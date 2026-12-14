"""Detección automática del idioma original (japonés, chino, coreano o inglés) a partir de la página.

El detector de texto clasifica cada bloque como japonés o inglés; eso se combina con la orientación
(el texto japonés de manga es casi siempre vertical) y se confirma leyendo unas líneas con el OCR:
la escritura (kana/kanji frente a letras latinas) no miente.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from .detector import DetectedBlock


@dataclass(frozen=True)
class ScriptCounts:
    kana: int = 0
    han: int = 0
    hangul: int = 0
    latin: int = 0

    @property
    def letters(self) -> int:
        return self.kana + self.han + self.hangul + self.latin


def script_counts(text: str) -> ScriptCounts:
    kana = han = hangul = latin = 0
    for ch in text:
        if not ch.isalpha():
            continue
        code = ord(ch)
        if 0x3040 <= code <= 0x30FF or 0xFF66 <= code <= 0xFF9F:
            kana += 1
        elif 0x4E00 <= code <= 0x9FFF or 0x3400 <= code <= 0x4DBF:
            han += 1
        elif 0xAC00 <= code <= 0xD7AF or 0x1100 <= code <= 0x11FF:
            hangul += 1
        elif unicodedata.name(ch, "").startswith("LATIN"):
            latin += 1
    return ScriptCounts(kana, han, hangul, latin)


# Mínimo de letras para fiarse de la escritura: con menos, una sola palabra despista.
MIN_LETTERS = 6
# Proporción de hangul a partir de la cual la página es coreana (nunca aparece en japonés).
HANGUL_RATIO = 0.25
# Proporción de letras latinas a partir de la cual la página es inglesa.
LATIN_RATIO = 0.7
# Proporción de CJK (kana + han) sobre el total para considerar la página de escribir vertical.
CJK_RATIO = 0.5
# Proporción de kana DENTRO del CJK por debajo de la cual los kanji solos se leen como chino:
# el japonés siempre lleva kana (partículas, conjugaciones, furigana); el chino, no.
KANA_RATIO = 0.2

# Caracteres que solo existen en chino tradicional (frente al simplificado). Lista corta y
# conservadora a propósito: si no aparece ninguno, la página se lee como chino simplificado.
_TRADITIONAL_MARKERS = set(
    "國學臺灣來說個時後點嗎麼們飯愛歡貝錯寫華億元員總經驗線紙張圖書語言變成練習題"
    "實現感謝機會應該國內傳統網頁軟體檔案資料夾對話視訊頻確隨拿沒過東車馬龍鳥島灣"
    "醫藥聽開關頭問聞間園連這哪還聲燈畫戀難類風景雲電霜靈飛齊黨擊戰擔據擴攝準備險"
    "餘館驚體驗蓋製見觀規親覺鐵鋪鑰"
)


def _variant(counts: ScriptCounts, text: str) -> str:
    """Chino simplificado o tradicional (si no hay marcas claras, simplificado)."""
    if any(ch in _TRADITIONAL_MARKERS for ch in text if ord(ch) > 0x2E00):
        return "zh-hant"
    return "zh"


def lang_from_counts(counts: ScriptCounts, text: str = "") -> str | None:
    """Idioma que corresponde a una cuenta de escrituras (``None`` si no es concluyente)."""
    letters = counts.letters
    if letters < MIN_LETTERS:
        return None
    if counts.hangul and counts.hangul / letters >= HANGUL_RATIO:
        return "ko"  # el hangul no existe en japonés ni en chino
    if counts.latin / letters >= LATIN_RATIO:
        return "en"
    cjk = counts.kana + counts.han
    if not cjk or cjk / letters < CJK_RATIO:
        return None
    if counts.kana > 0 and counts.kana / cjk >= KANA_RATIO:
        return "ja"  # hay kana suficiente: es japonés
    return _variant(counts, text) if counts.han else None


def guess_from_text(texts: Iterable[str]) -> str | None:
    """Idioma según la escritura del texto reconocido; ``None`` si no concluyente."""
    counts = [script_counts(t) for t in texts]
    total = ScriptCounts(sum(c.kana for c in counts), sum(c.han for c in counts),
                         sum(c.hangul for c in counts), sum(c.latin for c in counts))
    return lang_from_counts(total, "".join(texts))


def guess_from_blocks(blocks: Iterable[DetectedBlock], texts: Sequence[str | None] | None = None) -> tuple[str | None, float]:
    """(idioma, confianza 0–1) según el detector; ``None`` si no hay texto suficiente.

    ``texts`` (uno por bloque, ``None`` donde todavía no se ha leído) afinan el resultado con la
    escritura: el detector solo distingue japonés de inglés, así que un bloque CJK también puede
    ser chino o coreano y solo el texto lo dice. Sin textos, el comportamiento es el de siempre.
    """
    ja = en = 0.0
    n = 0
    readings: list[str] = []
    for i, b in enumerate(blocks):
        weight = float(b.area) ** 0.5 * max(b.confidence, 0.2)
        if b.lang_hint == "ja":
            ja += weight
        elif b.lang_hint == "eng":
            en += weight
        if b.vertical:
            ja += weight * 0.5
        if texts:
            readings.append(texts[i] if i < len(texts) and texts[i] else "")
        n += 1
    total = ja + en
    if n < 2 or total <= 0:
        return _script_lang(readings), 0.0
    lang = "ja" if ja >= en else "en"
    share = (ja if lang == "ja" else en) / total
    script = _script_lang(readings)
    if script is not None and script != lang:
        return script, share  # el texto leído manda sobre la pista del detector
    return lang, share


def _script_lang(readings: list[str]) -> str | None:
    """Idioma deducido solo de la escritura de los textos ya leídos."""
    if not readings:
        return None
    return guess_from_text([r for r in readings if r])


def direction_for(lang: str) -> str:
    return "rtl" if lang in ("ja", "zh", "zh-hant") else "ltr"


__all__ = ["script_counts", "guess_from_blocks", "guess_from_text", "direction_for", "ScriptCounts",
           "lang_from_counts"]