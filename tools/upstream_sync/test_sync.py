# -*- coding: utf-8 -*-
"""Pruebas de la herramienta de vigilancia upstream (FASE 7) con HTTP simulado.

No se toca Internet: se sustituye `urllib.request.urlopen` (monkeypatch) por un
falso transporte que devuelve respuestas guionizadas por URL, cuenta peticiones
y respeta ETag/If-None-Match. Ejecutar:  python -m pytest tools/upstream_sync -q
"""
from __future__ import annotations

import io
import json
import sys
import urllib.error
from email.message import Message
from pathlib import Path
from urllib.response import addinfourl

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sync  # noqa: E402

G = sync.GITHUB_API
FICHA = {"license": {"spdx_id": "Apache-2.0"}, "pushed_at": "2026-12-01T00:00:00Z",
         "archived": False, "html_url": "https://github.com/org/repo"}
RELEASE_V1 = {"tag_name": "v1.0.0", "name": "v1.0.0", "published_at": "2026-12-01T00:00:00Z",
              "prerelease": False, "html_url": "https://github.com/org/repo/releases/tag/v1.0.0"}
TAGS_V1 = [{"name": "v1.0.0", "commit": {"sha": "abc123def4567890"}}]


class FakeTransporte:
    """Sustituto de urllib.request.urlopen: respuestas por URL con cola y ETag.

    registrar(url, estado, datos, etag, veces) fija la respuesta de una URL
    (o la encola con encolar=True); cuando una se agota (veces), se atiende
    la siguiente. Si la petición lleva
    If-None-Match igual al ETag registrado, responde 304 sin cuerpo (como un
    servidor real), aunque el cuerpo «vivo» haya cambiado.
    """

    def __init__(self):
        self.respuestas: dict[str, list[dict]] = {}
        self.peticiones: list[tuple[str, dict[str, str]]] = []

    def registrar(self, url, estado=200, datos=None, etag=None, veces=10**9, encolar=False):
        cuerpo = json.dumps(datos).encode("utf-8") if datos is not None else b""
        item = {"estado": estado, "cuerpo": cuerpo, "etag": etag, "veces": veces}
        if encolar and url in self.respuestas:
            self.respuestas[url].append(item)   # se añade tras las ya registradas
        else:
            self.respuestas[url] = [item]       # sustituye la cola de esa URL

    def __call__(self, peticion, timeout=None):  # firma de urlopen
        url = peticion.full_url
        enviadas = {k.lower(): v for k, v in peticion.header_items()}
        self.peticiones.append((url, enviadas))
        cola = self.respuestas.setdefault(url, [])
        while cola and cola[0]["veces"] <= 0:
            cola.pop(0)
        item = cola[0] if cola else {"estado": 404, "cuerpo": b"{}", "etag": None, "veces": 10**9}
        if item["veces"] < 10**9:
            item["veces"] -= 1
        inm = enviadas.get("if-none-match")
        if inm and item["etag"] and inm == item["etag"]:
            raise urllib.error.HTTPError(url, 304, "Not Modified", _cabeceras({}), io.BytesIO(b""))
        if item["estado"] >= 400:
            raise urllib.error.HTTPError(url, item["estado"], "simulado", _cabeceras({}), io.BytesIO(item["cuerpo"]))
        return addinfourl(io.BytesIO(item["cuerpo"]), _cabeceras({"ETag": item["etag"]} if item["etag"] else {}),
                          url, code=item["estado"])

    def cuenta(self, url) -> int:
        return sum(1 for u, _ in self.peticiones if u == url)


def _cabeceras(d: dict) -> Message:
    m = Message()
    for k, v in d.items():
        m[k] = v
    return m


@pytest.fixture
def fake(monkeypatch) -> FakeTransporte:
    f = FakeTransporte()
    monkeypatch.setattr(sync.urllib.request, "urlopen", f)
    monkeypatch.setattr(sync.time, "sleep", lambda s: None)  # backoff instantáneo en las pruebas
    return f


def repos_prueba(tmp_path: Path, repos: list[dict]) -> Path:
    ruta = tmp_path / "repos.json"
    ruta.write_text(json.dumps({"version": 1, "repos": repos}, ensure_ascii=False), encoding="utf-8")
    return ruta


def escribir_estado(ruta: Path, repos: dict) -> None:
    ruta.write_text(json.dumps({"version": 1, "actualizado": "2026-12-13T00:00:00 UTC", "repos": repos},
                               ensure_ascii=False), encoding="utf-8")


