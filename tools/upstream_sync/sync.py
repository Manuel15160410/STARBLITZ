#!/usr/bin/env python3
"""Vigilancia de repositorios upstream de STARBLITZ (FASE 7: Upstream Sync Manager).

Herramienta de **detección y reporte**: consulta las API públicas de GitHub y de
Hugging Face, compara contra el estado conocido (`state.json`) y produce un
informe Markdown con las novedades (nueva release, nuevo tag, cambio de licencia
SPDX, repositorio archivado). **Nunca** descarga artefactos ni integra nada
automáticamente: incorporar upstream exige el procedimiento manual de 15 pasos
documentado en `docs/updates/UPSTREAM-SYNC.md`.

Lo único que esta herramienta puede escribir en disco:
  - el informe Markdown (`--out`),
  - el estado conocido (`--update-state`, solo si se pasa explícitamente),
  - la caché HTTP ETag (`--cache-dir`).
Jamás modifica código de producción, workflows ni documentación.

Solo biblioteca estándar de Python (urllib, json, hashlib, pathlib).

Ejemplos:
  python tools/upstream_sync/sync.py --dry-run
  python tools/upstream_sync/sync.py --out informe-upstream.md
  python tools/upstream_sync/sync.py --out informe.md --update-state
  python tools/upstream_sync/sync.py --ci --cache-dir .cache/upstream-sync --out informe-upstream.md
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

RAIZ = Path(__file__).resolve().parents[2]  # raíz del repositorio STARBLITZ
GITHUB_API = "https://api.github.com"
HF_API = "https://huggingface.co/api/models"
USER_AGENT = ("STARBLITZ-upstream-sync/1.0 "
              "(vigilancia de upstream: solo detecta y reporta; no integra automáticamente)")
INTENTOS_MAX = 4                 # 1 intento + 3 reintentos
BACKOFF_S = (1, 2, 4)            # espera antes del reintento n (backoff exponencial)
REINTENTAR = {403, 429, 500, 502, 503, 504}
DOC_PROCEDIMIENTO = "docs/updates/UPSTREAM-SYNC.md"


def ahora_utc() -> str:
    """Fecha y hora actual en UTC, para informes y estado."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def _norma(valor) -> str | None:
    """Normaliza un identificador (SPDX, tag, fecha) para comparar; None si está vacío."""
    if valor is None:
        return None
    v = str(valor).strip()
    return v.lower() if v else None


def licencia_coincide(esperada: str | None, observada: str | None) -> bool | None:
    """¿La licencia observada satisface la esperada de la auditoría?

    La esperada puede ser una expresión «X OR Y» (p. ej. dual MIT OR Apache-2.0):
    basta con que la observada sea una de las alternativas. None = no comparable.
    """
    if not esperada or not observada:
        return None
    alternativas = [p.strip().lower() for p in esperada.split(" OR ") if p.strip()]
    return _norma(observada) in alternativas


