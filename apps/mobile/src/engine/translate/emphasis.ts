/** Qué palabras de la traducción van en negrita. Port de `translate/emphasis.py`. */
import { wordKey, type Region } from '@starblitz/shared';
import { CancelledError } from '../core/errors';

const MAX_SHARE = 0.6;
const MAX_ASK = 40;
const FILLER = new Set('a al con de del el en es la las lo los mi mis no o para por que se si su sus tu tus un una unas unos y'.split(' '));

export type EmphasisAsk = (items: { region: Region; phrases: string[] }[]) => Promise<string[][]>;

const wordsOf = (text: string) => text.split(/\s+/).map(wordKey).filter(Boolean);

/** Iguales, o la misma raíz con otra terminación («increíble» / «increíbles»). */
function same(a: string, b: string): boolean {
  if (a === b) return true;
  const n = Math.min(a.length, b.length), stem = Math.max(4, n - 2);
  return n >= 4 && a.slice(0, stem) === b.slice(0, stem) && Math.abs(a.length - b.length) <= 3;
}

/** Palabras de la traducción (`words`, ya normalizadas) que corresponden a `phrase`. */
export function locate(phrase: string, words: string[], exact = false): string[] {
  const keys = wordsOf(phrase);
  const content = keys.filter((k) => !FILLER.has(k));
  const wanted = content.length ? content : keys;
  if (exact) return wanted.length && wanted.every((k) => words.includes(k)) ? wanted : [];
  return words.filter((w) => wanted.some((k) => same(w, k)));
}

/** Rellena `emphasis` en las regiones recién traducidas. Es un adorno: si algo falla, el texto se rotula sin destacar. */
export async function applyEmphasis(regions: Region[], known: { source: string; target: string }[], ask: EmphasisAsk): Promise<void> {
  const targets = new Map<string, string>();
  for (const k of known) if (k.source.trim() && k.target.trim() && !targets.has(wordKey(k.source))) targets.set(wordKey(k.source), k.target);
  const found = new Map<Region, string[]>();
  let pending: { region: Region; phrases: string[] }[] = [];
  for (const r of regions) {
    const words = wordsOf(r.translation);
    if (!r.emphasis_source?.length || !words.length) {
      r.emphasis = (r.emphasis ?? []).filter((w) => words.includes(w)); // sin negrita en el original: se respeta lo que puso la persona
      continue;
    }
    const hits: string[] = [], phrases: string[] = [];
    for (const phrase of r.emphasis_source) {
      const target = targets.get(wordKey(phrase));
      const hit = target ? locate(target, words) : locate(phrase, words, true);
      if (hit.length) hits.push(...hit);
      else phrases.push(phrase);
    }
    found.set(r, hits);
    if (phrases.length) pending.push({ region: r, phrases });
  }
  pending = pending.slice(0, MAX_ASK);
  if (pending.length) {
    let answers: string[][] = [];
    try { answers = await ask(pending); } catch (e) {
      if (e instanceof CancelledError) throw e;
      console.warn('No se pudo trasladar la negrita del original:', e instanceof Error ? e.name : 'error');
    }
    pending.forEach(({ region }, i) => {
      for (const phrase of answers[i] ?? []) found.get(region)!.push(...locate(phrase, wordsOf(region.translation)));
    });
  }
  for (const [r, hits] of found) {
    const words = wordsOf(r.translation);
    const chosen = [...new Set(words)].filter((w) => hits.includes(w));
    const len = (list: string[]) => list.reduce((n, w) => n + w.length, 0);
    r.emphasis = len(words.filter((w) => chosen.includes(w))) / Math.max(1, len(words)) <= MAX_SHARE ? chosen : [];
  }
}
