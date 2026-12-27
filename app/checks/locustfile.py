"""Buyers for Locust: open an event, buy a ticket, look at the order. No request is retried.

Replies are counted under their own names, so a sold out event (409) never counts as an order.

A buyer reconnects after about 10 visits, so new API pods get buyers too. One connection for
each visit is not possible from one laptop: a closed connection holds its port for a minute,
and Linux has 28,000 ports, so tests above 470 visits per second would measure that limit.
"""

import json
import os
import random
import uuid
from collections import Counter
from pathlib import Path

from locust import FastHttpUser, events, task

EVENTS = [int(event) for event in os.environ["EVENTS"].split(",")]
TOTALS = Path(os.environ["TOTALS"])

totals: Counter[str] = Counter()


class Buyer(FastHttpUser):
    connection_timeout = 10
    network_timeout = 10

    def wait_time(self) -> float:
        return random.uniform(1, 3)

    @task
    def visit(self) -> None:
        event = random.choice(EVENTS)
        self.client.get(f"/events/{event}", name="GET /events")
        self.wait()
        order = self.buy(event)
        if order:
            self.wait()
            self.look_at(order)
        if random.random() < 0.1:
            self.client.client.clientpool.close()

    def buy(self, event: int) -> str | None:
        totals["sent"] += 1
        with self.client.post(
            "/orders",
            json={"event_id": event, "user_id": "load"},
            headers={"Idempotency-Key": str(uuid.uuid4())},
            name="POST /orders failed",
            catch_response=True,
        ) as response:
            if response.status_code == 201:
                response.request_meta["name"] = "POST /orders accepted"
                totals["accepted"] += 1
                response.success()
                return response.json()["id"]
            if response.status_code == 409:
                response.request_meta["name"] = "POST /orders sold out"
                totals["sold out"] += 1
                response.success()
            else:
                totals["failed"] += 1
                response.failure(f"status {response.status_code}")
        return None

    def look_at(self, order: str) -> None:
        with self.client.get(
            f"/orders/{order}", name="GET /orders", catch_response=True
        ) as response:
            if response.status_code == 404:
                totals["accepted but not found"] += 1


@events.quit.add_listener
def write_totals(**_: object) -> None:
    """Counts of the whole run, one file for each Locust process."""
    file = TOTALS.with_suffix(f".{os.getpid()}")
    # Renamed when complete, so a reader never sees half a file.
    part = file.with_name(f"{file.name}.part")
    part.write_text(json.dumps(totals))
    part.rename(file)
