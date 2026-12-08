"""Фейковый WB для тестов: повторяет поведение учебного WB, замеченное вручную.

- PUT /api/v3/stocks/{wh}: 204; 409 со списком [{code, message, data:[{chrtId,...}]}] для
  неизвестных chrtId; 400 на пустой список и на sku вместо chrtId.
- POST /content/v2/get/cards/list: курсорная пагинация.
- Можно заранее подложить «сбои»: очередь статусов, которые вернутся первыми.
"""

import json
from collections import deque
from dataclasses import dataclass, field

import httpx

WAREHOUSE_ID = 615903


@dataclass
class FakeWb:
    # chrtId -> список баркодов
    sizes: dict[int, list[str]] = field(default_factory=dict)
    stocks: dict[int, int] = field(default_factory=dict)
    # Сколько раз отдать 409 без указания товаров на пачку, содержащую этот chrtId
    opaque_bad: set[int] = field(default_factory=set)
    scripted: deque = field(default_factory=deque)  # (status, headers, body) для ближайших ответов
    requests: list[httpx.Request] = field(default_factory=list)
    page_size_seen: list[int] = field(default_factory=list)
    # Сборочные задания: (id, chrtId, supplierStatus, warehouseId)
    orders: list[tuple[int, int, str, int]] = field(default_factory=list)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def put_calls(self) -> list[list[dict]]:
        return [json.loads(r.content)["stocks"] for r in self.requests if r.method == "PUT"]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.headers.get("Authorization") != "test-token":
            return httpx.Response(401, json={"title": "unauthorized"})
        if self.scripted:
            status, headers, body = self.scripted.popleft()
            return httpx.Response(status, headers=headers, json=body)

        path = request.url.path
        if request.method == "PUT" and path.startswith("/api/v3/stocks/"):
            return self._put_stocks(request)
        if request.method == "POST" and path == "/content/v2/get/cards/list":
            return self._cards(request)
        if request.method == "GET" and path == "/api/v3/orders":
            orders = [{"id": i, "chrtId": c, "warehouseId": w} for i, c, _, w in self.orders]
            return httpx.Response(200, json={"orders": orders, "next": 0})
        if request.method == "POST" and path == "/api/v3/orders/status":
            ids = set(json.loads(request.content)["orders"])
            st = [{"id": i, "supplierStatus": s} for i, _, s, _ in self.orders if i in ids]
            return httpx.Response(200, json={"orders": st})
        if request.method == "GET" and path == "/api/v3/warehouses":
            return httpx.Response(200, json=[{"id": WAREHOUSE_ID, "name": "Основной склад"}])
        return httpx.Response(404, json={"title": "Not Found"})

    def _put_stocks(self, request: httpx.Request) -> httpx.Response:
        if int(request.url.path.rsplit("/", 1)[1]) != WAREHOUSE_ID:
            return httpx.Response(404, json={"title": "warehouse not found"})
        stocks = json.loads(request.content).get("stocks") or []
        if not stocks:
            return httpx.Response(400, json={"code": "IncorrectRequestBody", "message": "Incorrect required body"})
        if any("chrtId" not in s for s in stocks):
            return httpx.Response(400, json={"code": "SKUUploadDisabled", "message": "use chrtId"})
        if any(s["chrtId"] in self.opaque_bad for s in stocks):
            return httpx.Response(409, json={"code": "Conflict", "message": "something is wrong"})
        unknown = [s for s in stocks if s["chrtId"] not in self.sizes]
        if unknown:
            data = [{"sku": "", "chrtId": s["chrtId"], "amount": s["amount"]} for s in unknown]
            return httpx.Response(409, json=[{"data": data, "code": "NotFound", "message": "Not found"}])
        for s in stocks:
            self.stocks[s["chrtId"]] = s["amount"]
        return httpx.Response(204)

    def _cards(self, request: httpx.Request) -> httpx.Response:
        cursor = json.loads(request.content)["settings"]["cursor"]
        limit = cursor["limit"]
        self.page_size_seen.append(limit)
        ids = sorted(self.sizes)
        start = 0
        if "nmID" in cursor:
            start = ids.index(cursor["nmID"]) + 1
        page = ids[start : start + limit]
        # Для простоты одна карточка = один размер, nmID = chrtId.
        cards = [{"nmID": c, "sizes": [{"chrtID": c, "skus": self.sizes[c]}]} for c in page]
        next_cursor = {"updatedAt": "2026-12-08T00:00:00Z", "nmID": page[-1], "total": len(page)} if page else {}
        return httpx.Response(200, json={"cards": cards, "cursor": next_cursor})
