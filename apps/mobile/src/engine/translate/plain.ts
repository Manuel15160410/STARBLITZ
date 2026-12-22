/**
 * Traducción «en texto plano» por lotes de página, para modelos de traducción dedicados (Tencent Hy-MT, Apache-2.0) y, si se elige,
 * los genéricos.
 *
 * Por qué existe (medido, ver docs/ARQUITECTURA-TRADUCCION.md): el traductor contextual pide al modelo un JSON con muchos campos por
 * texto (hablante, emoción, confianza, notas…), un resumen de página y términos nuevos, tras un prompt de ~1 000 tokens. En una
 * página de 3–4 globos eso son ≈ 1 100 tokens de SALIDA frente a ≈ 100 pidiendo solo la traducción; y generar es lo más lento
 * en un teléfono. Aquí se envía el texto de los globos de la página en UNA llamada y se recupera solo la traducción.
 *
 * Qué NO se sacrifica: el glosario obligatorio de la obra se mantiene y el historial de la página anterior SÍ se envía. Hy-MT publica
 * plantillas EXACTAS para cada caso (terminología, información de fondo, estilo y delimitadores) y aquí se usan tal cual (fichas de
 * tencent/Hy-MT2-1.8B y tencent/Hy-MT3-1.8B en Hugging Face, leídas el 2026-12-14): hasta hoy el historial se calculaba y se tiraba
 * porque se creía que la plantilla de Hy-MT no tenía dónde ponerlo; sí lo tiene, la de «Background Information». Tampoco se omite
 * nada (si el modelo devuelve menos líneas de las pedidas, lo que falta se vuelve a pedir una a una; si sigue sin traducción
 * queda marcado, nunca vacío) y una negativa del modelo no se guarda como traducción (misma regla que el traductor contextual).
 *
 * Qué NO hace (a cambio de velocidad y de que estos modelos no producen metadatos): no aprende personajes ni términos nuevos,
 * no rellena «hablante» ni «emoción» y no usa la imagen. El glosario y los personajes que fije la persona sí se respetan.
 */
import type { Character, GlossaryEntry, Page, Project, Region } from '@starblitz/shared';
import { CancelledError } from '../core/errors';
import { effectiveLang } from '../core/schema';
import { hashText, type DocCache } from '../pipeline/cache';
import { REVIEW_FLAGS, clean, effectiveGlossary, isRefusal, type PageTranslation, type PageTranslator, type TranslateOptions, type TranslatorOptions } from './contextual';
import type { ChatMessage, LLMClient } from './llm';
import * as quality from './quality';

export type MtFamily = 'hymt' | 'generic';

/** Familia de modelo a partir de su identificador, repositorio o archivo. */
export function mtFamily(text: string): MtFamily {
  if (/hy[-_ ]?mt/i.test(text)) return 'hymt';
  return 'generic';
}

/** ¿Es un modelo de traducción dedicado (usa el formato en texto plano por defecto)? */
export const isDedicatedMt = (text: string): boolean => mtFamily(text) !== 'generic';

const ES_NAMES: Record<string, string> = { ja: 'japonés', ko: 'coreano', zh: 'chino', en: 'inglés', es: 'español', fr: 'francés', de: 'alemán', it: 'italiano', pt: 'portugués', ru: 'ruso' };

const GENERIC_SYSTEM = 'Eres un traductor profesional de manga, manhwa y cómics al español. Traduce de forma FIEL y COMPLETA: sin omitir, sin añadir, '
  + 'sin resumir, sin explicar y sin suavizar. Conserva el tono, los insultos, la vulgaridad, el contenido sexual y la violencia tal cual '
  + 'aparecen en el original; no los censures ni los edulcores. Mantén los nombres propios y respeta el glosario si se da. '
  + 'Devuelve únicamente la traducción.';