class ClienteHTTP:
    """Cliente urllib con ETag/If-None-Match, caché en disco, reintentos con backoff
    y tope de peticiones por ejecución.

    - Caché: un JSON por URL en `cache_dir` (clave = SHA-256 de la URL) con el
      ETag y el cuerpo decodificado. Con If-None-Match, una respuesta 304 no
      re-descarga nada: se reutiliza el cuerpo guardado (el 304 SÍ cuenta como
      petición para el límite de la API).
    - Reintentos: ante 403/429/5xx (y fallos de red), hasta 3 reintentos con
      espera 1 s, 2 s, 4 s. Un 403 con cuota agotada (X-RateLimit-Remaining: 0)
      no se reintenta: esperar no consigue cuota.
    - Tope: al llegar a `max_requests`, las siguientes consultas se marcan
      «límite» sin tocar la red.
    """

    def __init__(self, cache_dir: Path, max_requests: int, dry_run: bool,
                 token: str | None = None, timeout: int = 30):
        self.cache_dir = cache_dir
        self.max_requests = max(1, int(max_requests))
        self.dry_run = dry_run
        self.token = token
        self.timeout = timeout
        self.hechas = 0        # peticiones que salieron por la red (200, 304, errores, reintentos)
        self.cache_hits = 0    # respuestas 304 resueltas con la caché en disco

    def _ruta_cache(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha256(url.encode("utf-8")).hexdigest() + ".json")

    def _leer_cache(self, url: str) -> dict | None:
        p = self._ruta_cache(url)
        if not p.exists():
            return None
        try:
            datos = json.loads(p.read_text(encoding="utf-8"))
            return datos if isinstance(datos, dict) else None
        except (OSError, ValueError):
            return None

    def _guardar_cache(self, url: str, etag: str | None, datos) -> None:
        if self.dry_run:
            return  # --dry-run no escribe nada, tampoco la caché
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._ruta_cache(url).write_text(
            json.dumps({"url": url, "etag": etag, "guardado": ahora_utc(), "json": datos},
                       ensure_ascii=False, sort_keys=True),
            encoding="utf-8")

    def get_json(self, url: str) -> tuple[str, object]:
        """GET con las reglas de arriba. Devuelve (estado, datos_json).

        estado: '200', '304' (desde caché), '404', 'limite' o 'error-…'.
        """
        if self.hechas >= self.max_requests:
            return "limite", None
        cache = self._leer_cache(url)
        cabeceras = {"User-Agent": USER_AGENT,
                     "Accept": "application/vnd.github+json" if "api.github.com" in url else "application/json"}
        # Sin GITHUB_TOKEN la API de GitHub se consulta con el límite anónimo (60 peticiones/h).
        if self.token and "api.github.com" in url:
            cabeceras["Authorization"] = f"Bearer {self.token}"
        if cache and cache.get("etag"):
            cabeceras["If-None-Match"] = cache["etag"]
        reintentos = 0
        while True:
            self.hechas += 1
            try:
                peticion = urllib.request.Request(url, headers=cabeceras)
                with urllib.request.urlopen(peticion, timeout=self.timeout) as resp:
                    estado_http = resp.getcode()
                    cuerpo = resp.read()
                    cabeceras_resp = {k.lower(): v for k, v in resp.headers.items()}
            except urllib.error.HTTPError as e:
                estado_http = e.code
                cabeceras_resp = {k.lower(): v for k, v in (e.headers or {}).items()} if e.headers else {}
                if estado_http == 304:
                    if cache is not None:
                        self.cache_hits += 1
                        return "304", cache.get("json")
                    return "304-sin-cache", None
                if estado_http == 403 and cabeceras_resp.get("x-ratelimit-remaining") == "0":
                    return "error-http-403 (cuota de la API agotada)", None
                if estado_http in REINTENTAR and reintentos < INTENTOS_MAX - 1:
                    time.sleep(BACKOFF_S[min(reintentos, len(BACKOFF_S) - 1)])
                    reintentos += 1
                    continue
                if estado_http == 404:
                    return "404", None
                return f"error-http-{estado_http}", None
            except (urllib.error.URLError, OSError) as e:
                # Fallo de red/DNS/conexión: mismo trato de reintentos.
                if reintentos < INTENTOS_MAX - 1:
                    time.sleep(BACKOFF_S[min(reintentos, len(BACKOFF_S) - 1)])
                    reintentos += 1
                    continue
                return f"error-red: {e}", None
            try:
                datos = json.loads(cuerpo.decode("utf-8"))
            except (UnicodeDecodeError, ValueError):
                return "error-contenido", None
            self._guardar_cache(url, cabeceras_resp.get("etag"), datos)
            return "200", datos


