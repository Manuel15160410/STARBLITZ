/**
 * Localización del globo que contiene cada bloque de texto. Port de `vision/bubbles.py`.
 *
 * Método clásico y determinista: se elimina el texto, se segmenta la zona del color de fondo que rodea
 * al texto y se toma la componente conexa que lo contiene. Si queda acotada (no se «derrama» por la
 * viñeta) es un globo: su interior define el área donde maquetar la traducción y su color de fondo
 * permite borrar el texto sin tocar el dibujo.
 */
import { channelMedians, cropClone, scoped, type Cv, type Mat } from '../runtime/cv';
import type { Box, DetectedBlock } from './types';

export interface BubbleInfo {
  polygon: [number, number][];
  bbox: Box;
  /** Color de fondo (RGB). */
  fill: [number, number, number];
  /** Fondo liso: se puede rellenar sin reconstrucción. */
  uniform: boolean;
}

/** Color medio (BGR, mediana por canal) y dispersión del anillo de píxeles alrededor del texto. */
export function textRingStats(cv: Cv, img: Mat, textMask: Mat, bbox: Box): { median: number[]; spread: number } {
  const [x1, y1, x2, y2] = bbox;
  const pad = Math.max(4, Math.trunc(0.15 * Math.min(x2 - x1, y2 - y1)));
  const h = textMask.rows, w = textMask.cols;
  const sx1 = Math.max(0, x1 - pad), sy1 = Math.max(0, y1 - pad), sx2 = Math.min(w, x2 + pad), sy2 = Math.min(h, y2 + pad);
  return scoped((s) => {
    const rect = new cv.Rect(sx1, sy1, sx2 - sx1, sy2 - sy1);
    const sub = s.add(textMask.roi(rect));
    const dil = s.add(new cv.Mat());
    cv.dilate(sub, dil, s.add(cv.Mat.ones(5, 5, cv.CV_8UC1)), new cv.Point(-1, -1), 2, cv.BORDER_CONSTANT, cv.morphologyDefaultBorderValue());
    const region = cropClone(s, img, rect);
    const rw = rect.width, rh = rect.height;
    const dd = dil.data;
    const ring: number[] = [];
    for (let i = 0; i < rw * rh; i++) if (dd[i] === 0) ring.push(i);
    const useAll = ring.length < 20;
    const idx = useAll ? undefined : ring;
    const data = region.data;
    const med = channelMedians(data, 3, idx);
    const count = useAll ? rw * rh : ring.length;
    let sum = 0;
    for (let k = 0; k < count; k++) {
      const base = (idx ? idx[k] : k) * 3;
      sum += Math.abs(data[base] - med[0]) + Math.abs(data[base + 1] - med[1]) + Math.abs(data[base + 2] - med[2]);
    }
    return { median: med, spread: count ? sum / (count * 3) : 0 };
  });
}

const PAPER_MIN_PIXELS = 30;
export const PAPER_MAX_SPREAD = 22.0;

/**
 * Color del «papel» que se ve ENTRE las letras, dentro del propio bloque (port de `paper_stats`). El anillo exterior falla con
 * los globos ajustados al texto: cruza el contorno y mide el dibujo de alrededor (el «globo» acababa siendo la silueta del texto).
 */
export function paperStats(cv: Cv, img: Mat, textMask: Mat, bbox: Box): { median: number[]; spread: number } | null {
  const [x1, y1, x2, y2] = bbox;
  const rw = x2 - x1, rh = y2 - y1;
  if (rw <= 0 || rh <= 0) return null;
  return scoped((s) => {
    const rect = new cv.Rect(x1, y1, rw, rh);
    const sub = s.add(textMask.roi(rect));
    const dil = s.add(new cv.Mat());
    cv.dilate(sub, dil, s.add(cv.Mat.ones(3, 3, cv.CV_8UC1)), new cv.Point(-1, -1), 1, cv.BORDER_CONSTANT, cv.morphologyDefaultBorderValue());
    const region = cropClone(s, img, rect);
    const dd = dil.data;
    const idx: number[] = [];
    for (let i = 0; i < rw * rh; i++) if (dd[i] === 0) idx.push(i);
    if (idx.length < PAPER_MIN_PIXELS) return null;
    const data = region.data;
    const med = channelMedians(data, 3, idx);
    return { median: med, spread: robustSpread(data, idx, med) };
  });
}

