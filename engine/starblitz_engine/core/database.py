"""Base de datos local (SQLite): series, proyectos, páginas, ejecuciones y ajustes. Las imágenes siguen en disco.

Todo depende de un solo archivo, así que al abrirlo se comprueba, se guarda una copia cada cierto tiempo y, si está dañado, se
recupera la última copia sana. El archivo dañado nunca se borra.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from .errors import AppError

log = logging.getLogger(__name__)

SCHEMA_VERSION = 1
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


class Database:
    def __init__(self, path: Path):
        self.path = path
        self.backups = path.parent / "backups"
        self.notice = ""        # aviso para la persona si hubo que recuperar los datos
        self.recovered = False
        self._lock = threading.RLock()
        self._depth = 0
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
        if version == 0:
            db.executescript(f"BEGIN IMMEDIATE; {_SCHEMA} PRAGMA user_version = {SCHEMA_VERSION}; COMMIT;")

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
        if not self.one("SELECT 1 FROM projects LIMIT 1"):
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

    # -- consultas ---------------------------------------------------------------------
    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Todo o nada. Dentro de otra transacción se une a ella."""
        with self._lock:
            if self._depth == 0:
                self._db.execute("BEGIN IMMEDIATE")
            self._depth += 1
            try:
                yield self._db
            except BaseException:
                self._depth -= 1
                if self._depth == 0:
                    self._db.execute("ROLLBACK")
                raise
            self._depth -= 1
            if self._depth == 0:
                self._db.execute("COMMIT")

    def run(self, sql: str, args: tuple = ()) -> int:
        with self.transaction() as db:
            return db.execute(sql, args).rowcount

    def all(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self._lock:
            return self._db.execute(sql, args).fetchall()

    def one(self, sql: str, args: tuple = ()) -> tuple | None:
        with self._lock:
            return self._db.execute(sql, args).fetchone()
