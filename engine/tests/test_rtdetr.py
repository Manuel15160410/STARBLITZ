"""Detector EXPERIMENTAL RT-DETRv2: post-procesado y pipeline con una sesión ONNX simulada.

No descarga pesos: la sesión se simula con una factoría que devuelve cajas/etiquetas/puntuaciones
sintéticas, y se comprueba el contrato completo (preprocesado, umbral 0,3, split por clase, dedupe
entre tramos, líneas sintéticas, máscara Otsu). El modelo real solo se cargaría con el .onnx instalado.
"""
from __future__ import annotations

from types import SimpleNamespace

import cv2
import numpy as np
import pytest

from starblitz_engine.core.settings import ProcessingSettings
from starblitz_engine.models.registry import get_spec
from starblitz_engine.vision import rtdetr as rt
from starblitz_engine.vision.detector import tile_spans


class FakeSession:
    """Sesión ONNX falsa: devuelve salidas prefijadas y registra lo que recibió."""

    def __init__(self, outputs_by_call):
        self._outputs = list(outputs_by_call)
        self.calls: list[dict] = []

    # API mínima de onnxruntime.InferenceSession
    def get_inputs(self):
        return [SimpleNamespace(name="images"), SimpleNamespace(name="orig_target_sizes")]

    def get_outputs(self):
        return [SimpleNamespace(name="labels"), SimpleNamespace(name="boxes"), SimpleNamespace(name="scores")]

    def run(self, _out, feed):
        img = feed["images"]
        sizes = feed["orig_target_sizes"]
        assert img.shape == (1, 3, 640, 640) and img.dtype == np.float32
        assert sizes.shape == (1, 2) and sizes.dtype == np.int64
        self.calls.append({"images": img, "orig_target_sizes": sizes})
        labels, boxes, scores = self._outputs[len(self.calls) - 1]
        return [np.asarray(labels, np.int64).reshape(1, -1),
                np.asarray(boxes, np.float32).reshape(1, -1, 4),
                np.asarray(scores, np.float32).reshape(1, -1)]


def make_detector(monkeypatch, outputs_by_call) -> rt.RtdetrTextDetector:
    session = FakeSession(outputs_by_call)
    monkeypatch.setattr(rt, "create_session", lambda path, device="auto": session)
    det = rt.RtdetrTextDetector("fake.onnx", "cpu")
    det.fake = session  # para inspección
    return det


def _page_with_text() -> np.ndarray:
    img = np.full((400, 600, 3), 255, np.uint8)
    cv2.putText(img, "HELLO WORLD", (60, 160), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 4)
    cv2.putText(img, "SECOND LINE", (60, 260), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (0, 0, 0), 4)
    return img


def test_registry_pins_rtdetr_variants():
    s = get_spec("text-detector-rtdetr")
    assert s and not s.required and s.license.startswith("Apache-2.0")
    assert s.files[0].rel_path == "detector-v4-s_int8.onnx"
    assert s.files[0].sha256 == "5fe9e4f576e49d4e7e8b0e029d6d3cdc252abd4694113e1cae120e62c931ea79"
    r50 = get_spec("text-detector-rtdetr-r50")
    assert r50 and r50.files[0].sha256 == "b5022ad46416b6fe4f88b0cc082cfd2ff5b1cfc624088c2f19879485493f5913"
    fp32 = get_spec("text-detector-rtdetr-fp32")
    assert fp32 and fp32.files[0].sha256 == "065744e91c0594ad8663aa8b870ce3fb27222942eded5a3cc388ce23421bd195"
    assert all("huggingface.co/ogkalu/comic-text-and-bubble-detector" in u for s in (s, r50, fp32) for u in s.files[0].urls)


def test_settings_accept_rtdetr_and_default_is_unchanged():
    assert ProcessingSettings(detector="rtdetr").detector == "rtdetr"
    assert ProcessingSettings().detector == "default"


def test_threshold_and_class_filter(monkeypatch):
    img = _page_with_text()
    outputs = [([0, 1, 2, 1],                       # bubble + dos textos + uno bajo el umbral
                [[10, 10, 100, 100], [40, 100, 500, 200], [40, 210, 500, 310], [0, 0, 50, 50]],
                [0.95, 0.9, 0.5, 0.29])]
    det = make_detector(monkeypatch, outputs)
    blocks, mask = det.detect(img)
    assert [b.confidence for b in blocks] == pytest.approx([0.9, 0.5])  # globo fuera; 0,29 < 0,3 fuera
    assert all(b.lang_hint == "unknown" for b in blocks)
    assert mask.shape == img.shape[:2] and mask.dtype == np.uint8


def test_boxes_are_clipped_to_the_page(monkeypatch):
    img = _page_with_text()
    outputs = [([1], [[-50, -20, 9999, 9999]], [0.9])]
    det = make_detector(monkeypatch, outputs)
    blocks, _ = det.detect(img)
    assert blocks[0].bbox == (0, 0, 600, 400)


