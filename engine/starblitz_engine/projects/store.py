"""Persistencia de proyectos: datos en SQLite (`core/database.py`) e imágenes en disco. Segura ante concurrencia."""

from __future__ import annotations

import io
import json
import logging
import shutil
import sqlite3
import threading
import time
from collections import defaultdict
from pathlib import Path

from PIL import Image
from pydantic import ValidationError as PydanticError

from ..core.database import Database
from ..core.errors import NotFoundError
from ..core.fsutil import atomic_write_bytes
from ..core.ids import new_id, validate_id
from .schema import Page, Project, Region, Series, now
from .series import apply_edits, join_memory

log = logging.getLogger(__name__)

THUMB_WIDTH = 360
LEGACY_SERIES = "_series"  # carpeta de las versiones que guardaban las series en archivos


class ProjectStore:
    def __init__(self, root: Path, db: Database | None = None):
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True)
        self._locks: dict[str, threading.RLock] = defaultdict(threading.RLock)
        self._guard = threading.Lock()
        self.db = db or Database(root / "library.db")
        self._import_files()
        if self.db.recovered:
            self._adopt_orphans()

    def lock(self, project_id: str) -> threading.RLock:
        with self._guard:
            return self._locks[project_id]

    # -- rutas --------------------------------------------------------------
    def project_dir(self, project_id: str) -> Path:
        return self.root / validate_id(project_id, "proyecto")

    def page_dir(self, project_id: str, page_id: str) -> Path:
        return self.project_dir(project_id) / "pages" / validate_id(page_id, "página")

    def original_path(self, project_id: str, page: Page) -> Path:
        return self.page_dir(project_id, page.id) / f"original.{page.ext}"

    def thumb_path(self, project_id: str, page_id: str) -> Path:
        return self.page_dir(project_id, page_id) / "thumb.webp"

    def mask_path(self, project_id: str, page_id: str) -> Path:
        return self.page_dir(project_id, page_id) / "mask.png"

    def clean_path(self, project_id: str, page_id: str) -> Path:
        return self.page_dir(project_id, page_id) / "clean.png"

    def clean_thumb(self, project_id: str, page_id: str) -> Path | None:
        """Miniatura de la página reconstruida (se genera al pedirla y se renueva si la imagen limpia cambia)."""
        src = self.clean_path(project_id, page_id)
        if not src.exists():
            return None
        dst = self.page_dir(project_id, page_id) / "thumb-clean.webp"
        if not dst.exists() or dst.stat().st_mtime < src.stat().st_mtime:
            self._write_thumb(dst, src.read_bytes())
        return dst

    # -- datos de versiones anteriores ----------------------------------------
    def _import_files(self) -> None:
        """Pasa a la base de datos los proyectos y series guardados en archivos JSON. Los archivos no se modifican ni se borran."""
        known = {i for (i,) in self.db.all("SELECT id FROM series")}
        for f in sorted((self.root / LEGACY_SERIES).glob("*.json")):
            if f.stem not in known:
                try:
                    self._put_series(Series.model_validate_json(f.read_bytes()))
                except (OSError, PydanticError) as exc:
                    log.warning("Serie no importada: %s (%s)", f.name, type(exc).__name__)
        known = {i for (i,) in self.db.all("SELECT id FROM projects")}
        for f in sorted(self.root.glob("*/project.json")):
            if f.parent.name in known:
                continue
            try:
                self._import_project(f.parent)
            except (OSError, PydanticError, sqlite3.IntegrityError) as exc:  # se reintenta en el próximo arranque
                log.warning("Proyecto no importado: %s (%s)", f.parent.name, type(exc).__name__)

    def _import_project(self, folder: Path) -> None:
        text = (folder / "project.json").read_text(encoding="utf-8", errors="replace")
        project = Project.model_validate_json(text)
        with self.db.transaction():
            self._put_project(folder.name, project.name, project.series_id, project.updated, project.model_copy(update={"id": folder.name}).model_dump_json())
            for page_id in project.page_ids:
                f = folder / "pages" / validate_id(page_id, "página") / "page.json"
                if f.exists():  # tal cual, aunque esté dañada: se verá con su error y se podrá rehacer
                    raw = f.read_text(encoding="utf-8", errors="replace")
                    try:
                        page = Page.model_validate_json(raw)
                        status, updated = page.status, page.updated
                    except PydanticError:
                        status, updated = "error", project.updated
                    self._put_page(folder.name, page_id, status, updated, raw)
            if (folder / "run.json").exists():
                self.db.run("INSERT INTO runs (project_id, data) VALUES (?, ?)", (folder.name, (folder / "run.json").read_text(encoding="utf-8", errors="replace")))
        log.info("Proyecto importado a la base de datos: %s (%d páginas)", folder.name, len(project.page_ids))

    def _adopt_orphans(self) -> None:
        """Tras recuperar una copia antigua puede haber carpetas con imágenes sin su proyecto: se crean de nuevo para poder procesarlas."""
        known = {i for (i,) in self.db.all("SELECT id FROM projects")}
        for folder in sorted(self.root.glob("*/pages")):
            project_id = folder.parent.name
            pages = sorted((d for d in folder.iterdir() if any(d.glob("original.*"))), key=lambda d: min(f.stat().st_mtime_ns for f in d.glob("original.*")))
            if project_id in known or not pages:
                continue
            project = Project(id=project_id, name=f"Recuperado {project_id[-4:]}", page_ids=[d.name for d in pages], cover_page_id=pages[0].name)
            self._put_project(project.id, project.name, "", project.updated, project.model_dump_json())

    # -- proyectos ----------------------------------------------------------
    def list(self) -> list[dict]:
        out = []
        for project_id, data in self.db.all("SELECT id, data FROM projects ORDER BY id"):
            try:
                out.append(self.summary(Project.model_validate_json(data)))
            except Exception as exc:  # un proyecto dañado no puede ocultar los demás
                log.warning("Proyecto ilegible ignorado: %s (%s)", project_id, type(exc).__name__)
        out.sort(key=lambda p: p["updated"], reverse=True)
        return out

    def summary(self, project: Project) -> dict:
        pages = self.pages(project)
        regions = [r for p in pages for r in p.regions]
        review = sum(1 for r in regions if r.status == "review")
        translated = sum(1 for r in regions if r.translation.strip())
        return {
            "id": project.id,
            "name": project.name,
            "created": project.created,
            "updated": project.updated,
            "source_lang": project.source_lang,
            "series_id": project.series_id,
            "series_name": self._series_name(project.series_id),
            "detected_lang": project.detected_lang,
            "target_variant": project.target_variant,
            "page_count": len(pages),
            "cover_page_id": project.cover_page_id or (project.page_ids[0] if project.page_ids else None),
            "regions": len(regions),
            "translated": translated,
            "review": review,
            "approved_pages": sum(1 for p in pages if p.approved),
            "cleaned_pages": sum(1 for p in pages if p.has_clean),
            "last_job": project.last_job,
        }

    def create(self, project: Project) -> Project:
        d = self.project_dir(project.id)
        (d / "pages").mkdir(parents=True, exist_ok=False)
        self.save(project)
        return project

    def new_project_id(self) -> str:
        while True:
            pid = new_id("p")
            if not self.project_dir(pid).exists():
                return pid

    def get(self, project_id: str) -> Project:
        row = self.db.one("SELECT data FROM projects WHERE id = ?", (validate_id(project_id, "proyecto"),))
        if not row:
            raise NotFoundError("el proyecto")
        project = Project.model_validate_json(row[0])
        if project.series_id:
            if not self._series_exists(project.series_id):
                project.series_id = ""  # la serie ya no existe: el capítulo sigue con su propia copia
            elif series := self._read_series(project.series_id):
                self._load_memory(project, series)
        return project

    def save(self, project: Project) -> None:
        with self.db.transaction():  # el proyecto y la memoria de su serie se guardan juntos o no se guardan
            if project.series_id:
                self._share_memory(project)
            project.updated = now()
            self._put_project(project.id, project.name, project.series_id, project.updated, project.model_dump_json())

    def _put_project(self, project_id: str, name: str, series_id: str, updated: float, data: str) -> None:
        self.db.run("INSERT INTO projects (id, name, series_id, updated, data) VALUES (?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                    "name = excluded.name, series_id = excluded.series_id, updated = excluded.updated, data = excluded.data",
                    (project_id, name, series_id, updated, data))

    def delete(self, project_id: str) -> None:
        d = self.project_dir(project_id)
        with self.lock(project_id):
            (d / "project.json").unlink(missing_ok=True)  # si no, se volvería a importar
            if not self.db.run("DELETE FROM projects WHERE id = ?", (project_id,)):
                raise NotFoundError("el proyecto")
            shutil.rmtree(d, ignore_errors=True)

    # -- ejecución ----------------------------------------------------------
    def load_run(self, project_id: str) -> dict | None:
        row = self.db.one("SELECT data FROM runs WHERE project_id = ?", (validate_id(project_id, "proyecto"),))
        try:
            data = json.loads(row[0]) if row else None
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def save_run(self, project_id: str, data: dict) -> None:
        self.db.run("INSERT INTO runs (project_id, data) VALUES (?, ?) ON CONFLICT (project_id) DO UPDATE SET data = excluded.data",
                    (project_id, json.dumps(data, ensure_ascii=False)))

    # -- series -------------------------------------------------------------
    def _series_exists(self, series_id: str) -> bool:
        return self.db.one("SELECT 1 FROM series WHERE id = ?", (validate_id(series_id, "identificador de la serie"),)) is not None

    def _put_series(self, series: Series) -> None:
        self.db.run("INSERT INTO series (id, name, updated, data) VALUES (?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                    "name = excluded.name, updated = excluded.updated, data = excluded.data",
                    (series.id, series.name, series.updated, series.model_dump_json()))

    def _read_series(self, series_id: str) -> Series | None:
        """`None` si no existe o está dañada: el capítulo sigue con su propia copia y los datos dañados no se tocan."""
        row = self.db.one("SELECT data FROM series WHERE id = ?", (validate_id(series_id, "identificador de la serie"),))
        try:
            return Series.model_validate_json(row[0]) if row else None
        except PydanticError as exc:
            log.warning("Serie ilegible: %s (%s)", series_id, type(exc).__name__)
            return None

    def _series_name(self, series_id: str) -> str:
        series = self._read_series(series_id) if series_id else None
        return series.name if series else ""

    @staticmethod
    def _load_memory(project: Project, series: Series) -> None:
        copy = series.model_copy(deep=True)
        project.characters, project.glossary = copy.characters, copy.glossary
        project._series_base = (series.id, series.characters, series.glossary)

    def _share_memory(self, project: Project) -> None:
        # Orden de bloqueo: siempre proyecto y después serie.
        with self.lock(f"series/{project.series_id}"):
            series = self._read_series(project.series_id)
            if series is None:
                return
            base = project._series_base
            if base and base[0] == series.id:
                characters = apply_edits(series.characters, base[1], project.characters)
                glossary = apply_edits(series.glossary, base[2], project.glossary)
            else:  # acaba de entrar en la serie
                characters, glossary = join_memory(series.characters, project.characters), join_memory(series.glossary, project.glossary)
            if (characters, glossary) != (series.characters, series.glossary):
                series = series.model_copy(update={"characters": characters, "glossary": glossary, "updated": now()}, deep=True)
                self._put_series(series)
            self._load_memory(project, series)

    def _all_series(self) -> list[Series]:
        return [s for (sid,) in self.db.all("SELECT id FROM series ORDER BY id") if (s := self._read_series(sid))]

    def list_series(self) -> list[dict]:
        used = [p["series_id"] for p in self.list()]
        out = [{"id": s.id, "name": s.name, "project_count": used.count(s.id), "characters": len(s.characters), "glossary": len(s.glossary)}
               for s in self._all_series()]
        return sorted(out, key=lambda s: s["name"].lower())

    def create_series(self, name: str) -> Series:
        """Crea la serie, o devuelve la que ya tiene ese nombre."""
        name = name.strip()
        with self.lock("series"):
            for s in self._all_series():
                if s.name.lower() == name.lower():
                    return s
            series = Series(id=new_id("s"), name=name)
            self._put_series(series)
            return series

    def require_series(self, series_id: str) -> None:
        if self._read_series(series_id) is None:
            raise NotFoundError("la serie")

    def delete_series(self, series_id: str) -> None:
        """Disuelve la serie: los capítulos se conservan, cada uno con una copia de la memoria común."""
        if not self._series_exists(series_id):
            raise NotFoundError("la serie")
        for (project_id,) in self.db.all("SELECT id FROM projects WHERE series_id = ?", (series_id,)):
            with self.lock(project_id):
                project = self.get(project_id)
                project.series_id = ""
                self.save(project)
        (self.root / LEGACY_SERIES / f"{series_id}.json").unlink(missing_ok=True)  # si no, se volvería a importar
        self.db.run("DELETE FROM series WHERE id = ?", (series_id,))

    # -- páginas ------------------------------------------------------------
    def _raw_page(self, project_id: str, page_id: str) -> str | None:
        row = self.db.one("SELECT data FROM pages WHERE project_id = ? AND id = ?", (validate_id(project_id, "proyecto"), validate_id(page_id, "página")))
        return row[0] if row else None

    def _read_page(self, project_id: str, page_id: str) -> tuple[Page | None, dict]:
        """La página y sus datos en bruto; la página es ``None`` si no se puede leer entera."""
        try:
            data = json.loads(self._raw_page(project_id, page_id) or "null")
        except ValueError as exc:
            log.warning("Página ilegible en %s: %s (%s)", project_id, page_id, type(exc).__name__)
            return None, {}
        if not isinstance(data, dict):
            return None, {}
        try:
            return Page.model_validate(data), data
        except PydanticError as exc:
            log.warning("Página con datos no válidos en %s: %s (%d)", project_id, page_id, exc.error_count())
            return None, data

    def get_page(self, project_id: str, page_id: str) -> Page:
        """Una página ilegible no falla: se devuelve en estado «error», con lo que se pueda rescatar, para rehacerla o eliminarla."""
        page, data = self._read_page(project_id, page_id)
        return page or self._rebuild_page(project_id, page_id, data)

    def _rebuild_page(self, project_id: str, page_id: str, data: dict) -> Page:
        row = self.db.one("SELECT data FROM projects WHERE id = ?", (project_id,))
        listed = Project.model_validate_json(row[0]).page_ids if row else []
        if page_id not in listed:
            raise NotFoundError("la página")
        regions = []
        for raw in data.get("regions") if isinstance(data.get("regions"), list) else []:
            try:
                regions.append(Region.model_validate(raw))
            except PydanticError:
                continue
        index = listed.index(page_id)
        original = next(iter(sorted(self.page_dir(project_id, page_id).glob("original.*"))), None)
        size = (800, 1200)
        if original:
            try:
                with Image.open(original) as im:
                    size = im.size
            except OSError:
                pass  # también está dañada la imagen: al procesar se avisará en esta página
        if original is None:
            error = "No se encuentra la imagen de esta página. Elimínala y vuelve a importarla."
        else:
            error = "Los datos de esta página están dañados. Su imagen se conserva: procesa el proyecto para rehacerla."
            if regions:
                error += f" Se {'rescató 1 texto' if len(regions) == 1 else f'rescataron {len(regions)} textos'}."
        name = data.get("filename")
        page = Page(id=page_id, index=index, filename=name if isinstance(name, str) else f"Página {index + 1}",
                    ext=original.suffix[1:] if original else "png", width=size[0], height=size[1], sha1="", dhash="",
                    regions=regions, status="error", error=error)
        page._damaged = True
        return page

    def save_page(self, project_id: str, page: Page) -> None:
        if page._damaged and (raw := self._raw_page(project_id, page.id)) is not None:
            atomic_write_bytes(self.page_dir(project_id, page.id) / f"page.damaged-{time.time_ns()}.json", raw.encode("utf-8"))
        page.updated = now()
        self._put_page(project_id, page.id, page.status, page.updated, page.model_dump_json())
        page._damaged = False

    def _put_page(self, project_id: str, page_id: str, status: str, updated: float, data: str) -> None:
        self.db.run("INSERT INTO pages (project_id, id, status, updated, data) VALUES (?, ?, ?, ?, ?) ON CONFLICT (project_id, id) DO UPDATE SET "
                    "status = excluded.status, updated = excluded.updated, data = excluded.data", (project_id, page_id, status, updated, data))

    def pages(self, project: Project) -> list[Page]:
        return [self.get_page(project.id, pid) for pid in project.page_ids]

    def add_page(self, project: Project, data: bytes, ext: str, filename: str, width: int, height: int,
                 sha1: str, dhash: str, duplicate_of: str | None) -> Page:
        page_id = new_id("g")
        d = self.page_dir(project.id, page_id)
        d.mkdir(parents=True, exist_ok=False)
        atomic_write_bytes(d / f"original.{ext}", data)
        page = Page(id=page_id, index=len(project.page_ids), filename=filename, ext=ext, width=width, height=height,
                    sha1=sha1, dhash=dhash, duplicate_of=duplicate_of)
        self._write_thumb(d / "thumb.webp", data)
        self.save_page(project.id, page)
        project.page_ids.append(page_id)
        return page

    def delete_page(self, project: Project, page_id: str) -> None:
        if page_id not in project.page_ids:
            raise NotFoundError("la página")
        project.page_ids.remove(page_id)
        self.db.run("DELETE FROM pages WHERE project_id = ? AND id = ?", (project.id, page_id))
        shutil.rmtree(self.page_dir(project.id, page_id), ignore_errors=True)
        if project.cover_page_id == page_id:
            project.cover_page_id = None
        self.reindex(project)

    def reorder(self, project: Project, ordered_ids: list[str]) -> None:
        if sorted(ordered_ids) != sorted(project.page_ids):
            from ..core.errors import ValidationError

            raise ValidationError("invalid_order", "El nuevo orden debe contener exactamente las mismas páginas.")
        project.page_ids = list(ordered_ids)
        self.reindex(project)

    def reindex(self, project: Project) -> None:
        for i, pid in enumerate(project.page_ids):
            page = self.get_page(project.id, pid)
            if page.index != i and not page._damaged:  # el orden de una dañada sale del proyecto, sin tocar su archivo
                page.index = i
                self.save_page(project.id, page)

    def update_region(self, project_id: str, page_id: str, region_id: str, patch: dict) -> Region:
        with self.lock(project_id):
            page = self.get_page(project_id, page_id)
            for i, r in enumerate(page.regions):
                if r.id == region_id:
                    merged = r.model_dump()
                    merged.update({k: v for k, v in patch.items() if v is not None})
                    if "translation" in patch and patch.get("status") is None and r.status != "approved":
                        merged["status"] = "edited"
                    merged["updated"] = now()
                    page.regions[i] = Region.model_validate(merged)
                    page.regions.sort(key=lambda x: x.order)
                    self.save_page(project_id, page)
                    return page.regions[[x.id for x in page.regions].index(region_id)]
        raise NotFoundError("el texto")

    @staticmethod
    def _write_thumb(path: Path, data: bytes) -> None:
        with Image.open(io.BytesIO(data)) as im:
            im = im.convert("RGB")
            ratio = THUMB_WIDTH / im.width
            im = im.resize((THUMB_WIDTH, max(1, int(im.height * ratio))), Image.Resampling.LANCZOS) if ratio < 1 else im
            buf = io.BytesIO()
            im.save(buf, "WEBP", quality=82, method=4)
        atomic_write_bytes(path, buf.getvalue())
