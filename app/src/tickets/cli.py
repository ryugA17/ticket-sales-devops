import argparse
import logging
import sys

import psycopg
import uvicorn

from tickets import worker
from tickets.api import create_app
from tickets.config import Settings
from tickets.migrate import migrate, wait_for_database
from tickets.orders import seat_mismatches

WAIT_SECONDS = 180


def main() -> None:
    parser = argparse.ArgumentParser(prog="tickets")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("api", help="serve HTTP on port 8000")
    commands.add_parser("worker", help="take payments for pending orders")
    commands.add_parser("migrate", help="apply missing database migrations")
    commands.add_parser("wait-for-schema", help="wait until the needed migrations are applied")
    commands.add_parser("check-seats", help="exit 1 if any seat count is wrong")
    seed = commands.add_parser("seed", help="create an event and print its id")
    seed.add_argument("--name", default="show")
    seed.add_argument("--capacity", type=int, required=True)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = Settings.from_env()

    match args.command:
        case "api":
            uvicorn.run(
                create_app(settings),
                host="0.0.0.0",  # noqa: S104
                port=8000,
                access_log=False,
                timeout_graceful_shutdown=20,
            )
        case "worker":
            worker.run(settings)
        case "migrate":
            wait_for_database(settings.database_url, WAIT_SECONDS)
            print("applied:", migrate(settings.database_url) or "nothing to do")
        case "wait-for-schema":
            wait_for_database(settings.database_url, WAIT_SECONDS, schema=True)
        case "check-seats":
            with psycopg.connect(settings.database_url) as conn:
                problems = seat_mismatches(conn)
            print(*problems or ["seat counts are correct"], sep="\n")
            sys.exit(bool(problems))
        case "seed":
            with psycopg.connect(settings.database_url) as conn:
                row = conn.execute(
                    "INSERT INTO events (name, capacity) VALUES (%s, %s) RETURNING id",
                    (args.name, args.capacity),
                ).fetchone()
            print(row[0])


if __name__ == "__main__":
    main()
