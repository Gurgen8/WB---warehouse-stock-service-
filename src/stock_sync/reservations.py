"""Резерв под несобранные заказы FBS.

Ответ заказчика (08.12): в выгрузке — то, что физически лежит на полках; отгруженное оттуда уже убрано.
Значит, товар из заказа, который ещё не отгружен, лежит на полке и попадает в выгрузку, хотя уже продан.
Если отправить на WB остаток с полки как есть, мы каждую минуту возвращаем проданный товар в продажу.

Поэтому: остаток на WB = на полке − несобранные заказы нашего склада.
Несобранные = supplierStatus new (новое задание) или confirm (на сборке).
complete (отгружено) склад уже вычел сам; cancel — товар не продан.
"""

import time
from collections import Counter

from stock_sync.wb_client import WbClient

UNSHIPPED_STATUSES = {"new", "confirm"}


async def fetch_reserved(client: WbClient, warehouse_id: int, lookback_days: int) -> Counter[int]:
    """chrtId -> сколько штук в несобранных заказах нашего склада."""
    date_from = int(time.time()) - lookback_days * 86400
    orders = [o for o in await client.list_orders(date_from) if o.get("warehouseId") == warehouse_id]
    if not orders:
        return Counter()
    statuses = await client.order_statuses([o["id"] for o in orders])
    # Одно сборочное задание FBS = одна единица товара.
    return Counter(o["chrtId"] for o in orders if statuses.get(o["id"]) in UNSHIPPED_STATUSES)
