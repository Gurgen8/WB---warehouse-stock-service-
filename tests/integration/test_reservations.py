"""Резерв под несобранные заказы: только new/confirm и только наш склад."""

from stock_sync.reservations import fetch_reserved
from tests.fake_wb import WAREHOUSE_ID

OTHER_WAREHOUSE = 122906


async def test_counts_only_unshipped_orders_of_our_warehouse(client, fake_wb):
    fake_wb.orders = [
        (1, 100, "new", WAREHOUSE_ID),
        (2, 100, "confirm", WAREHOUSE_ID),
        (3, 100, "complete", WAREHOUSE_ID),  # отгружен — склад уже вычел
        (4, 100, "cancel", WAREHOUSE_ID),  # отменён — товар не продан
        (5, 200, "new", OTHER_WAREHOUSE),  # чужой склад («Люберцы», другой проект)
        (6, 300, "new", WAREHOUSE_ID),
    ]
    reserved = await fetch_reserved(client, WAREHOUSE_ID, lookback_days=30)
    assert reserved == {100: 2, 300: 1}


async def test_no_orders_no_status_request(client, fake_wb):
    assert await fetch_reserved(client, WAREHOUSE_ID, 30) == {}
    assert [r.url.path for r in fake_wb.requests] == ["/api/v3/orders"]
