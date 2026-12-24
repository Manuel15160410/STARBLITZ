"""Cómo guarda sus datos el motor: operaciones con nombre sobre documentos, nunca SQL.

Con la aplicación de escritorio, la base de datos es de Rust (`apps/desktop/src-tauri/src/storage.rs`) y el motor se la pide por
`AppStorage`. Suelto (pruebas, herramientas), usa `core/database.py`, con el mismo esquema y las mismas operaciones.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from collections.abc import Iterator
from contextlib import contextmanager

from .errors import AppError

ENV = "STARBLITZ_STORAGE"  # «puerto:contraseña», lo pone la aplicación al arrancar el motor


class StorageError(AppError):
    status_code = 500

    def __init__(self, detail: str = ""):
        super().__init__("storage", "No se pudieron guardar o leer los datos." + (f" ({detail})" if detail else ""))


class Storage:
    """Operaciones: ver `Read` y `Write` en `storage.rs`."""

    notice = ""         # aviso para la persona si hubo que recuperar los datos
    recovered = False

    def __init__(self) -> None:
        self._batches = threading.local()

    def read(self, op: str, **fields: str) -> str | None:
        """Un documento, o ``None`` si no existe."""
        return self._read({"op": op, **fields})

    def list(self, op: str, **fields: str) -> list[tuple[str, str]]:
        """Pares (id, documento)."""
        return [(i, d) for i, d in self._read({"op": op, **fields})]

    def write(self, op: str, **fields) -> int:
        """Aplica un cambio (o lo añade al lote abierto en este hilo). Devuelve cuántas filas cambiaron."""
        change = {"op": op, **fields}
        batch = getattr(self._batches, "open", None)
        if batch is None:
            return self._write([change])
        batch.append(change)
        return 0

    @contextmanager
    def batch(self) -> Iterator[None]:
        """Los cambios de dentro se aplican todos juntos al salir, o ninguno si hay un error. Dentro de otro lote se une a él."""
        if getattr(self._batches, "open", None) is not None:
            yield
            return
        self._batches.open = changes = []
        try:
            yield
        finally:
            self._batches.open = None
        if changes:
            self._write(changes)

    def close(self) -> None: ...

    def _read(self, what: dict): raise NotImplementedError

    def _write(self, changes: list[dict]) -> int: raise NotImplementedError


class AppStorage(Storage):
    """La base de datos de la aplicación de escritorio, por un canal local con contraseña. Una conexión por hilo.

    Por el mismo canal van la cola, las descargas y el servidor de modelos (`core/app_services.py`)."""

    def __init__(self, address: str):
        super().__init__()
        port, self._token = address.split(":", 1)
        self._port = int(port)
        self._local = threading.local()
        status = self.ask({"status": {}})
        self.notice, self.recovered = status["notice"], status["recovered"]

    @classmethod
    def from_environment(cls) -> "AppStorage | None":
        address = os.environ.pop(ENV, "")  # fuera del entorno: los procesos que lance el motor no la heredan
        return cls(address) if address else None

    def _read(self, what: dict):
        return self.ask({"read": what})

    def _write(self, changes: list[dict]) -> int:
        return self.ask({"write": changes})

    def ask(self, request: dict):
        """Una petición a la aplicación (`Request` en `channel.rs`)."""
        line = json.dumps(request).encode("ascii") + b"\n"
        # Repetir es seguro al leer y al guardar documentos: aplicarlos dos veces deja el mismo resultado. Lo demás se pide una vez.
        for last in (False, True) if request.keys() & {"read", "write", "status"} else (True,):
            try:
                answer = json.loads(self._send(line))
                break
            except (OSError, ValueError) as exc:
                self._local.stream = None
                if last:
                    raise StorageError("la aplicación no responde") from exc
        if "error" in answer:
            raise StorageError(answer["error"])
        return answer["ok"]

    def _send(self, line: bytes) -> bytes:
        stream = getattr(self._local, "stream", None)
        if stream is None:
            sock = socket.create_connection(("127.0.0.1", self._port), timeout=30)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            stream = self._local.stream = sock.makefile("rwb")
            stream.write(self._token.encode("ascii") + b"\n")
        stream.write(line)
        stream.flush()
        answer = stream.readline()
        if not answer.endswith(b"\n"):
            raise ConnectionError("respuesta incompleta")
        return answer
