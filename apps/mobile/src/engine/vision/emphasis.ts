/** Palabras destacadas en negrita dentro de un texto del original. Port de `vision/emphasis.py` (mismos umbrales y mismos casos de prueba). */
import { CJK, components, LATIN, MIN_HEIGHT, MIN_LETTERS, type Glyph } from './lettering';

const MIN_GAP = 0.18;
const GAP_MARGIN = 1.15;
const MIN_RATIO = 1.3;
const CLEAR_MARGIN = 1.08;
const MAX_SHARE = 0.5;
const EDGES = /^[^\p{L}\p{N}_]+|[^\p{L}\p{N}_]+$/gu;
const size = (w: string) => [...w].length;

/** Palabras destacadas, en orden de lectura; las consecutivas van juntas. Ante la duda, ninguna. */
export function emphasizedWords(ink: Uint8Array | null, width: number, text: string, vertical: boolean): string[] {
  const words = text.split(/\s+/).filter(Boolean);
  if (!ink || vertical || words.length < 2 || CJK.test(text) || (text.match(LATIN)?.length ?? 0) < MIN_LETTERS) return [];
  const strokes = wordStrokes(ink, width, words);
  if (!strokes || strokes.filter(Boolean).length < 2) return [];
  const base = usual(strokes, words);
  const heavy = strokes.map((s) => s > 0 && s >= MIN_RATIO * base);
  const light = strokes.filter((s, i) => s > 0 && !heavy[i]);
  if (!heavy.includes(true) || !light.length || Math.min(...strokes.filter((_, i) => heavy[i])) < CLEAR_MARGIN * Math.max(...light)) return [];
  // Una palabra sin medida propia («I», «A») entre dos destacadas va con ellas.
  for (let i = 1; i < words.length - 1; i++) if (!strokes[i] && heavy[i - 1] && heavy[i + 1]) heavy[i] = true;
  const total = (list: string[]) => list.reduce((n, w) => n + size(w), 0);
  if (total(words.filter((_, i) => heavy[i])) > MAX_SHARE * total(words)) return [];
  const out: string[] = [];
  words.forEach((word, i) => {
    if (!heavy[i]) return;
    if (i && heavy[i - 1]) out[out.length - 1] += ` ${word}`;
    else out.push(word);
  });
  return out.map((p) => p.replace(EDGES, '')).filter(Boolean);
}

/** Grosor habitual: el primer cuarto ponderado por letras (la mediana ya sería de las destacadas si ocupan casi la mitad). */
function usual(strokes: number[], words: string[]): number {
  const pairs = strokes.map((s, i) => [s, size(words[i])]).filter(([s]) => s > 0).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const half = pairs.reduce((n, p) => n + p[1], 0) / 4;
  let seen = 0;
  for (const [s, n] of pairs) { seen += n; if (seen >= half) return s; }
  return pairs[pairs.length - 1][0];
}

/** Grosor medio del trazo de cada palabra (0 = sin medida), o `null` si los trazos no cuadran con las palabras leídas. */
function wordStrokes(ink: Uint8Array, width: number, words: string[]): number[] | null {
  const all = components(ink, width);
  if (all.length < MIN_LETTERS) return null;
  const tall = all.map((g) => g.h).sort((a, b) => a - b)[Math.trunc(0.8 * (all.length - 1))];
  if (tall < MIN_HEIGHT) return null;
  const letters = all.filter((g) => g.h >= 0.5 * tall && g.h <= 1.5 * tall).sort((a, b) => 2 * a.y0 + a.h - (2 * b.y0 + b.h) || a.x0 - b.x0);
  const rows: Glyph[][] = [];
  for (const g of letters) {
    const last = rows[rows.length - 1];
    if (last && g.y0 + g.h / 2 - last.reduce((n, r) => n + r.y0 + r.h / 2, 0) / last.length <= 0.6 * tall) last.push(g);
    else rows.push([g]);
  }
  const centers = rows.map((row) => row.reduce((n, r) => n + r.y0 + r.h / 2, 0) / row.length);
  // Los signos también cuentan para los huecos: sin su guion, «SPIDER-MAN» parecería dos palabras.
  for (const g of all) {
    if (g.h >= 0.5 * tall || !rows.length) continue;
    const off = centers.map((c) => Math.abs(g.y0 + g.h / 2 - c)), k = off.indexOf(Math.min(...off));
    if (off[k] <= 0.9 * tall) rows[k].push(g);
  }
  const gaps: [number, number, number][] = []; // [hueco, renglón, posición]
  rows.forEach((row, k) => {
    row.sort((a, b) => a.x0 - b.x0 || a.y0 - b.y0);
    let end = row[0].x0 + row[0].w;
    for (let j = 1; j < row.length; j++) { gaps.push([row[j].x0 - end, k, j]); end = Math.max(end, row[j].x0 + row[j].w); }
  });
  gaps.sort((a, b) => b[0] - a[0] || a[1] - b[1] || a[2] - b[2]);
  const need = words.length - rows.length;
  if (need < 0 || need > gaps.length) return null;
  if (need && gaps[need - 1][0] < MIN_GAP * tall) return null;
  if (need && need < gaps.length && gaps[need - 1][0] < GAP_MARGIN * Math.max(1, gaps[need][0])) return null;
  const cuts = new Set(gaps.slice(0, need).map(([, k, j]) => `${k},${j}`));
  const found: Glyph[][] = [];
  rows.forEach((row, k) => row.forEach((g, j) => { if (j === 0 || cuts.has(`${k},${j}`)) found.push([]); found[found.length - 1].push(g); }));
  // La anchura de cada palabra debe cuadrar con sus letras: si no, los trazos y el texto no van a la par.
  const spans = found.map((g) => Math.max(...g.map((b) => b.x0 + b.w)) - Math.min(...g.map((b) => b.x0)));
  const pitch = spans.reduce((a, b) => a + b, 0) / words.reduce((n, w) => n + size(w), 0);
  if (words.some((w, i) => size(w) > 2 && !(spans[i] / (pitch * size(w)) >= 0.4 && spans[i] / (pitch * size(w)) <= 2.2))) return null;
  return found.map((g) => stroke(ink, width, g.filter((b) => b.h >= 0.5 * tall && b.w <= 1.8 * tall)));
}

function stroke(ink: Uint8Array, width: number, letters: Glyph[]): number {
  if (letters.length < 2) return 0;
  let area = 0, edges = 0;
  for (const g of letters) {
    area += g.pixels.length;
    for (const p of g.pixels) { // con vecindad de 8, un vecino con tinta es siempre de la misma letra
      const x = p % width;
      if (x === 0 || !ink[p - 1]) edges++;
      if (x === width - 1 || !ink[p + 1]) edges++;
      if (p < width || !ink[p - width]) edges++;
      if (p + width >= ink.length || !ink[p + width]) edges++;
    }
  }
  return (2 * area) / edges;
}
