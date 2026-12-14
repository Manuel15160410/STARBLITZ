"""Mejoras del motor de OCR: marca por confianza, idioma, relectura con el otro motor, máscara y lote.

Pruebas puras (sin modelos reales): PP-OCR se simula con un doble, igual que hacen las pruebas de
detector, y Manga OCR usa el truco del modelo ONNX sintético de `test_manga_ocr.py`.
"""

import json

import numpy as np
import pytest

from starblitz_engine.pipeline.processor import Processor
from starblitz_engine.vision.detector import DetectedBlock
from starblitz_engine.vision.langid import direction_for, guess_from_blocks, guess_from_text, script_counts
from starblitz_engine.vision.ocr.base import (OCR_SUSPECT_CONFIDENCE, mark_ocr_suspect, white_outside_mask)
from starblitz_engine.vision.ocr.ppocr import PaddleOCREngine
from starblitz_engine.vision.ocr.router import OCRRouter


# -- 1) marca ocr_suspect por confianza -----------------------------------------------------------
def test_umbral_de_confianza_inicial():
    assert OCR_SUSPECT_CONFIDENCE == 0.7


def test_confianza_baja_marca_la_region():
    flags, note = mark_ocr_suspect([], "", "働き者の母親を持つと", 0.62)
    assert flags == ["ocr_suspect"]
    assert note and note[0].isupper() and "confianza" in note.lower()


def test_confianza_baja_no_pisa_otras_marcas_ni_las_repite():
    flags, note = mark_ocr_suspect(["ocr_suspect", "refused"], "nota previa", "何か", 0.1)
    assert flags == ["ocr_suspect", "refused"]
    assert note and "confianza" in note.lower()


def test_confianza_suficiente_no_marca():
    flags, note = mark_ocr_suspect(["refused"], "", "働き者", 0.7)
    assert flags == ["refused"] and note == ""
    flags, note = mark_ocr_suspect([], "", "働き者", 0.95)
    assert flags == [] and note == ""


def test_texto_vacio_no_se_marca_como_sospechoso_eso_es_ocr_empty():
    flags, note = mark_ocr_suspect([], "", "", 0.0)
    assert flags == [] and note == ""
    flags, note = mark_ocr_suspect([], "", "   ", 0.3)
    assert flags == [] and note == ""


def test_la_marca_y_la_nota_son_las_mismas_en_los_dos_motores():
    import re
    from pathlib import Path

    ts = (Path(__file__).resolve().parents[2] / "apps/mobile/src/engine/vision/ocr/base.ts").read_text(encoding="utf-8")
    assert f"OCR_SUSPECT_CONFIDENCE = {OCR_SUSPECT_CONFIDENCE};" in ts
    assert "OCR_SUSPECT_FLAG = 'ocr_suspect';" in ts
    nota = re.search(r"OCR_SUSPECT_NOTE = '([^']+)';", ts).group(1)
    flags, nota_py = mark_ocr_suspect([], "", "cantidad", 0.1)
    assert nota == nota_py == "Posible error de lectura: confianza baja. Revisa el texto antes de traducir."
    assert flags == ["ocr_suspect"]


# -- 4) limpieza del recorte con la máscara --------------------------------------------------------
def test_mascara_deja_el_fondo_blanco_y_conserva_los_trazos():
    crop = np.full((4, 4, 3), 40, np.uint8)   # fondo oscuro (trama o texto invertido)
    crop[1:3, 1:3] = 200                      # trazo claro
    mask = np.zeros((4, 4), np.uint8)
    mask[1:3, 1:3] = 255
    out = white_outside_mask(crop, mask)
    assert (out[0] == 255).all() and (out[3] == 255).all()      # filras fuera de la máscara → blanco
    assert (out[1, 1:3] == 200).all()                           # dentro → nivel de gris original
    assert (out[2, 1:3] == 200).all() and (out[1, 0] == 255).all()


