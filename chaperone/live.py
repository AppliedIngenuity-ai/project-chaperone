"""The page served by FastAPI, with what each run does as it happens (the tabs "Watch" and "Run").

Every address answers as chaperone.web's server does (`answer_get` and `answer_post`): the same token, the same
escaping, the same script policy. One more, the WebSocket `/ws`, sends the events of every run of the session: first
every event so far, then each new one as it happens, each with its run. An event has names, labels and verdicts, never a value, so a page that
joins late, or goes back through a run, needs nothing else. The page sends nothing on it. When the project's ui.yaml has
`show_values`, it also sends, beside the events, what the rules permit a display to show of each value (`shown`, Run._shown), for the tab "Run".

`LiveServer` has the methods of the standard library's server that `Session` uses, so either one can serve it.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
import threading
from typing import Any
from urllib.parse import urlsplit

import uvicorn
from fastapi import FastAPI, Request, Response, WebSocket, WebSocketDisconnect

from .web import PLAIN, TOO_MUCH, Answer, answer_get, answer_post, cookie_ok


def same_origin(origin: str | None, host: str | None) -> bool:
    """Whether a WebSocket was opened by this page: a browser states the page's origin, and another site's is refused."""
    return bool(origin and host) and urlsplit(origin or "").netloc == host


def create_app(session: Any) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def send(answer: Answer) -> Response:
        return Response(answer.data(), answer.status, answer.headers())

    @app.websocket("/ws")
    async def events(websocket: WebSocket) -> None:
        if not cookie_ok(session, websocket.headers.get("cookie", "")) or not same_origin(websocket.headers.get("origin"), websocket.headers.get("host")):
            await websocket.close(code=1008)                 # closed before accept(), so the browser gets a 403
            return
        await websocket.accept()
        loop, waiting = asyncio.get_running_loop(), asyncio.Queue()

        def tell(message: dict[str, Any]) -> None:
            """Called in a run's own thread. A page that has gone must not stop the run."""
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(waiting.put_nowait, message)
        session.watchers.append(tell)                        # before the existing events are read; the page drops an event it gets twice

        async def push() -> None:
            runs = [{"workflow": name, "run": entry["run"].id, "events": list(entry["run"].events)[:entry.get("told")], "shown": list(entry.get("shown", [])), "said": list(entry.get("said", []))}
                    for name, entry in list(session.runs.items())]
            await websocket.send_text(json.dumps({"runs": runs}))
            while True:
                await websocket.send_text(json.dumps(await waiting.get()))
        pushing = asyncio.create_task(push())
        try:
            while True:                                      # messages from the page are ignored; the loop ends when the page disconnects
                await websocket.receive()
                if websocket.client_state.name != "CONNECTED":
                    return
        except (WebSocketDisconnect, RuntimeError):
            return
        finally:
            session.watchers.remove(tell)
            pushing.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await pushing

    # These run in a worker thread, so the events of a run are sent while a page is drawn from the pre-run check.
    @app.get("/{path:path}")
    def get(path: str, request: Request) -> Response:
        return send(answer_get(session, _target(request), request.headers.get("cookie", "")))

    @app.post("/{path:path}")
    async def post(path: str, request: Request) -> Response:
        body = b""
        async for part in request.stream():                  # read in parts; refused once longer than TOO_MUCH
            body += part
            if len(body) > TOO_MUCH:
                return send(Answer(413, "Too much was sent.", PLAIN))
        return send(await asyncio.to_thread(answer_post, session, _target(request), request.headers.get("cookie", ""), body))
    return app


def _target(request: Request) -> str:
    return request.url.path + (f"?{request.url.query}" if request.url.query else "")


class LiveServer:
    def __init__(self, session: Any, host: str, port: int) -> None:
        family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self._socket = socket.socket(family, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:                                                 # Bind the port before the address is printed, so the printed address is already reserved.
            self._socket.bind((host, port))
            self._socket.listen(2048)
        except OSError:
            self._socket.close()
            raise
        self.server_address = self._socket.getsockname()
        self._ended = threading.Event()                      # not set while serve_forever runs
        self._ended.set()
        self._server = uvicorn.Server(uvicorn.Config(create_app(session), log_level="warning", access_log=False, server_header=False,
                                                     timeout_graceful_shutdown=2))

    def serve_forever(self) -> None:
        self._ended.clear()
        try:
            self._server.run(sockets=[self._socket])
        finally:
            self._ended.set()

    def shutdown(self) -> None:                              # returns when serve_forever has returned, as http.server's shutdown does
        self._server.should_exit = True
        self._ended.wait()

    def server_close(self) -> None:
        self._socket.close()
