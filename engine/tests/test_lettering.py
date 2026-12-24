"""Tipografía parecida a la original. La paridad con Android se comprueba con la misma fixture (`lettering.json`)."""

import base64
import json
from pathlib import Path

import cv2
import numpy as np
import pytest

from starblitz_engine.vision.bubbles import ink_strokes
from starblitz_engine.vision.lettering import Lettering, closest_face, match_lettering, measure_lettering

CASES = json.loads((Path(__file__).resolve().parents[2] / "apps/mobile/test/fixtures/lettering.json").read_text(encoding="utf-8"))["cases"]
PLAIN = {"font": "dialogue", "bold": False, "italic": False}


def _ink(case) -> np.ndarray:
    bits = np.unpackbits(np.frombuffer(base64.b64decode(case["ink"]), np.uint8))
    rows = len(bits) // case["width"]
    return np.pad(bits[:rows * case["width"]].reshape(rows, case["width"]) * 255, 8)


@pytest.mark.parametrize("case", CASES, ids=[c["name"] for c in CASES])
def test_measures_match_the_shared_fixture(case):
    m = measure_lettering(_ink(case))
    assert (round(m.weight, 6), m.slant, round(m.width, 6)) == tuple(case["measure"])
    assert match_lettering(_ink(case), case["text"], False, "dialogue") == case["face"]


def test_bold_and_italic_are_recognised_from_a_page_image():
    """El recorrido real: imagen en color suavizada, máscara gruesa del detector y corte de los trazos."""
    for name, expected in (("dialogue negrita ·", (True, False)), ("dialogue cursiva ·", (False, True)), ("dialogue ·", (False, False))):
        case = next(c for c in CASES if c["name"].startswith(name) and c["text"].isupper())
        ink = _ink(case)
        soft = cv2.GaussianBlur(ink, (3, 3), 0).astype(float)[..., None] / 255
        img = (np.array((190, 225, 240)) * (1 - soft) + np.array((30, 20, 200)) * soft).astype(np.uint8)
        mask = cv2.dilate(ink, np.ones((5, 5), np.uint8))
        bbox = (0, 0, ink.shape[1], ink.shape[0])
        face = match_lettering(ink_strokes(img, mask, bbox, None, np.array((190.0, 225, 240)), 0.0), case["text"], False, "dialogue")
        assert (face["font"], face["bold"], face["italic"]) == ("dialogue", *expected)


def test_other_alphabets_vertical_or_short_texts_are_not_compared():
    ink, text = _ink(CASES[0]), CASES[0]["text"]
    assert match_lettering(ink, "先輩、待って!", False, "dialogue") is None
    assert match_lettering(ink, text, True, "dialogue") is None
    assert match_lettering(ink, "NO!", False, "dialogue") is None
    assert match_lettering(None, text, False, "dialogue") is None


def test_usual_font_stays_unless_another_is_clearly_closer():
    assert closest_face(Lettering(0.126, 0.0, 0.77), True, "dialogue") == PLAIN
    assert closest_face(Lettering(0.166, 0.0, 0.83), True, "dialogue") == {**PLAIN, "bold": True}
    assert closest_face(Lettering(0.156, 0.2, 0.68), False, "dialogue")["font"] != "shout"
