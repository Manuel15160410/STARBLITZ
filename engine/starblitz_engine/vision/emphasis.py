"""Palabras destacadas en negrita dentro de un texto del original. Equivalente a `apps/mobile/src/engine/vision/emphasis.ts`.

Los trazos se agrupan en renglones y palabras; si salen tantas palabras como en el texto leído, se compara el grosor de cada una con el
del resto. Ante cualquier duda (palabras que no cuadran, diferencia pequeña, casi todo grueso) no se destaca nada.
"""

from __future__ import annotations

import re

import cv2
import numpy as np

from .lettering import _CJK, _LATIN, MIN_HEIGHT, MIN_LETTERS

MIN_GAP = 0.18        # hueco mínimo entre palabras, en alturas de letra
GAP_MARGIN = 1.15     # el menor hueco entre palabras frente al mayor entre letras
MIN_RATIO = 1.3       # grosor de una palabra destacada frente al normal del texto
CLEAR_MARGIN = 1.08   # y frente a la más gruesa de las no destacadas
MAX_SHARE = 0.5       # si destaca más de la mitad, no es énfasis


def emphasized_words(ink: np.ndarray | None, text: str, vertical: bool) -> list[str]:
    """Palabras destacadas, en orden de lectura; las consecutivas van juntas («AMAZING SPIDER-MAN»)."""
    words = text.split()
    if ink is None or vertical or len(words) < 2 or _CJK.search(text) or len(_LATIN.findall(text)) < MIN_LETTERS:
        return []
    strokes = _word_strokes(ink, words)
    if not strokes:
        return []
    known = sorted(s for s in strokes if s)
    if len(known) < 2:
        return []
    base = _usual(strokes, words)
    heavy = [bool(s) and s >= MIN_RATIO * base for s in strokes]
    light = [s for s, h in zip(strokes, heavy) if s and not h]
    if not any(heavy) or not light or min(s for s, h in zip(strokes, heavy) if h) < CLEAR_MARGIN * max(light):
        return []
    # Una palabra sin medida propia («I», «A») entre dos destacadas va con ellas.
    for i in range(1, len(words) - 1):
        if not strokes[i] and heavy[i - 1] and heavy[i + 1]:
            heavy[i] = True
    if sum(len(w) for w, h in zip(words, heavy) if h) > MAX_SHARE * sum(len(w) for w in words):
        return []
    out: list[str] = []
    for i, word in enumerate(words):
        if heavy[i]:
            if i and heavy[i - 1]:
                out[-1] += f" {word}"
            else:
                out.append(word)
    return [w for w in (re.sub(r"^\W+|\W+$", "", p) for p in out) if w]


def _usual(strokes: list[float], words: list[str]) -> float:
    """Grosor habitual: el primer cuarto ponderado por letras (la mediana ya sería de las destacadas si ocupan casi la mitad)."""
    pairs = sorted((s, len(w)) for s, w in zip(strokes, words) if s)
    half, seen = sum(n for _s, n in pairs) / 4, 0
    for s, n in pairs:
        seen += n
        if seen >= half:
            return s
    return pairs[-1][0]


def _word_strokes(ink: np.ndarray, words: list[str]) -> list[float] | None:
    """Grosor medio del trazo de cada palabra (0 = sin medida), o ``None`` si los trazos no cuadran con las palabras leídas."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats((ink > 0).astype(np.uint8), connectivity=8)
    boxes = [(i, *(int(v) for v in stats[i])) for i in range(1, n)]
    if len(boxes) < MIN_LETTERS:
        return None
    heights = sorted(b[4] for b in boxes)
    tall = heights[int(0.8 * (len(heights) - 1))]
    if tall < MIN_HEIGHT:
        return None
    letters = sorted((b for b in boxes if 0.5 * tall <= b[4] <= 1.5 * tall), key=lambda b: (2 * b[2] + b[4], b[1]))
    rows: list[list[tuple]] = []
    for b in letters:
        center = b[2] + b[4] / 2
        if rows and center - sum(r[2] + r[4] / 2 for r in rows[-1]) / len(rows[-1]) <= 0.6 * tall:
            rows[-1].append(b)
        else:
            rows.append([b])
    centers = [sum(r[2] + r[4] / 2 for r in row) / len(row) for row in rows]
    # Los signos también cuentan para los huecos: sin su guion, «SPIDER-MAN» parecería dos palabras.
    for b in boxes:
        if b[4] < 0.5 * tall and rows:
            k = min(range(len(rows)), key=lambda i: abs(b[2] + b[4] / 2 - centers[i]))
            if abs(b[2] + b[4] / 2 - centers[k]) <= 0.9 * tall:
                rows[k].append(b)
    gaps: list[tuple[float, int, int]] = []  # (hueco, renglón, posición)
    for k, row in enumerate(rows):
        row.sort(key=lambda b: (b[1], b[2]))
        end = row[0][1] + row[0][3]
        for j in range(1, len(row)):
            gaps.append((row[j][1] - end, k, j))
            end = max(end, row[j][1] + row[j][3])
    gaps.sort(key=lambda g: (-g[0], g[1], g[2]))
    need = len(words) - len(rows)
    if need < 0 or need > len(gaps):
        return None
    if need and gaps[need - 1][0] < MIN_GAP * tall:
        return None
    if need and need < len(gaps) and gaps[need - 1][0] < GAP_MARGIN * max(1, gaps[need][0]):
        return None
    cuts = {(k, j) for _g, k, j in gaps[:need]}
    found: list[list[tuple]] = []
    for k, row in enumerate(rows):
        for j, b in enumerate(row):
            if j == 0 or (k, j) in cuts:
                found.append([])
            found[-1].append(b)
    # La anchura de cada palabra debe cuadrar con sus letras: si no, los trazos y el texto no van a la par.
    spans = [max(b[1] + b[3] for b in g) - min(b[1] for b in g) for g in found]
    pitch = sum(spans) / sum(len(w) for w in words)
    if any(not 0.4 <= span / (pitch * len(w)) <= 2.2 for span, w in zip(spans, words) if len(w) > 2):
        return None
    return [_stroke(labels, [b for b in g if b[4] >= 0.5 * tall and b[3] <= 1.8 * tall]) for g in found]


def _stroke(labels: np.ndarray, letters: list[tuple]) -> float:
    if len(letters) < 2:
        return 0.0
    area = edges = 0
    for i, x, y, w, h, a in letters:
        glyph = np.pad((labels[y:y + h, x:x + w] == i).astype(np.int32), 1)
        area += a
        edges += int(np.abs(np.diff(glyph, axis=0)).sum() + np.abs(np.diff(glyph, axis=1)).sum())
    return 2 * area / edges
