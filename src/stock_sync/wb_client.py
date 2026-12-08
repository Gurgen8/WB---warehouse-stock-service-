"""HTTP-клиент учебного WB: лимиты запросов, повторы и подробный лог.

Повторяем только то, что может пройти при повторе: 429, 5xx, сетевые ошибки и таймауты.
Ошибки 4xx (неверные данные, нет товара, нет доступа) повтором не исправить, поэтому
они сразу уходят вызывающему коду как WbRequestError.
"""

import asyncio
import json
import logging
import random
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Self

import httpx

from stock_sync.config import Settings

http_log = logging.getLogger("stock_sync.http")

RETRYABLE_STATUSES = {429, 500, 502, 503, 504}
SENSITIVE_HEADERS = {"authorization", "cookie", "set-cookie"}


class WbError(Exception):
    pass


class WbRequestError(WbError):
    """WB ответил ошибкой, которую не исправить повтором (4xx, кроме 429)."""

    def __init__(self, status: int, body: Any, url: str):
        self.status = status
        self.body = body
        self.url = url
        super().__init__(f"WB {status} на {url}: {body}")


class WbUnavailableError(WbError):
    """Временная ошибка не прошла за max_attempts попыток."""


@dataclass(frozen=True)
class StockItem:
    chrt_id: int
    amount: int


def mask_headers(headers: httpx.Headers | dict[str, str]) -> dict[str, str]:
    return {k: ("***" if k.lower() in SENSITIVE_HEADERS else v) for k, v in dict(headers).items()}


def _body(content: bytes) -> Any:
    if not content:
        return None
    try:
        return json.loads(content)
    except ValueError:
        return content.decode("utf-8", errors="replace")


class HostRateLimiter:
    """Не даёт слать запросы чаще, чем разрешил WB.

    WB сообщает паузу в заголовке X-Ratelimit-Retry (секунды). Запоминаем её для хоста,
    и следующий запрос к этому хосту ждёт. Так не тратим попытки на заведомые 429.
    """

    def __init__(
        self, clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    ):
        self._not_before: dict[str, float] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._clock = clock
        self._sleep = sleep

    def lock(self, host: str) -> asyncio.Lock:
        return self._locks.setdefault(host, asyncio.Lock())

    async def wait(self, host: str) -> None:
        delay = self._not_before.get(host, 0.0) - self._clock()
        if delay > 0:
            await self._sleep(delay)

    def block_for(self, host: str, seconds: float) -> None:
        self._not_before[host] = max(self._not_before.get(host, 0.0), self._clock() + seconds)


