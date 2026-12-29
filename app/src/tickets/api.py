import hmac
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated
from uuid import UUID

import psycopg
from fastapi import FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Histogram, generate_latest
from psycopg.rows import dict_row
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, Field

from tickets import orders
from tickets.config import Settings
from tickets.db import create_pool, create_readiness_pool
from tickets.migrate import SCHEMA_IS_READY

REQUESTS = Counter("http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram(
    "http_request_duration_seconds",
    "HTTP request time",
    ["method", "route", "status"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5),
)

METHODS = {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}


class NewOrder(BaseModel):
    event_id: int = Field(ge=orders.TEST_EVENT, lt=2**63)
    user_id: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00]+$")


class OrderView(BaseModel):
    id: UUID
    event_id: int
    user_id: str
    status: orders.Status


class EventView(BaseModel):
    id: int
    name: str
    capacity: int
    reserved: int


def _view(order: orders.Order) -> OrderView:
    return OrderView(
        id=order.id, event_id=order.event_id, user_id=order.user_id, status=order.status
    )


def create_app(settings: Settings) -> FastAPI:
    pool = create_pool(settings)
    readiness_pool = create_readiness_pool(settings)
    test_order_key = orders.test_order_key(settings.database_url).encode()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        pool.open()
        await readiness_pool.open()
        yield
        await readiness_pool.close(timeout=1)
        pool.close(timeout=1)

    app = FastAPI(title="Tickets", lifespan=lifespan)

    @app.middleware("http")
    async def measure(request: Request, call_next):
        started = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = getattr(request.scope.get("route"), "path", "unmatched")
            if getattr(request.state, "test_order", False):
                route = "test order"  # neither a sale nor a failed request of a buyer
            method = request.method if request.method in METHODS else "other"
            labels = (method, route, str(status))
            REQUESTS.labels(*labels).inc()
            LATENCY.labels(*labels).observe(time.perf_counter() - started)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(psycopg.OperationalError)
    def database_unavailable(_request: Request, _error: Exception) -> Response:
        return Response(status_code=503, headers={"Retry-After": "1"})

    @app.exception_handler(RequestValidationError)
    def invalid_request(_request: Request, error: RequestValidationError) -> Response:
        # The default reply repeats the input, which may not be valid UTF-8.
        problems = [{"loc": e["loc"], "msg": e["msg"], "type": e["type"]} for e in error.errors()]
        return JSONResponse({"detail": problems}, status_code=422)

    @app.post("/orders", status_code=201)
    def create_order(
        new: NewOrder,
        request: Request,
        response: Response,
        idempotency_key: Annotated[str, Header(min_length=1, max_length=200)],
        test_order: Annotated[str, Header(max_length=200)] = "",
    ) -> OrderView:
        if new.event_id == orders.TEST_EVENT:
            if not hmac.compare_digest(test_order.encode(), test_order_key):
                raise HTTPException(404, "event not found")
            request.state.test_order = True
        try:
            with pool.connection() as conn:
                order, created = orders.create_order(
                    conn, new.event_id, new.user_id, idempotency_key
                )
        except orders.SoldOut:
            raise HTTPException(409, "sold out") from None
        except orders.EventNotFound:
            raise HTTPException(404, "event not found") from None
        except orders.KeyReused:
            raise HTTPException(422, "idempotency key was used for another order") from None
        if not created:
            response.status_code = 200
        return _view(order)

    @app.get("/orders/{order_id}")
    def get_order(order_id: UUID, request: Request) -> OrderView:
        with pool.connection() as conn:
            order = orders.get_order(conn, order_id)
        if order is None:
            raise HTTPException(404, "order not found")
        request.state.test_order = order.event_id == orders.TEST_EVENT
        return _view(order)

    @app.get("/events/{event_id}")
    def get_event(event_id: int) -> EventView:
        with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cur:
            event = cur.execute(
                "SELECT id, name, capacity, reserved FROM events WHERE id = %s", (event_id,)
            ).fetchone()
        if event is None:
            raise HTTPException(404, "event not found")
        return EventView(**event)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz() -> dict[str, str]:
        try:
            async with readiness_pool.connection() as conn:
                ready = (await (await conn.execute(SCHEMA_IS_READY)).fetchone())[0]
        except psycopg.Error, PoolTimeout:
            ready = False
        if not ready:
            raise HTTPException(503, "database not ready")
        return {"status": "ready"}

    @app.get("/metrics")
    async def metrics() -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    return app
