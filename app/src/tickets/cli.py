import argparse
import logging
import signal
import sys
import threading

WAIT_SECONDS = 180


def main() -> None:
    parser = argparse.ArgumentParser(prog="tickets")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("api", help="serve HTTP")
    commands.add_parser("worker", help="take payments for pending orders")
    commands.add_parser("monitor", help="serve metrics read from the database")
    commands.add_parser("incident-bot", help="turn alerts into GitHub issues")
    commands.add_parser("outside-check", help="report when the cluster's monitoring stops")
    commands.add_parser("migrate", help="apply missing database migrations")
    commands.add_parser("wait-for-schema", help="wait until the needed migrations are applied")
    commands.add_parser("check-seats", help="exit 1 if any seat count is wrong")
    seed = commands.add_parser("seed", help="create an event and print its id")
    seed.add_argument("--name", default="show")
    seed.add_argument("--capacity", type=int, required=True)
    test_orders = commands.add_parser("test-orders", help="exit 1 if orders do not work")
    test_orders.add_argument("--api", default="http://api")
    test_orders.add_argument("--seconds", type=float, default=30)
    args = parser.parse_args()

    stopping = threading.Event()
    if args.command in ("worker", "monitor", "incident-bot", "outside-check"):
        # Before the slow imports below. In a container, a signal without a handler is ignored.
        for name in (signal.SIGTERM, signal.SIGINT):
            signal.signal(name, lambda *_: stopping.set())

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.command in ("incident-bot", "outside-check"):
        # These must work without the database.
        from tickets import incidents

        run = incidents.run_bot if args.command == "incident-bot" else incidents.run_outside_check
        run(stopping)
        return

    import psycopg

    from tickets.config import Settings
    from tickets.migrate import migrate, wait_for_database
    from tickets.orders import seat_mismatches

    settings = Settings.from_env()

    match args.command:
        case "api":
            import uvicorn

            from tickets.api import create_app

            uvicorn.run(
                create_app(settings),
                host="0.0.0.0",  # noqa: S104
                port=settings.port,
                access_log=False,
                # On shutdown, keep serving and close each connection with its next reply, so
                # clients that reuse connections move to another pod before this one stops.
                timeout_lame_duck=settings.drain_seconds,
                timeout_graceful_shutdown=15,
                # Longer than clients keep an idle connection, so the client closes it first.
                timeout_keep_alive=75,
            )
        case "worker":
            from tickets import worker

            worker.run(settings, stopping)
        case "monitor":
            from tickets import monitor

            monitor.run(settings, stopping)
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
        case "test-orders":
            from tickets.deploy_orders import place_test_orders

            place_test_orders(settings.database_url, args.api, args.seconds)
            print("test orders passed")
        case "seed":
            with psycopg.connect(settings.database_url) as conn:
                row = conn.execute(
                    "INSERT INTO events (name, capacity) VALUES (%s, %s) RETURNING id",
                    (args.name, args.capacity),
                ).fetchone()
            print(row[0])


if __name__ == "__main__":
    main()
