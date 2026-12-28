"""A small HTTP server for processes that are not the API."""

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("tickets.http")
MAX_BODY = 2**20


@contextmanager
def serving(
    port: int,
    routes: dict[str, Callable[[], bytes]],
    posts: dict[str, Callable[[bytes], None]] | None = None,
) -> Iterator[None]:
    """Serve each route in the background. A route that raises answers 500 with no body."""
    posts = posts or {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self._answer(routes.get(self.path))

        def do_POST(self) -> None:
            size = int(self.headers.get("Content-Length") or 0)
            if not 0 <= size <= MAX_BODY:
                self.send_error(413)
                return
            body, post = self.rfile.read(size), posts.get(self.path)
            self._answer(post and (lambda: post(body) or b""))

        def _answer(self, route: Callable[[], bytes] | None) -> None:
            status, body = 404, b""
            if route:
                try:
                    status, body = 200, route()
                except Exception as error:
                    log.error("%s failed: %s", self.path, error)
                    status = 500
            self.send_response(status)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_: object) -> None:
            pass

    server = ThreadingHTTPServer(("", port), Handler)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()
    yield
    server.shutdown()
    server.server_close()
