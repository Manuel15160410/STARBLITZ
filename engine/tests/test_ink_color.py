"""Color de la letra original. Los mismos casos y resultados que apps/mobile/test/unit/inkColor.test.ts (paridad)."""

import cv2
import numpy as np
import pytest

from starblitz_engine.vision.bubbles import ink_color, original_ink

PAPER, INK = 4, 3  # columnas del patrón: papel, borde suavizado (mezcla a medias) y tinta


def sample(paper, ink, width=60, height=20):
    """Franjas de papel y tinta con antialias en los bordes. Colores en RGB; devuelve la imagen en BGR y su máscara."""
    paper, ink = np.array(paper), np.array(ink)
    img, mask = np.zeros((height, width, 3), np.uint8), np.zeros((height, width), np.uint8)
    for x in range(width):
        k = x % 10
        rgb = ink if k in (5, 6, 7) else (paper + ink) // 2 if k in (4, 8) else paper
        img[:, x] = rgb[::-1]
        mask[:, x] = 255 if 4 <= k <= 8 else 0
    return img, mask


CASES = [
    ("rojo sobre blanco", (255, 255, 255), (200, 20, 30), "#c8141e"),
    ("azul sobre papel envejecido", (240, 225, 190), (20, 40, 160), "#1428a0"),
    ("amarillo sobre negro", (10, 10, 10), (250, 220, 40), "#fadc28"),
    ("negro de imprenta pardusco: negro limpio", (240, 225, 190), (45, 35, 30), "#111111"),
    ("blanco sucio sobre negro: blanco limpio", (10, 10, 10), (235, 230, 220), "#ffffff"),
    ("amarillo sobre blanco no se lee", (255, 255, 255), (250, 240, 120), None),
    ("casi igual que el papel", (200, 200, 200), (180, 180, 180), None),
]


@pytest.mark.parametrize("name, paper, ink, expected", CASES, ids=[c[0] for c in CASES])
def test_ink_color(name, paper, ink, expected):
    img, mask = sample(paper, ink)
    assert ink_color(img, mask, np.array(paper[::-1], float)) == expected


def test_mixed_colours_or_too_few_pixels_are_not_guessed():
    img, mask = sample((255, 255, 255), (200, 20, 30))
    img[10:][mask[10:] > 0] = (160, 40, 20)  # mitad roja, mitad azul: no hay un color dominante
    assert ink_color(img, mask, np.array((255.0, 255, 255))) is None
    img, mask = sample((255, 255, 255), (200, 20, 30), width=10, height=5)
    assert ink_color(img, mask, np.array((255.0, 255, 255))) is None


def _page(paper, ink):
    img = np.full((200, 400, 3), paper[::-1], np.uint8)
    cv2.putText(img, "HELLO", (60, 120), cv2.FONT_HERSHEY_SIMPLEX, 2.5, ink[::-1], 8, cv2.LINE_AA)
    mask = (np.abs(img.astype(int) - np.array(paper[::-1])).max(axis=2) > 10).astype(np.uint8) * 255
    ys, xs = np.nonzero(mask)
    return img, mask, (int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1)


def test_original_ink_reads_drawn_letters():
    img, mask, bbox = _page((255, 255, 255), (200, 20, 30))
    assert original_ink(img, mask, bbox, None, np.array((255.0, 255, 255)), 0.0) == "#c8141e"


def test_original_ink_gives_up_on_artwork():
    img, mask, bbox = _page((255, 255, 255), (200, 20, 30))
    noise = np.random.default_rng(1).integers(0, 255, img.shape, dtype=np.uint8)
    img[mask == 0] = noise[mask == 0]  # letras sobre dibujo: el fondo no permite saber qué es tinta
    assert original_ink(img, mask, bbox, None, np.array((128.0, 128, 128)), 60.0) is None