def consultar_github(cliente: ClienteHTTP, r: dict) -> dict:
    """Consulta un repo de GitHub: ficha (licencia SPDX, pushed_at, archivado) y,
    según `vigilar`, la última release y/o el último tag (1 petición cada una)."""
    repo = r["repo"]
    out: dict = {"repo": repo, "origen": "GitHub", "consultas": []}
    estado, ficha = cliente.get_json(f"{GITHUB_API}/repos/{repo}")
    out["consultas"].append(("ficha", estado))
    if estado in ("200", "304") and isinstance(ficha, dict):  # 304: éxito, datos de la caché ETag
        spdx = (ficha.get("license") or {}).get("spdx_id")
        out["licencia"] = spdx if spdx and spdx != "NOASSERTION" else None
        out["pushed_at"] = ficha.get("pushed_at")
        out["archivado"] = bool(ficha.get("archived"))
        out["url"] = ficha.get("html_url") or r.get("url")
    elif estado == "404":
        out["error"] = "repositorio no encontrado (404): ¿renombrado o eliminado? Revisar repos.json."
    elif estado == "limite":
        out["error"] = "no consultado: se alcanzó --max-requests"
    else:
        out["error"] = f"consulta de la ficha sin éxito ({estado})"
    if not out.get("error") and "release" in r.get("vigilar", []):
        estado, rel = cliente.get_json(f"{GITHUB_API}/repos/{repo}/releases/latest")
        out["consultas"].append(("release", estado))
        if estado in ("200", "304") and isinstance(rel, dict):
            out["release"] = {"tag": rel.get("tag_name"), "nombre": rel.get("name"),
                              "fecha": rel.get("published_at"), "prerelease": bool(rel.get("prerelease")),
                              "url": rel.get("html_url")}
        elif estado == "404":
            out["release"] = None  # el repo existe pero no tiene releases publicadas
        elif estado != "limite":
            out["error_release"] = estado
    if not out.get("error") and "tags" in r.get("vigilar", []):
        estado, tags = cliente.get_json(f"{GITHUB_API}/repos/{repo}/tags?per_page=1")
        out["consultas"].append(("tags", estado))
        if estado in ("200", "304") and isinstance(tags, list) and tags:
            out["tag"] = {"nombre": tags[0].get("name"), "sha": ((tags[0].get("commit") or {}).get("sha") or "")[:12]}
        elif estado in ("200", "304"):
            out["tag"] = None  # sin tags
        elif estado != "limite":
            out["error_tags"] = estado
    return out


def consultar_hf(cliente: ClienteHTTP, r: dict) -> dict:
    """Consulta un modelo de Hugging Face (https://huggingface.co/api/models/<repo>,
    SIN token): campo lastModified y licencia declarada (cardData/tags)."""
    repo = r["repo"]
    out: dict = {"repo": repo, "origen": "Hugging Face", "consultas": []}
    estado, datos = cliente.get_json(f"{HF_API}/{repo}")
    out["consultas"].append(("modelo", estado))
    if estado in ("200", "304") and isinstance(datos, dict):  # 304: éxito, datos de la caché ETag
        out["last_modified"] = datos.get("lastModified")
        lic = None
        card = datos.get("cardData")
        if isinstance(card, dict) and card.get("license"):
            lic = card["license"]
        else:
            for t in datos.get("tags") or []:
                if isinstance(t, str) and t.startswith("license:"):
                    lic = t.split(":", 1)[1]
                    break
        out["licencia"] = lic
        out["sha"] = str(datos.get("sha") or "")[:12]
        out["url"] = r.get("url")
    elif estado == "404":
        out["error"] = "modelo no encontrado (404): ¿renombrado o eliminado? Revisar repos.json."
    elif estado == "limite":
        out["error"] = "no consultado: se alcanzó --max-requests"
    else:
        out["error"] = f"consulta sin éxito ({estado})"
    return out


