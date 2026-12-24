/**
 * Rasgos medibles de la letra original (grosor, inclinación y anchura) y la tipografía de la app que más se les parece.
 * Port de `vision/lettering.py`: mismos umbrales, mismas medidas de referencia (`lettering_faces.json`) y mismos casos de prueba.
 */
import type { TextStyle } from '@starblitz/shared';
import raw from './lettering_faces.json';

export interface Lettering { weight: number; slant: number; width: number }
type Face = Pick<TextStyle, 'font' | 'bold' | 'italic'>;
interface FaceRef extends Face { upper: number[]; lower: number[] }
const FACES = raw.faces as FaceRef[];

export const MIN_LETTERS = 6;
export const MIN_HEIGHT = 14;
const SHEARS = Array.from({ length: 14 }, (_, i) => Math.round((i - 3) * 4) / 100);
const SCALE = [0.02, 0.08, 0.1];
const KEEP_MARGIN = 1.5;
export const LATIN = /[A-Za-zÀ-ÖØ-öø-ÿ]/g;
export const CJK = /[぀-ヿ㐀-鿿가-힯]/;

export interface Glyph { x0: number; y0: number; w: number; h: number; pixels: number[] }

/** Componentes conexas con vecindad de 8 (como `connectedComponentsWithStats`), sin depender de OpenCV. */
export function components(ink: Uint8Array, width: number): Glyph[] {
  const height = ink.length / width;
  const seen = new Uint8Array(ink.length);
  const out: Glyph[] = [];
  for (let start = 0; start < ink.length; start++) {
    if (!ink[start] || seen[start]) continue;
    const pixels = [start];
    seen[start] = 1;
    let x0 = width, y0 = height, x1 = 0, y1 = 0;
    for (let k = 0; k < pixels.length; k++) {
      const p = pixels[k], x = p % width, y = (p - x) / width;
      x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      for (let ny = Math.max(0, y - 1); ny <= Math.min(height - 1, y + 1); ny++) {
        for (let nx = Math.max(0, x - 1); nx <= Math.min(width - 1, x + 1); nx++) {
          const q = ny * width + nx;
          if (ink[q] && !seen[q]) { seen[q] = 1; pixels.push(q); }
        }
      }
    }
    out.push({ x0, y0, w: x1 - x0 + 1, h: y1 - y0 + 1, pixels });
  }
  return out;
}

const median = (values: number[]): number => {
  const s = Float64Array.from(values).sort(), n = s.length;
  return (s[Math.floor((n - 1) / 2)] + s[Math.floor(n / 2)]) / 2;
};

/** `ink`: distinto de 0 en los trazos; texto horizontal. `null` si no hay letras suficientes. */
export function measureLettering(ink: Uint8Array, width: number): Lettering | null {
  const all = components(ink, width);
  if (all.length < MIN_LETTERS) return null;
  const tall = all.map((g) => g.h).sort((a, b) => a - b)[Math.trunc(0.8 * (all.length - 1))];
  if (tall < MIN_HEIGHT) return null;
  // Letras: fuera puntos, comas y guiones (bajos) y letras pegadas o restos de dibujo (demasiado altos o anchos).
  const letters = all.filter((g) => g.h >= 0.6 * tall && g.h <= 1.3 * tall && g.w <= 1.8 * tall);
  if (letters.length < MIN_LETTERS) return null;
  const weights: number[] = [], widths: number[] = [], scores = new Float64Array(SHEARS.length);
  for (const g of letters) {
    const cell = new Uint8Array((g.w + 2) * (g.h + 2)), stride = g.w + 2;
    const points = g.pixels.map((p) => { const x = (p % width) - g.x0 + 1, y = Math.floor(p / width) - g.y0 + 1; cell[y * stride + x] = 1; return [x, y]; });
    let edges = 0;
    for (const [x, y] of points) {
      const c = y * stride + x;
      edges += 4 - cell[c - 1] - cell[c + 1] - cell[c - stride] - cell[c + stride];
    }
    const area = points.length;
    weights.push((2 * area) / edges / g.h);
    widths.push(g.w / g.h);
    SHEARS.forEach((shear, k) => {
      const hist = new Map<number, number>();
      for (const [x, y] of points) { const col = Math.floor(x + shear * y + 0.5); hist.set(col, (hist.get(col) ?? 0) + 1); }
      let sum = 0;
      for (const n of hist.values()) sum += n * n;
      scores[k] += sum / (area * g.h);
    });
  }
  let best = 0;
  scores.forEach((v, k) => { if (v > scores[best]) best = k; });
  const slant = scores[best] > 1.03 * scores[SHEARS.indexOf(0)] ? SHEARS[best] : 0;
  return { weight: median(weights), slant, width: median(widths) };
}

/** Tipografía más parecida. Si la habitual del tipo de texto (`usualFont`) es casi igual de buena, se queda. */
export function closestFace(found: Lettering, uppercase: boolean, usualFont: string): Face {
  const measured = [found.weight, found.slant, found.width];
  const distance = (f: FaceRef) => (uppercase ? f.upper : f.lower).reduce((sum, ref, k) => sum + ((measured[k] - ref) / SCALE[k]) ** 2, 0);
  const usual = FACES.find((f) => f.font === usualFont && !f.bold && !f.italic)!;
  // La de grito solo tiene mayúsculas: un texto en minúsculas nunca se parece a ella.
  const best = FACES.filter((f) => uppercase || f.font !== 'shout').reduce((a, b) => (distance(b) < distance(a) ? b : a));
  const { font, bold, italic } = distance(best) + KEEP_MARGIN < distance(usual) ? best : usual;
  return { font, bold, italic };
}

/** Tipografía para un texto leído, o `null` si no se puede comparar (vertical, otro alfabeto, pocas letras). */
export function matchLettering(ink: Uint8Array | null, width: number, text: string, vertical: boolean, usualFont: string): Face | null {
  if (!ink || vertical || CJK.test(text) || (text.match(LATIN)?.length ?? 0) < MIN_LETTERS) return null;
  const found = measureLettering(ink, width);
  return found ? closestFace(found, text === text.toUpperCase(), usualFont) : null;
}
