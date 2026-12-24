"""Servicios compartidos por las rutas de la API."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..core.app_services import AppJobManager, AppLlamaRuntime, app_download
from ..core.database import Database
from ..core.download import download_file
from ..core.jobs import EventBus, JobManager
from ..core.paths import DataPaths
from ..core.storage import AppStorage
from ..core.settings import SettingsStore
from ..llm.library import LLMLibrary
from ..llm.runtime import LlamaRuntime
from ..models.manager import ModelManager
from ..pipeline.processor import Processor
from ..projects.store import ProjectStore


@dataclass
class Services:
    paths: DataPaths
    token: str
    settings: SettingsStore
    store: ProjectStore
    models: ModelManager
    library: LLMLibrary
    runtime: LlamaRuntime
    bus: EventBus
    jobs: JobManager
    processor: Processor
    port: int = 0

    @classmethod
    def build(cls, paths: DataPaths, token: str, llama_dir: Path | None = None) -> "Services":
        app = AppStorage.from_environment()
        db = app or Database(paths.database)
        download = app_download(app) if app else download_file
        settings = SettingsStore(paths.settings_file, db)
        store = ProjectStore(paths.projects, db)
        models = ModelManager(paths.models, download)
        library = LLMLibrary(paths.models / "llm", download)
        runtime = AppLlamaRuntime(library, settings, paths.logs, llama_dir, app) if app else LlamaRuntime(library, settings, paths.logs, llama_dir)
        bus = EventBus()
        return cls(paths=paths, token=token, settings=settings, store=store, models=models, library=library,
                   runtime=runtime, bus=bus, jobs=AppJobManager(bus, app) if app else JobManager(bus),
                   processor=Processor(store, models, settings, library, runtime, bus.publish))

    def shutdown(self) -> None:
        self.runtime.shutdown()
        self.store.db.close()
