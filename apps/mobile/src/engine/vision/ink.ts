/** Color de la letra original (port de `ink_color`, `original_ink` e `ink_strokes` de `vision/bubbles.py`; mismos casos de prueba en los dos motores). */
import { channelMedians, cropClone, scoped, type Cv, type Mat } from '../runtime/cv';
import { PAPER_MAX_SPREAD, paperStats, type BubbleInfo } from './bubbles';
import type { Box } from './types';

const INK_MIN_PIXELS = 40;
/** Diferencia mínima con el papel (0–255) para hablar de tinta. */
const INK_MIN_DISTANCE = 60;
/** Diferencia con el color central para contar como la misma tinta. */
const INK_TOLERANCE = 60;
/** Con menos, las letras tienen varios colores o contorno: no hay un color dominante. */
const INK_MIN_SHARE = 0.75;
/** Contraste WCAG mínimo con el papel (texto grande). */
const INK_MIN_CONTRAST = 3;
const NEUTRAL_CHROMA = 40;

function luminance(rgb: number[]): number {
  const [r, g, b] = rgb.map((v) => { const c = v / 255; return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4; });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/**
 * Color dominante de los trazos (#rrggbb), o `null` si no es fiable o no se leería sobre su papel. Solo cuenta el núcleo del trazo (lo
 * más alejado del papel): el borde suavizado mezcla tinta y papel y apagaría el color. El negro pardo y el blanco sucio se limpian.
 */
export function inkColor(bgr: Uint8Array | Uint8ClampedArray, mask: Uint8Array | Uint8ClampedArray, paper: number[]): string | null {
  const ink: number[] = [];
  for (let i = 0; i < mask.length; i++) if (mask[i]) ink.push(i);
  if (ink.length < INK_MIN_PIXELS) return null;
  const distance = ink.map((i) => Math.max(Math.abs(bgr[i * 3] - paper[0]), Math.abs(bgr[i * 3 + 1] - paper[1]), Math.abs(bgr[i * 3 + 2] - paper[2])));
  const reach = Float64Array.from(distance).sort()[Math.trunc(0.9 * (distance.length - 1))];
  if (reach < INK_MIN_DISTANCE) return null;
  const core = ink.filter((_, k) => distance[k] >= 0.75 * reach);
  const median = channelMedians(bgr, 3, core);
  const same = core.filter((i) => Math.max(Math.abs(bgr[i * 3] - median[0]), Math.abs(bgr[i * 3 + 1] - median[1]), Math.abs(bgr[i * 3 + 2] - median[2])) <= INK_TOLERANCE);
  if (same.length / core.length < INK_MIN_SHARE) return null;
  let rgb = [median[2], median[1], median[0]].map((v) => Math.trunc(v + 0.5));
  const max = Math.max(...rgb), min = Math.min(...rgb);
  if (max - min < NEUTRAL_CHROMA) {
    if (max < 90) rgb = [17, 17, 17];
    else if (min > 200) rgb = [255, 255, 255];
  }
  const a = luminance(rgb), b = luminance([paper[2], paper[1], paper[0]]);
  if ((Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05) < INK_MIN_CONTRAST) return null;
  return '#' + rgb.map((v) => v.toString(16).padStart(2, '0')).join('');
}

type Ring = { median: number[]; spread: number };

/** Fondo liso sobre el que está escrito el bloque. `null` sobre dibujo: ahí no se sabe qué píxeles son tinta y no se adivina. */
function smoothBackground(cv: Cv, img: Mat, textMask: Mat, bbox: Box, bubble: BubbleInfo | null, ring: Ring): number[] | null {
  if (bbox[2] <= bbox[0] || bbox[3] <= bbox[1]) return null;
  const paper = paperStats(cv, img, textMask, bbox);
  if (paper && paper.spread < PAPER_MAX_SPREAD) return paper.median;
  if (bubble?.uniform) return [bubble.fill[2], bubble.fill[1], bubble.fill[0]];
  return ring.spread < 12 ? ring.median : null;
}

/** Trazos del bloque (255/0), cortados a media altura entre papel y tinta: la máscara del detector es más gruesa que la letra. */
export function strokes(bgr: Uint8Array | Uint8ClampedArray, mask: Uint8Array | Uint8ClampedArray, paper: number[]): Uint8Array | null {
  const distance = new Float64Array(mask.length);
  const inside: number[] = [];
  for (let i = 0; i < mask.length; i++) {
    if (!mask[i]) continue;
    distance[i] = Math.max(Math.abs(bgr[i * 3] - paper[0]), Math.abs(bgr[i * 3 + 1] - paper[1]), Math.abs(bgr[i * 3 + 2] - paper[2]));
    inside.push(distance[i]);
  }
  if (inside.length < INK_MIN_PIXELS) return null;
  const reach = Float64Array.from(inside).sort()[Math.trunc(0.9 * (inside.length - 1))];
  if (reach < INK_MIN_DISTANCE) return null;
  return Uint8Array.from(mask, (m, i) => (m && distance[i] >= 0.5 * reach ? 255 : 0));
}

export function inkStrokes(cv: Cv, img: Mat, textMask: Mat, bbox: Box, bubble: BubbleInfo | null, ring: Ring): Uint8Array | null {
  const background = smoothBackground(cv, img, textMask, bbox, bubble, ring);
  if (!background) return null;
  const [x1, y1, x2, y2] = bbox;
  return scoped((s) => {
    const rect = new cv.Rect(x1, y1, x2 - x1, y2 - y1);
    return strokes(cropClone(s, img, rect).data, cropClone(s, textMask, rect).data, background);
  });
}

/** Color de la letra original del bloque (ver `inkColor`). */
export function originalInk(cv: Cv, img: Mat, textMask: Mat, bbox: Box, bubble: BubbleInfo | null, ring: Ring): string | null {
  const background = smoothBackground(cv, img, textMask, bbox, bubble, ring);
  if (!background) return null;
  const [x1, y1, x2, y2] = bbox;
  return scoped((s) => {
    const rect = new cv.Rect(x1, y1, x2 - x1, y2 - y1);
    return inkColor(cropClone(s, img, rect).data, cropClone(s, textMask, rect).data, background);
  });
}
