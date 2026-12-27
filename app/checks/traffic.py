import asyncio
import random
import threading
import time
import uuid
from collections import Counter

import httpx
from cluster import Cluster


class Traffic:
    """Users who retry once with the same key when a connection breaks or the API answers 5xx."""

    def __init__(self, event: int):
        self.event = event
        self.first_try, self.final = Counter(), Counter()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=lambda: asyncio.run(self._users()))

    def __enter__(self):
        self._thread.start()
        time.sleep(2)
        return self

    def __exit__(self, *_):
        time.sleep(2)
        self._stop.set()
        self._thread.join()

    async def _users(self):
        await asyncio.gather(*(self._user() for _ in range(20)))

    async def _user(self):
        async with httpx.AsyncClient(base_url=Cluster.url, timeout=10) as client:
            while not self._stop.is_set():
                key = str(uuid.uuid4())
                result = await self._buy(client, key)
                self.first_try[result] += 1
                if not isinstance(result, int) or result >= 500:
                    result = await self._buy(client, key)
                self.final[result] += 1
                await asyncio.sleep(random.uniform(0.05, 0.15))

    async def _buy(self, client: httpx.AsyncClient, key: str) -> int | str:
        try:
            response = await client.post(
                "/orders",
                json={"event_id": self.event, "user_id": "load"},
                headers={"Idempotency-Key": key},
            )
            return response.status_code
        except httpx.HTTPError as error:
            return type(error).__name__
