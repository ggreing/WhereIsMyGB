"""In-process HTTP servers on 127.0.0.1 for the AI labelling tests (no real network).

* :class:`ScriptedServer`: answers each POST/GET with the next scripted response and
  records what it received (method, path, headers, JSON body).
* :class:`FileServer`: serves one in-memory file at a path, with HTTP ``Range`` support
  (and optional misbehaviour: ignore Range, stop early).
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


@dataclass
class Scripted:
    status: int = 200
    body: Any = None
    headers: dict[str, str] = field(default_factory=dict)


@dataclass
class Received:
    method: str
    path: str
    headers: dict[str, str]
    body: Any


class _Server(ThreadingHTTPServer):
    daemon_threads = True


class ScriptedServer:
    def __init__(self) -> None:
        self.responses: list[Scripted] = []
        self.received: list[Received] = []
        self.default = Scripted(500, {"error": {"message": "no scripted response"}})
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _handle(self) -> None:
                n = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(n) if n else b""
                try:
                    body = json.loads(raw) if raw else None
                except ValueError:
                    body = raw
                owner.received.append(
                    Received(
                        self.command,
                        self.path,
                        {k.lower(): v for k, v in self.headers.items()},
                        body,
                    )
                )
                r = owner.responses.pop(0) if owner.responses else owner.default
                data = r.body if isinstance(r.body, bytes) else json.dumps(r.body).encode()
                self.send_response(r.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                for k, v in r.headers.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            do_POST = _handle  # noqa: N815 - http.server API
            do_GET = _handle  # noqa: N815

        self._httpd = _Server(("127.0.0.1", 0), Handler)
        self.port = int(self._httpd.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()


def chat_reply(content: str, *, finish: str = "stop", tin: int = 100, tout: int = 20) -> Scripted:
    return Scripted(
        200,
        {
            "model": "m",
            "choices": [
                {"message": {"role": "assistant", "content": content}, "finish_reason": finish}
            ],
            "usage": {"prompt_tokens": tin, "completion_tokens": tout},
        },
    )


class FileServer:
    def __init__(self, path: str, data: bytes) -> None:
        self.path = path
        self.data = data
        self.ignore_range = False
        self.fail_status: int | None = None
        self.on_chunk: Callable[[int], None] | None = None
        self.requests: list[dict[str, str]] = []
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def do_GET(self) -> None:  # noqa: N802 - http.server API
                owner.requests.append({k.lower(): v for k, v in self.headers.items()})
                if owner.fail_status is not None:
                    self.send_response(owner.fail_status)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if self.path != owner.path:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                data = owner.data
                rng = self.headers.get("Range")
                start = 0
                if rng and not owner.ignore_range:
                    start = int(rng.split("=")[1].split("-")[0])
                    if start >= len(data):
                        self.send_response(416)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                else:
                    self.send_response(200)
                body = data[start:]
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self._httpd = _Server(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        threading.Thread(target=self._httpd.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