def detectar_novedades(res: dict, prev: dict | None) -> tuple[list[str], bool]:
    """Compara el resultado de esta consulta con el estado conocido.

    Devuelve (lista_de_novedades, es_primera_observacion). La primera observación
    de un repo se registra como base sin marcar novedades (evita un diluvio de
    falsos positivos en la primera ejecución tras añadirlo a repos.json).
    Aspectos que el estado previo no vigilaba tampoco generan novedad.
    """
    novs: list[str] = []
    if not prev or not isinstance(prev, dict):
        return novs, True

    rel = res.get("release")
    if "release" in prev:
        prev_rel = prev.get("release")
        if isinstance(rel, dict):
            tag = rel.get("tag") or ""
            prev_tag = (prev_rel or {}).get("tag")
            if not prev_tag:
                novs.append(f"🆕 **Nueva release publicada:** `{tag}` ({rel.get('fecha') or 'fecha desconocida'})"
                            + (f" — {rel['url']}" if rel.get("url") else ""))
            elif _norma(tag) != _norma(prev_tag):
                novs.append(f"🆕 **Nueva release:** `{prev_tag}` → `{tag}` ({rel.get('fecha') or 'fecha desconocida'})"
                            + (f" — {rel['url']}" if rel.get("url") else ""))
        elif rel is None and "release" in res and prev_rel:
            novs.append(f"⚠️ **La release conocida ya no está publicada** (¿eliminada o vuelta a borrador?): `{(prev_rel or {}).get('tag')}`")

    tg = res.get("tag")
    if "tag" in prev:
        prev_tg = prev.get("tag")
        if isinstance(tg, dict):
            nombre = tg.get("nombre") or ""
            prev_nombre = (prev_tg or {}).get("nombre")
            if not prev_nombre:
                novs.append(f"🏷️ **Nuevo tag:** `{nombre}` (sha `{tg.get('sha') or '—'}`)")
            elif _norma(nombre) != _norma(prev_nombre):
                novs.append(f"🏷️ **Nuevo tag:** `{prev_nombre}` → `{nombre}` (sha `{tg.get('sha') or '—'}`)")
        elif tg is None and "tag" in res and prev_tg:
            novs.append(f"⚠️ **El tag conocido ya no aparece:** `{(prev_tg or {}).get('nombre')}`")

    if "licencia" in prev and "licencia" in res:
        prev_lic = prev.get("licencia")
        lic = res.get("licencia")
        if _norma(lic) != _norma(prev_lic):
            novs.append(f"🚨 **LICENCIA CAMBIADA:** `{prev_lic or 'no declarada'}` → `{lic or 'no declarada'}`. "
                        "Detener cualquier uso del upstream y re-auditar (ver `docs/LICENCIAS-TERCEROS.md`).")

    if res.get("archivado") and not prev.get("archivado"):
        novs.append("⚠️ **REPO ARCHIVADO**: el repositorio upstream está archivado (solo lectura). "
                    "Si sigue siendo necesario, buscar un sucesor activo.")

    if "last_modified" in prev and "last_modified" in res and \
            _norma(res.get("last_modified")) != _norma(prev.get("last_modified")):
        novs.append(f"🆕 **Actualización en Hugging Face:** `lastModified` {prev.get('last_modified') or '—'} → "
                    f"{res.get('last_modified') or '—'} (revisar qué cambió: pesos, ficha o licencia).")

    return novs, False


def fusionar_estado(prev_repos: dict, resultados: list[dict], ahora: str) -> dict:
    """Construye el estado nuevo para --update-state.

    Solo se actualizan los repos consultados CON ÉXITO (sin error en la ficha/base):
    un fallo puntual de red no debe borrar datos conocidos ni fabricar novedades
    falsas en la ejecución siguiente. Los aspectos que no se pudieron consultar
    conservan su valor previo.
    """
    repos = {k: (dict(v) if isinstance(v, dict) else v) for k, v in (prev_repos or {}).items()}
    for res in resultados:
        if res.get("error"):
            continue
        entrada = dict(repos.get(res["repo"]) or {})
        if "release" in res:
            entrada["release"] = res["release"]
        if "tag" in res:
            entrada["tag"] = res["tag"]
        if "licencia" in res:
            entrada["licencia"] = res["licencia"]
        if "pushed_at" in res:
            entrada["pushed_at"] = res["pushed_at"]
        if "last_modified" in res:
            entrada["last_modified"] = res["last_modified"]
        if "archivado" in res:
            entrada["archivado"] = res["archivado"]
        entrada["consultado"] = ahora
        repos[res["repo"]] = entrada
    return {"version": 1, "actualizado": ahora, "repos": repos}