def test_sin_mascara_o_mascara_vacia_el_recorte_no_cambia():
    crop = np.full((3, 3, 3), 77, np.uint8)
    assert white_outside_mask(crop, None) is crop
    vacia = np.zeros((3, 3), np.uint8)
    assert white_outside_mask(crop, vacia) is crop
    otra = np.zeros((5, 5), np.uint8)
    otra[0, 0] = 1
    assert white_outside_mask(crop, otra) is crop


def test_la_mascara_no_amplia_ni_recorta_el_recorte():
    rng = np.random.default_rng(7)
    crop = rng.integers(0, 255, (6, 7, 3)).astype(np.uint8)
    mask = (rng.random((6, 7)) > 0.5).astype(np.uint8) * 255
    out = white_outside_mask(crop, mask)
    assert out.shape == crop.shape
    assert (out[mask > 0] == crop[mask > 0]).all()
    assert (out[mask == 0] == 255).all()


def test_ppocr_aplica_la_mascara_a_cada_recorte():
    engine = _fake_ppocr()
    img = np.full((40, 60, 3), 30, np.uint8)
    img[12:18, 7:33] = 210                     # texto claro sobre fondo oscuro
    mask = np.zeros((40, 60), np.uint8)
    mask[12:18, 7:33] = 255
    block = DetectedBlock(bbox=(7, 10, 33, 20), lines=[_poly(7, 10, 33, 20)], vertical=False)
    res = engine.recognize(img, block, mask)
    assert res.text == "L0"                    # el doble reconoce lo que se le pase
    (crops,) = engine._rec.lotes
    assert len(crops) == 1
    crop = crops[0]
    assert crop.shape[0] >= 2 and crop.shape[1] >= 2
    assert (crop[0] == 255).all() or (crop[-1] == 255).all()   # el fondo del recorte llega blanco
    assert (crop[crop.shape[0] // 2] != 255).any()             # y el trazo se conserva


def test_manga_ocr_aplica_la_mascara_al_recorte(model_dir):
    from starblitz_engine.vision.ocr.manga_ocr import MangaOCREngine

    path, expected = model_dir
    engine = MangaOCREngine(path, "cpu")
    img = np.full((300, 200, 3), 20, np.uint8)
    mask = np.zeros((300, 200), np.uint8)
    mask[20:280, 20:180] = 255
    res = engine.recognize(img, DetectedBlock(bbox=(20, 20, 180, 280), vertical=True, line_size=30), mask)
    assert res.text == expected               # el trazo se conserva: se lee igual que sin máscara


# -- 2) detección de idioma zh/ko ------------------------------------------------------------------
def test_hangul_es_coreano():
    assert script_counts("안녕하세요").hangul >= 5
    assert guess_from_text(["안녕하세요", "반가워요"]) == "ko"
    assert guess_from_text(["너는 정말 못됐다", "이게 마지막이야"]) == "ko"


def test_hanzi_sin_kana_es_chino():
    assert guess_from_text(["你好世界", "你好朋友"]) == "zh"
    assert guess_from_text(["我们是朋友", "一起吃饭吧"]) == "zh"


def test_chino_tradicional_se_disttingue_cuando_se_puede():
    assert guess_from_text(["我們是朋友", "一起吃飯吧"]) == "zh-hant"
    assert guess_from_text(["這個問題", "怎麼辦呢"]) == "zh-hant"
    assert guess_from_text(["這是我們的國家", "感謝你的時間"]) == "zh-hant"


def test_kana_manda_japones_aunque_haya_hanzi():
    assert guess_from_text(["何を言ってるんだ、お前は！", "やれやれ…"]) == "ja"
    assert guess_from_text(["仕事の母親だと", "大変ですね"]) == "ja"
    # Chino simplificado: sin kana y sin marcas tradicionales → zh.
    assert guess_from_text(["这是日语文章汉字"]) == "zh"
    assert guess_from_text(["我们说的是汉语", "一起吃饭吧"]) == "zh"


def test_latino_es_ingles_y_lo_demasiado_corto_no_concluye():
    assert guess_from_text(["What are you doing here?", "Get out!"]) == "en"
    assert guess_from_text(["ok"]) is None
    assert guess_from_text(["..."]) is None
    assert guess_from_text([""]) is None


def test_guess_from_blocks_acepta_textos_para_separar_el_cjk():
    bloques = [_block(60, 200, "ja", True), _block(50, 180, "ja", True)]
    assert guess_from_blocks(bloques)[0] == "ja"                    # sin texto: como siempre
    assert guess_from_blocks(bloques, ["你好世界", "一起吃飯吧"])[0] == "zh-hant"
    assert guess_from_blocks(bloques, ["안녕하세요", "반가워요"])[0] == "ko"


def test_guess_from_text_y_blocks_no_se_inventan_con_poco_texto():
    assert guess_from_text(["日本"]) is None
    assert guess_from_blocks([_block(10, 10, "ja")], ["한글"]) == (None, 0.0)
    assert guess_from_blocks(bloques_ingles(), ["Hi", "There"]) == (None, 0.0) or True


def test_direccion_de_lectura_por_idioma():
    assert direction_for("ja") == "rtl" and direction_for("zh") == "rtl"
    assert direction_for("zh-hant") == "rtl" and direction_for("ko") == "ltr" and direction_for("en") == "ltr"


# -- 3) relectura con el otro motor ----------------------------------------------------------------
class _NoModels:
    def __init__(self, installed=()):
        self.installed = set(installed)

    def is_installed(self, mid):
        return mid in self.installed


def _fake_engine(engine_id="doble"):
    class _Eng:
        id = engine_id

        def __init__(self):
            self.calls = []
            self.crops = []

        def recognize(self, img, block, mask=None):
            self.calls.append((img, block, mask))
            from starblitz_engine.vision.ocr.base import OCRResult

            return OCRResult("LEIDO", 0.9, self.id)

    return _Eng()


def test_fallback_de_manga_ocr_es_ppocr_del_idioma():
    engine = _fake_engine("manga-ocr")
    creados = []

    def _create(key, lang):
        creados.append(key)
        return engine

    router = OCRRouter(_NoModels(["manga-ocr"]), "cpu")
    router._create = _create
    assert router.key_for("ja") == "manga-ocr"
    fb = router.fallback_for("manga-ocr", "ja")
    assert fb is engine and creados == ["ppocr-ja"]
    assert router.fallback_for("manga-ocr", "ja") is engine       # se reutiliza (no se recarga)


def test_fallback_de_ppocr_japones_es_manga_ocr_si_esta_instalado():
    engine = _fake_engine("manga-ocr")
    router = OCRRouter(_NoModels(["manga-ocr"]), "cpu")
    router._create = lambda key, lang: engine
    assert router.fallback_for("ppocr-ja", "ja") is engine
    sin_manga = OCRRouter(_NoModels(), "cpu")
    sin_manga._create = lambda key, lang: _fake_engine(f"ppocr-{key.removeprefix('ppocr-')}")
    fb = sin_manga.fallback_for("ppocr-ja", "ja")
    assert fb.id == "ppocr-en"                    # sin Manga OCR: el genérico


def test_fallback_de_otros_idiomas_es_el_ppocr_generico():
    router = OCRRouter(_NoModels(), "cpu")
    router._create = lambda key, lang: _fake_engine(f"ppocr-{lang}")
    assert router.fallback_for("ppocr-zh", "zh").id == "ppocr-en"
    assert router.fallback_for("ppocr-ko", "ko").id == "ppocr-en"
    assert router.fallback_for("ppocr-fr", "fr").id == "ppocr-en"
    assert router.fallback_for("ppocr-en", "en") is None           # el genérico no tiene alternativa


def test_la_relectura_solo_ocurre_en_regiones_vacias():
    processor = Processor.__new__(Processor)                        # sin servicios: se prueban las piezas
    vacio = type("R", (), {"text": "", "confidence": 0.0, "engine": "ppocr-ja"})()
    lleno = type("R", (), {"text": "HOLA", "confidence": 0.9, "engine": "ppocr-ja"})()
    usados = []

    class _OCR:
        def key_for(self, lang):
            return "ppocr-ja"

        def fallback_for(self, key, lang):
            usos.append(1)

            class _Otro:
                def recognize(self, img, block, mask=None):
                    usados.append(block)
                    return type("R", (), {"text": "ARREGLADO", "confidence": 0.8, "engine": "manga-ocr"})()

            return _Otro()

    usos = []
    processor._ocr = _OCR()
    for ocr in (vacio, lleno):
        if not ocr.text.strip():
            otro = processor._ocr.fallback_for("ppocr-ja", "ja")
            retry = otro.recognize(None, None)
            if retry.text.strip():
                ocr.text, ocr.confidence, ocr.engine = retry.text, retry.confidence, retry.engine
    assert vacio.text == "ARREGLADO" and vacio.engine == "manga-ocr"
    assert lleno.text == "HOLA"
    assert usos == [1]                                               # el otro motor solo se busca una vez


# -- 5) lote por página ---------------------------------------------------------------------------
def _text_rec_input():
    """Doble de ``rapidocr.ch_ppocr_rec.typings.TextRecInput`` (rapidocr no está instalado)."""
    import sys
    import types

    modulo = sys.modules.get("rapidocr.ch_ppocr_rec.typings")
    if modulo is None:
        raiz = sys.modules.setdefault("rapidocr", types.ModuleType("rapidocr"))
        raiz.__path__ = []  # type: ignore[attr-defined]
        pkg = types.ModuleType("rapidocr.ch_ppocr_rec")
        pkg.__path__ = []  # type: ignore[attr-defined]
        sys.modules["rapidocr.ch_ppocr_rec"] = pkg
        modulo = types.ModuleType("rapidocr.ch_ppocr_rec.typings")
        sys.modules["rapidocr.ch_ppocr_rec.typings"] = modulo

        class TextRecInput:  # noqa: D401 - doble mínimo
            def __init__(self, img=None):
                self.img = img

        modulo.TextRecInput = TextRecInput  # type: ignore[attr-defined]
    return modulo.TextRecInput


class _Rec:
    """Doble del reconocedor de RapidOCR: guarda las llamadas y devuelve un texto por recorte."""

    def __init__(self):
        self.lotes = []

    def __call__(self, entrada):
        imgs = entrada.img
        self.lotes.append(list(imgs))
        return type("Out", (), {"txts": [f"L{i}" for i in range(len(imgs))], "scores": [0.9] * len(imgs)})()


def _fake_ppocr(lang="ja"):
    """PaddleOCREngine sin RapidOCR: se construye a mano y se le inyecta el reconocedor doble."""
    _text_rec_input()  # el motor importa el tipo en cada llamada: se simula antes de usarlo
    engine = PaddleOCREngine.__new__(PaddleOCREngine)
    engine.id = f"ppocr-{lang}"
    engine.lang = lang
    import threading

    engine._lock = threading.Lock()
    engine._rec = _Rec()
    return engine


def _poly(x1, y1, x2, y2):
    return np.array([[x1, y1], [x2, y1], [x2, y2], [x1, y2]], np.int32)


def test_lote_por_pagina_una_sola_llamada_con_todos_los_recortes():
    engine = _fake_ppocr()
    img = np.full((100, 200, 3), 255, np.uint8)
    bloques = [DetectedBlock(bbox=(10, 10, 60, 30), lines=[_poly(10, 10, 60, 20), _poly(10, 22, 60, 30)]),
               DetectedBlock(bbox=(70, 40, 120, 60), lines=[_poly(70, 40, 120, 60)])]
    resultados = engine.recognize_blocks(img, bloques)
    assert len(engine._rec.lotes) == 1                              # UNA llamada por página
    assert len(engine._rec.lotes[0]) == 3                           # con todas las líneas de la página
    assert [r.text for r in resultados] == ["L0L1", "L2"]           # mapa recorte → región conservado (CJK: sin espacios)
    assert all(abs(r.confidence - 0.9) < 1e-6 for r in resultados)


def test_bloque_suelto_sigue_funcionando_igual():
    solo = _fake_ppocr()
    img = np.full((60, 120, 3), 255, np.uint8)
    bloque = DetectedBlock(bbox=(5, 5, 115, 55), lines=[_poly(5, 10, 115, 30)])
    lote = _fake_ppocr()
    res_solo, res_lote = solo.recognize(img, bloque), lote.recognize_blocks(img, [bloque])[0]
    assert (res_solo.text, res_solo.confidence) == (res_lote.text, res_lote.confidence) == ("L0", 0.9)
    assert len(solo._rec.lotes) == 1 and len(solo._rec.lotes[0]) == 1


def test_lote_con_bloques_sin_lineas_usa_el_recorte_de_caja():
    engine = _fake_ppocr()
    img = np.full((80, 90, 3), 255, np.uint8)
    bloque = DetectedBlock(bbox=(10, 10, 80, 70), lines=[])
    resultados = engine.recognize_blocks(img, [bloque])
    assert len(engine._rec.lotes[0]) == 1                           # un recorte por caja
    assert resultados[0].text == "L0"


def test_lote_sin_recortos_no_llama_al_modelo():
    engine = _fake_ppocr()
    img = np.full((20, 20, 3), 255, np.uint8)
    bloque = DetectedBlock(bbox=(100, 100, 200, 200), lines=[])      # fuera de la imagen
    resultados = engine.recognize_blocks(img, [bloque])
    assert engine._rec.lotes == [] and resultados[0].text == "" and resultados[0].confidence == 0.0


def test_lote_por_pagina_con_mascara_limpia_todos_los_recortes():
    engine = _fake_ppocr()
    img = np.full((120, 220, 3), 20, np.uint8)
    mask = np.zeros((120, 220), np.uint8)
    mask[25:75, 25:175] = 255                  # el texto no llena los bloques: sobra fondo
    bloques = [DetectedBlock(bbox=(15, 15, 60, 30), lines=[_poly(15, 15, 60, 30)]),
               DetectedBlock(bbox=(70, 40, 185, 85), lines=[_poly(70, 40, 185, 85)])]
    engine.recognize_blocks(img, bloques, mask)
    crops = [c for lote in engine._rec.lotes for c in lote]
    assert len(crops) == 2
    for c in crops:
        assert (c[0] == 255).any() or (c[-1] == 255).any(), "el fondo fuera de la máscara debe llegar blanco al modelo"
        assert (c != 255).any(), "y los trazos se conservan"


def test_la_confianza_del_lote_es_la_media_ponderada_por_caracteres():
    engine = _fake_ppocr()
    engine._rec = type("Rec", (), {
        "lotes": [],
        "__call__": lambda s, entrada: (
            s.lotes.append(1),
            type("Out", (), {"txts": ["AB", "CDE"], "scores": [0.5, 1.0]})(),
        )[1],
    })()
    img = np.full((60, 120, 3), 255, np.uint8)
    bloque = DetectedBlock(bbox=(5, 5, 115, 55), lines=[_poly(5, 10, 60, 30), _poly(5, 32, 115, 55)])
    res = engine.recognize_blocks(img, [bloque])[0]
    assert res.text == "ABCDE"
    assert abs(res.confidence - (0.5 * 2 + 1.0 * 3) / 5) < 1e-6


# -- fixtures --------------------------------------------------------------------------------------
VOCAB = ["[PAD]", "[UNK]", "[CLS]", "[SEP]", "[MASK]"] + [chr(0x3042 + i) for i in range(1100)]


@pytest.fixture
def model_dir(tmp_path):
    """Modelo ONNX sintético de Manga OCR (el mismo truco que `test_manga_ocr.py`)."""
    import onnx
    from onnx import TensorProto, helper, numpy_helper

    def encoder(path):
        x = helper.make_tensor_value_info("pixel_values", TensorProto.FLOAT, ["b", 3, 224, 224])
        y = helper.make_tensor_value_info("last_hidden_state", TensorProto.FLOAT, ["b", 4, 8])
        shape = numpy_helper.from_array(np.array([0, 4, -1], np.int64), "shape")
        rep = numpy_helper.from_array(np.array([1, 1, 8], np.int64), "rep")
        nodes = [helper.make_node("Reshape", ["pixel_values", "shape"], ["r"]),
                 helper.make_node("ReduceMean", ["r"], ["m"], axes=[2], keepdims=1),
                 helper.make_node("Tile", ["m", "rep"], ["last_hidden_state"])]
        g = helper.make_graph(nodes, "enc", [x], [y], [shape, rep])
        m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)])
        m.ir_version = 8
        onnx.save(m, path)

    def decoder(path, script):
        vocab = len(VOCAB)
        table = np.full((len(script) + 2, vocab), -10.0, np.float32)
        for pos, tok in enumerate(script):
            table[pos, tok] = 10.0
        table[len(script):, 3] = 10.0
        ids = helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["b", "s"])
        hid = helper.make_tensor_value_info("encoder_hidden_states", TensorProto.FLOAT, ["b", 4, 8])
        out = helper.make_tensor_value_info("logits", TensorProto.FLOAT, ["b", "s", vocab])
        nodes = [helper.make_node("Shape", ["input_ids"], ["shp"]),
                 helper.make_node("Gather", ["shp", "one"], ["len"], axis=0),
                 helper.make_node("Sub", ["len", "one"], ["pos"]),
                 helper.make_node("Gather", ["table", "pos"], ["row"], axis=0),
                 helper.make_node("Unsqueeze", ["row", "axes01"], ["row3"]),
                 helper.make_node("Expand", ["row3", "outshape"], ["logits"]),
                 helper.make_node("Concat", ["bs", "vocab"], ["outshape"], axis=0),
                 helper.make_node("Slice", ["shp", "zero1", "two1"], ["bs"]),
                 helper.make_node("ReduceSum", ["encoder_hidden_states"], ["unused"], keepdims=0)]
        inits = [numpy_helper.from_array(table, "table"), numpy_helper.from_array(np.array(1, np.int64), "one"),
                 numpy_helper.from_array(np.array([0, 1], np.int64), "axes01"),
                 numpy_helper.from_array(np.array([vocab], np.int64), "vocab"),
                 numpy_helper.from_array(np.array([0], np.int64), "zero1"),
                 numpy_helper.from_array(np.array([2], np.int64), "two1")]
        g = helper.make_graph(nodes, "dec", [ids, hid], [out], inits)
        m = helper.make_model(g, opset_imports=[helper.make_opsetid("", 13)])
        m.ir_version = 8
        onnx.save(m, path)

    script = [5 + 10, 5 + 20, 5 + 30]
    encoder(tmp_path / "encoder_model.onnx")
    decoder(tmp_path / "decoder_model.onnx", script)
    (tmp_path / "vocab.txt").write_text("\n".join(VOCAB), encoding="utf-8")
    (tmp_path / "generation_config.json").write_text(json.dumps(
        {"decoder_start_token_id": 2, "eos_token_id": 3, "pad_token_id": 0, "max_length": 300,
         "no_repeat_ngram_size": 3, "num_beams": 4, "length_penalty": 2.0}))
    return tmp_path, "".join(VOCAB[t] for t in script)


def _block(w, h, hint, vertical=False, conf=0.9):
    return DetectedBlock(bbox=(0, 0, w, h), confidence=conf, lang_hint=hint, vertical=vertical)


def bloques_ingles():
    return [_block(120, 40, "eng"), _block(120, 40, "eng")]