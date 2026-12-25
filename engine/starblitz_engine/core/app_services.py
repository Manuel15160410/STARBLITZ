"""Lo que el motor delega en la aplicación de escritorio (Rust): cola de trabajos, descargas y servidor de modelos.

Cada clase tiene la misma interfaz que su equivalente para el motor suelto (`core/jobs.py`, `core/download.py`, `llm/runtime.py`).
"""

from __future__ import annotations

import contextlib
import logging
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from ..llm.runtime import Endpoint, LlamaRuntime
from .download import ProgressFn, download_error
from .errors import CancelledError
from .jobs import EventBus, Job, JobManager, Lane
from .storage import AppStorage, StorageError

log = logging.getLogger(__name__)

_FIELDS = ("kind", "title", "project_id", "lane", "status", "progress", "stage", "message", "result", "error", "created", "started",
           "finished", "eta_s", "detail", "pausable", "params")


class AppJobManager(JobManager):
    """La cola la lleva `jobs.rs`. Aquí quedan las funciones a ejecutar y el aviso a la interfaz."""

    def __init__(self, bus: EventBus, app: AppStorage):
        self._app = app
        self._ask("reset")  # lo que quedara a medias de un motor anterior
        super().__init__(bus)

    def _ask(self, op: str, **fields):
        return self._app.ask({"jobs": {"op": op, **fields}})

    def _sync(self, data: dict | None) -> Job | None:
        """El trabajo local al día con lo que dice la aplicación."""
        if data is None:
            return None
        job = self._jobs.get(data["id"]) or Job(id=data["id"], kind="", title="")
        for f in _FIELDS:
            if f in data:
                setattr(job, f, data[f])
        return job

    # -- alta y ejecución ----------------------------------------------------------
    def _add(self, job: Job, fn) -> Job:
        with self._lock:  # quien ejecuta espera a que la función esté apuntada
            data = self._ask("submit", kind=job.kind, title=job.title, project_id=job.project_id, lane=job.lane, pausable=job.pausable, params=job.params)
            job.id = data["id"]
            self._jobs[job.id], self._fns[job.id] = job, fn
            return self._sync(data)

    def _next(self, lane: Lane) -> tuple[Job, Callable] | None:
        try:
            data = self._ask("next", lane=lane, wait_s=20)
        except StorageError:
            time.sleep(1)
            return None
        if data is None:
            return None
        with self._lock:
            job, fn = self._sync(data), self._fns.pop(data["id"], None)
        if fn is None:
            self._ask("finish", id=data["id"], status="error", result=None, error="El motor ya no tiene este trabajo. Vuelve a lanzarlo.")
            return None
        return job, fn

    def _emit(self, job: Job) -> None:
        if job.status in ("running", "paused"):
            self._ask("update", id=job.id, paused=job.status == "paused", progress=job.progress, stage=job.stage, message=job.message,
                      eta_s=job.eta_s, detail=job.detail)
        self._publish(job)

    def _ended(self, job: Job) -> None:
        self._ask("finish", id=job.id, status=job.status, result=job.result, error=job.error)
        with self._lock:
            self._jobs.pop(job.id, None)  # el historial está en la aplicación
        self._publish(job)

    # -- consulta y control ------------------------------------------------------------
    def get(self, job_id: str) -> Job | None:
        return self._sync(self._ask("get", id=job_id))

    def _all(self) -> list[Job]:
        return [self._sync(d) for d in self._ask("list", project_id=None)]

    def _change(self, op: str, job_id: str) -> Job | None:
        job = self._sync(self._ask(op, id=job_id))
        if job:
            self._publish(job)
        return job

    def cancel(self, job_id: str) -> bool:
        job = self._change("cancel", job_id)
        if job:
            job.cancel.set()
        return job is not None

    def pause(self, job_id: str) -> bool:
        job = self._change("pause", job_id)
        if job:
            job.running.clear()
        return job is not None

    def resume(self, job_id: str) -> bool:
        job = self._change("resume", job_id)
        if job:
            job.running.set()
        return job is not None

    def dismiss(self, job_id: str) -> bool:
        return self._ask("dismiss", id=job_id) is not None