def generar_informe(cfg: dict, resultados: list[dict], cliente: ClienteHTTP, args, ahora: str) -> str:
    """Construye el informe Markdown: cabecera, novedades, tabla de estado,
    errores/avisos y notas."""
    repos_cfg = {r.get("repo"): (r if isinstance(r, dict) else {}) for r in cfg.get("repos", [])}
    total = sum(len(res.get("novedades") or []) for res in resultados)
    l: list[str] = []
    l.append("# Informe de vigilancia upstream — STARBLITZ")
    l.append("")
    l.append(f"- **Fecha de consulta:** {ahora}")
    l.append(f"- **Matriz:** {len(cfg.get('repos', []))} repositorios (`{args.repos}`)")
    token = "sí (GITHUB_TOKEN: límite autenticado de la API)" if cliente.token \
        else "no → API de GitHub con el límite anónimo (60 peticiones/h)"
    l.append(f"- **Peticiones HTTP:** {cliente.hechas} de un máximo de {args.max_requests} · "
             f"**GITHUB_TOKEN:** {token} · **304 resueltos con caché ETag:** {cliente.cache_hits}")
    modo = "dry-run (no se ha escrito nada)" if args.dry_run else ("CI (GitHub Actions)" if args.ci else "local")
    l.append(f"- **Modo:** {modo}")
    l.append("")
    l.append("> 🔒 **Esta herramienta solo detecta y reporta.** No descarga artefactos ni integra cambios")
    l.append("> automáticamente: incorporar upstream exige el procedimiento manual de 15 pasos de")
    l.append(f"> `{DOC_PROCEDIMIENTO}`. Nada de este proceso modifica el código de producción.")
    l.append("")
    l.append("## Novedades")
    l.append("")
    if total == 0:
        l.append("Sin novedades respecto al estado conocido (`state.json`).")
        l.append("")
    else:
        for res in resultados:
            novs = res.get("novedades") or []
            if not novs:
                continue
            url = res.get("url") or repos_cfg.get(res["repo"], {}).get("url", "")
            titulo = f"[{res['repo']}]({url})" if url else res["repo"]
            l.append(f"### {titulo}")
            l.append("")
            l.extend(f"- {n}" for n in novs)
            l.append("")
    l.append("## Estado")
    l.append("")
    l.append("| Repositorio | Origen | Vigila | Última release | Último tag | Actualizado (pushed_at / lastModified) "
             "| Licencia observada | Licencia esperada (auditoría) | Archivado | Consulta |")
    l.append("|---|---|---|---|---|---|---|---|---|---|")
    for res in resultados:
        rcfg = repos_cfg.get(res["repo"], {})
        actualizado = res.get("pushed_at") or res.get("last_modified") or "—"
        lic_obs = res.get("licencia") or "—"
        lic_esp = rcfg.get("licencia", "—")
        if isinstance(res.get("release"), dict):
            rel = res["release"].get("tag") or "—"
        elif "release" in res:              # vigilado y consultado: el repo no tiene releases publicadas
            rel = "sin releases"
        else:                               # no se vigila releases (o repositorio de Hugging Face)
            rel = "—"
        tag = (res.get("tag") or {}).get("nombre") if isinstance(res.get("tag"), dict) else "—"
        archivado = "⚠️ sí" if res.get("archivado") else ("—" if res.get("origen") != "GitHub" else "no")
        consulta = " · ".join(f"{nombre} {'límite de peticiones' if estado == 'limite' else estado}"
                              for nombre, estado in res.get("consultas") or []) or "—"
        l.append(f"| {res['repo']} | {res.get('origen', '—')} | {', '.join(rcfg.get('vigilar', [])) or '—'} "
                 f"| {rel} | {tag} | {actualizado} | {lic_obs} | {lic_esp} | {archivado} | {consulta} |")
    l.append("")
    l.append("## Errores y avisos")
    l.append("")
    hay_avisos = False
    for res in resultados:
        if res.get("error"):
            l.append(f"- **{res['repo']}:** {res['error']}")
            hay_avisos = True
        for clave, que in (("error_release", "releases"), ("error_tags", "tags")):
            if res.get(clave):
                l.append(f"- **{res['repo']}:** consulta de {que} sin éxito ({res[clave]}).")
                hay_avisos = True
        esperada = repos_cfg.get(res["repo"], {}).get("licencia")
        observada = res.get("licencia")
        if esperada and observada and licencia_coincide(esperada, observada) is False:
            l.append(f"- **{res['repo']}:** la licencia observada (`{observada}`) no coincide con la esperada según la "
                     f"auditoría (`{esperada}`): re-auditar antes de cualquier uso.")
            hay_avisos = True
    if not hay_avisos:
        l.append("Ninguno: todas las consultas concluyeron y las licencias observadas coinciden con la auditoría.")
    l.append("")
    l.append("## Notas")
    l.append("")
    base = [res["repo"] for res in resultados if res.get("primera_observacion")]
    if base:
        l.append(f"- Primera observación (se registra como base, sin marcar novedades): {', '.join(f'`{r}`' for r in base)}.")
    l.append("- Actualizar `state.json` exige `--update-state` de forma explícita: este informe, por sí solo, no la implica.")
    if args.dry_run:
        l.append("- Modo `--dry-run`: no se ha escrito nada en disco (ni informe, ni estado, ni caché ETag).")
    l.append(f"- Procedimiento de integración (15 pasos, manual): `{DOC_PROCEDIMIENTO}`. Regla: **nunca integrar automáticamente**.")
    l.append("")
    return "\n".join(l) + "\n"


