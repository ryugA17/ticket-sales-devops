import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Settings:
    database_url: str
    pool_size: int = 10
    payment_seconds: float = 0.05
    payment_fail_rate: float = 0.0
    claim_seconds: float = 30
    worker_concurrency: int = 16
    port: int = 8000
    drain_seconds: int = 8

    @classmethod
    def from_env(cls) -> Settings:
        env = os.environ
        settings = cls(
            database_url=env["DATABASE_URL"],
            pool_size=int(env.get("POOL_SIZE", cls.pool_size)),
            payment_seconds=float(env.get("PAYMENT_SECONDS", cls.payment_seconds)),
            payment_fail_rate=float(env.get("PAYMENT_FAIL_RATE", cls.payment_fail_rate)),
            claim_seconds=float(env.get("CLAIM_SECONDS", cls.claim_seconds)),
            worker_concurrency=int(env.get("WORKER_CONCURRENCY", cls.worker_concurrency)),
            port=int(env.get("PORT", cls.port)),
            drain_seconds=int(env.get("DRAIN_SECONDS", cls.drain_seconds)),
        )
        if not 0 <= settings.payment_fail_rate <= 1:
            raise ValueError("PAYMENT_FAIL_RATE must be between 0 and 1")
        if settings.worker_concurrency < 1:
            raise ValueError("WORKER_CONCURRENCY must be at least 1")
        return settings
