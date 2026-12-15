"""Detector de texto RT-DETRv2 (``ogkalu/comic-text-and-bubble-detector``, Apache-2.0) — EXPERIMENTAL.

Qué hace el MODELO: detección de objetos DETR (sin NMS) sobre clases ``0=bubble``, ``1=text_bubble``,
``2=text_free``. Entrada ``images`` (1,3,640,640) float32 RGB con resize directo (sin letterbox) y
``orig_target_sizes`` (1,2) int64 con el tamaño original; salidas ``labels``/``boxes``/``scores`` con
cajas XYXY en píxeles del tamaño original. No hay máscara ni líneas: las sintetiza este módulo.

Qué hace ESTE MÓDULO (código propio de STARBLITZ, no del modelo):
  * preprocesado upstream: resize directo a 640² + /255 + ``orig_target_sizes`` (sin normalización ImageNet);
  * post-procesado: umbral 0,3, sin NMS; las cajas de globo (clase 0) se descartan de los bloques de texto
    (el pipeline sigue resolviendo globos con ``bubbles.py``);
  * páginas alargadas (webtoon): tramos de ``detector.tile_spans`` (el mismo troceado que el detector clásico),
    con dedupe entre tramos por contención (``_dedupe_across``);
  * máscara de texto: Otsu por caja (patrón ``manga_det.line_mask``, que a su vez es el patrón del plan §3-A),
    dilatada 2 px, sobre las cajas de texto;
  * líneas sintéticas dentro de cada caja para mantener ``lines``/``vertical``/``line_size``: se binariza la
    caja (Otsu, clase minoritaria = trazos), se dilatan los trazos a lo largo del eje largo para fundir
    caracteres de una misma línea, y cada componente → rectángulo mínimo → cuadrilátero ordenado.

Limitaciones conocidas (ver docs/DETECTOR-RTDETR-MIGRACION.md): ``lang_hint`` siempre ``"unknown"``;
latencia y compatibilidad DirectML de los int8 sin medir hasta el paso 4 del plan; la máscara Otsu no
separa furigana/tramas tan bien como la U-Net del detector clásico.
"""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np

from ..core.onnx import Device, create_session
from .detector import (
    DetectedBlock,
    _dedupe_across,
    _line_geometry,
    _order_points,
    tile_spans,
)
from .manga_det import line_mask

INPUT_SIZE = 640
CONF_THRESH = 0.3
CLS_BUBBLE = 0
CLS_TEXT_BUBBLE = 1
CLS_TEXT_FREE = 2
TEXT_CLASSES = (CLS_TEXT_BUBBLE, CLS_TEXT_FREE)

_MIN_BOX_SIDE = 4          # cajas más finas son ruido del detector
_MIN_LINE_AREA = 16        # px² mínimos de un componente para ser una "línea"
_MERGE_FRAC = 0.08         # dilatación de trazos a lo largo del eje largo, fracción del lado de la caja
_DUCT_CONTRAST = 24        # contraste mínimo para que Otsu separe trazos de fondo