/**
 * Dispersión robusta (port de `robust_spread`): mediana de la mayor desviación por canal respecto a la mediana. La media de las
 * desviaciones la inflaban los píxeles de antialias de las letras (un globo blanco con texto denso daba 23 > 22).
 * Las desviaciones son múltiplos de 0,5 (la mediana puede acabar en ,5): histograma exacto de 511 casillas, igual que `np.median`.
 */
export function robustSpread(data: Uint8Array | Uint8ClampedArray, idx: number[], med: number[]): number {
  if (!idx.length) return 0;
  const hist = new Uint32Array(511);
  for (const i of idx) {
    const b = i * 3;
    const d = Math.max(Math.abs(data[b] - med[0]), Math.abs(data[b + 1] - med[1]), Math.abs(data[b + 2] - med[2]));
    hist[Math.round(d * 2)]++;
  }
  const n = idx.length, lo = Math.floor((n - 1) / 2), hi = Math.floor(n / 2);
  let seen = 0, a = -1, b = -1;
  for (let v = 0; v < hist.length; v++) {
    seen += hist[v];
    if (a < 0 && seen > lo) a = v;
    if (seen > hi) { b = v; break; }
  }
  return (a + b) / 4;
}

/**
 * Luminosidad media (0–255) del fondo sobre el que se rotula (port de `text_tone`): decide si la letra va en blanco o en negro.
 * Con el anillo exterior, en los globos llenos de texto la traducción salía en BLANCO dentro de un globo blanco.
 * Orden: papel entre letras si es liso, color del globo, anillo.
 */
export function textTone(cv: Cv, img: Mat, textMask: Mat, bbox: Box, bubble: BubbleInfo | null, ring: number[]): number {
  const paper = paperStats(cv, img, textMask, bbox);
  if (paper && paper.spread < PAPER_MAX_SPREAD) return (paper.median[0] + paper.median[1] + paper.median[2]) / 3;
  if (bubble) return (bubble.fill[0] + bubble.fill[1] + bubble.fill[2]) / 3;
  return (ring[0] + ring[1] + ring[2]) / 3;
}

/** Fondo para buscar el globo: el papel entre letras si es liso; si no, el anillo alrededor del texto. */
export function bubbleBackground(cv: Cv, img: Mat, textMask: Mat, bbox: Box): { median: number[]; spread: number } {
  const paper = paperStats(cv, img, textMask, bbox);
  return paper && paper.spread < PAPER_MAX_SPREAD ? paper : textRingStats(cv, img, textMask, bbox);
}

// Búsqueda AMPLIADA (igual que en Python): para agrupar líneas sueltas y, en el pipeline, como segundo intento EXCLUSIVO.
export const WIDE_WINDOW = 4.0;
export const WIDE_MAX_AREA = 40.0;
export const WIDE_MIN_MARGIN = 2.5;
/** Al agrupar líneas del detector experimental basta 1× (misma agrupación en el corpus y un 38 % más rápido). */
export const GROUP_MIN_MARGIN = 1.0;
/** Tras cortar la cola, el globo debe seguir cubriendo al menos este tanto del bloque de texto. */
export const TAIL_CORE_COVER = 0.6;

/** Regla par-impar (la misma cuenta que en Python). */
export function pointInPolygon(x: number, y: number, polygon: [number, number][]): boolean {
  let inside = false;
  for (let i = 0; i < polygon.length; i++) {
    const [x1, y1] = polygon[i];
    const [x2, y2] = polygon[(i + 1) % polygon.length];
    if ((y1 > y) !== (y2 > y) && x < x1 + ((y - y1) * (x2 - x1)) / (y2 - y1)) inside = !inside;
  }
  return inside;
}

export function findBubbleWide(cv: Cv, img: Mat, textMask: Mat, block: DetectedBlock, margin = WIDE_MIN_MARGIN): BubbleInfo | null {
  const [x1, y1, x2, y2] = block.bbox;
  return findBubble(cv, img, textMask, block, WIDE_WINDOW, WIDE_MAX_AREA, Math.trunc(margin * Math.max(x2 - x1, y2 - y1)));
}

