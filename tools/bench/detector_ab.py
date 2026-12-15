#!/usr/bin/env python3
"""Tiempo de deteccion A/B INTERCALADO y calidad relativa entre N detectores.

Para cada pagina se ejecutan todos los detectores uno tras otro (y en orden alterno), varias veces,
para que los cambios de velocidad del equipo (temperatura, energia) afecten por igual a todos.
Ademas de tiempos (minimo y mediana por pagina, como antes), compara cada detector contra una
referencia (--reference, por defecto el primero de --detectors) con metricas tipo manga_det_compare.py:
emparejamiento voraz de cajas por IoU >= 0,5 y IoU de mascara.

Uso:
  PYTHONPATH=engine python tools/bench/detector_ab.py <carpeta_paginas> <salida.json> \
      [--detectors default,manga-det,rtdetr] [--reps 3] [--reference default] \
      [--model default=/ruta/comictextdetector.onnx ...]

Los pesos se buscan en ~/models/<archivo> salvo que se pase --model (nombre=ruta). CPU forzada.
"""
from __future__ import annotations

import argparse
import json
import statistics as st
import sys
import time
from pathlib import Path

import cv2
import numpy as np

from starblitz_engine.vision.detector import TextDetector
from starblitz_engine.vision.manga_det import MangaLineDetector
from starblitz_engine.vision.rtdetr import RtdetrTextDetector

# nombre -> (id de registro, archivo por defecto, clase)
DETECTORS = {
    "default": ("text-detector", "comictextdetector.onnx", TextDetector),
    "manga-det": ("text-detector-manga", "manga_det.onnx", MangaLineDetector),
    "rtdetr": ("text-detector-rtdetr", "detector-v4-s_int8.onnx", RtdetrTextDetector),
}


def box_iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def match_boxes(mine, ref, thr: float = 0.5) -> int:
    """Emparejamiento voraz por IoU (cada caja de referencia se usa una vez)."""
    used: set[int] = set()
    n = 0
    for a in mine:
        best, bi = 0.0, -1
        for j, b in enumerate(ref):
            if j in used:
                continue
            v = box_iou(a, b)
            if v > best:
                best, bi = v, j
        if best >= thr:
            used.add(bi)
            n += 1
    return n


def mask_iou(a: np.ndarray, b: np.ndarray) -> float:
    if a.shape != b.shape:
        b = cv2.resize(b, (a.shape[1], a.shape[0]), interpolation=cv2.INTER_NEAREST)
    inter = int(((a > 0) & (b > 0)).sum())
    union = int(((a > 0) | (b > 0)).sum())
    return inter / union if union else 1.0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("pages", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--detectors", default="default,manga-det", help="lista separada por comas: " + ", ".join(DETECTORS))
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--model", action="append", default=[], metavar="nombre=ruta",
                    help="ruta del .onnx para un detector (por defecto ~/models/<archivo>)")
    ap.add_argument("--reference", default=None, help="detector de referencia para la calidad (defecto: el primero de --detectors)")
    args = ap.parse_args()

    names = [n.strip() for n in args.detectors.split(",") if n.strip()]
    for n in names:
        if n not in DETECTORS:
            raise SystemExit(f"detector desconocido: {n!r} (disponibles: {', '.join(DETECTORS)})")
    reference = args.reference or names[0]
    if reference not in names:
        raise SystemExit(f"--reference {reference!r} no esta en --detectors")
    overrides = dict(p.split("=", 1) for p in args.model)

    dets = {}
    for n in names:
        spec_id, rel, cls = DETECTORS[n]
        path = Path(overrides.get(n, Path.home() / "models" / rel))
        if not path.is_file():
            raise SystemExit(f"No esta el modelo de {n!r} ({spec_id}): {path} (usa --model {n}=/ruta/al.onnx)")
        dets[n] = cls(path, "cpu")

    files = sorted(p for p in args.pages.iterdir() if p.suffix.lower() in (".png", ".jpg", ".jpeg"))
    if not files:
        raise SystemExit(f"no hay paginas (.png/.jpg) en {args.pages}")
    warm = cv2.imread(str(files[0]))
    for d in dets.values():
        d.detect(warm)

    rows = []
    for k, f in enumerate(files):
        img = cv2.imread(str(f))
        t = {n: [] for n in dets}
        outs: dict[str, tuple] = {}
        for r in range(args.reps):
            order = names if (k + r) % 2 == 0 else list(reversed(names))
            for n in order:
                s = time.perf_counter()
                outs[n] = dets[n].detect(img)
                t[n].append(time.perf_counter() - s)
        row = {"pagina": f.name}
        for n in names:
            row[n] = round(min(t[n]), 3)
        ref_blocks, ref_mask = outs[reference]
        ref_boxes = [b.bbox for b in ref_blocks]
        for n in names:
            blocks, mask = outs[n]
            boxes = [b.bbox for b in blocks]
            row[f"{n}_cajas"] = len(blocks)
            row[f"{n}_vs_{reference}_emparejadas"] = match_boxes(boxes, ref_boxes)
            row[f"{n}_iou_mascara"] = round(mask_iou(mask, ref_mask), 4)
        rows.append(row)
        print(json.dumps(row), flush=True)

    res = {n: {"mediana_s": round(st.median(r[n] for r in rows), 3),
               "min_s": round(min(r[n] for r in rows), 3),
               "total_s": round(sum(r[n] for r in rows), 2)} for n in names}
    calidad = {}
    for n in names:
        if n == reference:
            continue
        matched = sum(r[f"{n}_vs_{reference}_emparejadas"] for r in rows)
        own = sum(r[f"{n}_cajas"] for r in rows)
        ref_total = sum(r[f"{reference}_cajas"] for r in rows)
        calidad[n] = {
            "cajas": own,
            "cajas_referencia": ref_total,
            "emparejadas_iou50": matched,
            "precision_aprox": round(matched / own, 4) if own else None,
            "cobertura_referencia": round(matched / ref_total, 4) if ref_total else None,
            "iou_mascara_medio": round(sum(r[f"{n}_iou_mascara"] for r in rows) / len(rows), 4),
        }
    summary = {
        "resumen": res,
        "calidad_vs_" + reference: calidad,
        "metodo": f"minimo de {args.reps} repeticiones por pagina, orden alterno, CPU, ONNX Runtime con desnormalizados a cero",
    }
    args.out.write_text(json.dumps({"resumen": summary, "paginas": rows}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
