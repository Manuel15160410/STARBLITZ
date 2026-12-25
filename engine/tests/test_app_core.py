"""El motor con la aplicación de Rust DE VERDAD detrás (`starblitz-desktop --core`): datos, cola, descargas y servidor de modelos.

Se ejecuta si STARBLITZ_CORE apunta al ejecutable. Hugging Face y llama-server son simulados.
"""

import json
import os
import threading
import time
from pathlib import Path

import pytest
from conftest import CORE, app_core, make_fake_llama_dir, make_png
from fastapi.testclient import TestClient

from starblitz_engine.api.app import create_app
from starblitz_engine.api.context import Services
from starblitz_engine.core.app_services import AppJobManager, AppLlamaRuntime
from starblitz_engine.core.paths import DataPaths
from starblitz_engine.projects.schema import Region

pytestmark = pytest.mark.skipif(not CORE, reason="sin STARBLITZ_CORE (ejecutable de la app)")
MODEL = {"repo": "fake-org/Tiny-MT-GGUF", "file": "Tiny-Q4_K_M.gguf"}


class Bench:
    """Una app con su motor; `restart` simula cerrar y volver a abrir STARBLITZ."""

    def __init__(self, root: Path):
        self.root, self.llama = root, make_fake_llama_dir(root / "llama")

    def open(self):
        self.core = app_core(self.root / "app")
        self.process = self.core.__enter__()
        self.svc = Services.build(DataPaths(self.root / "app").ensure(), "t", self.llama)
        self.api = TestClient(create_app(self.svc), headers={"Authorization": "Bearer t"})
        return self

    def close(self):
        self.core.__exit__(None, None, None)

    def wait(self, job, until=("done", "error", "cancelled"), timeout=30):
        end = time.time() + timeout
        while time.time() < end:
            now = self.api.get(f"/api/jobs/{job['id']}").json()
            if now["status"] in until:
                return now
            time.sleep(0.05)
        raise AssertionError(f"sigue en {now}")


@pytest.fixture
def bench(tmp_path, hf_endpoint, monkeypatch):
    b = Bench(tmp_path).open()
    yield b
    b.close()


def analyzed_project(b, pages=2):
    pid = b.api.post("/api/projects", json={"name": "Obra ñ", "source_lang": "ja"}).json()["id"]
    files = [("files", (f"{i}.png", make_png((255 - i, 255, 255), text=str(i) * (i + 1)), "image/png")) for i in range(pages)]
    assert b.wait(b.api.post(f"/api/projects/{pid}/import", files=files).json())["status"] == "done"
    store = b.svc.store
    for page in store.pages(store.get(pid)):
        page.regions = [Region(id=f"r{page.index}", order=0, bbox=(60, 60, 340, 260), layout_box=(60, 60, 340, 260), source_text="手紙が来た", max_chars=60)]
        page.status = "analyzed"
        store.save_page(pid, page)
    return pid


def test_install_translate_and_free_memory(bench):
    assert isinstance(bench.svc.jobs, AppJobManager) and isinstance(bench.svc.runtime, AppLlamaRuntime)
    done = bench.wait(bench.api.post("/api/llm/install", json=MODEL).json())
    assert done["status"] == "done", done["error"]
    folder = next((bench.root / "app/models/llm").iterdir())
    assert (folder / "manifest.json").exists() and not list(folder.glob("*.part"))
    pid = analyzed_project(bench)
    job = bench.wait(bench.api.post(f"/api/projects/{pid}/process", json={"stages": ["translate"]}).json())
    assert job["status"] == "done", job["error"]
    pages = bench.api.get(f"/api/projects/{pid}").json()["pages"]
    assert [p["regions"][0]["translation"] for p in pages] == ["ES: 手紙が来た"] * 2
    status = bench.api.get("/api/llm/runtime").json()
    assert status["running"] and status["pid"]
    bench.api.post("/api/llm/unload")
    assert not bench.api.get("/api/llm/runtime").json()["running"] and not os.path.exists(f"/proc/{status['pid']}")


def test_closing_halfway_leaves_a_job_that_can_be_retried(bench, monkeypatch):
    bench.wait(bench.api.post("/api/llm/install", json=MODEL).json())
    pid = analyzed_project(bench)
    started, release = threading.Event(), threading.Event()

    def stuck(ctx, *_a, **_k):
        started.set()
        release.wait(20)
    monkeypatch.setattr(bench.svc.processor, "run", stuck)
    job = bench.api.post(f"/api/projects/{pid}/process", json={"stages": ["translate"], "force": True}).json()
    assert started.wait(5) and bench.api.post(f"/api/projects/{pid}/process", json={}).status_code == 409
    bench.close()
    release.set()
    bench.open()
    left = bench.api.get(f"/api/jobs/{job['id']}").json()
    assert left["status"] == "error" and left["retryable"] and "interrumpió" in left["error"]
    again = bench.wait(bench.api.post(f"/api/jobs/{job['id']}/retry").json())
    assert again["status"] == "done" and bench.api.get(f"/api/jobs/{job['id']}").status_code == 404
    assert bench.api.post(f"/api/jobs/{again['id']}/retry").status_code == 409


def test_pause_resume_and_cancel(bench):
    steps = []

    def work(ctx):
        while len(steps) < 400:
            ctx.check()
            steps.append(1)
            ctx.update(len(steps) / 400)
            time.sleep(0.01)
    job = bench.svc.jobs.submit("process", "x", work, pausable=True, params={}).public()
    bench.wait(job, ("running",))
    assert bench.api.post(f"/api/jobs/{job['id']}/pause").json() == {"paused": True}
    bench.wait(job, ("paused",))
    frozen = len(steps)
    time.sleep(0.3)
    assert len(steps) == frozen
    bench.api.post(f"/api/jobs/{job['id']}/resume")
    bench.wait(job, ("running",))
    bench.api.post(f"/api/jobs/{job['id']}/cancel")
    ended = bench.wait(job)
    assert ended["status"] == "cancelled" and len(steps) < 400 and bench.api.delete(f"/api/jobs/{job['id']}").json() == {"dismissed": True}


def test_failed_download_explains_itself_and_retries(bench, fake_hf_server):
    fake_hf_server[0].STATE["corrupt"].add(MODEL["file"])
    failed = bench.wait(bench.api.post("/api/llm/install", json=MODEL).json())
    assert failed["status"] == "error" and "corrupta" in failed["error"] and failed["retryable"]
    fake_hf_server[0].STATE["corrupt"].clear()
    assert bench.wait(bench.api.post(f"/api/jobs/{failed['id']}/retry").json())["status"] == "done"


def test_the_queue_adds_no_noticeable_delay(bench):
    start = time.time()
    for i in range(30):
        assert bench.wait(bench.svc.jobs.submit("x", "x", lambda ctx: ctx.update(0.5, force=True)).public())["status"] == "done"
    assert time.time() - start < 6
    assert json.loads(json.dumps(bench.api.get("/api/jobs").json()))[0]["status"] == "done"
