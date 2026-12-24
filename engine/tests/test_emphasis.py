"""Negrita por palabra: detección en el original y traslado a la traducción."""

import base64
import json
from pathlib import Path

import numpy as np
import pytest

from starblitz_engine.core.errors import CancelledError
from starblitz_engine.projects.schema import Region
from starblitz_engine.translate.emphasis import apply_emphasis, locate, word_key
from starblitz_engine.vision.emphasis import emphasized_words

FIXTURE = Path(__file__).resolve().parents[2] / "apps" / "mobile" / "test" / "fixtures" / "emphasis.json"
CASES = json.loads(FIXTURE.read_text(encoding="utf-8"))["cases"]


def ink_of(case):
    bits = np.unpackbits(np.frombuffer(base64.b64decode(case["ink"]), np.uint8))
    rows = len(bits) // case["width"]
    return bits[:rows * case["width"]].reshape(rows, case["width"]) * 255


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_detects_bold_words_and_nothing_else(case):
    assert emphasized_words(ink_of(case), case["text"], False) == case["expected"]


def test_doubt_means_no_emphasis():
    case = next(c for c in CASES if c["expected"])
    assert emphasized_words(ink_of(case), case["text"] + " EXTRA WORDS HERE", False) == []  # el OCR no cuadra con los trazos
    assert emphasized_words(ink_of(case), case["text"], True) == []
    assert emphasized_words(None, case["text"], False) == []


def region(rid, translation, bold, **kw):
    return Region(id=rid, order=0, bbox=(0, 0, 9, 9), layout_box=(0, 0, 9, 9), source_text="x", translation=translation, emphasis_source=bold, **kw)


def never(_items):
    raise AssertionError("no hacía falta preguntar")


def test_names_and_glossary_need_no_model():
    a, b = region("a", "¡Soy Kaito, idiota!", ["KAITO"]), region("b", "Ahora mismo usaré contra ti el Corte Celestial.", ["Heaven Slash"])
    apply_emphasis([a, b], [("heaven slash", "Corte Celestial")], never)
    assert (a.emphasis, b.emphasis) == (["kaito"], ["corte", "celestial"])


def test_only_words_that_are_in_the_translation_are_accepted():
    r = region("a", "¿Este es el INCREÍBLE Hombre Araña? Esperaba algo más.", ["AMAZING"])
    apply_emphasis([r], [], lambda items: [["increíbles", "fantástico"]])
    assert r.emphasis == ["increíble"]


def test_failure_leaves_text_without_emphasis_but_cancel_stops():
    def broken(_items):
        raise RuntimeError("respuesta rota")

    def cancelled(_items):
        raise CancelledError()
    r = region("a", "Vete ahora.", ["NOW"], emphasis=["viejo"])
    apply_emphasis([r], [], broken)
    assert r.emphasis == []
    with pytest.raises(CancelledError):
        apply_emphasis([r], [], cancelled)


def test_emphasizing_almost_everything_is_discarded():
    r = region("a", "Vete ahora.", ["NOW"])
    apply_emphasis([r], [], lambda items: [["Vete ahora"]])
    assert r.emphasis == []


def test_manual_emphasis_survives_when_the_original_has_none():
    r = region("a", "Vete ahora mismo.", [], emphasis=["ahora", "nunca"])
    apply_emphasis([r], [], never)
    assert r.emphasis == ["ahora"]


def test_filler_words_do_not_drag_others():
    words = [word_key(w) for w in "¡No toques la espada de la reina!".split()]
    assert locate("la espada", words) == ["espada"] and locate("la", words) == ["la", "la"]