class WbClient:
    def __init__(
        self,
        settings: Settings,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._s = settings
        self._sleep = sleep
        self._limiter = HostRateLimiter(sleep=sleep)
        self._http = httpx.AsyncClient(
            headers={"Authorization": settings.wb_token.get_secret_value()},
            timeout=settings.http_timeout_seconds,
            transport=transport,
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    # ---------- методы API ----------

    async def update_stocks(self, warehouse_id: int, items: list[StockItem]) -> None:
        """PUT /api/v3/stocks/{warehouseId}. Успех: 204. Ошибка по товарам: 409 со списком."""
        await self._request(
            "PUT",
            f"{self._s.wb_marketplace_url}/api/v3/stocks/{warehouse_id}",
            json={"stocks": [{"chrtId": i.chrt_id, "amount": i.amount} for i in items]},
        )

    async def list_warehouses(self) -> list[dict]:
        return await self._request("GET", f"{self._s.wb_marketplace_url}/api/v3/warehouses")

    async def list_orders(self, date_from: int, page_size: int = 1000) -> list[dict]:
        """Сборочные задания FBS за период (GET /api/v3/orders), постранично по next. Только чтение."""
        orders: list[dict] = []
        next_id = 0
        while True:
            data = await self._request(
                "GET",
                f"{self._s.wb_marketplace_url}/api/v3/orders?limit={page_size}&next={next_id}&dateFrom={date_from}",
            )
            page = data.get("orders") or []
            orders += page
            if len(page) < page_size or not data.get("next"):
                return orders
            next_id = data["next"]

    async def order_statuses(self, order_ids: list[int]) -> dict[int, str]:
        """id -> supplierStatus (POST /api/v3/orders/status, до 1000 id за запрос). Только чтение."""
        statuses: dict[int, str] = {}
        for start in range(0, len(order_ids), 1000):
            data = await self._request(
                "POST",
                f"{self._s.wb_marketplace_url}/api/v3/orders/status",
                json={"orders": order_ids[start : start + 1000]},
            )
            for o in data.get("orders") or []:
                statuses[o["id"]] = o.get("supplierStatus")
        return statuses

    async def iter_cards(self, page_size: int = 100):
        """Все карточки продавца, постранично по курсору (POST /content/v2/get/cards/list)."""
        cursor: dict[str, Any] = {"limit": page_size}
        while True:
            data = await self._request(
                "POST",
                f"{self._s.wb_content_url}/content/v2/get/cards/list",
                json={"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}},
            )
            cards = data.get("cards") or []
            for card in cards:
                yield card
            next_cursor = data.get("cursor") or {}
            if len(cards) < page_size or not next_cursor.get("nmID"):
                return
            cursor = {
                "limit": page_size,
                "updatedAt": next_cursor["updatedAt"],
                "nmID": next_cursor["nmID"],
            }

    # ---------- транспорт ----------

    async def _request(self, method: str, url: str, json: Any = None) -> Any:
        host = httpx.URL(url).host
        last_error: str = ""
        for attempt in range(1, self._s.max_attempts + 1):
            # Последовательно на хост: параллельные запросы при лимите ~1 rps дают только 429.
            async with self._limiter.lock(host):
                await self._limiter.wait(host)
                started = time.monotonic()
                try:
                    resp = await self._http.request(method, url, json=json)
                except httpx.TransportError as e:
                    self._log(method, url, json, attempt, started, error=repr(e))
                    last_error = repr(e)
                    retry_after = None
                else:
                    body = _body(resp.content)
                    self._log(method, url, json, attempt, started, resp=resp, resp_body=body)
                    retry_after = _retry_after(resp)
                    if retry_after is not None:
                        self._limiter.block_for(host, retry_after)
                    if resp.status_code < 400:
                        return body
                    if resp.status_code not in RETRYABLE_STATUSES:
                        raise WbRequestError(resp.status_code, body, url)
                    last_error = f"HTTP {resp.status_code}: {body}"

            if attempt < self._s.max_attempts:
                await self._sleep(self._backoff(attempt, retry_after))

        raise WbUnavailableError(
            f"{method} {url}: не прошло за {self._s.max_attempts} попыток, последняя ошибка: {last_error}"
        )

    def _backoff(self, attempt: int, retry_after: float | None) -> float:
        exp = min(self._s.backoff_max_seconds, self._s.backoff_base_seconds * 2 ** (attempt - 1))
        delay = max(exp, retry_after or 0.0)
        return delay + random.uniform(0, delay * 0.1)  # джиттер, чтобы не биться синхронно

    @staticmethod
    def _log(
        method: str,
        url: str,
        req_body: Any,
        attempt: int,
        started: float,
        *,
        resp: httpx.Response | None = None,
        resp_body: Any = None,
        error: str | None = None,
    ) -> None:
        # ТЗ: «каждый запрос и ответ целиком». Пишем целиком, но токен маскируем.
        record: dict[str, Any] = {
            "method": method,
            "url": url,
            "attempt": attempt,
            "duration_ms": round((time.monotonic() - started) * 1000),
            "request_body": req_body,
        }
        if resp is not None:
            record |= {
                "request_headers": mask_headers(resp.request.headers),
                "status": resp.status_code,
                "response_headers": mask_headers(resp.headers),
                "response_body": resp_body,
            }
        if error:
            record["error"] = error
        level = logging.INFO if resp is not None and resp.status_code < 400 else logging.WARNING
        http_log.log(level, "wb_http", extra={"payload": record})


def _header_float(resp: httpx.Response, name: str) -> float | None:
    value = resp.headers.get(name)
    if value is None:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None


def _retry_after(resp: httpx.Response) -> float | None:
    """Сколько секунд WB просит подождать перед следующим запросом к этому хосту."""
    for name in ("X-Ratelimit-Retry", "Retry-After"):
        value = _header_float(resp, name)
        if value is not None:
            return value
    # Запрос прошёл, но лимит исчерпан: следующий получит 429, если не подождать.
    if _header_float(resp, "X-Ratelimit-Remaining") == 0:
        return _header_float(resp, "X-Ratelimit-Reset") or 1.0
    return None
