"""Qué palabras de la traducción van en negrita, a partir de las destacadas en el original. Igual que `emphasis.ts` en Android.

Primero se resuelve sin modelo (nombres que no cambian, glosario y personajes). El resto se pregunta al modelo en UNA petición por
página, y solo se acepta lo que de verdad está en la traducción. Es un adorno: si algo falla, el texto se rotula sin destacar.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable

from ..core.errors import CancelledError
from ..projects.schema import Region

log = logging.getLogger(__name__)

MAX_SHARE = 0.6  # si se destacara más, el énfasis se pierde
MAX_ASK = 40
# Palabras que solo se destacan si lo destacado son únicamente ellas («ÉL lo hizo»).
_FILLER = set("a al con de del el en es la las lo los mi mis no o para por que se si su sus tu tus un una unas unos y".split())

Ask = Callable[[list[tuple[Region, list[str]]]], list[list[str]]]


def word_key(word: str) -> str:
    """Palabra sin signos alrededor y en minúsculas: así se guarda en `Region.emphasis`."""
    return re.sub(r"^[\W_]+|[\W_]+$", "", word).lower()


def _same(a: str, b: str) -> bool:
    """Iguales, o la misma raíz con otra terminación («increíble» / «increíbles»)."""
    if a == b:
        return True
    n = min(len(a), len(b))
    return n >= 4 and a[:max(4, n - 2)] == b[:max(4, n - 2)] and abs(len(a) - len(b)) <= 3


def locate(phrase: str, words: list[str], exact: bool = False) -> list[str]:
    """Palabras de la traducción (`words`, ya normalizadas) que corresponden a `phrase`."""
    keys = [k for k in map(word_key, phrase.split()) if k]
    wanted = [k for k in keys if k not in _FILLER] or keys
    if exact:
        return wanted if wanted and all(k in words for k in wanted) else []
    return [w for w in words if any(_same(w, k) for k in wanted)]


def apply_emphasis(regions: list[Region], known: list[tuple[str, str]], ask: Ask) -> None:
    """Rellena `emphasis` en las regiones recién traducidas."""
    targets = {word_key(s): t for s, t in reversed(known) if s.strip() and t.strip()}
    found: dict[str, list[str]] = {}
    pending: list[tuple[Region, list[str]]] = []
    for r in regions:
        words = [k for k in map(word_key, r.translation.split()) if k]
        if not r.emphasis_source or not words:
            r.emphasis = [w for w in r.emphasis if w in words]  # sin negrita en el original: se respeta lo que puso la persona
            continue
        found[r.id], missing = [], []
        for phrase in r.emphasis_source:
            target = targets.get(word_key(phrase))
            hit = locate(target, words) if target else locate(phrase, words, exact=True)
            if hit:
                found[r.id] += hit
            else:
                missing.append(phrase)
        if missing:
            pending.append((r, missing))
    pending = pending[:MAX_ASK]
    if pending:
        try:
            answers = ask(pending)
        except CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("No se pudo trasladar la negrita del original: %s", type(exc).__name__)
            answers = []
        for (r, _missing), phrases in zip(pending, answers):
            words = [k for k in map(word_key, r.translation.split()) if k]
            for phrase in phrases:
                found[r.id] += locate(phrase, words)
    for r in regions:
        if r.id in found:
            words = [k for k in map(word_key, r.translation.split()) if k]
            chosen = [w for w in dict.fromkeys(words) if w in found[r.id]]
            share = sum(len(w) for w in words if w in chosen) / max(1, sum(map(len, words)))
            r.emphasis = chosen if share <= MAX_SHARE else []
