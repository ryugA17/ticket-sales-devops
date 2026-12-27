"""Start a separate copy of the Compose stack for one check, then remove it."""

import os
import subprocess
from contextlib import contextmanager
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[2]


class Stack:
    def __init__(self, name: str, api_port: int, db_port: int, **env: str):
        self.url = f"http://127.0.0.1:{api_port}"
        self.database_url = f"postgresql://tickets:local-only@127.0.0.1:{db_port}/tickets"
        self._command = ["docker", "compose", "--progress", "quiet", "-p", f"tickets-{name}"]
        self._env = os.environ | {"API_PORT": str(api_port), "DB_PORT": str(db_port)} | env

    def compose(self, *args: str) -> None:
        subprocess.run([*self._command, *args], cwd=ROOT, env=self._env, check=True)

    def query(self, sql: str, *params: object) -> list[tuple]:
        with psycopg.connect(self.database_url, autocommit=True) as conn:
            return conn.execute(sql, params).fetchall()

    def new_event(self, capacity: int) -> int:
        return self.query(
            "INSERT INTO events (name, capacity) VALUES ('check', %s) RETURNING id", capacity
        )[0][0]

    def check_seats(self) -> None:
        self.compose("exec", "-T", "api", "tickets", "check-seats")


@contextmanager
def running(name: str, api_port: int, db_port: int, **env: str):
    stack = Stack(name, api_port, db_port, **env)
    try:
        stack.compose("up", "-d", "--wait", "api", "worker")
        yield stack
    finally:
        stack.compose("down", "--volumes")
