"""Series: varios capítulos comparten personajes y glosario. Mismos casos de fusión que apps/shared/test/series.test.ts."""

import pytest

from starblitz_engine.core.errors import NotFoundError
from starblitz_engine.projects.schema import Character, GlossaryEntry, Project
from starblitz_engine.projects.series import apply_edits, join_memory
from starblitz_engine.projects.store import ProjectStore
from starblitz_engine.translate.plain import prioritize_characters


def term(source, target, locked=False):
    return GlossaryEntry(source=source, target=target, locked=locked)


def pairs(items):
    return [(g.source, g.target) for g in items]


@pytest.fixture
def store(tmp_path):
    return ProjectStore(tmp_path)


def chapter(store, name, series="", **kw):
    project = Project(id=store.new_project_id(), name=name, series_id=series, **kw)
    store.create(project)
    return project.id


# -- fusión ----------------------------------------------------------------------------------------------------------

def test_apply_edits_keeps_what_others_did_meanwhile():
    base = [term("Kaito", "Kaito"), term("Mizu", "Agua"), term("Viejo", "X")]
    edited = [term("Kaito", "Kaito el Grande"), term("Mizu", "Agua"), term("Nuevo", "N")]   # cambia uno, borra uno, añade uno
    latest = [term("Kaito", "Kaito"), term("Mizu", "Agua Sagrada"), term("Viejo", "X"), term("Ren", "Ren")]  # otro capítulo editó
    assert pairs(apply_edits(latest, base, edited)) == [("Kaito", "Kaito el Grande"), ("Mizu", "Agua Sagrada"), ("Nuevo", "N"), ("Ren", "Ren")]


def test_apply_edits_does_not_resurrect_what_another_chapter_deleted():
    base = [term("A", "a"), term("B", "b")]
    assert pairs(apply_edits([term("B", "b")], base, base)) == [("B", "b")]


def test_apply_edits_ignores_blank_rows_and_letter_case():
    assert pairs(apply_edits([], [], [term("", ""), term("KAITO", "1"), term("kaito ", "2")])) == [("KAITO", "1")]


def test_joining_a_series_prefers_what_the_person_locked():
    series = [term("A", "serie"), term("B", "serie", True)]
    own = [term("a", "capítulo", True), term("B", "capítulo", True), term("C", "capítulo")]
    assert pairs(join_memory(series, own)) == [("a", "capítulo"), ("B", "serie"), ("C", "capítulo")]


# -- almacén ---------------------------------------------------------------------------------------------------------

def test_chapters_of_a_series_share_memory_and_others_do_not(store):
    sid = store.create_series("Mi obra").id
    one, two, alone = chapter(store, "1", sid), chapter(store, "2", sid), chapter(store, "suelto")
    p = store.get(one)
    p.glossary.append(term("Zan", "Corte"))
    p.characters.append(Character(source="愛子", target="Aiko", gender="f"))
    store.save(p)
    assert pairs(store.get(two).glossary) == [("Zan", "Corte")] and store.get(two).characters[0].target == "Aiko"
    assert store.get(alone).glossary == []
    assert pairs(store.get(chapter(store, "3", sid)).glossary) == [("Zan", "Corte")]  # un capítulo nuevo empieza sabiéndolo


def test_saving_an_old_copy_does_not_undo_the_other_chapter(store):
    sid = store.create_series("Mi obra").id
    one, two = chapter(store, "1", sid), chapter(store, "2", sid)
    old = store.get(one)                       # p. ej. una importación larga
    p = store.get(two)
    p.glossary.append(term("Zan", "Corte"))
    store.save(p)
    old.name = "1 bis"
    store.save(old)
    assert pairs(store.get(one).glossary) == [("Zan", "Corte")] and store.get(one).name == "1 bis"


