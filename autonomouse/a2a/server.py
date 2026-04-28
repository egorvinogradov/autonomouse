"""Uvicorn lifecycle helper — run the bus in a daemon thread."""

from __future__ import annotations

import socket
import threading
import time

import uvicorn

from .bus import Bus


def _free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


class A2AServer:
    """Boots the FastAPI bus inside a daemon thread on localhost."""

    def __init__(
        self,
        bus: Bus,
        *,
        host: str = "127.0.0.1",
        port: int | None = None,
        log_level: str = "warning",
    ) -> None:
        self.bus = bus
        self.host = host
        self.port = port or _free_port(host)
        self._config = uvicorn.Config(
            bus.app,
            host=host,
            port=self.port,
            log_level=log_level,
            access_log=False,
            lifespan="off",
        )
        self._server = uvicorn.Server(self._config)
        self._thread: threading.Thread | None = None

    def start(self, *, ready_timeout_s: float = 10.0) -> None:
        self._thread = threading.Thread(target=self._server.run, name="a2a-bus", daemon=True)
        self._thread.start()
        deadline = time.time() + ready_timeout_s
        while time.time() < deadline:
            if self._server.started:
                return
            time.sleep(0.05)
        raise RuntimeError("A2A bus did not become ready within timeout")

    def stop(self) -> None:
        self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    def __enter__(self) -> "A2AServer":
        self.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.stop()

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"
