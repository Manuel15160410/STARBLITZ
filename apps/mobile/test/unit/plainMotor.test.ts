/**
 * Camino «en texto plano» de Hy-MT: plantillas oficiales, controles de calidad e hiperparámetros del servidor.
 * Espejo de `engine/tests/test_plain_motor.py` (paridad estricta entre los dos motores).
 * Con clientes SIMULADOS: se comprueba el protocolo y las decisiones del motor, no la calidad real del modelo.
 */
import { describe, expect, it } from 'vitest';
import type { Page, Project, Region } from '@starblitz/shared';
import { BuiltinClient, OpenAICompatibleClient, type ChatMessage } from '../../src/engine/translate/llm';
import { llamaArgs } from '../../src/engine/models/runtime';
import { PlainTranslator, buildPlainRequest, parsePlain } from '../../src/engine/translate/plain';
import { LLMClient } from '../../src/engine/translate/llm';
import { defaultStyle, newPage, newProject, newRegion } from '../../src/engine/core/schema';

const NO_CTX = { prevPage: null, nextPage: null, story: [], imageJpeg: null };

function project(patch: Partial<Parameters<typeof newProject>[0]> = {}): Project {
  return newProject({
    id: 'proj', name: 'Prueba', source_lang: 'en', target_variant: 'es-419', reading_direction: 'ltr',
    direction_auto: false, honorifics: 'adapt', sfx: 'keep', ...patch,
  });
}

function region(id: string, text: string, maxChars = 200): Region {
  return newRegion({
    id, order: 0, kind: 'dialogue', bbox: [0, 0, 100, 100], lines: [], vertical: false, line_size: 20, bubble: null,
    layout_box: [0, 0, 100, 100], source_text: text, ocr_confidence: 0.9, ocr_engine: 'test', max_chars: maxChars,
    style: defaultStyle(), erase: true, render: true,
  });
}

function pageOf(...texts: string[]): Page {
  const page = newPage({ id: 'p1', index: 0, filename: '1.png', ext: 'png', width: 800, height: 1200, sha1: 'a', dhash: '0', duplicate_of: null });
  page.regions = texts.map((t, i) => region(`r${i}`, t));
  return page;
}

/** Cliente de texto plano simulado: contesta con `reply` (o repitiendo las líneas numeradas del mensaje). */
class FakePlain extends LLMClient {
  plainCalls: { messages: ChatMessage[] }[] = [];
  constructor(private reply: ((messages: ChatMessage[]) => string | null) | null) {
    super({ temperature: 0.3, timeout_s: 60, use_vision: true });
  }
  override async chatPlain(messages: ChatMessage[]): Promise<string> {
    this.plainCalls.push({ messages });
    const custom = this.reply?.(messages);
    if (custom !== null && custom !== undefined) return custom;
    return messages[messages.length - 1].content;
  }
  async health() { return { ok: true }; }
  protected async chat(): Promise<string> { throw new Error('el camino plano no debe usar JSON'); }
}

async function translate(texts: string[], reply: ((m: ChatMessage[]) => string) | null, p = project()): Promise<Region[]> {
  const tr = new PlainTranslator(new FakePlain(reply), 'hy-mt2-1.8b-q4km', 'hymt',
    { review_threshold: 0.72, target_variant: p.target_variant });
  const res = await tr.translatePage(p, pageOf(...texts), NO_CTX);
  return res.updated;
}