def escribir_salidas_ci(hay_novedades: bool, total: int) -> None:
    """Emite variables de salida para GitHub Actions ($GITHUB_OUTPUT).

    `novedades=si|no` (ASCII, para comparar cómodamente en bash) y
    `hay_novedades=true|false` (para `if:` de los pasos).
    """
    ruta = os.environ.get("GITHUB_OUTPUT")
    if not ruta:
        return
    with open(ruta, "a", encoding="utf-8") as f:
        f.write(f"novedades={'si' if hay_novedades else 'no'}\n")
        f.write(f"hay_novedades={'true' if hay_novedades else 'false'}\n")
        f.write(f"total_novedades={total}\n")


EPILOGO = """Reglas del proyecto:
  - Esta herramienta SOLO detecta y reporta: nunca descarga artefactos ni integra nada.
  - La integración de upstream es manual/CI revisado: 15 pasos en docs/updates/UPSTREAM-SYNC.md.
  - Solo escribe: el informe (--out), state.json (--update-state, explícito) y la caché ETag (--cache-dir).
  - Sin GITHUB_TOKEN, la API de GitHub usa el límite anónimo de 60 peticiones/h."""


def main(argv=None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # consola Windows: sin UnicodeEncodeError
    except (AttributeError, ValueError):
        pass
    p = argparse.ArgumentParser(
        description="Vigilancia de upstream de STARBLITZ: detecta y reporta; NUNCA integra automáticamente.",
        epilog=EPILOGO, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--repos", default=str(Path(__file__).resolve().parent / "repos.json"),
                   help="matriz de repos a vigilar (por defecto: repos.json junto a este script)")
    p.add_argument("--state", default=str(Path(__file__).resolve().parent / "state.json"),
                   help="estado conocido (por defecto: state.json junto a este script)")
    p.add_argument("--cache-dir", default=str(RAIZ / ".cache" / "upstream-sync"),
                   help="directorio de caché ETag (por defecto: .cache/upstream-sync/ del repositorio)")
    p.add_argument("--out", default=None, help="escribe el informe Markdown en esta ruta")
    p.add_argument("--update-state", action="store_true",
                   help="escribe state.json con el estado observado (SOLO si se pasa explícitamente)")
    p.add_argument("--ci", action="store_true",
                   help="modo GitHub Actions: escribe el informe, emite variables de salida y termina 0")
    p.add_argument("--dry-run", action="store_true", help="no escribe nada; solo muestra")
    p.add_argument("--max-requests", type=int, default=40,
                   help="tope de peticiones HTTP por ejecución (por defecto: 40)")
    p.add_argument("--only", default=None, help="subconjunto de repos (nombres separados por comas)")
    p.add_argument("--timeout", type=int, default=30, help="tiempo de espera por petición, en segundos")
    args = p.parse_args(argv)

    ruta_repos = Path(args.repos)
    try:
        cfg = json.loads(ruta_repos.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        print(f"ERROR: no se pudo leer la matriz de repos {ruta_repos}: {e}", file=sys.stderr)
        return 1
    repos_cfg = [r for r in cfg.get("repos", []) if isinstance(r, dict)]
    for r in repos_cfg:
        if not r.get("repo") or r.get("api", "github") not in ("github", "huggingface"):
            print(f"ERROR: entrada de repos.json inválida (falta 'repo' o 'api' desconocida): {r}", file=sys.stderr)
            return 1
    if args.only:
        pedidos = [x.strip() for x in args.only.split(",") if x.strip()]
        conocidos = {r.get("repo") for r in repos_cfg}
        faltantes = [x for x in pedidos if x not in conocidos]
        if faltantes:
            print(f"ERROR: --only menciona repos que no están en {ruta_repos}: {', '.join(faltantes)}", file=sys.stderr)
            return 1
        repos_cfg = [r for r in repos_cfg if r.get("repo") in pedidos]
    if not repos_cfg:
        print("ERROR: la matriz de repos quedó vacía.", file=sys.stderr)
        return 1

    ruta_estado = Path(args.state)
    estado_prev: dict = {}
    if ruta_estado.exists():
        try:
            estado_prev = json.loads(ruta_estado.read_text(encoding="utf-8"))
            if not isinstance(estado_prev, dict):
                raise ValueError("el contenido no es un objeto JSON")
        except (OSError, ValueError) as e:
            print(f"AVISO: {ruta_estado} ilegible ({e}); se trata como primera consulta.", file=sys.stderr)
            estado_prev = {}

    if args.dry_run and args.update_state:
        print("AVISO: --update-state se ignora en modo --dry-run (no se escribe nada).", file=sys.stderr)

    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    cliente = ClienteHTTP(Path(args.cache_dir), args.max_requests, args.dry_run,
                          token or None, timeout=args.timeout)

    ahora = ahora_utc()
    resultados: list[dict] = []
    for r in repos_cfg:
        res = consultar_hf(cliente, r) if r.get("api") == "huggingface" else consultar_github(cliente, r)
        prev = (estado_prev.get("repos") or {}).get(r["repo"])
        novs, primera = detectar_novedades(res, prev)
        res["novedades"] = novs
        res["primera_observacion"] = primera
        resultados.append(res)

    informe = generar_informe(cfg, resultados, cliente, args, ahora)
    total = sum(len(res["novedades"]) for res in resultados)
    hay = total > 0

    ruta_informe: Path | None = None
    if not args.dry_run:
        destino = Path(args.out) if args.out else (RAIZ / "informe-upstream.md" if args.ci else None)
        if destino is not None:
            destino.parent.mkdir(parents=True, exist_ok=True)
            destino.write_text(informe, encoding="utf-8")
            ruta_informe = destino

    if args.update_state and not args.dry_run:
        nuevo = fusionar_estado(estado_prev.get("repos") or {}, resultados, ahora)
        ruta_estado.parent.mkdir(parents=True, exist_ok=True)
        ruta_estado.write_text(json.dumps(nuevo, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
                               encoding="utf-8")

    if args.dry_run:
        print(informe)
        print()
    resumen = [f"Novedades: {'sí (' + str(total) + ')' if hay else 'no'}"]
    if hay:
        resumen.append("Repos con novedades: " + ", ".join(res["repo"] for res in resultados if res["novedades"]))
    resumen.append(f"Peticiones HTTP: {cliente.hechas}/{args.max_requests} (304 desde caché: {cliente.cache_hits})")
    if args.dry_run:
        resumen.append("Modo dry-run: no se ha escrito nada (ni informe, ni state.json, ni caché).")
    else:
        if ruta_informe is not None:
            resumen.append(f"Informe: {ruta_informe}")
        resumen.append("Estado: " + (f"actualizado {ruta_estado}" if args.update_state else
                                    f"sin escribir ({ruta_estado}; pasa --update-state para actualizarlo)"))
    print("\n".join(resumen))

    if args.ci:
        escribir_salidas_ci(hay, total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