def test_joining_merges_and_leaving_keeps_a_copy(store):
    sid = store.create_series("Mi obra").id
    one, two = chapter(store, "1", sid, glossary=[term("A", "a")]), chapter(store, "2", glossary=[term("B", "b")])
    p = store.get(two)
    p.series_id = sid
    store.save(p)
    assert pairs(store.get(one).glossary) == [("A", "a"), ("B", "b")]
    p = store.get(two)
    p.series_id = ""
    store.save(p)
    p = store.get(two)
    p.glossary = []
    store.save(p)
    assert store.get(two).glossary == [] and pairs(store.get(one).glossary) == [("A", "a"), ("B", "b")]


def test_same_name_reuses_the_series(store):
    assert store.create_series(" Mi obra ").id == store.create_series("mi OBRA").id
    assert [s["name"] for s in store.list_series()] == ["Mi obra"]


def test_dissolving_a_series_keeps_chapters_and_their_memory(store):
    sid = store.create_series("Mi obra").id
    one = chapter(store, "1", sid, glossary=[term("A", "a")])
    two = chapter(store, "2", sid)
    store.delete_series(sid)
    assert store.list_series() == []
    for pid in (one, two):
        assert store.get(pid).series_id == "" and pairs(store.get(pid).glossary) == [("A", "a")]
    with pytest.raises(NotFoundError):
        store.delete_series(sid)


def test_damaged_series_neither_blocks_chapters_nor_is_overwritten(store):
    sid = store.create_series("Mi obra").id
    one = chapter(store, "1", sid, glossary=[term("A", "a")])
    store.db._db.execute("UPDATE series SET data = '{roto' WHERE id = ?", (sid,))
    p = store.get(one)
    assert pairs(p.glossary) == [("A", "a")] and p.series_id == sid  # usa la copia del propio capítulo
    store.save(p)
    assert store.db._db.execute("SELECT data FROM series").fetchone()[0] == "{roto" and store.list_series() == []
    assert [x["id"] for x in store.list()] == [one]


def test_summary_and_counts(store):
    sid = store.create_series("Mi obra").id
    chapter(store, "1", sid), chapter(store, "2", sid)
    assert [(s["name"], s["project_count"]) for s in store.list_series()] == [("Mi obra", 2)]
    assert {(p["series_id"], p["series_name"]) for p in store.list()} == {(sid, "Mi obra")}


def test_characters_in_the_page_go_first():
    cast = [Character(source=s, target=t) for s, t in (("A子", "Ako"), ("B男", "Bo"), ("愛子", "Aiko"))]
    assert [c.target for c in prioritize_characters(cast, ["愛子、来い！"])] == ["Aiko", "Ako", "Bo"]


# -- API ---------------------------------------------------------------------------------------------------------------

def test_api_flow(tmp_path):
    from fastapi.testclient import TestClient

    from starblitz_engine.api.app import create_app
    from starblitz_engine.api.context import Services
    from starblitz_engine.core.paths import DataPaths

    svc = Services.build(DataPaths(tmp_path).ensure(), "t")
    c = TestClient(create_app(svc), headers={"Authorization": "Bearer t"})
    sid = c.post("/api/series", json={"name": "Mi obra"}).json()["id"]
    one = c.post("/api/projects", json={"name": "1", "series_id": sid}).json()["id"]
    two = c.post("/api/projects", json={"name": "2"}).json()["id"]
    c.patch(f"/api/projects/{one}", json={"glossary": [{"source": "Zan", "target": "Corte"}]})
    assert c.patch(f"/api/projects/{two}", json={"series_id": sid}).json()["glossary"][0]["target"] == "Corte"
    c.patch(f"/api/projects/{two}", json={"glossary": []})  # borrar en un capítulo borra en la serie
    assert c.get(f"/api/projects/{one}").json()["project"]["glossary"] == []
    assert c.get("/api/series").json()[0]["project_count"] == 2
    assert c.patch(f"/api/projects/{two}", json={"series_id": ""}).json()["series_id"] == ""
    assert c.patch(f"/api/projects/{two}", json={"series_id": "noexiste"}).status_code == 404
    assert c.post("/api/projects", json={"name": "3", "series_id": "noexiste"}).status_code == 404
    assert c.post("/api/series", json={"name": "   "}).status_code == 422
    assert c.delete(f"/api/series/{sid}").status_code == 200 and c.get("/api/series").json() == []