describe('plantillas oficiales de Hy-MT', () => {
  it('usa las plantillas de terminología y de información de fondo cuando hay glosario e historial', () => {
    const u = buildPlainRequest('hymt', {
      lang: 'ja', texts: ['おはよう', '待って'], glossary: [{ source: '先輩', target: 'senpai' }],
      history: [{ source: 'ありがとう', target: 'Gracias' }], batch: true, variant: 'es-419',
    }).messages[0].content;
    expect(u).toContain('Reference the following translations:\n先輩 translates to senpai\n\n');
    expect(u).toContain('*[Background Information]*\nありがとう → Gracias\n\n');
    expect(u).toContain('Please translate the following text into Latin American Spanish, taking the provided background information into consideration.');
    expect(u).toContain('[Source Text]\n[1] おはよう\n[2] 待って');
  });

  it('con glosario y sin historial pide SOLO la traducción; en lote añade los delimitadores [n]', () => {
    const u = buildPlainRequest('hymt', { lang: 'ja', texts: ['おはよう'], glossary: [{ source: '先輩', target: 'senpai' }], history: [], batch: false, variant: 'es-419' })
      .messages[0].content;
    expect(u).toContain('you must ONLY output the translated result without any additional explanation');
    const lote = buildPlainRequest('hymt', { lang: 'ja', texts: ['おはよう', '待って'], glossary: [], history: [], batch: true, variant: 'es-419' })
      .messages[0].content;
    expect(lote).toContain('You must retain the exact same number of delimiters in the translation. Strictly do not omit, escape, or translate these symbols');
    expect(lote).toContain('Keep exactly one line per [n] marker');
    expect(lote).toContain('[1] おはよう\n[2] 待って');
  });

  it('el perfil añade la plantilla de estilo; sin perfil no la fuerza', () => {
    const con = buildPlainRequest('hymt', { lang: 'ja', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-419', profile: 'fiel' })
      .messages[0].content;
    expect(con).toContain('the translation style must strictly conform to [faithful to the source, preserving structure and nuance]');
    for (const [perfil, descriptor] of [['natural', 'natural and idiomatic Spanish'], ['coloquial', 'colloquial and natural spoken Spanish'],
      ['formal', 'formal register'], ['adaptacion', 'narrative adaptation prioritising effect over literalness']] as const) {
      const u = buildPlainRequest('hymt', { lang: 'ja', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-419', profile: perfil })
        .messages[0].content;
      expect(u).toContain(`conform to [${descriptor}]`);
    }
    const sin = buildPlainRequest('hymt', { lang: 'ja', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-419', profile: '' })
      .messages[0].content;
    expect(sin).not.toContain('translation style');
  });

  it('el fondo lleva los personajes con ficha y solo lo que existe', () => {
    const characters = [
      { source: '愛子', target: 'Aiko', gender: 'f' as const, speech: 'informal' },
      { source: '魔王', target: '', gender: '?' as const, speech: '' },
    ];
    const u = buildPlainRequest('hymt', {
      lang: 'ja', texts: ['x'], glossary: [], history: [{ source: '先輩', target: 'Senpai' }], batch: false, variant: 'es-419', characters,
    }).messages[0].content;
    expect(u).toContain('先輩 → Senpai\n愛子 → Aiko, female, speech: informal');
    expect(u).not.toContain('魔王');
    const plano = buildPlainRequest('hymt', {
      lang: 'ja', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-419',
      characters: [{ source: '魔王', target: '', gender: '?', speech: '' }],
    }).messages[0].content;
    expect(plano).not.toContain('Background Information');
  });

  it('la variante de español llega al destino y el genérico la mantiene', () => {
    const latam = buildPlainRequest('hymt', { lang: 'en', texts: ['Where are you going?'], glossary: [], history: [], batch: false, variant: 'es-419' })
      .messages[0].content;
    expect(latam).toContain('into Latin American Spanish');
    expect(latam).not.toContain('Peninsular');
    expect(latam.toLowerCase()).not.toContain('vosotros');
    const es = buildPlainRequest('hymt', { lang: 'en', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-ES' })
      .messages[0].content;
    expect(es).toContain('into Peninsular Spanish');
    const g = buildPlainRequest('generic', { lang: 'ja', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-ES' });
    expect(g.messages[1].content).toContain('Traduce del japonés al español de España:');
  });

  it('un solo mensaje de usuario, sin system y con extra vacío', () => {
    const req = buildPlainRequest('hymt', { lang: 'ja', texts: ['x'], glossary: [], history: [], batch: false, variant: 'es-419' });
    expect(req.messages).toHaveLength(1);
    expect(req.messages[0].role).toBe('user');
    expect(req.extra).toEqual({});
  });
});

describe('lectura de la respuesta y tope de tokens', () => {
  it('quita la numeración de un texto suelto', () => {
    expect(parsePlain('hymt', '[1] Hola', 1, false)).toEqual(['Hola']);
    expect(parsePlain('hymt', '[1]. Hola', 1, false)).toEqual(['Hola']);
    expect(parsePlain('hymt', '[1]: Hola', 1, false)).toEqual(['Hola']);
    expect(parsePlain('hymt', 'Hola', 1, false)).toEqual(['Hola']);
    expect(parsePlain('hymt', '[2] Hola', 1, false)).toEqual(['[2] Hola']); // no es el número pedido: no se toca
    expect(parsePlain('hymt', '[1] Hola\n[2] Adiós', 2, true)).toEqual(['Hola', 'Adiós']); // el lote se reparte como siempre
  });

  // Respuesta real de Hy-MT2-1.8B Q4_K_M (2026-12-22, página japonesa de 4 globos): las cuatro frases numeradas en UNA sola línea.
  const EN_UNA_LINEA = '[1] No hay problema. Deja todo en mis manos. [2] ¿De verdad vas a ir? Ya no puedes regresar. '
    + '[3] ¡Buenos días hoy! Hoy hace un clima maravilloso. [4] Maestro, espera un momento!! Ya estoy llegando.';
  const EN_CUATRO_GLOBOS = ['No hay problema. Deja todo en mis manos.', '¿De verdad vas a ir? Ya no puedes regresar.',
    '¡Buenos días hoy! Hoy hace un clima maravilloso.', 'Maestro, espera un momento!! Ya estoy llegando.'];

  it('reparte varias frases numeradas en una sola línea', () => {
    expect(parsePlain('hymt', EN_UNA_LINEA, 4, true)).toEqual(EN_CUATRO_GLOBOS);
  });

  it('reparte líneas unidas solo en parte', () => {
    expect(parsePlain('hymt', '[1] A [2] B\n[3] C', 3, true)).toEqual(['A', 'B', 'C']);
    expect(parsePlain('hymt', '[1] A\n[2] B [3] C', 3, true)).toEqual(['A', 'B', 'C']);
    expect(parsePlain('hymt', '[1] A [2] [3] C', 3, true)).toEqual(['A', '', 'C']); // la vacía se vuelve a pedir
  });

  it.each<[string, number, string[]]>([
    ['[1] Mira la nota [2] del libro\n[2] Adiós', 2, ['Mira la nota [2] del libro', 'Adiós']], // el 2 ya tiene su línea
    ['[1] Mira la nota [2] del libro', 3, ['Mira la nota [2] del libro', '', '']], // la secuencia no llega a n
    ['[1] Primero [3] y luego [2]', 3, ['Primero [3] y luego [2]', '', '']], // desordenada
    ['[1] Nota [2] aquí [2] Adiós', 2, ['Nota [2] aquí [2] Adiós', '']], // repetida: no se sabe cuál es el marcador
    ['[1] Son 2. No, 3) o 2: da igual', 3, ['Son 2. No, 3) o 2: da igual', '', '']], // cifras sin corchetes
    ['[1] En [1999] pasó [2] Adiós', 2, ['En [1999] pasó', 'Adiós']], // fuera de 1..n es texto
  ])('no rompe diálogos con corchetes o cifras: %j', (content, n, expected) => {
    expect(parsePlain('hymt', content, n, true)).toEqual(expected);
  });

  it('una página respondida en una línea se traduce en una sola llamada', async () => {
    let calls = 0;
    const out = await translate(['問題ない。全部俺に任せろ。', '本当に行くの？もう戻れないよ。',
      'おはよう！今日はいい天気だね。', '先生、ちょっと待って！今行きます。'], () => { calls += 1; return EN_UNA_LINEA; });
    expect(out.map((r) => r.translation)).toEqual(EN_CUATRO_GLOBOS);
    expect(calls).toBe(1);
  });

  it('el tope de salida nunca pasa de 1024', () => {
    const corto = buildPlainRequest('hymt', { lang: 'ja', texts: ['おはよう'], glossary: [], history: [], batch: false });
    expect(corto.maxTokens).toBe(96 + Math.max(24, [...'おはよう'].length * 3));
    expect(corto.maxTokens).toBeLessThan(1024);
    const largo = buildPlainRequest('hymt', { lang: 'ja', texts: Array(200).fill('あ'.repeat(80)), glossary: [], history: [], batch: true });
    expect(largo.maxTokens).toBe(1024);
  });
});

describe('controles de calidad en el camino plano', () => {
  it('«vosotros» en un proyecto latinoamericano marca variant y deja el texto en revisión', async () => {
    const [r] = await translate(['WHERE ARE YOU GOING?'], () => '¿Adónde vais vosotros?');
    expect(r.translation).toBe('¿ADÓNDE VAIS VOSOTROS?'); // el rótulo en mayúsculas del original se mantiene
    expect(r.flags).toContain('variant');
    expect(r.status).toBe('review');
    expect(r.review_note).toContain('vosotros');
  });

  it('ilegible, cortada e inventada marcan y revisan', async () => {
    const [g] = await translate(['Hello my friend, how are you today?'], () => '¡¡¡¡');
    expect(g.flags).toContain('garbled');
    expect(g.status).toBe('review');
    const [i] = await translate(["MAKE SURE IT'S DONE"], () => 'ASEGÚRATE DE QUE');
    expect(i.flags).toContain('incomplete');
    expect(i.status).toBe('review');
    const [v] = await translate(['Hi.'], () => 'Buenos días, me alegro mucho de volver a verte por aquí otra vez');
    expect(v.flags).toContain('invented');
    expect(v.status).toBe('review');
  });

  it('aplica match_case: los rótulos en mayúsculas se traducen en mayúsculas', async () => {
    const [a] = await translate(['WHAT ARE YOU DOING HERE?!'], () => '¿Qué haces aquí?');
    expect(a.translation).toBe('¿QUÉ HACES AQUÍ?');
    const [b] = await translate(['What are you doing here?!'], () => '¿QUÉ HACES AQUÍ?');
    expect(b.translation).toBe('¿QUÉ HACES AQUÍ?'); // sin rótulo en el original se deja como venga
  });

  it('una traducción sana sigue quedando traducida y sin marcas', async () => {
    const tr = new PlainTranslator(new FakePlain((m) => {
      const lines = m[m.length - 1].content.split('\n').filter((l) => /^\[\d+\] /.test(l));
      return lines.map((l, i) => `${l.slice(0, 4)} ${i === 0 ? 'Buenos días.' : 'Gracias.'}`).join('\n');
    }), 'hy-mt2-1.8b-q4km', 'hymt', { review_threshold: 0.72 });
    const res = await tr.translatePage(project(), pageOf('Good morning.', 'Thank you.'), NO_CTX);
    expect(res.updated.map((r) => r.translation)).toEqual(['Buenos días.', 'Gracias.']);
    expect(res.updated.every((r) => r.status === 'translated' && r.flags.length === 0)).toBe(true);
  });
});

describe('hiperparámetros del cliente integrado', () => {
  function sseResponse(): Response {
    const lines = ['data: ' + JSON.stringify({ choices: [{ delta: { content: 'Hola' } }] }) + '\n\n', 'data: [DONE]\n\n'];
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const l of lines) controller.enqueue(new TextEncoder().encode(l));
        controller.close();
      },
    });
    return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream' } });
  }

  it('manda la penalización de repetición que recomienda Hy-MT; el cliente genérico no', async () => {
    const original = globalThis.fetch;
    const captured: { url: string; body: string }[] = [];
    globalThis.fetch = (async (url: string, init: { body?: string }) => {
      captured.push({ url, body: String(init.body) });
      return sseResponse();
    }) as never;
    try {
      const runtime = { acquire: async () => ({ baseUrl: 'http://127.0.0.1:1', apiKey: '', release() { /* nada */ } }) } as never;
      const builtin = new BuiltinClient({ temperature: 0.3, timeout_s: 60, use_vision: false }, runtime);
      const out = await builtin.chatPlain([{ role: 'user', content: 'hola' }], { model: 'hy-mt2-1.8b-q4km' });
      expect(out).toBe('Hola');
      const body = JSON.parse(captured[0].body) as Record<string, unknown>;
      expect(body.repetition_penalty).toBe(1.05);
      expect(body.temperature).toBe(0); // determinismo dentro del capítulo

      const gen = new OpenAICompatibleClient({ temperature: 0.3, timeout_s: 60, use_vision: false }, 'http://127.0.0.1:1/v1');
      globalThis.fetch = (async (url: string, init: { body?: string }) => {
        captured.push({ url, body: String(init.body) });
        return new Response(JSON.stringify({ choices: [{ message: { content: 'Hola' } }] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } });
      }) as never;
      await gen.chatPlain([{ role: 'user', content: 'hola' }], { model: 'm' });
      const genBody = JSON.parse(captured[1].body) as Record<string, unknown>;
      expect('repetition_penalty' in genBody).toBe(false);
      expect('repeat_penalty' in genBody).toBe(false);
    } finally {
      globalThis.fetch = original;
    }
  });
});

describe('opciones de llama-server', () => {
  it('el nivel completo lleva KV cuantizado y prefill; los de reintento los descartan', () => {
    const full = llamaArgs({ ctx: 4096, threads: 4, gpuLayers: null, mmproj: null, level: 'full' });
    expect(full).toEqual(expect.arrayContaining(['-t', '4', '--cache-type-k', 'q8_0', '--cache-type-v', 'q8_0', '-ub', '512']));
    const basic = llamaArgs({ ctx: 4096, threads: 4, gpuLayers: null, mmproj: null, level: 'basic' });
    expect(basic).toContain('-t');
    expect(basic).not.toContain('--cache-type-k');
    expect(basic).not.toContain('-ub');
    const bare = llamaArgs({ ctx: 4096, threads: 4, gpuLayers: null, mmproj: null, level: 'bare' });
    expect(bare).toEqual(['-c', '4096', '--parallel', '1', '-t', '4']);
  });
});