/**
 * Detección automática del idioma original (japonés, chino, coreano o inglés) a partir de la página.
 * Port de `vision/langid.py`: el detector clasifica cada bloque y se confirma leyendo unas líneas con el OCR.
 */
import { blockArea, type DetectedBlock } from './types';

export interface ScriptCounts { kana: number; han: number; hangul: number; latin: number }

const LETTER = /\p{L}/u;
const LATIN = /\p{Script=Latin}/u;

/** Mínimo de letras para fiarse de la escritura: con menos, una sola palabra despista. */
export const MIN_LETTERS = 6;
/** Proporción de hangul a partir de la cual la página es coreana (nunca aparece en japonés). */
export const HANGUL_RATIO = 0.25;
/** Proporción de letras latinas a partir de la cual la página es inglesa. */
export const LATIN_RATIO = 0.7;
/** Proporción de CJK (kana + han) sobre el total para considerar la página de escribir vertical. */
export const CJK_RATIO = 0.5;
/**
 * Proporción de kana DENTRO del CJK por debajo de la cual los kanji solos se leen como chino:
 * el japonés siempre lleva kana (partículas, conjugaciones, furigana); el chino, no.
 */
export const KANA_RATIO = 0.2;

/** Caracteres que solo existen en chino tradicional (frente al simplificado); lista corta y conservadora. */
const TRADITIONAL_MARKERS = new Set(Array.from(
  '國學臺灣來說個時後點嗎麼們飯愛歡貝錯寫華億元員總經驗線紙張圖書語言變成練習題實現感謝機會應該國內傳統網頁軟體檔案資料夾對話視訊頻確隨拿沒過東車馬龍鳥島灣醫藥聽開關頭問聞間園連這哪還聲燈畫戀難類風景雲電霜靈飛齊黨擊戰擔據擴攝準備險餘館驚體驗蓋製見觀規親覺鐵鋪鑰',
));

export function scriptCounts(text: string): ScriptCounts {
  let kana = 0, han = 0, hangul = 0, latin = 0;
  for (const ch of text) {
    if (!LETTER.test(ch)) continue;
    const code = ch.codePointAt(0)!;
    if ((code >= 0x3040 && code <= 0x30ff) || (code >= 0xff66 && code <= 0xff9f)) kana++;
    else if ((code >= 0x4e00 && code <= 0x9fff) || (code >= 0x3400 && code <= 0x4dbf)) han++;
    else if ((code >= 0xac00 && code <= 0xd7af) || (code >= 0x1100 && code <= 0x11ff)) hangul++;
    else if (LATIN.test(ch)) latin++;
  }
  return { kana, han, hangul, latin };
}

/** Chino simplificado o tradicional (si no hay marcas claras, simplificado). */
function variant(text: string): 'zh' | 'zh-hant' {
  for (const ch of text) if (ch.codePointAt(0)! > 0x2e00 && TRADITIONAL_MARKERS.has(ch)) return 'zh-hant';
  return 'zh';
}

/** Idioma que corresponde a una cuenta de escrituras (`null` si no es concluyente). */
export function langFromCounts(counts: ScriptCounts, text = ''): 'ja' | 'en' | 'zh' | 'zh-hant' | 'ko' | null {
  const letters = counts.kana + counts.han + counts.hangul + counts.latin;
  if (letters < MIN_LETTERS) return null;
  if (counts.hangul && counts.hangul / letters >= HANGUL_RATIO) return 'ko'; // el hangul no existe en japonés ni en chino
  if (counts.latin / letters >= LATIN_RATIO) return 'en';
  const cjk = counts.kana + counts.han;
  if (!cjk || cjk / letters < CJK_RATIO) return null;
  if (counts.kana > 0 && counts.kana / cjk >= KANA_RATIO) return 'ja'; // hay kana suficiente: es japonés
  return counts.han ? variant(text) : null;
}

/** (idioma, confianza 0–1) según el detector; `null` si no hay texto suficiente. */
export function guessFromBlocks(blocks: DetectedBlock[], texts?: (string | null)[]): { lang: string | null; confidence: number } {
  let ja = 0, en = 0, n = 0;
  const readings: (string | null)[] = [];
  for (const [i, b] of blocks.entries()) {
    const weight = Math.sqrt(blockArea(b)) * Math.max(b.confidence, 0.2);
    if (b.langHint === 'ja') ja += weight;
    else if (b.langHint === 'eng') en += weight;
    if (b.vertical) ja += weight * 0.5;
    if (texts) readings.push(i < texts.length ? texts[i] : null);
    n++;
  }
  const script = scriptLang(readings);
  const total = ja + en;
  if (n < 2 || total <= 0) return { lang: script, confidence: 0 };
  const lang = ja >= en ? 'ja' : 'en';
  const share = (ja >= en ? ja : en) / total;
  if (script && script !== lang) return { lang: script, confidence: share }; // el texto leído manda sobre la pista del detector
  return { lang, confidence: share };
}

/** Idioma según la escritura del texto reconocido; `null` si no es concluyente. */
export function guessFromText(texts: string[]): string | null {
  const counts = texts.map(scriptCounts);
  const total = counts.reduce((a, c) => ({ kana: a.kana + c.kana, han: a.han + c.han, hangul: a.hangul + c.hangul, latin: a.latin + c.latin }),
    { kana: 0, han: 0, hangul: 0, latin: 0 });
  return langFromCounts(total, texts.join(''));
}

/** Idioma deducido solo de la escritura de los textos ya leídos. */
function scriptLang(readings: (string | null)[]): string | null {
  const textos = readings.filter((r): r is string => !!r);
  return textos.length ? guessFromText(textos) : null;
}

export const directionFor = (lang: string): 'rtl' | 'ltr' => (['ja', 'zh', 'zh-hant'].includes(lang) ? 'rtl' : 'ltr');