/** Globo del bloque: búsqueda normal y, si falla, la ampliada siempre que no contenga el centro de otro texto. */
export function findBubbleExclusive(cv: Cv, img: Mat, textMask: Mat, block: DetectedBlock, others: [number, number][]): BubbleInfo | null {
  const bubble = findBubble(cv, img, textMask, block);
  if (bubble) return bubble;
  const wide = findBubbleWide(cv, img, textMask, block);
  return wide && !others.some(([cx, cy]) => pointInPolygon(cx, cy, wide.polygon)) ? wide : null;
}

/** Globo que contiene el bloque. `window`, `maxAreaRatio` y `minMargin` solo se amplían en la búsqueda ampliada. */
export function findBubble(cv: Cv, img: Mat, textMask: Mat, block: DetectedBlock, window = 1.6, maxAreaRatio = 6.0, minMargin = 0): BubbleInfo | null {
  const h = img.rows, w = img.cols;
  const [x1, y1, x2, y2] = block.bbox;
  const bw = x2 - x1, bh = y2 - y1;
  if (bw < 4 || bh < 4) return null;
  const { median: bg, spread } = bubbleBackground(cv, img, textMask, block.bbox);
  const uniform = spread < 12.0;

  // Ventana de búsqueda acotada: un globo rara vez supera ~3x el bloque de texto.
  const mx = Math.max(Math.trunc(bw * window) + 20, minMargin), my = Math.max(Math.trunc(bh * window) + 20, minMargin);
  const wx1 = Math.max(0, x1 - mx), wy1 = Math.max(0, y1 - my), wx2 = Math.min(w, x2 + mx), wy2 = Math.min(h, y2 + my);
  const ww = wx2 - wx1, wh = wy2 - wy1;
  const tol = uniform ? 38 : 26;

  return scoped((s) => {
    const rect = new cv.Rect(wx1, wy1, ww, wh);
    const win = cropClone(s, img, rect).data;
    const similar = s.add(new cv.Mat(wh, ww, cv.CV_8UC1));
    const sd = similar.data;
    const b0 = bg[0], b1 = bg[1], b2 = bg[2];
    for (let i = 0; i < ww * wh; i++) {
      const d = Math.max(Math.abs(win[3 * i] - b0), Math.abs(win[3 * i + 1] - b1), Math.abs(win[3 * i + 2] - b2));
      sd[i] = d <= tol ? 1 : 0;
    }
    // El propio texto (y un margen) cuenta como fondo para que no parta el globo.
    const tm = s.add(new cv.Mat());
    cv.dilate(s.add(textMask.roi(rect)), tm, s.add(cv.Mat.ones(3, 3, cv.CV_8UC1)), new cv.Point(-1, -1), 2, cv.BORDER_CONSTANT, cv.morphologyDefaultBorderValue());
    const tmd = tm.data;
    for (let y = y1 - wy1; y < y2 - wy1; y++) {
      for (let x = x1 - wx1; x < x2 - wx1; x++) if (tmd[y * ww + x] > 0) sd[y * ww + x] = 1;
    }
    const opened = s.add(new cv.Mat());
    cv.morphologyEx(similar, opened, cv.MORPH_OPEN, s.add(cv.Mat.ones(3, 3, cv.CV_8UC1)), new cv.Point(-1, -1), 1, cv.BORDER_CONSTANT, cv.morphologyDefaultBorderValue());

    const labels = s.add(new cv.Mat()), stats = s.add(new cv.Mat()), centroids = s.add(new cv.Mat());
    const n = cv.connectedComponentsWithStats(opened, labels, stats, centroids, 4, cv.CV_32S);
    if (n <= 1) return null;
    const lab = labels.data32S;
    const counts = new Int32Array(n);
    for (let y = y1 - wy1; y < y2 - wy1; y++) {
      for (let x = x1 - wx1; x < x2 - wx1; x++) counts[lab[y * ww + x]]++;
    }
    counts[0] = 0;
    let label = 0;
    for (let i = 1; i < n; i++) if (counts[i] > counts[label]) label = i;
    if (counts[label] < 0.35 * (bw * bh)) return null;
    const st = stats.data32S;
    const cx = st[label * 5], cy = st[label * 5 + 1], cw = st[label * 5 + 2], ch = st[label * 5 + 3], area = st[label * 5 + 4];
    // Si la componente llega al borde de la ventana (salvo el borde de la página) se ha «derramado» por la viñeta.
    const hits: [boolean, boolean][] = [[cx <= 0, wx1 === 0], [cy <= 0, wy1 === 0], [cx + cw >= ww, wx2 === w], [cy + ch >= wh, wy2 === h]];
    for (const [edgeHit, pageEdge] of hits) if (edgeHit && !pageEdge) return null;
    if (area > maxAreaRatio * bw * bh) return null;

    const comp = s.add(new cv.Mat(wh, ww, cv.CV_8UC1));
    const cd = comp.data;
    for (let i = 0; i < cd.length; i++) cd[i] = lab[i] === label ? 255 : 0;
    let closed = s.add(new cv.Mat());
    cv.morphologyEx(comp, closed, cv.MORPH_CLOSE, s.add(cv.Mat.ones(5, 5, cv.CV_8UC1)), new cv.Point(-1, -1), 1, cv.BORDER_CONSTANT, cv.morphologyDefaultBorderValue());
    // La COLA del globo rompe la prueba de convexidad: una apertura del tamaño de la letra la corta, si lo que queda sigue
    // cubriendo el bloque de texto (igual que en Python).
    const k = Math.max(5, Math.trunc(block.lineSize * 0.9 + 0.5) | 1);
    const opened2 = s.add(new cv.Mat());
    cv.morphologyEx(closed, opened2, cv.MORPH_OPEN, s.add(cv.getStructuringElement(cv.MORPH_ELLIPSE, new cv.Size(k, k))),
      new cv.Point(-1, -1), 1, cv.BORDER_CONSTANT, cv.morphologyDefaultBorderValue());
    const od = opened2.data;
    let cover = 0;
    for (let y = y1 - wy1; y < y2 - wy1; y++) for (let x = x1 - wx1; x < x2 - wx1; x++) cover += od[y * ww + x];
    if (cover / (bw * bh) > TAIL_CORE_COVER * 255) closed = opened2;
    const contours = s.add(new cv.MatVector()), hier = s.add(new cv.Mat());
    cv.findContours(closed, contours, hier, cv.RETR_EXTERNAL, cv.CHAIN_APPROX_SIMPLE);
    if (contours.size() === 0) return null;
    let best: Mat | null = null, bestArea = -1;
    for (let i = 0; i < contours.size(); i++) {
      const c = contours.get(i);
      const a = cv.contourArea(c);
      if (a > bestArea) { best?.delete(); best = c; bestArea = a; } else c.delete();
    }
    const contour = s.add(best!);
    // Los globos son casi convexos; una forma irregular indica que se coló en el dibujo.
    const hull = s.add(new cv.Mat());
    cv.convexHull(contour, hull);
    const hullArea = cv.contourArea(hull);
    if (hullArea <= 0 || bestArea / hullArea < 0.82) return null;
    const eps = 0.006 * cv.arcLength(contour, true);
    const approx = s.add(new cv.Mat());
    cv.approxPolyDP(contour, approx, eps, true);
    if (approx.rows < 3) return null;
    const a32 = approx.data32S;
    const polygon: [number, number][] = [];
    for (let i = 0; i < approx.rows; i++) polygon.push([a32[2 * i] + wx1, a32[2 * i + 1] + wy1]);
    const xs = polygon.map((p) => p[0]), ys = polygon.map((p) => p[1]);
    // El globo CONTIENE su texto; si no, no es su globo (igual que en Python).
    const slack = Math.max(4.0, block.lineSize * 0.25);
    if (Math.min(...xs) > x1 + slack || Math.min(...ys) > y1 + slack || Math.max(...xs) < x2 - slack || Math.max(...ys) < y2 - slack) return null;
    return {
      polygon,
      bbox: [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)] as Box,
      fill: [Math.trunc(bg[2]), Math.trunc(bg[1]), Math.trunc(bg[0])] as [number, number, number],
      uniform,
    };
  });
}
