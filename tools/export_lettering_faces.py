"""Mide las tipografías de rotulación de la app con el mismo código que mide la letra original de un cómic (`vision/lettering.py`).

Genera (mismo contenido): engine/starblitz_engine/vision/lettering_faces.json y apps/mobile/src/engine/vision/lettering_faces.json
y apps/mobile/test/fixtures/lettering.json: letras dibujadas y resultado esperado, para comprobar que los dos motores coinciden.
Uso: python tools/export_lettering_faces.py
"""
import base64
import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
FONTS = ROOT / "apps" / "shared" / "src" / "assets" / "fonts"
OUTS = [ROOT / "engine" / "starblitz_engine" / "vision" / "lettering_faces.json",
        ROOT / "apps" / "mobile" / "src" / "engine" / "vision" / "lettering_faces.json"]
# (papel, negrita, cursiva, archivo). Igual que FONT_ROLES y FACES en typeset/fonts.ts.
FACES = [("dialogue", b, i, f"shantell-sans-latin-{700 if b else 500}-{'italic' if i else 'normal'}") for b in (False, True) for i in (False, True)]
FACES += [("whisper", b, i, f"comic-neue-latin-{700 if b else 400}-{'italic' if i else 'normal'}") for b in (False, True) for i in (False, True)]
FACES += [("narration", b, i, f"barlow-semi-condensed-latin-{700 if b else 500}-{'italic' if i else 'normal'}") for b in (False, True) for i in (False, True)]
FACES += [("shout", False, False, "bangers-latin-400-normal"), ("handwritten", False, False, "patrick-hand-latin-400-normal")]
TEXT = ("THE QUICK BROWN FOX", "JUMPS OVER THE LAZY DOG")
FIXTURE = ROOT / "apps" / "mobile" / "test" / "fixtures" / "lettering.json"
SIZE, GAP = 90, 8  # letras separadas: en algunas tipografías se tocan y contarían como una sola


def draw(path: Path, lines, size: int = SIZE) -> np.ndarray:
    font = ImageFont.truetype(str(path), size)
    im = Image.new("L", (size * 24, size * 2 * len(lines)), 0)
    pen = ImageDraw.Draw(im)
    for k, line in enumerate(lines):
        x = 40.0
        for c in line:
            pen.text((x, 20 + k * size * 1.6), c, font=font, fill=255)
            x += font.getlength(c) + GAP
    return (np.asarray(im) > 127).astype(np.uint8) * 255


def main() -> None:
    for out in OUTS:  # el módulo lee el archivo al importarse: en la primera generación aún no existe
        if not out.exists():
            out.write_text('{"faces": []}', encoding="utf-8")
    sys.path.insert(0, str(ROOT / "engine"))
    from starblitz_engine.vision.lettering import measure_lettering

    def features(name: str, lines) -> list[float]:
        m = measure_lettering(draw(FONTS / f"{name}.woff2", lines))
        return [round(m.weight, 3), round(m.slant, 2), round(m.width, 2)]
    faces = [{"font": role, "bold": b, "italic": i, "upper": features(name, TEXT), "lower": features(name, [t.lower() for t in TEXT])} for role, b, i, name in FACES]
    note = "[grosor, inclinación, anchura] respecto a la altura de la letra. Generado por tools/export_lettering_faces.py."
    body = ",\n".join("  " + json.dumps(f, ensure_ascii=False) for f in faces)
    for out in OUTS:
        out.write_text(f'{{\n "_note": "{note}",\n "faces": [\n{body}\n ]\n}}\n', encoding="utf-8")
        print(out)

    import importlib

    from starblitz_engine.vision import lettering
    importlib.reload(lettering)  # con las medidas recién escritas
    cases = []
    for (role, b, i, name), text, size in ((f, t, s) for f in FACES for t, s in (("WHERE DID HE GO?", 40), ("I saw him running!", 32))):
        ink = draw(FONTS / f"{name}.woff2", [text], size)
        ys, xs = np.nonzero(ink)
        ink = ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        m = lettering.measure_lettering(ink)
        cases.append({"name": f"{role}{' negrita' if b else ''}{' cursiva' if i else ''} · {text}", "text": text, "width": ink.shape[1],
                      "ink": base64.b64encode(np.packbits(ink > 0).tobytes()).decode(),
                      "measure": [round(m.weight, 6), m.slant, round(m.width, 6)],
                      "face": lettering.match_lettering(ink, text, False, "dialogue")})
    FIXTURE.write_text(json.dumps({"_note": "Generado por tools/export_lettering_faces.py.", "cases": cases}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(FIXTURE)


if __name__ == "__main__":
    main()
