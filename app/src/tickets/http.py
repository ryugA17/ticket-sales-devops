"""A small HTTP server for processes that are not the API."""

import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("tickets.http")


@contextmanager
def serving(port: int, routes: dict[str, Callable[[], bytes]]) -> Iterator[None]:
    """Serve each route in the background. A route that raises answers 500 with no body."""

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            route = routes.get(self.path)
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
