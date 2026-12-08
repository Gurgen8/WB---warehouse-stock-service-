"""Клиент WB против фейкового WB: повторы, лимиты, маскировка токена, пагинация."""

import json
import logging

import pytest

from stock_sync.wb_client import StockItem, WbRequestError, WbUnavailableError
from tests.fake_wb import WAREHOUSE_ID

TOO_MANY = (429, {"X-Ratelimit-Retry": "1", "X-Ratelimit-Limit": "1"}, {"title": "too many requests"})


async def test_retries_429_then_succeeds(client, fake_wb):
    fake_wb.sizes = {1: ["111"]}
    fake_wb.scripted.extend([TOO_MANY, TOO_MANY])
    await client.update_stocks(WAREHOUSE_ID, [StockItem(1, 5)])
    assert fake_wb.stocks == {1: 5}
    assert len(fake_wb.requests) == 3


async def test_gives_up_on_persistent_5xx(client, fake_wb):
    fake_wb.scripted.extend([(503, {}, {"title": "down"})] * 10)
    with pytest.raises(WbUnavailableError):
        await client.update_stocks(WAREHOUSE_ID, [StockItem(1, 5)])
    assert len(fake_wb.requests) == 3  # max_attempts, а не «пока не пройдёт»


@pytest.mark.parametrize("status", [400, 401, 403, 404, 409])
async def test_does_not_retry_client_errors(client, fake_wb, status):
    fake_wb.scripted.append((status, {}, {"title": "nope"}))
    with pytest.raises(WbRequestError) as e:
        await client.update_stocks(WAREHOUSE_ID, [StockItem(1, 5)])
    assert e.value.status == status
    assert len(fake_wb.requests) == 1


async def test_logs_full_exchange_but_masks_token(client, fake_wb, caplog):
    fake_wb.sizes = {1: ["111"]}
    with caplog.at_level(logging.INFO, logger="stock_sync.http"):
        await client.update_stocks(WAREHOUSE_ID, [StockItem(1, 5)])
    payload = caplog.records[-1].payload
    assert payload["request_body"] == {"stocks": [{"chrtId": 1, "amount": 5}]}
    assert payload["status"] == 204
    assert payload["request_headers"]["authorization"] == "***"
    assert "test-token" not in json.dumps(payload)


async def test_cards_pagination_reads_everything(client, fake_wb):
    fake_wb.sizes = {i: [f"b{i}"] for i in range(1, 251)}
    cards = [c async for c in client.iter_cards(page_size=100)]
    assert len(cards) == 250
    assert fake_wb.page_size_seen == [100, 100, 100]
