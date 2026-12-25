"""SQLite: importación de los proyectos en archivos, copias, daños y versiones."""

import json
import os
import sqlite3
import time

import pytest
from conftest import make_png

from starblitz_engine.core.database import BACKUPS_KEPT, SCHEMA_VERSION, Database
from starblitz_engine.core.errors import AppError
from starblitz_engine.core.settings import SettingsStore
from starblitz_engine.projects.schema import GlossaryEntry, Page, Project, Region, Series
from starblitz_engine.projects.store import ProjectStore


def write_legacy(root, pid="p0001", pages=("g0001", "g0002"), series_id=""):
    """Un proyecto tal como lo guardaban las versiones con archivos JSON."""
    folder = root / pid
    for i, gid in enumerate(pages):
        d = folder / "pages" / gid
        d.mkdir(parents=True)
        (d / "original.png").write_bytes(make_png())
        page = Page(id=gid, index=i, filename=f"{i}.png", ext="png", width=400, height=600, sha1=f"s{i}", dhash="0" * 16, status="cleaned",
                    regions=[Region(id="r1", order=0, bbox=(0, 0, 9, 9), layout_box=(0, 0, 9, 9), source_text="HI", translation="¡Hola, ñandú!", status="approved")])
        (d / "page.json").write_text(json.dumps(page.model_dump(mode="json"), ensure_ascii=False, indent=1), encoding="utf-8")
    project = Project(id=pid, name="Obra", page_ids=list(pages), series_id=series_id, glossary=[GlossaryEntry(source="A", target="a", locked=True)])
    (folder / "project.json").write_text(json.dumps(project.model_dump(mode="json"), ensure_ascii=False), encoding="utf-8")
    (folder / "run.json").write_text(json.dumps({"status": "done", "pages": {}}), encoding="utf-8")
    return project


def snapshot(root):
    return {str(f.relative_to(root)): f.read_bytes() for f in root.rglob("*") if f.is_file() and ".db" not in f.name}


def test_file_projects_are_imported_whole_and_files_stay_untouched(tmp_path):
    (tmp_path / "_series").mkdir()
    series = Series(id="s0001", name="Saga", glossary=[GlossaryEntry(source="B", target="b")])
    (tmp_path / "_series" / "s0001.json").write_text(series.model_dump_json(), encoding="utf-8")
    old = write_legacy(tmp_path, series_id="s0001")
    write_legacy(tmp_path, "p0002")
    before = snapshot(tmp_path)
    store = ProjectStore(tmp_path)
    assert snapshot(tmp_path) == before
    assert {p["id"]: (p["page_count"], p["translated"], p["series_name"]) for p in store.list()} == {"p0001": (2, 2, "Saga"), "p0002": (2, 2, "")}
    page = store.pages(store.get("p0001"))[1]
    assert (page.regions[0].translation, page.regions[0].status, page.updated > 0) == ("¡Hola, ñandú!", "approved", True)
    assert store.load_run("p0001")["status"] == "done" and store.get("p0001").created == old.created
    assert [g.source for g in store.get("p0002").glossary] == ["A"]


def test_import_happens_once_and_later_changes_win(tmp_path):
    write_legacy(tmp_path)
    write_legacy(tmp_path, "p0002")
    store = ProjectStore(tmp_path)
    p = store.get("p0001")
    p.name = "Nombre nuevo"
    store.save(p)
    store.delete("p0002")
    store.db.close()
    again = ProjectStore(tmp_path)
    assert [x["name"] for x in again.list()] == ["Nombre nuevo"]  # ni se deshace el cambio ni vuelve el eliminado


def test_a_damaged_file_does_not_stop_the_import(tmp_path):
    write_legacy(tmp_path)
    write_legacy(tmp_path, "p0002")
    (tmp_path / "p0001" / "pages" / "g0002" / "page.json").write_text("{roto", encoding="utf-8")
    (tmp_path / "p0002" / "project.json").write_text("{roto", encoding="utf-8")
    store = ProjectStore(tmp_path)
    assert [x["id"] for x in store.list()] == ["p0001"]
    assert [p.status for p in store.pages(store.get("p0001"))] == ["cleaned", "error"]
    assert (tmp_path / "p0002" / "project.json").exists()


def test_settings_are_imported_and_kept(tmp_path):
    path = tmp_path / "settings.json"
    path.write_text(json.dumps({"processing": {"max_pages": 77}}), encoding="utf-8")
    db = Database(tmp_path / "starblitz.db")
    s = SettingsStore(path, db)
    assert s.value.processing.max_pages == 77
    s.update({"processing": {"max_pages": 88}})
    db.close()
    assert SettingsStore(path, Database(tmp_path / "starblitz.db")).value.processing.max_pages == 88
    assert json.loads(path.read_text(encoding="utf-8")) == {"processing": {"max_pages": 77}}


