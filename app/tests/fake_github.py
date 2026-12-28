"""The part of the GitHub issues API that the incident bot uses, kept in memory."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPOSITORY = "me/shop"


class FakeGitHub:
    def __init__(
        self, address: str = "127.0.0.1", token: str = "secret-token", repository=REPOSITORY
    ):
        self.issues: list[dict] = []
        self.requests: list[tuple[str, str]] = []
        self.fail_with: int | None = None
        self.read_only = False
        self.headers: dict[str, str] = {}
        self.lose_next_reply = False
        self.deleted: set[int] = set()
        self.moved: set[int] = set()
        self.message = "failed"
        self.delay = 0.0
        self._token = token
        self._repository = repository
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer((address, 0), self._handler())
        self.url = f"http://{address}:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def _handler(fake):
        class Handler(BaseHTTPRequestHandler):
            def handle_request(self) -> None:
                size = int(self.headers.get("Content-Length") or 0)
                sent = json.loads(self.rfile.read(size)) if size else {}
                path = self.path.partition("?")[0]
                time.sleep(fake.delay)
                with fake._lock:
                    fake.requests.append((self.command, path))
                    status, reply = self.answer(path, sent)
                    lose, fake.lose_next_reply = (
                        fake.lose_next_reply and self.command == "POST",
                        fake.lose_next_reply and self.command != "POST",
                    )
                if lose:
                    self.connection.close()
                    return
                body = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                for name, value in fake.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                self.wfile.write(body)

            def answer(self, path: str, sent: dict) -> tuple[int, object]:
                if fake.fail_with:
                    return fake.fail_with, {"message": fake.message}
                if self.headers["Authorization"] != f"Bearer {fake._token}":
                    return 401, {"message": "Bad credentials"}
                if fake.read_only and self.command != "GET":
                    return 403, {"message": "Resource not accessible by personal access token"}
                issues = f"/repos/{fake._repository}/issues"
                if self.command == "GET" and path == issues:
                    return 200, fake.issues
                if self.command == "POST" and path == issues:
                    fake.issues.append({"number": len(fake.issues) + 1, "state": "open"} | sent)
                    return 201, fake.issues[-1]
                number = path.removeprefix(issues + "/")
                if number.isdigit() and int(number) in fake.deleted:
                    return 410, {"message": "This issue was deleted"}
                if number.isdigit() and int(number) in fake.moved:
                    return 301, {"message": "Moved Permanently"}
                if self.command == "PATCH" and number.isdigit():
                    fake.issues[int(number) - 1] |= sent
                    return 200, fake.issues[int(number) - 1]
                return 404, {"message": "Not Found"}

            do_GET = do_POST = do_PATCH = handle_request

            def log_message(self, *_: object) -> None:
                pass

        return Handler
