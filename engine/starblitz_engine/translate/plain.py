"""Traducción «en texto plano» por lotes de página para modelos de traducción dedicados (Tencent Hy-MT, Apache-2.0).

Equivalente exacto de `apps/mobile/src/engine/translate/plain.ts`. El traductor contextual pide un JSON con muchos campos por texto
(≈ 1 100 tokens de SALIDA por página de 3–4 globos frente a ≈ 100 pidiendo solo la traducción: ver docs/ARQUITECTURA-TRADUCCION.md).
Aquí se envía el texto de los globos de la página en UNA llamada y se recupera solo la traducción.

No se sacrifica fidelidad: se mantiene el glosario obligatorio de la obra y el historial de la página anterior SÍ se envía. Hy-MT publica
plantillas EXACTAS para cada caso (terminología, información de fondo, estilo y delimitadores) y aquí se usan tal cual (fichas de
tencent/Hy-MT2-1.8B y tencent/Hy-MT3-1.8B en Hugging Face, leídas el 2026-12-14): hasta hoy el historial se calculaba y se tiraba porque
se creía que la plantilla de Hy-MT no tenía dónde ponerlo; sí lo tiene, la de «Background Information». Tampoco se omite nada (lo que falte
se vuelve a pedir uno a uno y, si sigue sin traducción, queda marcado, nunca vacío) y una negativa del modelo no se guarda como
traducción. A cambio no aprende personajes/términos nuevos ni rellena hablante/emoción, y no usa la imagen.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Sequence

from ..core.errors import CancelledError, LLMUnavailableError
from ..core.settings import TranslationSettings
from ..projects.schema import Character, Page, Project, Region
from . import quality
from .emphasis import apply_emphasis
from .contextual import _REFUSAL, REVIEW_FLAGS, PageTranslation, _clean, effective_glossary
from .llm import ChatMessage, LLMClient

log = logging.getLogger(__name__)

ES_NAMES = {"ja": "japonés", "ko": "coreano", "zh": "chino", "en": "inglés", "es": "español", "fr": "francés",
            "de": "alemán", "it": "italiano", "pt": "portugués", "ru": "ruso"}
_CJK = re.compile(r"[぀-ヿ㐀-鿿가-힯]")
_ONLY_SYMBOLS = re.compile(r"^[\W_\s…]*$", re.U)

GENERIC_SYSTEM = (
    "Eres un traductor profesional de manga, manhwa y cómics al español. Traduce de forma FIEL y COMPLETA: sin omitir, sin añadir, "
    "sin resumir, sin explicar y sin suavizar. Conserva el tono, los insultos, la vulgaridad, el contenido sexual y la violencia tal "
    "cual aparecen en el original; no los censures ni los edulcores. Mantén los nombres propios y respeta el glosario si se da. "
    "Devuelve únicamente la traducción.")


def mt_family(text: str) -> str:
    """Familia de modelo a partir de su identificador, repositorio o archivo: «hymt» o «generic»."""
    if re.search(r"hy[-_ ]?mt", text, re.I):
        return "hymt"
    return "generic"


def is_dedicated_mt(text: str) -> bool:
    return mt_family(text) != "generic"


# -- Plantillas oficiales de Hy-MT (Tencent, Apache-2.0) ---------------------------------------------
# Las publica el autor en las fichas de Hugging Face de tencent/Hy-MT2-1.8B y tencent/Hy-MT3-1.8B (leídas el 2026-12-14) y el modelo se
# entrenó con ese formato concreto: se copian TAL CUAL. Ninguna lleva system_prompt (estos modelos no lo usan) ni nombra el idioma de
# origen: lo detectan ellos solos. Hy-MT3 (arXiv 2611.27673) está preparado además para tolerar errores de OCR al traducir imágenes.
HYMT_TARGET_LANG = {"es-419": "Latin American Spanish", "es-ES": "Peninsular Spanish"}
HYMT_STYLE = {"natural": "natural and idiomatic Spanish",
              "fiel": "faithful to the source, preserving structure and nuance",
              "coloquial": "colloquial and natural spoken Spanish",
              "formal": "formal register",
              "adaptacion": "narrative adaptation prioritising effect over literalness"}
HYMT_GENDER = {"m": "male", "f": "female", "n": "neutral"}
HYMT_DELIMITERS = ("You must retain the exact same number of delimiters in the translation. Strictly do not omit, escape, or translate "
                   "these symbols, and pay close attention to their placement.")

# Notas legibles de las marcas que añade el control de calidad del camino plano (en el contextual las escribe el modelo en «issue»).
FLAT_NOTES = {"variant": "Usa «vosotros» o sus formas (-áis, -éis, os, vuestro): con variante latinoamericana se usa «ustedes».",
              "invented": "La traducción añade contenido que no está en el original: revísala.",
              "garbled": "La traducción no es texto legible (solo signos repetidos): revísala.",
              "incomplete": "La traducción quedó cortada a media frase: revísala."}
# Marcas del control de calidad que dejan el texto en revisión («variant» ya está en REVIEW_FLAGS; el modelo no emite estas).
FLAT_REVIEW = {"invented", "garbled", "incomplete"}


@dataclass
class Pair:
    source: str
    target: str


@dataclass
class PlainRequest:
    messages: list[ChatMessage]
    extra: dict
    max_tokens: int


def _numbered(texts: list[str]) -> str:
    return "\n".join(f"[{i + 1}] {t}" for i, t in enumerate(texts))


# Marca de numeración que algún modelo añade al responder un texto suelto («[1] Hola», «[1]. Hola», «[1]: Hola»).
_LEADING_NUMBER = re.compile(r"^\s*\[1\][\s.:]*")
# El razonamiento que algunos modelos vierten antes de traducir se descarta (igual que en el traductor contextual).
_THINK = re.compile(r"<" + "think>" + ".*?" + "</" + "think>", re.S)


def _max_tokens(texts: list[str]) -> int:
    """Tope de salida: una página son unas decenas de líneas cortas, así que 1024 llega de sobra (y evita respuestas en bucle)."""
    return min(1024, 96 + sum(max(24, len(t) * 3) for t in texts))


def _hymt_target(variant: str) -> str:
    """Idioma destino de la plantilla oficial, con variante (sin variante conocida: «Spanish»)."""
    return HYMT_TARGET_LANG.get(variant or "", "Spanish")


def prioritize_characters(characters: Sequence[Character], texts: list[str]) -> list[Character]:
    """Primero los personajes nombrados en la página: el fondo solo admite unas pocas fichas y una serie puede tener muchos."""
    page = "\n".join(texts).lower()
    return sorted(characters, key=lambda c: not (c.source.strip() and c.source.strip().lower() in page))


def _hymt_background(history: list[Pair], characters: Sequence[Character]) -> str:
    """Fondo de la plantilla «Background Information»: los últimos diálogos ya traducidos y una línea por personaje con ficha (género
    conocido o forma de hablar definida). Solo se incluye lo que exista: nunca se inventa nada."""
    lines = [f"{h.source} → {h.target}" for h in history[:4] if h.source.strip() and h.target.strip()]
    with_file = [c for c in characters if (getattr(c, "speech", "") or "").strip()
                 or getattr(c, "gender", "?") in ("m", "f", "n")]
    for c in with_file[:6]:
        line = f"{c.source} → {(getattr(c, 'target', '') or c.source).strip()}"
        if getattr(c, "gender", "?") in ("m", "f", "n"):
            line += f", {HYMT_GENDER[c.gender]}"
        if (getattr(c, "speech", "") or "").strip():
            line += f", speech: {c.speech.strip()}"
        lines.append(line)
    return "\n".join(lines)


def _hymt_prompt(*, texts: list[str], glossary: list[Pair], history: list[Pair], characters: Sequence[Character],
                 batch: bool, variant: str, profile: str) -> str:
    """Mensaje único de usuario con las plantillas oficiales de Hy-MT compuestas: terminología (glosario), información de fondo
    (historial de la página anterior y personajes), estilo (perfil de traducción) y delimitadores (lote numerado)."""
    target = _hymt_target(variant)
    source = _numbered(texts) if batch else texts[0]
    head = ""
    if glossary:
        head = "Reference the following translations:\n" + "\n".join(f"{g.source} translates to {g.target}" for g in glossary) + "\n\n"
    background = _hymt_background(history, characters)
    style = HYMT_STYLE.get(profile or "")
    if background:
        # El estilo se añade con su frase oficial: si el fondo lo sustituye, casi todas las páginas pierden «natural and idiomatic».
        note = f" Note that the translation style must strictly conform to [{style}]." if style else ""
        body = (f"*[Background Information]*\n{background}\n\nPlease translate the following text into {target}, "
                f"taking the provided background information into consideration.{note}\n\n[Source Text]\n{source}")
    elif style:
        body = (f"Please translate the following text into {target}. Note that the translation style must strictly "
                f"conform to [{style}]:\n\n{source}")
    elif glossary:
        body = (f"Translate the following text into {target}. Note that you must ONLY output the translated result "
                f"without any additional explanation:\n\n{source}")
    else:
        body = (f"Translate the following text into {target}. Note that you should only output the translated result "
                f"without any additional explanation:\n\n{source}")
    if batch:
        # La instrucción de delimitadores oficial, con los marcadores [n] concretos de los lotes por página.
        body += ("\n\n" + HYMT_DELIMITERS + " Keep exactly one line per [n] marker: do not merge, skip or add lines. "
                 "Do not soften or censor any word.")
    return head + body


def build_plain_request(family: str, *, lang: str, texts: list[str], glossary: list[Pair], history: list[Pair], batch: bool,
                        variant: str = "es-419", profile: str = "", characters: Sequence[Character] = ()) -> PlainRequest:
    """Petición con el formato nativo de cada familia."""
    max_tokens = _max_tokens(texts)
    if family == "hymt":
        user = _hymt_prompt(texts=texts, glossary=glossary, history=history, characters=characters, batch=batch,
                            variant=variant, profile=profile)
        return PlainRequest([ChatMessage("user", user)], {}, max_tokens)
    system = GENERIC_SYSTEM + (" Usa español de España." if variant == "es-ES" else " Usa español latino neutro.")
    if glossary:
        system += "\nGlosario obligatorio (usa exactamente estas traducciones):\n" + "\n".join(f"{g.source} => {g.target}" for g in glossary)
    origin = ES_NAMES.get(lang, lang)
    dest = "español de España" if variant == "es-ES" else "español latino neutro"
    user = (f"Traduce del {origin} al {dest}. Mantén la numeración [n], una línea por texto, sin unir, omitir ni añadir líneas:\n\n"
           f"{_numbered(texts)}" if batch else f"Traduce del {origin} al {dest}:\n\n{texts[0]}")
    return PlainRequest([ChatMessage("system", system), ChatMessage("user", user)],
                        {"chat_template_kwargs": {"enable_thinking": False}}, max_tokens)


def parse_plain(family: str, content: str, n: int, batch: bool) -> list[str]:
    """Reparte la respuesta en `n` traducciones alineadas; lo que no se pueda asignar queda vacío (nunca se inventa)."""
    text = _THINK.sub("", content or "").strip()
    if not batch or n == 1:
        # Un solo texto: puede venir con el número de línea que se pidió («[1] Hola», «[1]. Hola», «[1]: Hola»); se quita.
        return [_LEADING_NUMBER.sub("", text) if n == 1 else text]
    got: dict[int, str] = {}
    for line in text.split("\n"):
        m = re.match(r"^\s*\[?(\d+)[\]\.\):]\s*(.*)$", line)
        if m:
            got[int(m.group(1))] = m.group(2).strip()
    return [got.get(k + 1, "") for k in range(n)]


class PlainTranslator:
    uses_image = False

    def __init__(self, client: LLMClient, model: str, family: str, settings: TranslationSettings):
        self.client = client
        self.model = model
        self.family = family
        self.s = settings
        self.stats = {"llm_calls": 0}

    def _ask(self, *, lang: str, texts: list[str], glossary: list[Pair], history: list[Pair], batch: bool, variant: str,
             profile: str, characters: Sequence[Character], cancel: threading.Event | None) -> list[str]:
        req = build_plain_request(self.family, lang=lang, texts=texts, glossary=glossary, history=history, batch=batch,
                                  variant=variant, profile=profile, characters=characters)
        if cancel and cancel.is_set():
            raise CancelledError()
        self.stats["llm_calls"] += 1
        # temperature 0.0 a propósito: el autor de Hy-MT recomienda 0.7 para texto general, pero en un capítulo entero hace falta que
        # el mismo nombre y el mismo término del glosario salgan IGUALES en todos los globos (y que un reintento reprodujera la
        # respuesta). 0.7 introduciría variabilidad y rompería esa coherencia.
        content = self.client.chat_plain(req.messages, model=self.model, temperature=0.0, max_tokens=req.max_tokens, extra=req.extra,
                                         cancel=cancel)
        return parse_plain(self.family, content, len(texts), batch)

    def translate_page(self, project: Project, page: Page, *, prev_page: Page | None, next_page: Page | None,
                       story: list[str], image_jpeg: bytes | None, cancel: threading.Event | None = None) -> PageTranslation:
        # Lo que la persona aprobó o editó a mano nunca se vuelve a traducir (mismo criterio que el traductor contextual).
        targets = [r for r in page.regions if r.source_text.strip() and r.status not in ("approved", "edited")]
        if not targets:
            return PageTranslation(updated=[], summary=page.summary)
        lang = project.lang
        texts = [r.source_text for r in targets]
        glossary = self._relevant_glossary(project, texts, prev_page)
        history = self._history(prev_page)
        common = {"lang": lang, "glossary": glossary, "history": history, "variant": project.target_variant,
                  "profile": getattr(project, "translation_profile", "") or "", "characters": prioritize_characters(project.characters, texts),
                  "cancel": cancel}
        try:
            outs = self._ask(texts=texts, batch=len(texts) > 1, **common)
        except CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 — un fallo del lote no debe perder la página: se reintenta texto a texto
            log.warning("Fallo al traducir la página %d por lotes; se reintenta texto a texto: %s", page.index + 1, exc)
            outs = [""] * len(texts)
        retried: set[int] = set()
        for k, text in enumerate(texts):
            if outs[k].strip() and not (_REFUSAL.search(outs[k]) and not _REFUSAL.search(text)):
                continue
            try:
                outs[k] = self._ask(texts=[text], batch=False, **common)[0]
            except CancelledError:
                raise
            except Exception:  # noqa: BLE001
                outs[k] = ""
            retried.add(k)
        updated = [self._to_region(r, outs[k], k in retried, project.target_variant) for k, r in enumerate(targets)]

        def ask(items: list[tuple[Region, list[str]]]) -> list[list[str]]:
            # Estos modelos solo traducen: se traduce lo destacado y se busca en la traducción del texto completo.
            flat = [p for _r, phrases in items for p in phrases]
            answers = iter(self._ask(texts=flat, batch=len(flat) > 1, **common))
            return [[next(answers, "") for _ in phrases] for _r, phrases in items]

        terms = [(g.source, g.target) for g in effective_glossary(project, self.s.dictionary)]
        apply_emphasis(updated, terms + [(c.source, c.target) for c in project.characters], ask)
        return PageTranslation(updated=updated, summary="")

    def _to_region(self, r: Region, out: str, retried: bool, variant: str) -> Region:
        region = r.model_copy(deep=True)
        text = _clean(out)
        if not text:
            region.flags = sorted(set(region.flags) | {"untranslated"})
            region.status = "review"
            region.note = region.note or "El modelo no devolvió traducción para este texto."
            return region
        if _REFUSAL.search(text) and not _REFUSAL.search(r.source_text):
            region.translation = ""
            region.flags = sorted(set(region.flags) | {"refused"})
            region.status = "review"
            region.note = ("El modelo se negó a traducir este texto en lugar de traducirlo. Prueba con otro modelo "
                           "en Modelos o escribe la traducción a mano.")
            return region
        flags: set[str] = set()
        confidence = 0.75 if retried else 0.8
        notes: list[str] = []
        if _CJK.search(text) and not _ONLY_SYMBOLS.match(r.source_text):
            flags.add("ambiguous")
            confidence = 0.5
            notes.append("La traducción contiene caracteres del idioma original: revísala.")
        if r.max_chars and len(text) > r.max_chars * 1.35:
            flags.add("too_long")
        # Los mismos controles que el traductor contextual, con los mismos helpers y umbrales (`translate/quality.py`). En texto plano
        # no hay eco del original ni metadatos, así que solo saltan inventada / ilegible / cortada / «vosotros».
        issues = quality.check(r.source_text, text, "", variant, [])
        flags |= set(issues)
        notes.extend(FLAT_NOTES[i] for i in issues if i in FLAT_NOTES)
        if notes:
            region.review_note = " ".join(notes)
        region.translation = quality.match_case(r.source_text, text)  # los rótulos en MAYÚSCULAS del cómic se mantienen
        region.speaker = ""
        region.emotion = ""
        region.note = ""
        region.confidence = confidence
        region.flags = sorted(flags)
        region.status = "review" if (confidence < self.s.review_threshold or flags & REVIEW_FLAGS
                                     or "too_long" in flags or flags & FLAT_REVIEW) else "translated"
        return region

    def _relevant_glossary(self, project: Project, texts: list[str], prev_page: Page | None) -> list[Pair]:
        haystack = " ".join([*texts, *(r.source_text for r in (prev_page.regions if prev_page else []))])
        out: list[Pair] = []
        seen: set[str] = set()

        def add(source: str, target: str) -> None:
            s, t = source.strip(), target.strip()
            if s and t and s not in seen and s in haystack:
                seen.add(s)
                out.append(Pair(s, t))

        for g in effective_glossary(project, self.s.dictionary):
            add(g.source, g.target)
        for c in project.characters:
            if c.target:
                add(c.source, c.target)
        return out[:40]

    @staticmethod
    def _history(prev_page: Page | None) -> list[Pair]:
        if not prev_page:
            return []
        ok = [r for r in prev_page.regions if r.source_text.strip() and r.translation.strip()
              and not ({"refused", "untranslated"} & set(r.flags))]
        return [Pair(r.source_text, r.translation) for r in ok[-4:]]


def make_translator(client: LLMClient, model: str, settings: TranslationSettings, library=None):
    """Traductor adecuado al modelo: de texto plano para los dedicados; el contextual (JSON) para el resto."""
    from .contextual import ContextualTranslator

    info = None
    if library is not None:
        try:
            info = next((m for m in library.installed() if m.id == model), None)
        except Exception:  # noqa: BLE001
            info = None
    identity = " ".join([model, getattr(info, "repo", "") or "", *(getattr(info, "files", None) or [])])
    from ..llm.hf import BLOCKED_MODEL_MESSAGE, is_blocked_model
    if is_blocked_model(identity):
        raise LLMUnavailableError(BLOCKED_MODEL_MESSAGE)
    family = mt_family(identity)
    if family != "generic":
        return PlainTranslator(client, model, family, settings)
    return ContextualTranslator(client, model, settings)