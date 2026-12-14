"""Contrato común de los motores OCR y utilidades de recorte."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Protocol

import cv2
import numpy as np

from ..detector import DetectedBlock


@dataclass
class OCRResult:
    text: str
    confidence: float
    engine: str


class OCREngine(Protocol):
    id: str

    def recognize(self, img_bgr: np.ndarray, block: DetectedBlock, mask: np.ndarray | None = None) -> OCRResult: ...


# Confianza por debajo de la cual una lectura se marca como sospechosa. UMBRAL INICIAL: hay que
# verificarlo en hardware real (PP-OCR y Manga OCR son muy optimistas en los globos limpios y muy
# pesimistas en las onomatopeyas, que son normales). El motor TypeScript usa el mismo valor.
OCR_SUSPECT_CONFIDENCE = 0.7

# El traductor ya trata esta marca como duda (REVIEW_FLAGS) y el prompt le pide no inventar.
OCR_SUSPECT_FLAG = "ocr_suspect"
OCR_SUSPECT_NOTE = "Posible error de lectura: confianza baja. Revisa el texto antes de traducir."


def mark_ocr_suspect(flags: Iterable[str], note: str, text: str, confidence: float) -> tuple[list[str], str]:
    """Marca la región como lectura sospechosa si la confianza no llega al umbral.

    El texto vacío no se marca aquí: eso ya es ``ocr_empty``. Devuelve las marcas (ordenadas y sin
    repetir) y la nota que debe llevar la región.
    """
    if not text.strip() or confidence >= OCR_SUSPECT_CONFIDENCE:
        return sorted(set(flags)), note
    return sorted({*flags, OCR_SUSPECT_FLAG}), OCR_SUSPECT_NOTE


def warp_line(img: np.ndarray, poly: np.ndarray) -> np.ndarray:
    """Endereza el cuadrilátero de una línea de texto a un rectángulo."""
    pts = poly.astype(np.float32)
    w = int(max(np.linalg.norm(pts[0] - pts[1]), np.linalg.norm(pts[2] - pts[3])))
    h = int(max(np.linalg.norm(pts[0] - pts[3]), np.linalg.norm(pts[1] - pts[2])))
    w, h = max(w, 2), max(h, 2)
    dst = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    m = cv2.getPerspectiveTransform(pts, dst)
    return cv2.warpPerspective(img, m, (w, h), borderMode=cv2.BORDER_REPLICATE, flags=cv2.INTER_CUBIC)


def white_outside_mask(crop: np.ndarray, mask: np.ndarray | None) -> np.ndarray:
    """Deja el fondo en blanco allí donde la máscara de texto no marca trazos.

    Los píxeles de dentro conservan su nivel de gris original (no se binariza ni se altera el
    trazo). Si no hay máscara, si no coincide con el recorte o si no cubre nada de él, el recorte
    se devuelve tal cual: solo se limpia cuando la máscara existe de verdad.
    """
    if mask is None or mask.shape[:2] != crop.shape[:2] or not mask.any():
        return crop
    out = crop.copy()
    out[mask == 0] = 255
    return out


def ordered_lines(block: DetectedBlock, rtl_columns: bool = True) -> list[np.ndarray]:
    """Orden de lectura de las líneas de un bloque.

    Vertical (japonés/chino): columnas de derecha a izquierda.
    Horizontal: de arriba abajo.
    """
    if block.vertical:
        key = (lambda p: -p[:, 0].mean()) if rtl_columns else (lambda p: p[:, 0].mean())
    else:
        key = lambda p: p[:, 1].mean()  # noqa: E731
    return sorted(block.lines, key=key)


def crop_bbox(img: np.ndarray, bbox: tuple[int, int, int, int], pad: int = 0) -> np.ndarray:
    h, w = img.shape[:2]
    x1, y1, x2, y2 = bbox
    return img[max(0, y1 - pad):min(h, y2 + pad), max(0, x1 - pad):min(w, x2 + pad)]
