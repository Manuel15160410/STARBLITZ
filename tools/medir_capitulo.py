#!/usr/bin/env python3
"""Mide STARBLITZ con un capítulo real en ESTE equipo (etapa 2 del plan: decidir con datos).

Usa el motor de verdad, arrancado como lo hace la aplicación, y responde a tres preguntas:

  detectores   ¿Qué detector encuentra mejor los textos? (el actual, PP-OCRv6 Manga y RT-DETRv2)
  modelos      ¿Merece la pena Hy-MT3 7B frente a 1.8B en esta GPU? (velocidad, VRAM, capas en la GPU y textos dudosos)
  CUDA         ¿Es CUDA más rápido que Vulkan para traducir? (descarga aparte la versión oficial de llama.cpp, con SHA-256 fijado)

Todos los modelos traducen EXACTAMENTE los mismos textos: el capítulo se analiza una vez y se duplica el proyecto.

El capítulo no sale del equipo. Deja en la carpeta de salida:
  revision.html   revisión humana a ciegas (contiene viñetas y textos: no la compartas)
  informe.md      tablas con todos los datos y las traducciones (tampoco la compartas)
  resumen.json    SOLO números y nombres de modelos y hardware: este sí se puede compartir

Lo que NO mide: calidad literaria (para eso está la revisión humana) ni CUDA en la visión (el motor instalado usa DirectML; se
decidirá según cuánto pese la visión en el tiempo total).

Solo biblioteca estándar más Pillow y psutil, que ya incluye el motor.

  python tools/medir_capitulo.py                                  (pregunta el capítulo y el idioma)
  python tools/medir_capitulo.py C:\\mangas\\cap1.zip --idioma ja --paginas 20
  python tools/medir_capitulo.py cap1.zip --idioma ja --rapida      (3 páginas: comprobar que todo funciona)
"""
from __future__ import annotations

import argparse
import base64
import contextlib
import hashlib
import html
import io
import json
import os
import platform
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from probar_real import ApiError, Engine  # noqa: E402

