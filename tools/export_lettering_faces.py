"""Mide las tipografías de rotulación de la app con el mismo código que mide la letra original de un cómic (`vision/lettering.py`).

Genera (mismo contenido): engine/starblitz_engine/vision/lettering_faces.json y apps/mobile/src/engine/vision/lettering_faces.json
y apps/mobile/test/fixtures/lettering.json y emphasis.json: letras dibujadas y resultado esperado, para comprobar que los dos motores
coinciden (emphasis.json: textos con alguna palabra en negrita).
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
EMPHASIS = [("I TOLD YOU TO STAY\nAWAY FROM MY FAMILY!", ["AWAY"]), ("SO THIS IS THE\nAMAZING SPIDER-MAN?\nI EXPECTED MORE.", ["AMAZING SPIDER-MAN"]),
            ("Nobody told me you\nwere coming today, so\nwhy are you here?", ["coming"]), ("GET OUT OF HERE\nRIGHT NOW!", [])]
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


def draw_mixed(regular: Path, bold: Path, text: str, heavy: list[str], size: int) -> np.ndarray:
    fonts = [ImageFont.truetype(str(p), size) for p in (regular, bold)]
    marked = {w for phrase in heavy for w in phrase.split()}
    im = Image.new("L", (size * 16, size * 6), 0)
    pen = ImageDraw.Draw(im)
    for k, line in enumerate(text.split("\n")):
        x = 20.0
        for word in line.split():
            font = fonts[word.strip("?!.,") in marked]
            pen.text((round(x), 10 + round(k * size * 1.2)), word, font=font, fill=255)
            x += font.getlength(word) + fonts[0].getlength(" ")
    ink = (np.asarray(im) > 127).astype(np.uint8) * 255
    ys, xs = np.nonzero(ink)
    return ink[ys.min():ys.max() + 1, xs.min():xs.max() + 1]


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

    from starblitz_engine.vision.emphasis import emphasized_words
    pairs = [("shantell-sans-latin-500-normal", "shantell-sans-latin-700-normal"), ("comic-neue-latin-400-normal", "comic-neue-latin-700-italic"),
             ("barlow-semi-condensed-latin-500-normal", "barlow-semi-condensed-latin-700-normal")]
    cases = []
    for regular, bold in pairs:
        for text, heavy in EMPHASIS:
            ink = draw_mixed(FONTS / f"{regular}.woff2", FONTS / f"{bold}.woff2", text, heavy, 36)
            flat = " ".join(text.split())
            cases.append({"name": f"{regular} · {flat}", "text": flat, "width": ink.shape[1], "drawn": heavy,
                          "ink": base64.b64encode(np.packbits(ink > 0).tobytes()).decode(), "expected": emphasized_words(ink, flat, False)})
    out = FIXTURE.with_name("emphasis.json")
    out.write_text(json.dumps({"_note": "Generado por tools/export_lettering_faces.py.", "cases": cases}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(out)


if __name__ == "__main__":
    main()