def ejecutar(tmp_path: Path, fake: FakeTransporte, extra: list[str], repos: list[dict],
             informe: bool = True) -> tuple[int, Path, Path, Path]:
    """Ejecuta sync.main con rutas aisladas en tmp_path. Devuelve (código, repos.json, state.json, informe)."""
    r_repos = repos_prueba(tmp_path, repos)
    r_state = tmp_path / "state.json"
    cache = tmp_path / "cache"
    r_informe = tmp_path / "informe.md"
    argv = ["--repos", str(r_repos), "--state", str(r_state), "--cache-dir", str(cache), "--max-requests", "50"]
    if informe:
        argv += ["--out", str(r_informe)]
    codigo = sync.main(argv + extra)
    return codigo, r_repos, r_state, r_informe


REPOS_A = [{"repo": "org/repo", "api": "github", "vigilar": ["release", "tags"], "licencia": "Apache-2.0",
            "url": "https://github.com/org/repo"}]
URLS_A = [f"{G}/repos/org/repo", f"{G}/repos/org/repo/releases/latest", f"{G}/repos/org/repo/tags?per_page=1"]


def registrar_repo_a(fake: FakeTransporte, ficha=None, release=None, tags=None):
    fake.registrar(URLS_A[0], 200, ficha or FICHA, etag='"ficha-1"')
    fake.registrar(URLS_A[1], 200, RELEASE_V1 if release is None else release, etag='"rel-1"')
    fake.registrar(URLS_A[2], 200, TAGS_V1 if tags is None else tags, etag='"tags-1"')


def test_nueva_release_detectada(tmp_path, fake):
    registrar_repo_a(fake, release=dict(RELEASE_V1, tag_name="v2.0.0",
                                        html_url="https://github.com/org/repo/releases/tag/v2.0.0"))
    escribir_estado(tmp_path / "prev.json", {"org/repo": {"release": {"tag": "v0.9.0"}, "tag": {"nombre": "v0.9.0"},
                                                          "licencia": "Apache-2.0", "archivado": False}})
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(tmp_path / "prev.json")], REPOS_A)
    assert codigo == 0
    texto = informe.read_text(encoding="utf-8")
    assert "Nueva release" in texto and "v0.9.0" in texto and "v2.0.0" in texto
    assert "## Novedades" in texto and "org/repo" in texto


def test_nuevo_tag_detectado(tmp_path, fake):
    registrar_repo_a(fake, tags=[{"name": "v1.0.1", "commit": {"sha": "def456"}}])
    escribir_estado(tmp_path / "prev.json", {"org/repo": {"release": {"tag": "v1.0.0"}, "tag": {"nombre": "v1.0.0"},
                                                          "licencia": "Apache-2.0", "archivado": False}})
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(tmp_path / "prev.json")], REPOS_A)
    assert codigo == 0
    texto = informe.read_text(encoding="utf-8")
    assert "Nuevo tag" in texto and "v1.0.0" in texto and "v1.0.1" in texto


def test_cambio_de_licencia_alerta(tmp_path, fake):
    registrar_repo_a(fake, ficha=dict(FICHA, license={"spdx_id": "GPL-3.0"}))
    escribir_estado(tmp_path / "prev.json", {"org/repo": {"release": {"tag": "v1.0.0"}, "tag": {"nombre": "v1.0.0"},
                                                          "licencia": "Apache-2.0", "archivado": False}})
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(tmp_path / "prev.json")], REPOS_A)
    assert codigo == 0
    texto = informe.read_text(encoding="utf-8")
    assert "LICENCIA CAMBIADA" in texto
    assert "Apache-2.0" in texto and "GPL-3.0" in texto
    # Aviso adicional: la observada no coincide con la esperada de la auditoría.
    assert "no coincide con la esperada" in texto


def test_304_por_etag_no_redescarga(tmp_path, fake):
    # Primera consulta (sin estado): 200 + ETag, guarda caché y estado base.
    registrar_repo_a(fake)
    codigo1, _, _, _ = ejecutar(tmp_path, fake, ["--update-state"], REPOS_A)
    assert codigo1 == 0
    cache = tmp_path / "cache"
    assert cache.exists() and len(list(cache.glob("*.json"))) == 3
    # Segunda consulta: el cuerpo «vivo» cambia (v9.9.9) pero el ETag no → el
    # servidor responde 304 y la herramienta debe usar la CACHÉ, no re-descargar.
    fake.registrar(URLS_A[1], 200, dict(RELEASE_V1, tag_name="v9.9.9"), etag='"rel-1"', veces=1)
    codigo2, _, _, informe = ejecutar(tmp_path, fake, [], REPOS_A)
    assert codigo2 == 0
    texto = informe.read_text(encoding="utf-8")
    assert "v9.9.9" not in texto          # el cuerpo vivo NO se usó
    assert "v1.0.0" in texto              # el dato sale de la caché
    assert any("if-none-match" in h for _, h in fake.peticiones[3:])  # envió If-None-Match
    assert all(u != URLS_A[1] or h.get("if-none-match") == '"rel-1"' for u, h in fake.peticiones[3:])
    assert "304" in texto


