"""Una página ilegible no impide abrir, ordenar, importar ni procesar su proyecto, y sus datos nunca se pierden."""

import json

import pytest
from conftest import make_png

from starblitz_engine.core.errors import NotFoundError
from starblitz_engine.pipeline.processor import _todo
from starblitz_engine.projects.schema import Project, Region
from starblitz_engine.projects.store import ProjectStore


@pytest.fixture
def book(tmp_path):
    store = ProjectStore(tmp_path)
    project = store.create(Project(id=store.new_project_id(), name="Obra"))
    for i in range(3):
        page = store.add_page(project, make_png(), "png", f"{i}.png", 400, 600, f"s{i}", "0" * 16, None)
        page.regions = [Region(id=f"r{k}", order=k, bbox=(0, 0, 9, 9), layout_box=(0, 0, 9, 9), source_text="HI", translation=f"Hola {k}",
                               status="edited") for k in range(2)]
        page.status = "cleaned"
        store.save_page(project.id, page)
    store.save(project)
    return store, project


def stored(store, project, i=1):
    return store.db._db.execute("SELECT data FROM pages WHERE id = ?", (project.page_ids[i],)).fetchone()[0]


def damage(store, project, content, i=1):
    store.db._db.execute("UPDATE pages SET data = ? WHERE id = ?", (content, project.page_ids[i]))


@pytest.mark.parametrize("content", ["", "{", "[]", '{"id": 1}', "\x00" * 64])
def test_the_project_opens_and_the_page_can_be_redone(book, content):
    store, project = book
    damage(store, project, content)
    pages = store.pages(store.get(project.id))
    assert [p.id for p in pages] == project.page_ids and [p.status for p in pages] == ["cleaned", "error", "cleaned"]
    bad = pages[1]
    assert (bad.index, bad.width, bad.height, bad.ext, bad.regions) == (1, 400, 600, "png", []) and "dañados" in bad.error
    assert _todo(bad, ["analyze", "translate", "clean"], False) == ["analyze", "translate", "clean"]
    assert store.summary(project)["page_count"] == 3
    assert stored(store, project) == content  # abrir no toca los datos


def test_healthy_texts_are_rescued(book):
    store, project = book
    data = json.loads(stored(store, project))
    data["regions"][0]["bbox"] = "roto"
    damage(store, project, json.dumps(data))
    page = store.get_page(project.id, project.page_ids[1])
    assert [r.translation for r in page.regions] == ["Hola 1"] and page.status == "error" and "1 texto" in page.error


def test_saving_keeps_a_copy_of_the_damaged_file(book):
    store, project = book
    damage(store, project, "{roto")
    page = store.get_page(project.id, project.page_ids[1])
    page.status, page.error = "analyzed", ""
    store.save_page(project.id, page)
    assert store.get_page(project.id, page.id).status == "analyzed"
    copies = list(store.page_dir(project.id, page.id).glob("page.damaged-*.json"))
    assert [c.read_text(encoding="utf-8") for c in copies] == ["{roto"]


def test_a_missing_page_is_shown_and_can_be_deleted(book):
    import shutil
    store, project = book
    shutil.rmtree(store.page_dir(project.id, project.page_ids[1]))
    store.db._db.execute("DELETE FROM pages WHERE id = ?", (project.page_ids[1],))
    page = store.pages(project)[1]
    assert page.status == "error" and "imagen" in page.error
    store.delete_page(project, page.id)
    assert [p.status for p in store.pages(project)] == ["cleaned", "cleaned"]


def test_reorder_works_and_does_not_rewrite_the_damaged_page(book):
    store, project = book
    damage(store, project, "{roto")
    damaged = project.page_ids[1]
    store.reorder(project, project.page_ids[::-1])
    store.save(project)
    store.reorder(project, [project.page_ids[1], project.page_ids[0], project.page_ids[2]])
    store.save(project)
    assert store.db._db.execute("SELECT data FROM pages WHERE id = ?", (damaged,)).fetchone()[0] == "{roto"
    assert [(p.index, p.status) for p in store.pages(project)] == [(0, "error"), (1, "cleaned"), (2, "cleaned")]


def test_unknown_pages_are_still_not_found(book):
    store, project = book
    with pytest.raises(NotFoundError):
        store.get_page(project.id, "gdesconocida")