class RtdetrTextDetector:
    """Misma interfaz que ``TextDetector.detect``: (bloques, máscara uint8 0/255 a resolución original)."""

    kind = "rtdetr"

    def __init__(self, model_path: Path, device: Device = "auto"):
        self.session = create_session(model_path, device)
        self.input_names = {i.name for i in self.session.get_inputs()}
        self._in_images = "images" if "images" in self.input_names else self._first_input(0)
        self._in_sizes = "orig_target_sizes" if "orig_target_sizes" in self.input_names else self._first_input(1)

    def _first_input(self, index: int) -> str:
        inputs = sorted(self.input_names)
        if len(inputs) <= index:
            raise RuntimeError(
                f"El modelo RT-DETR no expone las entradas esperadas ('images', 'orig_target_sizes'); "
                f"tiene: {sorted(self.input_names)}. Revisar el contrato ONNX (ver docs/DETECTOR-RTDETR-MIGRACION.md §2.2).")
        return inputs[index]

    # ----------------------------------------------------------------------
    def detect(self, img_bgr: np.ndarray) -> tuple[list[DetectedBlock], np.ndarray]:
        h, w = img_bgr.shape[:2]
        along_y = h >= w
        spans = tile_spans(max(h, w), min(h, w))
        raw: list[tuple[np.ndarray, float, int, int]] = []  # (box, score, class, part)
        for part, (start, end, own_start, own_end) in enumerate(spans):
            crop = img_bgr[start:end] if along_y else img_bgr[:, start:end]
            boxes, scores, classes = self._infer(crop)
            axis = 1 if along_y else 0
            boxes = boxes.copy()
            if len(boxes):
                boxes[:, [axis, axis + 2]] += start
                centers = (boxes[:, axis] + boxes[:, axis + 2]) / 2
                keep = (centers >= own_start) & (centers < own_end)
                boxes, scores, classes = boxes[keep], scores[keep], classes[keep]
            raw.extend((b, s, c, part) for b, s, c in zip(boxes, scores, classes))

        boxes = np.array([r[0] for r in raw], dtype=np.float32).reshape(-1, 4)
        scores = np.array([r[1] for r in raw], dtype=np.float32)
        classes = np.array([r[2] for r in raw], dtype=np.int64)
        parts = [r[3] for r in raw]
        if len(boxes) > 1:
            keep = _dedupe_across(list(boxes), parts, list(scores))
            boxes, scores, classes = boxes[keep], scores[keep], classes[keep]

        is_text = np.isin(classes, TEXT_CLASSES)
        t_boxes, t_scores = boxes[is_text], scores[is_text]

        mask = np.zeros((h, w), np.uint8)
        blocks: list[DetectedBlock] = []
        quads: list[np.ndarray] = []
        for box, score in zip(t_boxes, t_scores):
            x1, y1, x2, y2 = (int(round(v)) for v in box)
            x1, y1 = max(0, x1), max(0, y1)
            x2, y2 = min(w, x2), min(h, y2)
            if x2 - x1 < _MIN_BOX_SIDE or y2 - y1 < _MIN_BOX_SIDE:
                continue
            rect = np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], np.int32)
            lines = _synthetic_lines(img_bgr, (x1, y1, x2, y2))
            geoms = [_line_geometry(p) for p in lines]
            elongated = [g for g in geoms if g[0] > g[1] * 1.5]
            if elongated:
                vertical = sum(1 for g in elongated if g[2]) * 2 > len(elongated)
            else:
                vertical = (y2 - y1) > (x2 - x1) * 1.2
            line_size = float(np.median([g[1] for g in geoms])) if geoms else float(min(x2 - x1, y2 - y1)) / 2
            blocks.append(DetectedBlock(bbox=(x1, y1, x2, y2), lines=lines, vertical=vertical,
                                        confidence=float(score), lang_hint="unknown", line_size=line_size))
            quads.append(rect)

        if quads:
            mask = line_mask(img_bgr, quads)
        return blocks, mask

    # ----------------------------------------------------------------------
    def _infer(self, crop_bgr: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Una pasada del modelo sobre un recorte. Devuelve cajas XYXY en píxeles del recorte."""
        h, w = crop_bgr.shape[:2]
        rgb = cv2.cvtColor(crop_bgr, cv2.COLOR_BGR2RGB)
        resized = cv2.resize(rgb, (INPUT_SIZE, INPUT_SIZE), interpolation=cv2.INTER_LINEAR)
        tensor = np.ascontiguousarray((resized.astype(np.float32) / 255.0).transpose(2, 0, 1)[None])
        sizes = np.array([[w, h]], dtype=np.int64)
        outputs = self.session.run(None, {self._in_images: tensor, self._in_sizes: sizes})
        names = [o.name for o in self.session.get_outputs()]
        by_name = dict(zip(names, outputs)) if len(names) == len(outputs) else {}
        labels = _first_present(by_name, ("labels", "label"), outputs, 0).reshape(-1)
        boxes = _first_present(by_name, ("boxes", "boxes_xyxy"), outputs, 1).reshape(-1, 4)
        scores = _first_present(by_name, ("scores", "scores_", "confidence"), outputs, 2).reshape(-1)
        keep = scores >= CONF_THRESH
        boxes, scores, labels = boxes[keep], scores[keep], labels[keep]
        boxes = boxes.astype(np.float32)
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, w)
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, h)
        return boxes, scores.astype(np.float32), labels.astype(np.int64)


def _first_present(by_name: dict, names: tuple[str, ...], outputs: list, index: int) -> np.ndarray:
    for n in names:
        if n in by_name:
            return np.asarray(by_name[n])
    if index < len(outputs):
        return np.asarray(outputs[index])
    raise RuntimeError(f"El modelo RT-DETR no expone las salidas esperadas ('labels', 'boxes', 'scores'); "
                       f"salidas: {list(by_name) or len(outputs)}")


def _ink_mask(gray: np.ndarray) -> np.ndarray:
    """Trazos de texto por Otsu (la clase minoritaria), misma idea que ``manga_det.line_mask``."""
    if int(gray.max()) - int(gray.min()) < _DUCT_CONTRAST:
        return np.zeros(gray.shape, np.uint8)
    t, _ = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    dark = gray <= t
    light = gray > t
    return (dark if dark.sum() <= light.sum() else light).astype(np.uint8)


def _synthetic_lines(img_bgr: np.ndarray, box: tuple[int, int, int, int]) -> list[np.ndarray]:
    """Líneas sintéticas dentro de una caja de texto: funde caracteres por dilatación a lo largo del eje
    largo y convierte cada componente en un rectángulo mínimo. Sin texto legible → la caja entera como línea."""
    x1, y1, x2, y2 = box
    crop = img_bgr[y1:y2, x1:x2]
    ch, cw = crop.shape[:2]
    fallback = [np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], np.int32)]
    if ch < 4 or cw < 4:
        return fallback
    gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    ink = _ink_mask(gray)
    if ink.sum() == 0:
        return fallback
    vertical = ch > cw * 1.2
    axis_len = ch if vertical else cw
    k = max(3, int(round(axis_len * _MERGE_FRAC))) | 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (1, k) if vertical else (k, 1))
    merged = cv2.dilate(ink, kernel)
    contours, _ = cv2.findContours(merged, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    min_area = max(_MIN_LINE_AREA, crop.size * 0.0002)
    lines: list[np.ndarray] = []
    for c in contours:
        x, y, w, h = cv2.boundingRect(c)
        if w * h < min_area or max(w, h) < 4:
            continue
        rect = cv2.minAreaRect(c)
        pts = cv2.boxPoints(rect).astype(np.float32)
        pts += np.array([x1, y1], np.float32)
        pts[:, 0] = pts[:, 0].clip(0, img_bgr.shape[1])
        pts[:, 1] = pts[:, 1].clip(0, img_bgr.shape[0])
        lines.append(_order_points(pts).astype(np.int32))
    if not lines:
        return fallback
    lines.sort(key=lambda p: (p[:, 0].mean() if vertical else p[:, 1].mean()))
    return lines
