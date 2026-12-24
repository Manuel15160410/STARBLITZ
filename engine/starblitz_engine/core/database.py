"""Base de datos local (SQLite) para usar el motor sin la aplicación de escritorio; con ella, la lleva Rust (`storage.rs`).

Series, proyectos, páginas, ejecuciones y ajustes. Las imágenes siguen en disco.

Todo depende de un solo archivo, así que al abrirlo se comprueba, se guarda una copia cada cierto tiempo y, si está dañado, se
recupera la última copia sana. El archivo dañado nunca se borra.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import closing
from pathlib import Path

from .errors import AppError
from .storage import Storage, StorageError

log = logging.getLogger(__name__)

SCHEMA_VERSION = 2
BACKUPS_KEPT = 5
BACKUP_EVERY_S = 3600
_DAMAGED = {sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB}

# `data` guarda el documento completo (validado por `projects/schema.py`); las demás columnas son para buscar y ordenar.
_SCHEMA = """
CREATE TABLE settings (key TEXT PRIMARY KEY, data TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE series (id TEXT PRIMARY KEY, name TEXT NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL) WITHOUT ROWID;
CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, series_id TEXT NOT NULL DEFAULT '', updated REAL NOT NULL, data TEXT NOT NULL);
CREATE INDEX projects_series ON projects (series_id);
CREATE TABLE pages (project_id TEXT NOT NULL REFERENCES projects (id) ON DELETE CASCADE, id TEXT NOT NULL, status TEXT NOT NULL,
                    updated REAL NOT NULL, data TEXT NOT NULL, PRIMARY KEY (project_id, id));
