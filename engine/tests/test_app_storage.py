"""El motor con la base de datos en manos de la aplicación: mismo resultado que con la suya, por un canal local."""

import json
import socketserver
import threading

import pytest
from conftest import make_png

from starblitz_engine.core.database import Database
from starblitz_engine.core.storage import ENV, AppStorage, StorageError
from starblitz_engine.projects.schema import Project
from starblitz_engine.projects.store import ProjectStore


@pytest.fixture
def app(tmp_path):
    """Doble de `storage_server.rs`: mismo protocolo, sobre la base de datos de Python."""
    db = Database(tmp_path / "app.db")

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            if self.rfile.readline() != b"clave\n":
                return
            for line in self.rfile:
                request = json.loads(line)
                if server.drop:
                    server.drop -= 1
                    return
                try:
                    ok = {"notice": "aviso", "recovered": False} if "status" in request else (
                        db._read(request["read"]) if "read" in request else db._write(request["write"]))
                    answer = {"ok": ok}
                except StorageError as exc:
                    answer = {"error": str(exc)}
                self.wfile.write(json.dumps(answer).encode() + b"\n")

    class Server(socketserver.ThreadingTCPServer):
        daemon_threads = True
        drop = 0
    server = Server(("127.0.0.1", 0), Handler)
    server.address = f"{server.server_address[1]}:clave"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()


def test_projects_work_the_same_through_the_app(app, tmp_path):
    store = ProjectStore(tmp_path / "projects", AppStorage(app.address))
    sid = store.create_series("Saga ñ").id
    project = store.create(Project(id=store.new_project_id(), name="Obra", series_id=sid))
    page = store.add_page(project, make_png(), "png", "1.png", 400, 600, "s", "0", None)
    store.save(project)
    errors = []

    def work(k):
        try:
            for i in range(20):
                store.save_run(project.id, {"n": i})
                store.get_page(project.id, page.id)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
    threads = [threading.Thread(target=work, args=(k,)) for k in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and store.load_run(project.id) == {"n": 19}
    assert store.list()[0]["series_name"] == "Saga ñ" and store.db.notice == "aviso"
    store.delete(project.id)
    assert store.list() == []


def test_a_failed_batch_changes_nothing_and_is_reported(app):
    db = AppStorage(app.address)
    with pytest.raises(StorageError):
        with db.batch():
            db.write("put_project", id="a", name="A", series_id="", updated=1.0, data="{}")
            db.write("put_run", project_id="no-existe", data="{}")
    assert db.list("all_projects") == []


def test_a_dropped_connection_is_retried_once(app):
    db = AppStorage(app.address)
    app.drop = 1
    assert db.write("put_setting", key="app", data="{}") == 1
    app.drop = 2
    with pytest.raises(StorageError):
        db.read("setting", key="app")
    assert db.read("setting", key="app") == "{}"


def test_the_password_is_required_and_not_inherited(app, monkeypatch):
    with pytest.raises(StorageError):
        AppStorage(app.address.replace("clave", "otra"))
    monkeypatch.setenv(ENV, app.address)
    assert AppStorage.from_environment() is not None
    import os
    assert ENV not in os.environ and AppStorage.from_environment() is None