def test_reintento_ante_429(tmp_path, fake):
    registrar_repo_a(fake)
    # La ficha falla una vez con 429 y luego responde 200: [429, 200].
    fake.registrar(URLS_A[0], 429, {"mensaje": "Límite de peticiones"}, veces=1)
    fake.registrar(URLS_A[0], 200, FICHA, etag='"ficha-1"', encolar=True)
    codigo, _, _, informe = ejecutar(tmp_path, fake, [], REPOS_A)
    assert codigo == 0
    assert fake.cuenta(URLS_A[0]) == 2    # 429 + reintento con éxito
    assert "org/repo" in informe.read_text(encoding="utf-8")


def test_agotamiento_de_max_requests(tmp_path, fake):
    repos = REPOS_A + [{"repo": "org/otro", "api": "github", "vigilar": ["release"], "licencia": "MIT",
                        "url": "https://github.com/org/otro"}]
    registrar_repo_a(fake)
    fake.registrar(f"{G}/repos/org/otro", 200, dict(FICHA, html_url="https://github.com/org/otro"))
    fake.registrar(f"{G}/repos/org/otro/releases/latest", 200, RELEASE_V1)
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--max-requests", "2"], repos)
    assert codigo == 0
    assert len(fake.peticiones) == 2      # no se pasó del tope
    texto = informe.read_text(encoding="utf-8")
    assert "límite" in texto.lower()      # lo no consultado queda registrado
    assert "org/otro" in texto            # y aparece en el informe como no consultado


def test_dry_run_no_escribe_nada(tmp_path, fake, capsys):
    registrar_repo_a(fake)
    codigo, _, r_state, r_informe = ejecutar(tmp_path, fake, ["--dry-run", "--update-state"], REPOS_A)
    assert codigo == 0
    assert not r_state.exists()           # ni state.json (aunque se pidiera --update-state)
    assert not r_informe.exists()         # ni el informe (--out se ignora)
    assert not (tmp_path / "cache").exists()  # ni la caché ETag
    salida = capsys.readouterr().out
    assert "Informe de vigilancia upstream" in salida  # el informe se muestra en pantalla
    assert "no se ha escrito nada" in salida


def test_update_state_solo_explicito(tmp_path, fake):
    registrar_repo_a(fake)
    # Sin la bandera: state.json NO se escribe.
    codigo1, _, r_state, _ = ejecutar(tmp_path, fake, [], REPOS_A)
    assert codigo1 == 0 and not r_state.exists()
    # Con la bandera: se escribe con los datos observados.
    codigo2, _, r_state, _ = ejecutar(tmp_path, fake, ["--update-state"], REPOS_A)
    assert codigo2 == 0 and r_state.exists()
    estado = json.loads(r_state.read_text(encoding="utf-8"))
    entrada = estado["repos"]["org/repo"]
    assert entrada["release"]["tag"] == "v1.0.0"
    assert entrada["tag"]["nombre"] == "v1.0.0"
    assert entrada["licencia"] == "Apache-2.0"
    assert entrada["archivado"] is False
    # Segunda ejecución con ese estado: sin novedades (comparación contra lo conocido).
    registrar_repo_a(fake)
    codigo3, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(r_state)], REPOS_A)
    assert codigo3 == 0
    assert "Sin novedades" in informe.read_text(encoding="utf-8")


def test_repo_archivado(tmp_path, fake):
    registrar_repo_a(fake, ficha=dict(FICHA, archived=True))
    escribir_estado(tmp_path / "prev.json", {"org/repo": {"release": {"tag": "v1.0.0"}, "tag": {"nombre": "v1.0.0"},
                                                          "licencia": "Apache-2.0", "archivado": False}})
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(tmp_path / "prev.json")], REPOS_A)
    assert codigo == 0
    texto = informe.read_text(encoding="utf-8")
    assert "REPO ARCHIVADO" in texto
    assert "⚠️ sí" in texto  # columna Archivado de la tabla de estado