CREATE TABLE runs (project_id TEXT PRIMARY KEY REFERENCES projects (id) ON DELETE CASCADE, data TEXT NOT NULL);
"""
# La cola solo se guarda con la aplicación (`jobs.rs`); la tabla se crea igual para que el esquema sea el mismo.
_JOBS = """
CREATE TABLE jobs (id TEXT PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL) WITHOUT ROWID;
"""




def _put(table: str, keys: tuple[str, ...], *columns: str) -> tuple[str, tuple[str, ...]]:
    names = (*keys, *columns)
    return (f"INSERT INTO {table} ({', '.join(names)}) VALUES ({', '.join('?' * len(names))}) ON CONFLICT ({', '.join(keys)}) "
            f"DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in columns)}", names)


# Las mismas operaciones que `Read` y `Write` en `apps/desktop/src-tauri/src/storage.rs`: (SQL, campos, ¿lista?).
_READS = {
    "setting": ("SELECT data FROM settings WHERE key = ?", ("key",), False),
    "series": ("SELECT data FROM series WHERE id = ?", ("id",), False),
    "all_series": ("SELECT id, data FROM series ORDER BY id", (), True),
    "project": ("SELECT data FROM projects WHERE id = ?", ("id",), False),
    "all_projects": ("SELECT id, data FROM projects ORDER BY id", (), True),
    "projects_in_series": ("SELECT id, data FROM projects WHERE series_id = ? ORDER BY id", ("series_id",), True),
    "page": ("SELECT data FROM pages WHERE project_id = ? AND id = ?", ("project_id", "id"), False),
    "run": ("SELECT data FROM runs WHERE project_id = ?", ("project_id",), False),
}
_WRITES = {
    "put_setting": _put("settings", ("key",), "data"),
    "put_series": _put("series", ("id",), "name", "updated", "data"),
    "delete_series": ("DELETE FROM series WHERE id = ?", ("id",)),
    "put_project": _put("projects", ("id",), "name", "series_id", "updated", "data"),
    "delete_project": ("DELETE FROM projects WHERE id = ?", ("id",)),
    "put_page": _put("pages", ("project_id", "id"), "status", "updated", "data"),
    "delete_page": ("DELETE FROM pages WHERE project_id = ? AND id = ?", ("project_id", "id")),
    "put_run": _put("runs", ("project_id",), "data"),
}


class Database(Storage):
    def __init__(self, path: Path):
        super().__init__()
        self.path = path
        self.backups = path.parent / "backups"
        self._lock = threading.RLock()
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = self._open()
        except sqlite3.DatabaseError as exc:
            if (getattr(exc, "sqlite_errorcode", 0) & 0xFF) not in _DAMAGED:
                raise  # bloqueada, sin permisos o disco lleno: no está dañada y no se toca
            self._recover()
            self._db = self._open()
        self._backup_if_due()

    # -- apertura ---------------------------------------------------------------
    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None, check_same_thread=False)
        try:
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA synchronous = FULL")  # un apagón no pierde lo ya guardado
            db.execute("PRAGMA foreign_keys = ON")
            problem = db.execute("PRAGMA quick_check(1)").fetchone()[0]
            if problem != "ok":
                error = sqlite3.DatabaseError(problem)
                error.sqlite_errorcode = sqlite3.SQLITE_CORRUPT
                raise error
            self._migrate(db)
            return db
        except BaseException:
            db.close()
            raise

    @staticmethod
    def _migrate(db: sqlite3.Connection) -> None:
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise AppError("newer_data", "Tus datos se guardaron con una versión más nueva de STARBLITZ. Actualiza la aplicación para abrirlos.", 409)
        if version < SCHEMA_VERSION:
            steps = " ".join([_SCHEMA, _JOBS][version:])
            db.executescript(f"BEGIN IMMEDIATE; {steps} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")

    def close(self) -> None:
        with self._lock:
            self._db.close()

    # -- copias y recuperación -----------------------------------------------------
    def _copies(self) -> list[Path]:
        return sorted(self.backups.glob(f"{self.path.stem}-*.db"), reverse=True)

    def _backup_if_due(self) -> None:
        copies = self._copies()
        if copies and time.time() - copies[0].stat().st_mtime < BACKUP_EVERY_S:
            return
        if not self._db.execute("SELECT 1 FROM projects LIMIT 1").fetchone():
            return
        try:
            self.backup()
        except (OSError, sqlite3.Error) as exc:  # sin espacio, por ejemplo: no impide trabajar
            log.warning("No se pudo guardar la copia de la base de datos: %s", type(exc).__name__)

    def backup(self) -> Path:
        self.backups.mkdir(parents=True, exist_ok=True)
        target = self.backups / f"{self.path.stem}-{time.time_ns()}.db"
        partial = target.with_suffix(".tmp")
        with self._lock, closing(sqlite3.connect(partial)) as copy:
            self._db.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")
        partial.replace(target)
        for old in self._copies()[BACKUPS_KEPT:]:
            old.unlink(missing_ok=True)
        return target

    def _recover(self) -> None:
        damaged = self.path.with_name(f"{self.path.stem}-dañada-{time.time_ns()}.db")
        for suffix in ("", "-wal", "-shm"):
            source = Path(f"{self.path}{suffix}")
            if source.exists():
                source.replace(f"{damaged}{suffix}")
        log.error("Base de datos dañada: se conserva como %s", damaged.name)
        self.recovered = True
        for copy in self._copies():
            try:
                with closing(sqlite3.connect(copy)) as source, closing(sqlite3.connect(self.path)) as target:
                    if source.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                        continue
                    source.backup(target)
            except sqlite3.DatabaseError:
                self.path.unlink(missing_ok=True)
                continue
            when = time.strftime("%d-%m-%Y %H:%M", time.localtime(copy.stat().st_mtime))
            self.notice = (f"La base de datos estaba dañada y se recuperó la copia del {when}. Los cambios posteriores pueden faltar; "
                           "las imágenes se conservan.")
            return
        self.notice = "La base de datos estaba dañada y no había copias. Se recuperó lo posible a partir de los archivos; las imágenes se conservan."

    # -- operaciones -------------------------------------------------------------------
    def _read(self, what: dict):
        sql, fields, many = _READS[what["op"]]
        with self._lock:
            rows = self._db.execute(sql, [what[f] for f in fields]).fetchall()
        return rows if many else rows[0][0] if rows else None

    def _write(self, changes: list[dict]) -> int:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                changed = 0
                for c in changes:
                    sql, fields = _WRITES[c["op"]]
                    changed += self._db.execute(sql, [c[f] for f in fields]).rowcount
                self._db.execute("COMMIT")
            except BaseException as exc:
                self._db.execute("ROLLBACK")
                if isinstance(exc, sqlite3.Error):
                    raise StorageError(str(exc)) from exc
                raise
        return changed