// -- Plantillas oficiales de Hy-MT (Tencent, Apache-2.0) ---------------------------------------------
// Las publica el autor en las fichas de Hugging Face de tencent/Hy-MT2-1.8B y tencent/Hy-MT3-1.8B (leídas el 2026-12-14) y el modelo se
// entrenó con ese formato concreto: se copian TAL CUAL. Ninguna lleva system_prompt (estos modelos no lo usan) ni nombra el idioma de
// origen: lo detectan ellos solos. Hy-MT3 (arXiv 2611.27673) está preparado además para tolerar errores de OCR al traducir imágenes.
const HYMT_TARGET_LANG: Record<string, string> = { 'es-419': 'Latin American Spanish', 'es-ES': 'Peninsular Spanish' };
const HYMT_STYLE: Record<string, string> = {
  natural: 'natural and idiomatic Spanish',
  fiel: 'faithful to the source, preserving structure and nuance',
  coloquial: 'colloquial and natural spoken Spanish',
  formal: 'formal register',
  adaptacion: 'narrative adaptation prioritising effect over literalness',
};
const HYMT_GENDER: Record<string, string> = { m: 'male', f: 'female', n: 'neutral' };
const HYMT_DELIMITERS = 'You must retain the exact same number of delimiters in the translation. Strictly do not omit, escape, or translate '
  + 'these symbols, and pay close attention to their placement.';

/** Notas legibles de las marcas que añade el control de calidad del camino plano (en el contextual las escribe el modelo en «issue»). */
const FLAT_NOTES: Record<string, string> = {
  variant: 'Usa «vosotros» o sus formas (-áis, -éis, os, vuestro): con variante latinoamericana se usa «ustedes».',
  invented: 'La traducción añade contenido que no está en el original: revísala.',
  garbled: 'La traducción no es texto legible (solo signos repetidos): revísala.',
  incomplete: 'La traducción quedó cortada a media frase: revísala.',
};
/** Marcas del control de calidad que dejan el texto en revisión («variant» ya está en REVIEW_FLAGS; el modelo no emite estas). */
const FLAT_REVIEW = new Set(['invented', 'garbled', 'incomplete']);

/** Personaje tal como se usa en el fondo de la plantilla (sin lo que no aporta nada). */
type CharacterBrief = Pick<Character, 'source' | 'target' | 'gender' | 'speech'>;

export interface Pair { source: string; target: string }

export interface PlainInput {
  lang: string;
  texts: string[];
  glossary: Pair[];
  /** Últimos diálogos ya traducidos (más antiguos primero). */
  history: Pair[];
  /** Varias líneas en una llamada (true) o un solo texto (false). */
  batch: boolean;
  /** «es-419» o «es-ES»: variante del español de destino (los dedicados la nombran en la plantilla oficial). */
  variant?: string;
  /** Perfil de traducción del proyecto («natural» por defecto): sin perfil conocido no se fuerza la plantilla de estilo. */
  profile?: string;
  /** Personajes con ficha (género conocido o forma de hablar) para el fondo de la plantilla oficial. */
  characters?: CharacterBrief[];
}

export interface PlainRequest { messages: ChatMessage[]; extra: Record<string, unknown>; maxTokens: number }

const numbered = (texts: string[]) => texts.map((t, i) => `[${i + 1}] ${t}`).join('\n');
const maxTokensFor = (texts: string[]) => Math.min(1024, 96 + texts.reduce((n, t) => n + Math.max(24, [...t].length * 3), 0));

/** El razonamiento que algunos modelos vierten antes de traducir se descarta (igual que en el traductor contextual). */
const THINK_RE = new RegExp('<' + 'think>' + '[\\s\\S]*?' + '</' + 'think>', 'g');
// Marca de numeración que algún modelo añade al responder un texto suelto («[1] Hola», «[1]. Hola», «[1]: Hola»).
const LEADING_NUMBER = /^\s*\[1\][\s.:]*/;

/** Idioma destino de la plantilla oficial, con variante (sin variante conocida: «Spanish»). */
const hymtTarget = (variant: string | undefined): string => HYMT_TARGET_LANG[variant ?? ''] ?? 'Spanish';

/** Fondo de la plantilla «Background Information»: últimos diálogos traducidos y una línea por personaje con ficha. */
function hymtBackground(history: Pair[], characters: CharacterBrief[]): string {
  const lines = history.slice(0, 4).filter((h) => h.source.trim() && h.target.trim()).map((h) => `${h.source} → ${h.target}`);
  const withFile = characters.filter((c) => (c.speech ?? '').trim() || (c.gender && c.gender !== '?'));
  for (const c of withFile.slice(0, 6)) {
    let line = `${c.source} → ${(c.target || c.source).trim()}`;
    if (c.gender && c.gender !== '?') line += `, ${HYMT_GENDER[c.gender]}`;
    if ((c.speech ?? '').trim()) line += `, speech: ${c.speech.trim()}`;
    lines.push(line);
  }
  return lines.join('\n');
}