def test_informe_contiene_las_secciones_esperadas(tmp_path, fake):
    registrar_repo_a(fake)
    escribir_estado(tmp_path / "prev.json", {"org/repo": {"release": {"tag": "v1.0.0"}, "tag": {"nombre": "v1.0.0"},
                                                          "licencia": "Apache-2.0", "archivado": False}})
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(tmp_path / "prev.json")], REPOS_A)
    assert codigo == 0
    texto = informe.read_text(encoding="utf-8")
    for seccion in ("# Informe de vigilancia upstream", "## Novedades", "## Estado", "## Errores y avisos",
                    "## Notas", "Fecha de consulta", "Licencia observada", "Licencia esperada", "Consulta",
                    "Sin novedades", "docs/updates/UPSTREAM-SYNC.md", "Ninguno:"):
        assert seccion in texto, f"Falta en el informe: {seccion}"
    assert "Nueva release" not in texto.split("## Estado")[0].split("## Novedades")[1]  # novedades vacías
    assert "| org/repo | GitHub |" in texto  # fila de la tabla de estado


def test_modelo_huggingface_lastmodified(tmp_path, fake):
    repos = [{"repo": "org/modelo", "api": "huggingface", "vigilar": ["lastModified"], "licencia": "Apache-2.0",
              "url": "https://huggingface.co/org/modelo"}]
    url_hf = f"{sync.HF_API}/org/modelo"
    fake.registrar(url_hf, 200, {"id": "org/modelo", "lastModified": "2026-12-13T10:00:00.000Z",
                                 "cardData": {"license": "apache-2.0"}, "sha": "a" * 40}, etag='"hf-1"')
    # Primera observación: base, sin novedades; registra lastModified con --update-state.
    codigo1, _, r_state, _ = ejecutar(tmp_path, fake, ["--update-state"], repos)
    assert codigo1 == 0
    estado = json.loads(r_state.read_text(encoding="utf-8"))
    assert estado["repos"]["org/modelo"]["last_modified"] == "2026-12-13T10:00:00.000Z"
    # El modelo se actualiza en HF: nueva fecha lastModified → novedad.
    fake.registrar(url_hf, 200, {"id": "org/modelo", "lastModified": "2026-12-14T09:00:00.000Z",
                                 "cardData": {"license": "apache-2.0"}, "sha": "b" * 40}, etag='"hf-2"')
    codigo2, _, _, informe = ejecutar(tmp_path, fake, ["--state", str(r_state)], repos)
    assert codigo2 == 0
    texto = informe.read_text(encoding="utf-8")
    assert "Actualización en Hugging Face" in texto
    assert "2026-12-13T10:00:00.000Z" in texto and "2026-12-14T09:00:00.000Z" in texto


def test_licencia_dual_esperada_no_falsa_alarma(tmp_path, fake):
    # koharu (MIT OR Apache-2.0): si GitHub observa solo una de las dos, no hay aviso.
    repos = [{"repo": "org/dual", "api": "github", "vigilar": ["release"], "licencia": "MIT OR Apache-2.0",
              "url": "https://github.com/org/dual"}]
    fake.registrar(f"{G}/repos/org/dual", 200, dict(FICHA, license={"spdx_id": "MIT"},
                                                    html_url="https://github.com/org/dual"))
    fake.registrar(f"{G}/repos/org/dual/releases/latest", 200, RELEASE_V1)
    codigo, _, _, informe = ejecutar(tmp_path, fake, [], repos)
    assert codigo == 0
    assert "no coincide con la esperada" not in informe.read_text(encoding="utf-8")


def test_only_filtra_y_valida(tmp_path, fake, capsys):
    repos = REPOS_A + [{"repo": "org/b", "api": "github", "vigilar": ["release"], "licencia": "MIT",
                        "url": "https://github.com/org/b"}]
    registrar_repo_a(fake)
    fake.registrar(f"{G}/repos/org/b", 200, dict(FICHA, html_url="https://github.com/org/b"))
    fake.registrar(f"{G}/repos/org/b/releases/latest", 200, RELEASE_V1)
    codigo, _, _, informe = ejecutar(tmp_path, fake, ["--only", "org/repo"], repos)
    assert codigo == 0
    texto = informe.read_text(encoding="utf-8")
    assert "org/repo" in texto and "org/b" not in texto
    # Un nombre desconocido en --only es un error, no una ejecución silenciosa.
    codigo2 = sync.main(["--repos", str(tmp_path / "repos.json"), "--state", str(tmp_path / "s2.json"),
                         "--cache-dir", str(tmp_path / "c2"), "--only", "org/inexistente"])
    assert codigo2 == 1
    assert "org/inexistente" in capsys.readouterr().err
