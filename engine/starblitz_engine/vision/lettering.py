"""Rasgos medibles de la letra original (grosor, inclinación y anchura) y la tipografía de la app que más se les parece.

No identifica fuentes: compara tres medidas con las mismas medidas de las tipografías disponibles (`lettering_faces.json`, generado por
`tools/export_lettering_faces.py`). Solo para alfabeto latino: los trazos del japonés, chino o coreano no son comparables.
Equivalente a `apps/mobile/src/engine/vision/lettering.ts`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

MIN_LETTERS = 6            # con menos letras las medidas no son fiables
MIN_HEIGHT = 14            # px: por debajo, el suavizado engorda el trazo y falsea el grosor
SHEARS = [round(i * 0.04, 2) for i in range(-3, 11)]  # desplazamiento horizontal por píxel de altura


@dataclass
class Lettering:
    weight: float  # grosor del trazo / altura de la letra
    slant: float   # tangente de la inclinación hacia la derecha
    width: float   # anchura / altura de la letra


def measure_lettering(ink: np.ndarray) -> Lettering | None:
    """`ink`: 255 en los trazos, 0 fuera; texto horizontal. `None` si no hay letras suficientes."""
    n, labels, stats, _ = cv2.connectedComponentsWithStats((ink > 0).astype(np.uint8), connectivity=8)
    boxes = [(i, *(int(v) for v in stats[i])) for i in range(1, n)]
    if len(boxes) < MIN_LETTERS:
        return None
    heights = sorted(h for _i, _x, _y, _w, h, _a in boxes)
    tall = heights[int(0.8 * (len(heights) - 1))]
    if tall < MIN_HEIGHT:
        return None
    # Letras: fuera puntos, comas y guiones (bajos) y letras pegadas o restos de dibujo (demasiado altos o anchos).
    letters = [b for b in boxes if 0.6 * tall <= b[4] <= 1.3 * tall and b[3] <= 1.8 * tall]
    if len(letters) < MIN_LETTERS:
        return None
    weights, widths, scores = [], [], np.zeros(len(SHEARS))
    for i, x, y, w, h, area in letters:
        glyph = np.pad((labels[y:y + h, x:x + w] == i).astype(np.int32), 1)
        edges = int(np.abs(np.diff(glyph, axis=0)).sum() + np.abs(np.diff(glyph, axis=1)).sum())
        weights.append(2 * area / edges / h)
        widths.append(w / h)
        ys, xs = np.nonzero(glyph)
        for k, shear in enumerate(SHEARS):
            columns = np.floor(xs + shear * ys + 0.5).astype(np.int64)
            hist = np.bincount(columns - columns.min())
            scores[k] += float((hist.astype(np.float64) ** 2).sum()) / (area * h)
    best = int(np.argmax(scores))
    slant = SHEARS[best] if scores[best] > 1.03 * scores[SHEARS.index(0.0)] else 0.0
    return Lettering(float(np.median(weights)), slant, float(np.median(widths)))


_FACES = json.loads((Path(__file__).with_name("lettering_faces.json")).read_text(encoding="utf-8"))["faces"]
_LATIN = re.compile(r"[A-Za-zÀ-ÖØ-öø-ÿ]")
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
# Diferencia que se nota a simple vista en cada medida: así pesan igual al compararlas.
SCALE = (0.02, 0.08, 0.10)
KEEP_MARGIN = 1.5  # ventaja que necesita otra tipografía para sustituir a la habitual del tipo de texto


def closest_face(found: Lettering, uppercase: bool, default: str) -> dict:
    """Tipografía más parecida: ``{"font", "bold", "italic"}``. Si la habitual (`default`) es casi igual de buena, se queda."""
    def distance(face: dict) -> float:
        ref = face["upper" if uppercase else "lower"]
        return sum(((a - b) / s) ** 2 for a, b, s in zip((found.weight, found.slant, found.width), ref, SCALE))
    usual = next(f for f in _FACES if f["font"] == default and not f["bold"] and not f["italic"])
    # La de grito solo tiene mayúsculas: un texto en minúsculas nunca se parece a ella.
    best = min((f for f in _FACES if uppercase or f["font"] != "shout"), key=distance)
    chosen = best if distance(best) + KEEP_MARGIN < distance(usual) else usual
    return {k: chosen[k] for k in ("font", "bold", "italic")}


def match_lettering(ink: np.ndarray | None, text: str, vertical: bool, default: str) -> dict | None:
    """Tipografía para un texto leído, o ``None`` si no se puede comparar (vertical, otro alfabeto, pocas letras)."""
    if ink is None or vertical or _CJK.search(text) or len(_LATIN.findall(text)) < MIN_LETTERS:
        return None
    found = measure_lettering(ink)
    return closest_face(found, text == text.upper(), default) if found else None