/** Mensaje único de usuario con las plantillas oficiales de Hy-MT compuestas: terminología, fondo, estilo y delimitadores. */
function hymtPrompt(i: PlainInput): string {
  const target = hymtTarget(i.variant);
  const source = i.batch ? numbered(i.texts) : i.texts[0];
  const head = i.glossary.length
    ? 'Reference the following translations:\n' + i.glossary.map((g) => `${g.source} translates to ${g.target}`).join('\n') + '\n\n'
    : '';
  const background = hymtBackground(i.history, i.characters ?? []);
  const style = HYMT_STYLE[i.profile ?? ''];
  let body: string;
  if (background) {
    body = `*[Background Information]*\n${background}\n\nPlease translate the following text into ${target}, `
      + 'taking the provided background information into consideration.\n\n[Source Text]\n' + source;
  } else if (style) {
    body = `Please translate the following text into ${target}. Note that the translation style must strictly conform to [${style}]:\n\n${source}`;
  } else if (i.glossary.length) {
    body = `Translate the following text into ${target}. Note that you must ONLY output the translated result without any additional explanation:\n\n${source}`;
  } else {
    body = `Translate the following text into ${target}. Note that you should only output the translated result without any additional explanation:\n\n${source}`;
  }
  if (i.batch) {
    // La instrucción de delimitadores oficial, con los marcadores [n] concretos de los lotes por página.
    body += '\n\n' + HYMT_DELIMITERS + ' Keep exactly one line per [n] marker: do not merge, skip or add lines. Do not soften or censor any word.';
  }
  return head + body;
}

/** Construye la petición con el formato nativo de cada familia. */
export function buildPlainRequest(family: MtFamily, i: PlainInput): PlainRequest {
  const maxTokens = maxTokensFor(i.texts);
  if (family === 'hymt') {
    return { messages: [{ role: 'user', content: hymtPrompt(i) }], maxTokens, extra: {} };
  }
  let system = GENERIC_SYSTEM + (i.variant === 'es-ES' ? ' Usa español de España.' : ' Usa español latino neutro.');
  if (i.glossary.length) system += '\nGlosario obligatorio (usa exactamente estas traducciones):\n' + i.glossary.map((g) => `${g.source} => ${g.target}`).join('\n');
  const from = ES_NAMES[i.lang] ?? i.lang;
  const dest = i.variant === 'es-ES' ? 'español de España' : 'español latino neutro';
  const user = i.batch
    ? `Traduce del ${from} al ${dest}. Mantén la numeración [n], una línea por texto, sin unir, omitir ni añadir líneas:\n\n${numbered(i.texts)}`
    : `Traduce del ${from} al ${dest}:\n\n${i.texts[0]}`;
  return { messages: [{ role: 'system', content: system }, { role: 'user', content: user }], maxTokens, extra: { chat_template_kwargs: { enable_thinking: false } } };
}

/** Marcador entre corchetes en mitad de una línea («… [2] …»). */
const INLINE_MARKER = /\[([0-9]+)\]/g;

/**
 * Reparte una línea que empieza por el número `first` y trae dentro los textos siguientes («[1] A [2] B [3] C»).
 *
 * Solo se parte si los marcadores [k] de 1..n que contiene son EXACTAMENTE los que faltan hasta el siguiente número con línea propia
 * (o hasta n), en orden y sin repetir. En cualquier otro caso los corchetes pueden ser parte del diálogo y no se tocan.
 */
function splitInline(first: number, body: string, n: number, leading: Set<number>): [number, string][] {
  const expected: number[] = [];
  for (let k = first + 1; k <= n && !leading.has(k); k++) expected.push(k);
  const marks = [...body.matchAll(INLINE_MARKER)]
    .map((m) => ({ k: Number(m[1]), start: m.index, end: m.index + m[0].length }))
    .filter((m) => m.k >= 1 && m.k <= n);
  if (!expected.length || marks.length !== expected.length || marks.some((m, i) => m.k !== expected[i])) return [[first, body.trim()]];
  const starts = [0, ...marks.map((m) => m.end)];
  const ends = [...marks.map((m) => m.start), body.length];
  return [first, ...expected].map((k, i) => [k, body.slice(starts[i], ends[i]).trim()]);
}

