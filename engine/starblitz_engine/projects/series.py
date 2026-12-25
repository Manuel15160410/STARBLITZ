"""Fusión de la memoria (personajes y glosario) que comparten los capítulos de una serie. Igual que `apps/shared/src/series.ts`.

Cada capítulo trabaja con una copia. Al guardar solo se llevan a la serie los cambios hechos desde que se abrió: así, guardar una copia
antigua no deshace lo que mientras tanto se cambió desde otro capítulo.
"""

from __future__ import annotations

from typing import TypeVar

from .schema import Character, GlossaryEntry

Entry = TypeVar("Entry", Character, GlossaryEntry)


def _by_key(items: list[Entry]) -> dict[str, Entry]:
    out: dict[str, Entry] = {}
    for e in items:
        key = e.source.strip().lower()
        if key:
            out.setdefault(key, e)
    return out


def apply_edits(latest: list[Entry], base: list[Entry], edited: list[Entry]) -> list[Entry]:
    """`latest` con los cambios que van de `base` a `edited`: altas, bajas y modificaciones."""
    now, before, mine = _by_key(latest), _by_key(base), _by_key(edited)
    out = []
    for key, e in mine.items():
        if key not in before or e != before[key]:
            out.append(e)            # añadido o cambiado aquí
        elif key in now:
            out.append(now[key])     # sin cambios aquí: vale lo que haya en la serie (si otro lo borró, no vuelve)
    return out + [e for key, e in now.items() if key not in mine and key not in before]


def join_memory(series: list[Entry], own: list[Entry]) -> list[Entry]:
    """Al entrar en una serie: manda la serie, salvo lo que la persona fijó en el capítulo y en la serie no estaba fijado."""
    theirs, mine = _by_key(series), _by_key(own)
    out = [mine[k] if k in mine and mine[k].locked and not e.locked else e for k, e in theirs.items()]
    return out + [e for k, e in mine.items() if k not in theirs]