def test_input_contract_and_orig_target_sizes(monkeypatch):
    img = _page_with_text()
    outputs = [([1], [[10, 10, 200, 100]], [0.9])]
    det = make_detector(monkeypatch, outputs)
    det.detect(img)
    call = det.fake.calls[0]
    assert list(call["orig_target_sizes"][0]) == [600, 400]  # [w, h] de la página
    assert call["images"].max() <= 1.0 and call["images"].min() >= 0.0


def test_mask_marks_strokes_and_lines_are_synthetic(monkeypatch):
    img = _page_with_text()
    outputs = [([1], [[40, 110, 500, 190]], [0.9])]
    det = make_detector(monkeypatch, outputs)
    blocks, mask = det.detect(img)
    assert len(blocks) == 1
    b = blocks[0]
    assert b.lines, "la caja debe generar líneas sintéticas"
    assert all(p.shape == (4, 2) for p in b.lines)
    assert b.line_size > 0
    assert (mask > 0).sum() > 0
    box_area = (b.bbox[2] - b.bbox[0]) * (b.bbox[3] - b.bbox[1])
    assert (mask > 0).sum() < box_area * 0.9  # no rellena toda la caja


def test_mask_covers_strokes_of_the_box(monkeypatch):
    img = _page_with_text()
    outputs = [([1], [[40, 110, 500, 190]], [0.9])]
    det = make_detector(monkeypatch, outputs)
    _, mask = det.detect(img)
    ink = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) < 128
    box_ink = ink[110:190, 40:500]
    covered = (mask[110:190, 40:500] > 0) & box_ink
    assert covered.sum() / box_ink.sum() > 0.5


def test_vertical_box_gives_vertical_block(monkeypatch):
    img = np.full((400, 600, 3), 255, np.uint8)
    for y in range(20, 370, 40):  # "columna" de glifos apilados (texto vertical simulado)
        cv2.rectangle(img, (272, y), (328, y + 26), (0, 0, 0), -1)
    outputs = [([2], [[250, 10, 350, 390]], [0.88])]
    det = make_detector(monkeypatch, outputs)
    blocks, _ = det.detect(img)
    assert blocks[0].vertical is True


def test_tiling_dedupes_across_spans(monkeypatch):
    # Franja vertical de 3000 px: el mismo texto detectado desde dos tramos debe contarse una vez.
    img = np.full((3000, 400, 3), 255, np.uint8)
    spans = tile_spans(3000, 400)
    assert len(spans) > 2
    calls = []
    for i, (start, end, _, _) in enumerate(spans):
        if i == 0:
            calls.append(([1], [[100, 370, 300, 522]], [0.9]))            # coords de página = coords del recorte 0
        elif i == 1:
            calls.append(([1], [[100, 374 - 336, 304, 526 - 336]], [0.85]))  # mismo objeto visto desde el tramo 1
        else:
            calls.append(([], [], []))
    det = make_detector(monkeypatch, calls)
    blocks, _ = det.detect(img)
    assert len(blocks) == 1
    assert abs(blocks[0].confidence - 0.9) < 1e-6  # gana la de mayor puntuación


def test_bubble_only_page_yields_no_blocks_and_empty_mask(monkeypatch):
    img = _page_with_text()
    outputs = [([0], [[10, 10, 300, 300]], [0.99])]
    det = make_detector(monkeypatch, outputs)
    blocks, mask = det.detect(img)
    assert blocks == [] and not mask.any()


def test_pipeline_missing_model_raises_model_missing(tmp_path, monkeypatch):
    """Con detector='rtdetr' y sin modelo instalado, el error es el estándar «modelo no instalado»."""
    from starblitz_engine.api.context import Services
    from starblitz_engine.core.errors import ModelMissingError
    from starblitz_engine.core.paths import DataPaths

    paths = DataPaths(tmp_path).ensure()
    svc = Services.build(paths, token="t")
    try:
        svc.settings.update({"processing": {"device": "cpu", "detector": "rtdetr"}})
        svc.processor.refresh_settings()
        with pytest.raises(ModelMissingError):
            svc.processor.detector()
    finally:
        svc.shutdown()


def test_pipeline_selects_rtdetr_when_installed(tmp_path, monkeypatch):
    """Con el modelo instalado, el pipeline instancia el detector RT-DETRv2 (con sesión simulada)."""
    from starblitz_engine.api.context import Services
    from starblitz_engine.core.paths import DataPaths

    paths = DataPaths(tmp_path).ensure()
    dst = paths.models / "text-detector-rtdetr" / "detector-v4-s_int8.onnx"
    dst.parent.mkdir(parents=True)
    dst.write_bytes(b"fake-onnx")

    created = {}

    class FakeRtdetr(rt.RtdetrTextDetector):
        def __init__(self, path, device="auto"):
            created["path"] = path

    monkeypatch.setattr("starblitz_engine.pipeline.processor.RtdetrTextDetector", FakeRtdetr)

    svc = Services.build(paths, token="t")
    try:
        svc.settings.update({"processing": {"device": "cpu", "detector": "rtdetr"}})
        svc.processor.refresh_settings()
        det = svc.processor.detector()
        assert isinstance(det, FakeRtdetr)
        assert created["path"].name == "detector-v4-s_int8.onnx"
    finally:
        svc.shutdown()