def app_download(app: AppStorage) -> Callable[..., Path]:
    """`download_file` hecho por la aplicación (`downloads.rs`)."""

    def download(urls, dest: Path, *, expected_size: int = 0, sha256: str | None = None, headers: dict[str, str] | None = None,
                 progress: ProgressFn | None = None, cancel: threading.Event | None = None,
                 wait_if_paused: Callable[..., None] | None = None) -> Path:
        def ask(op: str, **fields):
            return app.ask({"download": {"op": op, **fields}})

        job = ask("start", urls=list(urls), dest=str(dest.resolve()), size=expected_size, sha256=sha256, headers=headers or {})
        cancel = cancel or threading.Event()
        while True:
            state = ask("status", id=job)
            if progress and state["done"]:
                progress(state["done"], state["total"] or expected_size or state["done"])
            if state["state"] == "done":
                return dest
            if state["state"] == "cancelled":
                raise CancelledError()
            if state["state"] == "failed":
                raise download_error(state["code"], dest.name)
            if cancel.wait(0.25):
                ask("cancel", id=job)
                continue
            if wait_if_paused:
                try:
                    wait_if_paused(lambda: ask("pause", id=job))
                except CancelledError:
                    cancel.set()  # la vuelta siguiente la cancela
                ask("resume", id=job)
    return download


class AppLlamaRuntime(LlamaRuntime):
    """`llama-server` lo arranca, vigila y cierra la aplicación (`model_server.rs`). Aquí se decide con qué modelo y opciones."""

    def __init__(self, library, settings, logs_dir: Path, bin_dir: Path | None, app: AppStorage):
        super().__init__(library, settings, logs_dir, bin_dir)
        self._app = app

    def _ask(self, op: str, **fields):
        return self._app.ask({"model_server": {"op": op, **fields}})

    def running_model(self) -> str | None:
        s = self._ask("status")
        return s["model"] if s["state"] == "ready" else None

    def status(self) -> dict:
        s = self._ask("status")
        running = s["state"] == "ready"
        return {"available": self.available(), "running": running, "model": s["model"] if running else None, "pid": s["pid"],
                "uptime_s": s["uptime_s"], "idle_s": s["idle_s"], "flags": s["flags"] if running else [], "error": self._last_error,
                "log_tail": self.log_tail(12)}

    @contextlib.contextmanager
    def use(self, model_id: str, cancel: threading.Event | None = None) -> Iterator[Endpoint]:
        endpoint = self.ensure(model_id, cancel)
        self._ask("use", delta=1)
        try:
            yield endpoint
        finally:
            self._ask("use", delta=-1)

    def _current(self, model_id: str) -> Endpoint | None:
        s = self._ask("status")
        return Endpoint(s["url"], s["key"], model_id) if s["state"] == "ready" and s["model"] == model_id else None

    def _start(self, exe: Path, model_id: str, cancel: threading.Event) -> Endpoint:
        levels = [self._command(exe, model_id, "{port}", "{key}", level)[1:] for level in ("full", "basic", "bare")]
        log.info("Iniciando llama-server con %s", model_id)
        self._ask("start", exe=str(exe), model=model_id, levels=levels, log=str(self.log_path.resolve()), idle_s=self._idle_limit_s())
        while (state := self._ask("status")["state"]) == "starting":
            if cancel.wait(0.2):
                self.stop()
                raise CancelledError()
        if state == "ready" and (endpoint := self._current(model_id)):
            self._last_error = ""
            return endpoint
        raise self._start_failed(self._failure_reason())

    def stop(self) -> None:
        self._ask("stop")


__all__ = ["AppJobManager", "AppLlamaRuntime", "app_download"]
