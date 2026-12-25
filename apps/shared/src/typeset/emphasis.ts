/** Negrita por palabra. `Region.emphasis` guarda las palabras en minúsculas y sin signos; dentro de la maquetación van marcadas. */
import type { FontRole, Region, TextStyle } from '../types';

/** Marca interna (uso privado de Unicode) delante de cada palabra destacada; nunca se dibuja ni se guarda. */
export const MARK = '\uE000';
/** Tipografías con un solo grosor: ahí lo destacado se inclina, porque la negrita no se vería. */
const SINGLE_WEIGHT = new Set<FontRole>(['shout', 'sfx', 'handwritten']);

/** Palabra sin signos alrededor y en minúsculas (igual que `word_key` en Python). */
export const wordKey = (word: string): string => word.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, '').toLowerCase();

export function markEmphasis(text: string, emphasis: string[] | undefined): string {
  if (!emphasis?.length) return text;
  const keys = new Set(emphasis);
  return text.replace(/\S+/g, (w) => (keys.has(wordKey(w)) ? MARK + w : w));
}

export interface TextRun { text: string; bold: boolean }

/** Tramos seguidos de una línea con el mismo grosor. */
export function textRuns(line: string): TextRun[] {
  const runs: TextRun[] = [];
  for (const word of line.split(' ')) {
    const bold = word.startsWith(MARK), text = bold ? word.slice(1) : word, last = runs[runs.length - 1];
    if (last && last.bold === bold) last.text += ` ${text}`;
    else runs.push({ text, bold });
  }
  return runs;
}

export function emphasisStyle(style: TextStyle): TextStyle {
  return SINGLE_WEIGHT.has(style.font) ? { ...style, italic: !style.italic } : { ...style, bold: true };
}

/** Palabras de la traducción para elegir cuáles se destacan en el editor (cada una una vez, en orden). */
export function emphasisChoices(region: Pick<Region, 'translation' | 'emphasis'>): { key: string; label: string; on: boolean }[] {
  const out = new Map<string, { key: string; label: string; on: boolean }>();
  for (const w of region.translation.split(/\s+/)) {
    const key = wordKey(w);
    if (key && !out.has(key)) out.set(key, { key, label: w.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ''), on: !!region.emphasis?.includes(key) });
  }
  return [...out.values()];
}

/** Lista nueva al pulsar una palabra; de paso quita las que ya no están en la traducción. */
export function toggleEmphasis(region: Pick<Region, 'translation' | 'emphasis'>, key: string): string[] {
  return emphasisChoices(region).filter((c) => (c.key === key ? !c.on : c.on)).map((c) => c.key);
}