DETECTORS = {"default": "text-detector", "manga-det": "text-detector-manga", "rtdetr": "text-detector-rtdetr"}
DETECTOR_LABELS = {"default": "comic-text-detector (actual)", "manga-det": "PP-OCRv6 Manga", "rtdetr": "RT-DETRv2 S int8"}
MODELS = ["tencent/Hy-MT3-1.8B-GGUF:Hy-MT3-1.8B-Q8_0.gguf", "tencent/Hy-MT3-7B-GGUF:Hy-MT3-7B-Q4_K_M.gguf"]
LANGS = {"ja": "japonés", "ko": "coreano", "zh": "chino simplificado", "zh-hant": "chino tradicional", "en": "inglés"}
IMAGES = (".jpg", ".jpeg", ".png", ".webp")
# Misma versión de llama.cpp que incluye la app (b12017), en su compilación oficial para CUDA 12.4.
CUDA_BASE = "https://github.com/ggml-org/llama.cpp/releases/download/b12017/"
CUDA_FILES = {
    "llama-b12017-bin-win-cuda-12.4-x64.zip": "294eb8f846bdcd21a7b59b8483fac56fc44f14f7d7580107022a911ee76fab48",
    "cudart-llama-bin-win-cuda-12.4-x64.zip": "8c79a9b226de4b3cacfd1f83d24f962d0773be79f1e7b75c6af4ded7e32ae1d6",
}
JOB_TIMEOUT_S = 4 * 3600
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def say(text: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {text}", flush=True)


# ── piezas puras (con pruebas en engine/tests/test_medir_capitulo.py) ───────────────────────────────────────────

def parse_llama_log(text: str) -> dict:
    """Velocidad real según el propio llama-server (ponderada por tokens) y capas que quedaron en la GPU."""
    def total(pattern: str) -> tuple[int, float | None]:
        found = [(float(ms), int(n)) for ms, n in re.findall(pattern + r"\s*=\s*([\d.]+) ms /\s*(\d+)", text, re.M)]
        ms, tokens = sum(f[0] for f in found), sum(f[1] for f in found)
        return tokens, round(tokens / ms * 1000, 1) if ms else None
    layers = re.findall(r"offloaded (\d+/\d+) layers to GPU", text)
    out_tokens, out_speed = total(r"(?<!prompt )\beval time")
    in_tokens, in_speed = total(r"prompt eval time")
    return {"capas_gpu": layers[-1] if layers else None, "tokens_salida": out_tokens, "tokens_s": out_speed,
            "tokens_entrada": in_tokens, "entrada_tokens_s": in_speed}


def parse_onnx_providers(text: str) -> dict[str, str]:
    return dict(re.findall(r"Sesión ONNX (\S+) con (\w+)", text))


def spread(items: list, n: int) -> list:
    """`n` elementos repartidos por toda la lista (no solo los primeros)."""
    if n >= len(items):
        return list(items)
    if n <= 1:
        return items[:n]
    return [items[round(i * (len(items) - 1) / (n - 1))] for i in range(n)]


def natural(name: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", name)]


def load_source(path: Path) -> tuple[str, bytes]:
    if not path.exists():
        raise SystemExit(f"No existe: {path}")
    if path.is_file():
        return "capitulo" + path.suffix.lower(), path.read_bytes()
    files = sorted((p for p in path.iterdir() if p.suffix.lower() in IMAGES), key=lambda p: natural(p.name))
    if not files:
        raise SystemExit(f"La carpeta no contiene imágenes JPG, PNG o WEBP: {path}")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for p in files:
            z.write(p, p.name)
    return "capitulo.zip", buf.getvalue()


def fetch(url: str, dst: Path, sha256: str) -> None:
    """Descarga con SHA-256 fijado: si no coincide, no queda nada en disco."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    part, digest = dst.with_name(dst.name + ".part"), hashlib.sha256()
    try:
        with urllib.request.urlopen(url, timeout=60) as r, open(part, "wb") as fh:
            while chunk := r.read(1 << 20):
                digest.update(chunk)
                fh.write(chunk)
        if digest.hexdigest() != sha256:
            raise RuntimeError(f"El SHA-256 de {dst.name} no coincide: se descarta la descarga.")
        part.replace(dst)
    finally:
        part.unlink(missing_ok=True)


def prepare_data_dir(data_dir: Path) -> None:
    """Vacía los proyectos de mediciones anteriores (los modelos se conservan). Nunca toca una carpeta que no sea de esta herramienta."""
    mark, projects = data_dir / "medicion.txt", data_dir / "projects"
    if projects.exists() and not mark.exists():
        raise SystemExit(f"La carpeta {data_dir} no es de una medición y contiene proyectos: elige otra con --data-dir.")
    data_dir.mkdir(parents=True, exist_ok=True)
    mark.write_text("Datos de tools/medir_capitulo.py. Se puede borrar.\n", encoding="utf-8")
    shutil.rmtree(projects, ignore_errors=True)


def shareable(results: dict) -> dict:
    """Solo números y nombres de modelos y hardware. Ni textos, ni imágenes, ni nombres de archivo, ni rutas."""
    return {
        "version": 1, "equipo": results.get("equipo", {}),
        "capitulo": {k: v for k, v in results.get("capitulo", {}).items() if k in ("paginas", "idioma", "textos")},
        "detectores": [{k: v for k, v in d.items() if k != "cajas"} for d in results.get("detectores", [])],
        "traduccion": [{k: v for k, v in t.items() if k != "lineas"} for t in results.get("traduccion", [])],
        "avisos": len(results.get("avisos", [])),
    }


REVIEW_JS = """
const D = JSON.parse(document.getElementById('datos').textContent), KEY = 'starblitz-revision-' + D.id;
let R = {}; try { R = JSON.parse(localStorage.getItem(KEY)) || {}; } catch {}
const el = (t, p = {}, ...k) => { const e = Object.assign(document.createElement(t), p); e.append(...k); return e; };
const save = () => { try { localStorage.setItem(KEY, JSON.stringify(R)); } catch {} count(); };
function choice(key, label, opts) {
  const f = el('fieldset', {}, el('legend', { textContent: label }));
  for (const [v, t] of opts) {
    const i = el('input', { type: 'radio', name: key, value: v, checked: R[key] === v });
    i.onchange = () => { R[key] = v; save(); };
    f.append(el('label', {}, i, ' ' + t));
  }
  return f;
}
function number(key, label) {
  const i = el('input', { type: 'number', min: 0, value: R[key] ?? '' });
  i.oninput = () => { if (i.value === '') delete R[key]; else R[key] = +i.value; save(); };
  return el('label', { className: 'num' }, label + ' ', i);
}
const Q = [['bien', 'Bien'], ['aceptable', 'Aceptable'], ['mal', 'Mal'], ['nose', 'No lo sé']];
const T = document.getElementById('textos'), P = document.getElementById('detectores'), F = document.getElementById('fondos');
D.textos.forEach((t, n) => {
  const c = el('article', {}, el('h3', { textContent: `Texto ${n + 1} · página ${t.pagina}` }), el('img', { src: t.recorte, alt: 'Viñeta original' }),
    el('p', { className: 'src', textContent: t.ocr || '(sin lectura)' }), choice(`t${n}.ocr`, '¿El texto leído es correcto?', [['si', 'Sí'], ['no', 'No'], ['nose', 'No lo sé']]));
  t.opciones.forEach((o, k) => c.append(el('div', { className: 'op' }, el('p', { className: 'es', textContent: `${'ABCD'[k]}: ${o.texto || '(sin traducir)'}` }), choice(`t${n}.${k}`, `Traducción ${'ABCD'[k]}`, Q))));
  if (t.opciones.length > 1) c.append(choice(`t${n}.pref`, '¿Cuál prefieres?', [...t.opciones.map((_, k) => [String(k), 'ABCD'[k]]), ['igual', 'Igual']]));
  T.append(c);
});
D.detectores.forEach((d, n) => {
  const c = el('article', {}, el('h3', { textContent: `Página ${d.pagina}` }));
  d.opciones.forEach((o, k) => c.append(el('div', { className: 'op' }, el('p', { textContent: `Detector ${k + 1}` }), el('img', { src: o.imagen, alt: 'Cajas detectadas' }), number(`d${n}.${k}.faltan`, 'Textos sin caja:'), number(`d${n}.${k}.sobran`, 'Cajas sin texto:'))));
  P.append(c);
});
D.fondos.forEach((f, n) => F.append(el('article', {}, el('h3', { textContent: `Página ${f.pagina}` }), el('img', { src: f.imagen, alt: 'Original y fondo reconstruido' }), choice(`f${n}`, '¿Cómo quedó el fondo?', Q))));
function result() {
  const m = {}, det = {}, ocr = {}, fondo = {}, add = (o, k) => { o[k] = (o[k] || 0) + 1; };
  D.textos.forEach((t, n) => {
    if (R[`t${n}.ocr`]) add(ocr, R[`t${n}.ocr`]);
    t.opciones.forEach((o, k) => { const x = m[o.id] ||= { bien: 0, aceptable: 0, mal: 0, nose: 0, preferida: 0 }; const v = R[`t${n}.${k}`]; if (v) x[v]++; if (R[`t${n}.pref`] === String(k)) x.preferida++; });
  });
  D.detectores.forEach((d, n) => d.opciones.forEach((o, k) => { const x = det[o.id] ||= { paginas: 0, faltan: 0, sobran: 0 }; const a = R[`d${n}.${k}.faltan`], b = R[`d${n}.${k}.sobran`]; if (a !== undefined || b !== undefined) { x.paginas++; x.faltan += a || 0; x.sobran += b || 0; } }));
  D.fondos.forEach((_, n) => { if (R[`f${n}`]) add(fondo, R[`f${n}`]); });
  return { version: 1, modelos: m, detectores: det, ocr, fondos: fondo };
}
function count() { document.getElementById('n').textContent = `${Object.keys(R).length} respuestas guardadas en este navegador`; }
document.getElementById('fin').onclick = () => {
  const text = JSON.stringify(result(), null, 1);
  document.getElementById('res').textContent = text;
  el('a', { href: URL.createObjectURL(new Blob([text], { type: 'application/json' })), download: 'revision.json' }).click();
};
count();
"""

REVIEW_CSS = """
body{font:16px/1.5 system-ui,sans-serif;max-width:1000px;margin:0 auto;padding:24px;background:#f5f6fa;color:#161a2b}
article{background:#fff;border:1px solid #d6d9e6;border-radius:10px;padding:16px;margin:16px 0}img{max-width:100%;border:1px solid #d6d9e6}
fieldset{border:0;padding:0;margin:8px 0}legend{font-weight:600}fieldset label{display:inline-block;margin-right:16px;padding:4px 0}
.src{font-size:18px}.es{font-size:18px;font-weight:600}.op{border-top:1px solid #e4e6ef;margin-top:12px;padding-top:8px}.num{display:inline-block;margin-right:20px}
.num input{width:70px;font:inherit}footer{position:sticky;bottom:0;background:#161a2b;color:#fff;padding:12px 16px;border-radius:10px}
button{font:inherit;padding:8px 16px;margin-right:12px}pre{white-space:pre-wrap}
"""


def review_html(texts: list[dict], detectors: list[dict], backgrounds: list[dict], seed: int) -> str:
    """Página de revisión autónoma. Las opciones van barajadas y sin nombre: la correspondencia solo aparece al terminar."""
    rng = random.Random(seed)

    def shuffled(options: list[dict]) -> list[dict]:
        options = list(options)
        rng.shuffle(options)
        return options
    data = {
        "id": str(seed),
        "textos": [{"pagina": t["pagina"], "recorte": t["recorte"], "ocr": t["ocr"],
                    "opciones": shuffled([{"id": m, "texto": s} for m, s in t["textos"].items()])} for t in texts],
        "detectores": [{"pagina": d["pagina"], "opciones": shuffled([{"id": k, "imagen": v} for k, v in d["imagenes"].items()])} for d in detectors],
        "fondos": backgrounds,
    }
    # «<» escapado: un texto del cómic no puede cerrar la etiqueta ni inyectar HTML (el resto se pinta con textContent).
    payload = json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")
    return f"""<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Revisión a ciegas</title>
<style>{REVIEW_CSS}</style><h1>Revisión a ciegas</h1>
<p>Las opciones están mezcladas a propósito: no sabrás qué modelo o detector es cada una hasta terminar. Puedes dejar preguntas sin responder.
Si no lees el idioma original, usa «No lo sé» en la lectura y valora si el español suena natural y encaja con la viñeta.</p>
<h2>1. Traducciones</h2><div id="textos"></div><h2>2. Detección de textos</h2><p>Cuenta los textos que se quedaron sin caja y las cajas que no rodean ningún texto.</p>
<div id="detectores"></div><h2>3. Fondo reconstruido</h2><p>Izquierda, original; derecha, sin el texto. Un texto que sigue ahí es porque no tuvo traducción válida.</p><div id="fondos"></div>
<footer><button id="fin">Terminar y guardar revision.json</button><span id="n"></span></footer><pre id="res"></pre>
<script id="datos" type="application/json">{payload}</script><script>{REVIEW_JS}</script></html>"""


# ── medición ───────────────────────────────────────────────────────────────────────────────────────────────

def nvidia(query: str) -> list[str]:
    exe = shutil.which("nvidia-smi") or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "nvidia-smi.exe")
    try:
        r = subprocess.run([exe, f"--query-gpu={query}", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=8,
                           creationflags=NO_WINDOW)
        return [x.strip() for x in r.stdout.strip().splitlines()[0].split(",")] if r.returncode == 0 and r.stdout.strip() else []
    except (OSError, subprocess.SubprocessError):
        return []


class Peak(threading.Thread):
    """Máximos durante una tarea: VRAM de toda la tarjeta y RAM del motor más sus procesos hijos."""

    def __init__(self, pid: int):
        super().__init__(daemon=True)
        import psutil

        self.psutil, self.proc, self.done = psutil, psutil.Process(pid), threading.Event()
        self.vram: float | None = None
        self.ram = 0.0

    def run(self) -> None:
        while True:
            used = nvidia("memory.used")
            if used and used[0].replace(".", "").isdigit():
                self.vram = max(self.vram or 0.0, float(used[0]))
            try:
                total = sum(p.memory_info().rss for p in (self.proc, *self.proc.children(recursive=True)))
                self.ram = max(self.ram, total / 2**20)
            except self.psutil.Error:
                pass
            if self.done.wait(1.0):
                return

    def __enter__(self) -> "Peak":
        self.start()
        return self

    def __exit__(self, *_exc) -> None:
        self.done.set()
        self.join(12)

    def result(self) -> dict:
        return {"vram_max_mb": self.vram and round(self.vram), "ram_max_mb": round(self.ram)}


def run_job(eng: Engine, label: str, path: str, body: dict | None = None) -> dict:
    """Lanza una tarea y la espera, con el progreso en pantalla. Devuelve la tarea con `segundos` (medidos por el motor)."""
    last = [0.0]

    def tick(j: dict) -> None:
        if time.time() - last[0] > 20 and j["status"] == "running":
            last[0] = time.time()
            eta = f", faltan ~{j['eta_s'] // 60 + 1} min" if j.get("eta_s") else ""
            say(f"  {label}: {j['progress']:.0%}{eta}")
    job = eng.wait_job(eng.call("POST", path, body), JOB_TIMEOUT_S, tick)
    if job["status"] != "done":
        raise ApiError(f"{label}: {job.get('error') or job['status']}")
    return {**job, "segundos": round(job["finished"] - job["started"], 2)}


def pages_of(eng: Engine, pid: str) -> list[dict]:
    return eng.call("GET", f"/api/projects/{pid}")["pages"]


def clone(eng: Engine, data_dir: Path, pid: str, name: str, lang: str) -> str:
    """Duplica un proyecto en disco: todos los modelos parten de los mismos textos y de una memoria de personajes vacía."""
    new = eng.call("POST", "/api/projects", {"name": name, "source_lang": lang})["id"]
    root = data_dir / "projects"
    shutil.copytree(root / pid / "pages", root / new / "pages", dirs_exist_ok=True)
    with contextlib.closing(sqlite3.connect(data_dir / "starblitz.db", timeout=30)) as db, db:
        project = json.loads(db.execute("SELECT data FROM projects WHERE id = ?", (pid,)).fetchone()[0])
        db.execute("UPDATE projects SET data = ? WHERE id = ?", (json.dumps({**project, "id": new, "name": name}, ensure_ascii=False), new))
        db.execute("INSERT INTO pages (project_id, id, status, updated, data) SELECT ?, id, status, updated, data FROM pages WHERE project_id = ?", (new, pid))
    return new


def data_uri(image, width: int) -> str:
    image = image.convert("RGB")
    if image.width > width:
        image = image.resize((width, max(1, round(image.height * width / image.width))))
    buf = io.BytesIO()
    image.save(buf, "JPEG", quality=80)
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()


def page_image(eng: Engine, pid: str, gid: str, kind: str = "original"):
    from PIL import Image

    return Image.open(io.BytesIO(eng.call("GET", f"/api/projects/{pid}/pages/{gid}/image/{kind}"))).convert("RGB")


def measure_detectors(eng: Engine, data_dir: Path, base: str, lang: str, res: dict, save) -> dict[str, str]:
    """Analiza el capítulo con cada detector. Devuelve detector → proyecto analizado."""
    done: dict[str, str] = {}
    first = pages_of(eng, base)[0]["id"]
    for det in DETECTORS:
        say(f"Detector: {DETECTOR_LABELS[det]}")
        try:
            eng.call("PATCH", "/api/settings", {"processing": {"detector": det}})
            warm = clone(eng, data_dir, base, "calentamiento", lang)  # cargar los modelos no cuenta como tiempo por página
            run_job(eng, "preparación", f"/api/projects/{warm}/process", {"stages": ["analyze"], "page_ids": [first]})
            eng.call("DELETE", f"/api/projects/{warm}")
            pid = clone(eng, data_dir, base, f"detector {det}", lang)
            with Peak(eng.proc.pid) as peak:
                job = run_job(eng, "análisis", f"/api/projects/{pid}/process", {"stages": ["analyze"]})
        except ApiError as e:
            res["avisos"].append(f"Detector {det}: {e}")
            say(f"  AVISO: {e}")
            continue
        pages = pages_of(eng, pid)
        regions = [r for p in pages for r in p["regions"]]
        res["detectores"].append({
            "id": det, "nombre": DETECTOR_LABELS[det], "segundos": job["segundos"], "s_pagina": round(job["segundos"] / len(pages), 2),
            "textos": len(regions), "en_globo": sum(1 for r in regions if r.get("bubble")),
            "sin_lectura": sum(1 for r in regions if "ocr_empty" in r["flags"]),
            "lectura_dudosa": sum(1 for r in regions if "ocr_suspect" in r["flags"]),
            "paginas_error": sum(1 for p in pages if p["status"] == "error"), **peak.result(),
        })
        done[det] = pid
        save()
    eng.call("PATCH", "/api/settings", {"processing": {"detector": "default"}})
    return done


def measure_model(eng: Engine, data_dir: Path, analyzed: str, lang: str, model: str, backend: str, clean: bool, res: dict) -> str:
    """Traduce el capítulo ya analizado con un modelo. Con `clean`, también reconstruye los fondos."""
    say(f"Traducción: {model} · {backend}")
    eng.call("POST", "/api/llm/activate", {"id": model})
    eng.call("POST", "/api/llm/unload")
    t0 = time.time()
    eng.call("POST", "/api/llm/test", {"text": {"ja": "おはよう。", "ko": "안녕.", "en": "Hello."}.get(lang, "你好。"), "source_lang": lang}, timeout=1500)
    load_s = round(time.time() - t0, 1)
    pid = clone(eng, data_dir, analyzed, f"{model} {backend}", lang)
    with Peak(eng.proc.pid) as peak:
        job = run_job(eng, "traducción", f"/api/projects/{pid}/process", {"stages": ["translate"]})
    log = (data_dir / "logs" / "llama-server.log").read_text(encoding="utf-8", errors="replace")
    row = {"id": f"{model} · {backend}", "modelo": model, "motor": backend, "carga_s": load_s, "segundos": job["segundos"],
           **parse_llama_log(log), **peak.result()}
    if clean:
        with Peak(eng.proc.pid) as clean_peak:
            row["fondos_s"] = run_job(eng, "fondos", f"/api/projects/{pid}/process", {"stages": ["clean"]})["segundos"]
        row["fondos_vram_max_mb"] = clean_peak.result()["vram_max_mb"]
    pages = pages_of(eng, pid)
    regions = [r for p in pages for r in p["regions"] if r["source_text"].strip()]
    row.update({
        "s_pagina": round(job["segundos"] / len(pages), 2), "textos": len(regions),
        "sin_traducir": sum(1 for r in regions if not r["translation"].strip()),
        "por_revisar": sum(1 for r in regions if r["status"] == "review"),
        "demasiado_largos": sum(1 for r in regions if "too_long" in r["flags"]),
        "paginas_error": sum(1 for p in pages if p["status"] == "error"),
        "lineas": [{"pagina": p["index"] + 1, "id": r["id"], "ocr": r["source_text"], "es": r["translation"], "marcas": r["flags"]}
                   for p in pages for r in p["regions"] if r["source_text"].strip()],
    })
    res["traduccion"].append(row)
    say(f"  {row['s_pagina']} s por página · {row['tokens_s'] or '¿?'} tokens/s · capas en GPU: {row['capas_gpu'] or 'ninguna'}")
    return pid


def cuda_server(cache: Path) -> Path:
    target = cache / "llama-cuda-b12017"
    exe = target / "llama-server.exe"
    if exe.is_file() and (target / "cublas64_12.dll").is_file():
        return exe
    for name, sha in CUDA_FILES.items():
        say(f"Descargando {name}")
        fetch(CUDA_BASE + name, cache / name, sha)
        with zipfile.ZipFile(cache / name) as z:
            z.extractall(target)
        (cache / name).unlink()
    return exe


def build_review(eng: Engine, detectors: dict[str, str], translated: dict[str, str], res: dict, n_texts: int, n_pages: int) -> str:
    from PIL import ImageDraw

    say("Preparando la revisión a ciegas")
    texts, boxes, backs = [], [], []
    if translated:
        pid = next(iter(translated.values()))
        by_model = {m: {r["id"]: r["translation"] for p in pages_of(eng, q) for r in p["regions"]} for m, q in translated.items()}
        pages = pages_of(eng, pid)
        for p, r in spread([(p, r) for p in pages for r in p["regions"] if r["source_text"].strip()], n_texts):
            im = page_image(eng, pid, p["id"])
            x1, y1, x2, y2 = r["bbox"]
            m = max(60, int(max(x2 - x1, y2 - y1) * 0.6))
            crop = im.crop((max(0, x1 - m), max(0, y1 - m), min(im.width, x2 + m), min(im.height, y2 + m)))
            texts.append({"pagina": p["index"] + 1, "recorte": data_uri(crop, 460), "ocr": r["source_text"],
                          "textos": {name: by_model[name].get(r["id"], "") for name in translated}})
        for p in spread([p for p in pages if p["has_clean"] and p["regions"]], n_pages):
            a, b = page_image(eng, pid, p["id"]), page_image(eng, pid, p["id"], "clean")
            side = a.resize((a.width * 2, a.height))
            side.paste(a, (0, 0))
            side.paste(b, (a.width, 0))
            backs.append({"pagina": p["index"] + 1, "imagen": data_uri(side, 1300)})
    if detectors:
        found = {d: pages_of(eng, pid) for d, pid in detectors.items()}
        for i in spread(list(range(len(next(iter(found.values()))))), n_pages):
            images = {}
            for d, pages in found.items():
                im = page_image(eng, detectors[d], pages[i]["id"])
                draw = ImageDraw.Draw(im)
                for r in pages[i]["regions"]:
                    draw.rectangle(r["bbox"], outline=(230, 0, 60), width=max(3, im.width // 250))
                images[d] = data_uri(im, 900)
            boxes.append({"pagina": i + 1, "imagenes": images})
    return review_html(texts, boxes, backs, seed=random.SystemRandom().randrange(1, 10**9))


def write_report(out: Path, res: dict) -> None:
    def table(rows: list[dict], cols: list[tuple[str, str]]) -> list[str]:
        clean = lambda v: "—" if v is None else str(v).replace("|", "/").replace("\n", " ")  # noqa: E731
        return ["| " + " | ".join(t for _, t in cols) + " |", "|" + "---|" * len(cols)] + \
               ["| " + " | ".join(clean(r.get(k)) for k, _ in cols) + " |" for r in rows]
    lines = ["# Medición de un capítulo real", "", "> Contiene textos del capítulo: no lo compartas. Para compartir, usa `resumen.json`.", ""]
    lines += [f"- **{k}:** {v}" for k, v in {**res["equipo"], **res["capitulo"]}.items()]
    lines += ["", "## Detectores", "", "Más textos no significa mejor: puede ser más troceado. Lo decide la revisión humana.", ""]
    lines += table(res["detectores"], [("nombre", "Detector"), ("s_pagina", "s/página (con OCR)"), ("textos", "Textos"), ("en_globo", "En globo"),
                                       ("sin_lectura", "Sin lectura"), ("lectura_dudosa", "Lectura dudosa"), ("paginas_error", "Págs. con error"), ("vram_max_mb", "VRAM máx. (MB)")])
    lines += ["", "## Traducción", "", "La VRAM es la de toda la tarjeta, con lo que ya usaran Windows y otros programas.", ""]
    lines += table(res["traduccion"], [("id", "Modelo · motor"), ("s_pagina", "s/página"), ("tokens_s", "tokens/s"), ("capas_gpu", "Capas en GPU"), ("vram_max_mb", "VRAM máx. (MB)"),
                                       ("ram_max_mb", "RAM máx. (MB)"), ("carga_s", "Carga (s)"), ("textos", "Textos"), ("sin_traducir", "Sin traducir"),
                                       ("por_revisar", "Por revisar"), ("demasiado_largos", "Demasiado largos"), ("fondos_s", "Fondos (s, total)")])
    if res["avisos"]:
        lines += ["", "## Avisos", ""] + [f"- {a}" for a in res["avisos"]]
    if res["traduccion"]:
        rows = res["traduccion"]
        lines += ["", "## Traducciones", ""]
        merged = [{"pagina": x["pagina"], "ocr": x["ocr"], **{str(i): r["lineas"][n]["es"] for i, r in enumerate(rows) if n < len(r["lineas"])}}
                  for n, x in enumerate(rows[0]["lineas"])]
        lines += table(merged, [("pagina", "Pág."), ("ocr", "Leído"), *((str(i), r["id"]) for i, r in enumerate(rows))])
    (out / "informe.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (out / "resumen.json").write_text(json.dumps(shareable(res), ensure_ascii=False, indent=1), encoding="utf-8")


def ask(args: argparse.Namespace) -> None:
    if args.capitulo is None:
        raw = input("Arrastra aquí el capítulo (ZIP, CBZ, PDF o carpeta con imágenes) y pulsa Intro:\n> ").strip().strip('"')
        args.capitulo = Path(raw)
    while args.idioma not in LANGS:
        args.idioma = input("Idioma original (" + ", ".join(f"{k} = {v}" for k, v in LANGS.items()) + "):\n> ").strip().lower()


def keep_awake() -> None:
    """Windows no suspende el equipo mientras este proceso esté en marcha (la pantalla sí puede apagarse)."""
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("capitulo", nargs="?", type=Path)
    ap.add_argument("--idioma", default="", help=", ".join(LANGS))
    ap.add_argument("--paginas", type=int, default=20, help="páginas que se miden, desde el principio (20)")
    ap.add_argument("--rapida", action="store_true", help="3 páginas: solo comprobar que todo funciona")
    ap.add_argument("--modelos", default=",".join(MODELS), help="repo:archivo separados por comas")
    ap.add_argument("--sin-cuda", action="store_true", help="no descargar ni medir la versión CUDA de llama.cpp (~670 MB)")
    ap.add_argument("--revision-textos", type=int, default=40)
    ap.add_argument("--revision-paginas", type=int, default=5)
    ap.add_argument("--llama-server", default=os.environ.get("STARBLITZ_LLAMA_SERVER"))
    ap.add_argument("--data-dir", type=Path, default=Path(".cache/medicion/datos"), help="modelos y proyectos de la medición (no es la de tu app)")
    ap.add_argument("--out", type=Path, default=Path(".cache/medicion") / time.strftime("resultado-%Y%m%d-%H%M%S"))
    a = ap.parse_args()
    ask(a)
    name, data = load_source(a.capitulo)
    limit = 3 if a.rapida else max(1, a.paginas)
    out, data_dir = a.out.resolve(), a.data_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    prepare_data_dir(data_dir)
    keep_awake()

    gpu = nvidia("name,memory.total,driver_version,memory.used")
    res: dict = {"equipo": {"sistema": f"{platform.system()} {platform.release()}", "fecha": time.strftime("%Y-%m-%d")},
                 "capitulo": {"origen": str(a.capitulo), "idioma": a.idioma}, "detectores": [], "traduccion": [], "avisos": []}
    if gpu:
        res["equipo"].update({"gpu": gpu[0], "vram_total_mb": gpu[1], "controlador": gpu[2], "vram_en_uso_al_empezar_mb": gpu[3]})
    else:
        res["avisos"].append("No se detectó una GPU NVIDIA: no hay datos de VRAM y no se mide CUDA.")

    def save() -> None:
        write_report(out, res)

    models = [m.split(":", 1) for m in a.modelos.split(",") if m]
    detectors: dict[str, str] = {}
    analyzed, ids = "", []
    try:
        with Engine(data_dir, a.llama_server, out / "motor.log") as eng:
            hw = eng.call("GET", "/api/system", timeout=120)
            res["equipo"].update({"cpu": hw["hardware"]["cpu"], "ram_mb": hw["hardware"]["ram_mb"], "perfil": hw["profile"]["id"], "motor": hw["version"]})
            for mid in (*DETECTORS.values(), "manga-ocr", "lama"):
                if not next(m for m in eng.call("GET", "/api/models")["vision"] if m["id"] == mid)["installed"]:
                    say(f"Descargando {mid}")
                    run_job(eng, mid, f"/api/models/{mid}/install")
            for repo, file in models:
                have = [m for m in eng.call("GET", "/api/llm")["installed_models"] if m["repo"] == repo and file in m["files"]]
                if not have:
                    say(f"Descargando {file}")
                ids.append(have[0]["id"] if have else run_job(eng, file, "/api/llm/install", {"repo": repo, "file": file, "force": True})["result"]["id"])

            say("Importando el capítulo")
            eng.call("PATCH", "/api/settings", {"processing": {"max_pages": 1000, "device": "auto", "detector": "default"}})
            base = eng.call("POST", "/api/projects", {"name": "capítulo", "source_lang": a.idioma})["id"]
            job = eng.wait_job(eng.upload(f"/api/projects/{base}/import", name, data), 1800)
            pages = pages_of(eng, base)
            if job["status"] != "done" or not pages:
                raise ApiError(f"No se pudo importar el capítulo: {job.get('error') or (job.get('result') or {}).get('errors')}")
            for p in pages[limit:]:
                eng.call("DELETE", f"/api/projects/{base}/pages/{p['id']}")
            res["capitulo"]["paginas"] = min(limit, len(pages))
            say(f"{res['capitulo']['paginas']} páginas para medir")

            detectors = measure_detectors(eng, data_dir, base, a.idioma, res, save)
            if not detectors:
                raise ApiError("Ningún detector pudo analizar el capítulo.")
            analyzed = detectors.get("default") or next(iter(detectors.values()))
            res["equipo"]["vision"] = parse_onnx_providers((out / "motor.log").read_text(encoding="utf-8", errors="replace"))
            translated: dict[str, str] = {}
            for mid in ids:
                try:
                    translated[mid] = measure_model(eng, data_dir, analyzed, a.idioma, mid, "vulkan" if gpu else "app", True, res)
                except ApiError as e:
                    res["avisos"].append(f"Modelo {mid}: {e}")
                    say(f"  AVISO: {e}")
                save()
            if translated:
                res["capitulo"]["textos"] = res["traduccion"][0]["textos"]
            (out / "revision.html").write_text(build_review(eng, detectors, translated, res, a.revision_textos, a.revision_paginas), encoding="utf-8")
            eng.call("POST", "/api/llm/unload")
        if gpu and sys.platform == "win32" and not a.sin_cuda:
            try:
                exe = cuda_server(data_dir.parent)
                with Engine(data_dir, str(exe), out / "motor-cuda.log") as eng:
                    for mid in ids:
                        try:
                            measure_model(eng, data_dir, analyzed, a.idioma, mid, "cuda", False, res)
                        except ApiError as e:
                            res["avisos"].append(f"CUDA, modelo {mid}: {e}")
                            say(f"  AVISO: {e}")
                        save()
            except (OSError, RuntimeError, zipfile.BadZipFile) as e:
                res["avisos"].append(f"CUDA: {e}")
                say(f"  AVISO: no se pudo medir CUDA ({e})")
    except ApiError as e:
        res["avisos"].append(str(e))
        say(f"ERROR: {e}")
    save()
    print(f"\nResultados en: {out}\n  1. Abre revision.html y valora los textos.\n  2. Comparte solo resumen.json y revision.json (sin textos ni imágenes).")
    return 0 if res["traduccion"] and not res["avisos"] else 1


if __name__ == "__main__":
    sys.exit(main())