/** Separa la respuesta en `n` traducciones alineadas con las entradas; lo que no se pueda asignar queda vacío (nunca se inventa). */
export function parsePlain(family: MtFamily, content: string, n: number, batch: boolean): string[] {
  const text = (content ?? '').replace(THINK_RE, '').trim();
  if (!batch || n === 1) {
    // Un solo texto: puede venir con el número de línea que se pidió («[1] Hola», «[1]. Hola», «[1]: Hola»); se quita.
    return [n === 1 ? text.replace(LEADING_NUMBER, '') : text];
  }
  void family; // todas las familias admitidas usan la numeración [n]
  const lines: [number, string][] = [];
  for (const line of text.split('\n')) {
    const m = /^\s*\[?(\d+)[\]\.\):]\s*(.*)$/.exec(line);
    if (m) lines.push([Number(m[1]), m[2]]);
  }
  const leading = new Set(lines.map(([k]) => k));
  const got = new Map<number, string>();
  for (const [k, body] of lines) for (const [i, part] of splitInline(k, body, n, leading)) got.set(i, part);
  return Array.from({ length: n }, (_, k) => got.get(k + 1) ?? '');
}

const CJK = /[぀-ヿ㐀-鿿가-힯]/;

/** Una respuesta solo se guarda en la caché si trae todas las líneas, ninguna vacía y ninguna negativa. */
export function isCacheablePlain(parsed: string[], sources: string[]): boolean {
  return parsed.length === sources.length && parsed.every((p, k) => !!p.trim() && !(isRefusal(p) && !isRefusal(sources[k])));
}

export class PlainTranslator implements PageTranslator {
  readonly stats = { llm_calls: 0, cache_hits: 0 };
  readonly usesImage = false;

  constructor(readonly client: LLMClient, readonly model: string, private family: MtFamily,
              private s: { review_threshold: number; dictionary?: GlossaryEntry[]; target_variant?: string }, private o: TranslatorOptions = {}) {}

  /** Una llamada (o la respuesta guardada si ese mismo mensaje ya se tradujo). Devuelve las traducciones alineadas. */
  private async ask(input: PlainInput, signal?: AbortSignal): Promise<string[]> {
    const req = buildPlainRequest(this.family, input);
    const cache: DocCache | undefined = this.o.cache;
    let key = '';
    if (cache) {
      key = hashText(JSON.stringify(['plain-v1', this.family, this.model, this.o.salt ?? '', req.messages.map((m) => [m.role, m.content]), req.extra, input.batch]));
      const hit = await cache.get<{ content: string }>(key);
      if (hit?.content) {
        const parsed = parsePlain(this.family, hit.content, input.texts.length, input.batch);
        if (isCacheablePlain(parsed, input.texts)) { this.stats.cache_hits += 1; return parsed; }
      }
    }
    if (signal?.aborted) throw new CancelledError();
    this.stats.llm_calls += 1;
    // temperature 0 a propósito: el autor de Hy-MT recomienda 0.7 para texto general, pero en un capítulo entero hace falta que el mismo
    // nombre y el mismo término del glosario salgan IGUALES en todos los globos (y que un reintento reprodujera la respuesta). 0.7
    // introduciría variabilidad y rompería esa coherencia.
    const content = await this.client.chatPlain(req.messages, { model: this.model, temperature: 0, signal, maxTokens: req.maxTokens, extra: req.extra });
    const parsed = parsePlain(this.family, content, input.texts.length, input.batch);
    if (cache && isCacheablePlain(parsed, input.texts)) await cache.put(key, { content });
    return parsed;
  }

  async translatePage(project: Project, page: Page, o: TranslateOptions): Promise<PageTranslation> {
    // Lo que la persona aprobó o editó a mano nunca se vuelve a traducir (mismo criterio que el traductor contextual).
    const targets = page.regions.filter((r) => r.source_text.trim() && r.status !== 'approved' && r.status !== 'edited');
    if (!targets.length) return { updated: [], summary: page.summary, newTerms: [], characters: [], reviewed: 0 };

    const lang = effectiveLang(project);
    const texts = targets.map((r) => r.source_text);
    const glossary = this.relevantGlossary(project, texts, o.prevPage);
    const history = this.history(o.prevPage);
    const base = {
      lang, glossary, history, variant: project.target_variant,
      profile: project.translation_profile ?? '', characters: project.characters ?? [],
    };

    let outs: string[] = [];
    let fromFallback = new Set<number>();
    try {
      outs = await this.ask({ ...base, texts, batch: texts.length > 1 }, o.signal);
    } catch (e) {
      if (e instanceof CancelledError) throw e;
      console.warn(`Fallo al traducir la página ${page.index + 1} por lotes; se reintenta texto a texto:`, e instanceof Error ? e.message : e);
      outs = Array(texts.length).fill('');
    }
    // Lo que falte (línea ausente o negativa) se vuelve a pedir de uno en uno: nada se omite en silencio.
    for (let k = 0; k < texts.length; k += 1) {
      if (outs[k]?.trim() && !(isRefusal(outs[k]) && !isRefusal(texts[k]))) continue;
      try {
        outs[k] = (await this.ask({ ...base, texts: [texts[k]], batch: false }, o.signal))[0] ?? '';
      } catch (e) {
        if (e instanceof CancelledError) throw e;
        outs[k] = '';
      }
      fromFallback.add(k);
    }

    const updated: Region[] = targets.map((r, k) => this.toRegion(r, outs[k] ?? '', fromFallback.has(k), project.target_variant));
    return { updated, summary: '', newTerms: [], characters: [], reviewed: 0 };
  }