def make_book(root):
    store = ProjectStore(root)
    project = store.create(Project(id=store.new_project_id(), name="Obra"))
    store.add_page(project, make_png(), "png", "1.png", 400, 600, "s", "0", None)
    store.save(project)
    return store, project


def test_damaged_database_is_restored_from_the_last_good_copy(tmp_path):
    store, project = make_book(tmp_path)
    store.db.backup()
    late = store.create(Project(id=store.new_project_id(), name="Posterior a la copia"))
    store.add_page(late, make_png(), "png", "1.png", 400, 600, "s", "0", None)
    store.save(late)
    store.db.close()
    path = tmp_path / "library.db"
    path.write_bytes(b"esto no es una base de datos" * 400)
    again = ProjectStore(tmp_path)
    names = sorted(p["name"] for p in again.list())
    assert len(names) == 2 and names[0] == "Obra" and names[1].startswith("Recuperado")  # su imagen sigue: se puede volver a procesar
    assert [p.status for p in again.pages(again.get(late.id))] == ["error"]
    assert "copia del" in again.db.notice
    assert any(f.read_bytes().startswith(b"esto no es") for f in tmp_path.glob("library-dañada-*.db"))


def test_damaged_database_without_copies_starts_from_the_files(tmp_path):
    write_legacy(tmp_path)
    (tmp_path / "library.db").write_bytes(b"\x00basura" * 900)
    store = ProjectStore(tmp_path)
    assert [p["name"] for p in store.list()] == ["Obra"] and "no había copias" in store.db.notice


def test_locked_database_is_not_treated_as_damaged(tmp_path, monkeypatch):
    make_book(tmp_path)[0].db.close()
    before = (tmp_path / "library.db").read_bytes()

    def locked(self):
        error = sqlite3.OperationalError("database is locked")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error
    monkeypatch.setattr(Database, "_open", locked)
    with pytest.raises(sqlite3.OperationalError):
        Database(tmp_path / "library.db")
    assert (tmp_path / "library.db").read_bytes() == before and not list(tmp_path.glob("*dañada*"))


def test_newer_data_is_refused_without_touching_it(tmp_path):
    store, _ = make_book(tmp_path)
    store.db._db.execute(f"PRAGMA user_version = {SCHEMA_VERSION + 1}")
    store.db.close()
    with pytest.raises(AppError) as error:
        ProjectStore(tmp_path)
    assert error.value.code == "newer_data" and not list(tmp_path.glob("*dañada*"))


def test_copies_are_made_from_time_to_time_and_old_ones_removed(tmp_path):
    store, _ = make_book(tmp_path)
    store.db.close()
    db = Database(tmp_path / "library.db")
    assert len(db._copies()) == 1
    db.close()
    assert len(Database(tmp_path / "library.db")._copies()) == 1  # hace menos de una hora
    os.utime(db._copies()[0], (time.time() - 7200,) * 2)
    assert len(Database(tmp_path / "library.db")._copies()) == 2
    for _ in range(BACKUPS_KEPT + 2):
        db2 = Database(tmp_path / "library.db")
        db2.backup()
        db2.close()
    assert len(db._copies()) == BACKUPS_KEPT


def test_a_failed_change_leaves_nothing_half_done(tmp_path):
    store, project = make_book(tmp_path)
    with pytest.raises(RuntimeError):
        with store.db.batch():
            project.name = "A medias"
            store.save(project)
            raise RuntimeError
    assert store.get(project.id).name == "Obra"


def test_rust_uses_the_same_schema_and_operations():
    from pathlib import Path

    from starblitz_engine.core import database
    rust = (Path(__file__).resolve().parents[2] / "apps/desktop/src-tauri/src/storage.rs").read_text(encoding="utf-8")
    assert database._SCHEMA.strip() in rust and database._JOBS.strip() in rust and f"SCHEMA_VERSION: i64 = {SCHEMA_VERSION};" in rust
    enums = rust[rust.index("pub enum Read"):rust.index("pub enum OpenError")]
    for op in [*database._READS, *database._WRITES]:
        assert f"    {op.title().replace('_', '')}" in enums, op


def test_a_first_version_database_is_upgraded_in_place(tmp_path):
    from starblitz_engine.core import database
    path = tmp_path / "library.db"
    with sqlite3.connect(path) as old:
        old.executescript(f"{database._SCHEMA} PRAGMA user_version = 1;")
        old.execute("INSERT INTO projects VALUES ('p1', 'Obra', '', 1, '{}')")
    old.close()
    db = Database(path)
    assert [i for i, _ in db.list("all_projects")] == ["p1"]
    assert db._db.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
