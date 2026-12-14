import socket
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx2
import pytest
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles

from fps import Module
from fps.web.fastapi import FastAPIModule
from fps.web.server import ServerModule

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "options", [{"host": "127.0.0.1"}, {"port": 8000}, {"port": 0}]
)
def test_bind_rejects_host_and_port(options):
    with pytest.raises(ValueError, match="bind cannot be used with host or port"):
        ServerModule("server", bind=["unix:fps.sock"], **options)


def test_empty_bind():
    with pytest.raises(ValueError, match="bind must contain at least one address"):
        ServerModule("server", bind=[])


def test_tcp_defaults():
    server = ServerModule("server")
    assert server.bind == ["127.0.0.1:8000"]
    assert server.host == "127.0.0.1"
    assert server.port == 8000
    assert ServerModule("server", port=0).port == 0


async def test_web(unused_tcp_port):
    class Submodule0(Module):
        async def prepare(self):
            app = await self.get(FastAPI)

            @app.get("/")
            def read_root():
                return {"Hello": "World"}

    class Module0(Module):
        def __init__(self, name):
            super().__init__(name)
            self.add_module(FastAPIModule, "fastapi_module")
            self.add_module(ServerModule, "server_module", port=unused_tcp_port)
            self.add_module(Submodule0, "submodule0")

    async with Module0("module0"), httpx2.AsyncClient() as client:
        response = await client.get(f"http://127.0.0.1:{unused_tcp_port}")

    assert response.json() == {"Hello": "World"}


async def test_routes(unused_tcp_port):
    class Submodule0(Module):
        async def prepare(self):
            app = await self.get(FastAPI)

            @app.get("/get")
            def get(): ...

            @app.websocket("/websocket")
            def websocket(): ...

            app.mount("/static", StaticFiles(directory="."), name="static")

    class Module0(Module):
        def __init__(self, name):
            super().__init__(name)
            self.add_module(
                FastAPIModule, "fastapi_module", openapi_url=None, routes_url="/routes"
            )
            self.add_module(ServerModule, "server_module", port=unused_tcp_port)
            self.add_module(Submodule0, "submodule0")

    async with Module0("module0"), httpx2.AsyncClient() as client:
        response = await client.get(f"http://127.0.0.1:{unused_tcp_port}/routes")

    assert response.json() == [
        {
            "methods": [
                "GET",
            ],
            "name": "get",
            "path": "/get",
        },
        {
            "methods": [
                "WEBSOCKET",
            ],
            "name": "websocket",
            "path": "/websocket",
        },
        {
            "methods": [
                "MOUNT",
            ],
            "name": "static",
            "path": "/static",
        },
    ]


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Requires Unix sockets")
async def test_multiple_binds(unused_tcp_port):
    app = FastAPI()

    @app.get("/")
    async def read_root():
        return {"Hello": "World"}

    # Keep the socket path short on platforms with long temporary directories.
    with TemporaryDirectory(dir="/tmp") as directory:
        paths = [Path(directory) / name for name in ("one.sock", "two.sock")]
        tcp = f"127.0.0.1:{unused_tcp_port}"
        root = Module("root")
        root.add_module(FastAPIModule, "fastapi", app=app)
        root.add_module(
            ServerModule, "server", bind=[tcp, *(f"unix:{path}" for path in paths)]
        )
        async with root:
            async with httpx2.AsyncClient() as client:
                response = await client.get(f"http://{tcp}/")
                assert response.json() == {"Hello": "World"}
            for path in paths:
                transport = httpx2.AsyncHTTPTransport(uds=str(path))
                async with httpx2.AsyncClient(transport=transport) as client:
                    response = await client.get("http://localhost/")
                assert response.json() == {"Hello": "World"}
        assert all(not path.exists() for path in paths)


@pytest.mark.skipif(not hasattr(socket, "AF_UNIX"), reason="Requires Unix sockets")
async def test_unix_socket_shutdown_failure(monkeypatch):
    with TemporaryDirectory(dir="/tmp") as directory:
        path = Path(directory) / "fps.sock"

        shutdown_reached = False

        async def failing_server(app, config, *, shutdown_trigger, mode, task_status):
            nonlocal shutdown_reached
            with socket.socket(socket.AF_UNIX) as listener:
                listener.bind(str(path))
                task_status.started()
                await shutdown_trigger()
                shutdown_reached = True
                raise RuntimeError("Server shutdown failed")

        monkeypatch.setattr("fps.web.server.serve", failing_server)
        root = Module("root")
        root.add_module(FastAPIModule, "fastapi")
        root.add_module(ServerModule, "server", bind=f"unix:{path}")
        async with root:
            assert path.is_socket()
        assert shutdown_reached
        assert not path.exists()