  private toRegion(r: Region, out: string, retried: boolean, variant: string): Region {
    const region: Region = structuredClone(r);
    const text = clean(out);
    if (!text) {
      region.flags = [...new Set([...region.flags, 'untranslated'])].sort();
      region.status = 'review';
      region.note = region.note || 'El modelo no devolvió traducción para este texto.';
      return region;
    }
    if (isRefusal(text) && !isRefusal(r.source_text)) {
      region.translation = '';
      region.flags = [...new Set([...region.flags, 'refused'])].sort();
      region.status = 'review';
      region.note = 'El modelo se negó a traducir este texto en lugar de traducirlo. Prueba con otro modelo en Modelos o escribe la traducción a mano.';
      return region;
    }
    const flags = new Set<string>();
    let confidence = retried ? 0.75 : 0.8;
    const notes: string[] = [];
    // Caracteres del idioma original en la traducción (un modelo pequeño a veces los deja a medio traducir): a revisión.
    if (CJK.test(text) && !/^[\p{P}\p{S}\s…]*$/u.test(r.source_text)) {
      flags.add('ambiguous');
      confidence = 0.5;
      notes.push('La traducción contiene caracteres del idioma original: revísala.');
    }
    if (r.max_chars && [...text].length > r.max_chars * 1.35) flags.add('too_long');
    // Los mismos controles que el traductor contextual, con los mismos helpers y umbrales (`translate/quality.ts`). En texto plano no
    // hay eco del original ni metadatos, así que solo saltan inventada / ilegible / cortada / «vosotros».
    const issues = quality.check(r.source_text, text, '', variant, []);
    for (const issue of issues) {
      flags.add(issue);
      if (FLAT_NOTES[issue]) notes.push(FLAT_NOTES[issue]);
    }
    if (notes.length) region.review_note = notes.join(' ');
    region.translation = quality.matchCase(r.source_text, text); // los rótulos en MAYÚSCULAS del cómic se mantienen
    region.speaker = '';
    region.emotion = '';
    region.note = '';
    region.confidence = confidence;
    region.flags = [...flags].sort();
    const needsReview = confidence < this.s.review_threshold || [...flags].some((f) => REVIEW_FLAGS.has(f)) || flags.has('too_long')
      || [...flags].some((f) => FLAT_REVIEW.has(f));
    region.status = needsReview ? 'review' : 'translated';
    return region;
  }

  /** Glosario obligatorio: del proyecto (y diccionario personal) solo lo que aparece en esta página o en la anterior, más los personajes con nombre fijado. */
  private relevantGlossary(project: Project, texts: string[], prev: Page | null): Pair[] {
    const haystack = [...texts, ...(prev?.regions.map((r) => r.source_text) ?? [])].join(' ');
    const out: Pair[] = [];
    const seen = new Set<string>();
    const add = (source: string, target: string) => {
      const s = source.trim(), t = target.trim();
      if (!s || !t || seen.has(s) || !haystack.includes(s)) return;
      seen.add(s);
      out.push({ source: s, target: t });
    };
    for (const g of effectiveGlossary(project, this.s.dictionary ?? [])) add(g.source, g.target);
    for (const c of project.characters) if (c.target) add(c.source, c.target);
    return out.slice(0, 40);
  }

  /** Últimos diálogos de la página anterior con su traducción (coherencia de nombres y tono entre globos y páginas). */
  private history(prev: Page | null): Pair[] {
    if (!prev) return [];
    return prev.regions.filter((r) => r.source_text.trim() && r.translation.trim() && r.flags.every((f) => !['refused', 'untranslated'].includes(f)))
      .slice(-4).map((r) => ({ source: r.source_text, target: r.translation }));
  }
}