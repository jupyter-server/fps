from __future__ import annotations

from contextlib import suppress
from functools import partial
from os.path import samestat
from pathlib import Path

from anycorn import Config, serve
from anyio import Event, create_task_group
from fastapi import FastAPI

from fps import Module


class ServerModule(Module):
    def __init__(
        self,
        name: str,
        *,
        host: str | None = None,
        port: int | None = None,
        bind: str | list[str] | None = None,
        websocket_permessage_deflate: bool = True,
    ) -> None:
        super().__init__(name)
        if bind is not None and (host is not None or port is not None):
            raise ValueError("bind cannot be used with host or port")
        self.host = "127.0.0.1" if host is None else host
        self.port = 8000 if port is None else port
        if isinstance(bind, str):
            bind = [bind]
        if bind == []:
            raise ValueError("bind must contain at least one address")
        self.bind = list(bind) if bind is not None else [f"{self.host}:{self.port}"]
        self.websocket_permessage_deflate = websocket_permessage_deflate
        self.shutdown_event = Event()

    async def start(self) -> None:
        app = await self.get(FastAPI)
        config = Config()
        config.bind = self.bind
        socket_paths = [
            Path(address.removeprefix("unix:")).absolute()
            for address in self.bind
            if address.startswith("unix:")
        ]
        config.websocket_permessage_deflate = self.websocket_permessage_deflate
        config.loglevel = "WARN"
        socket_stats = {}
        try:
            async with create_task_group() as tg:
                server_task = await tg.start(
                    partial(
                        serve,
                        app,  # type: ignore
                        config,
                        shutdown_trigger=self.shutdown_event.wait,
                        mode="asgi",
                    ),
                    return_handle=True,
                )

                for socket_path in socket_paths:
                    socket_stats[socket_path] = socket_path.lstat()

                async def stop():
                    self.shutdown_event.set()
                    await server_task

                self.add_teardown_callback(stop)
                self.done()
        finally:
            # A replacement server may already own the same path.
            for socket_path, socket_stat in socket_stats.items():
                with suppress(FileNotFoundError):
                    if samestat(socket_stat, socket_path.lstat()):
                        socket_path.unlink()
