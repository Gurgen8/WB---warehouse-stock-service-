"""Отправка пачками: ошибка одного товара не должна мешать остальным."""

import pytest

from stock_sync.catalog import Catalog
from stock_sync.sync import StockSender
from stock_sync.wb_client import StockItem, WbRequestError
from tests.fake_wb import WAREHOUSE_ID


def sender(client, fake_wb, batch_size=1000):
    catalog = Catalog(chrt_to_barcodes={c: b for c, b in fake_wb.sizes.items()})
    return StockSender(client, WAREHOUSE_ID, catalog, batch_size)


async def test_batches_by_batch_size(client, fake_wb):
    fake_wb.sizes = {i: [f"b{i}"] for i in range(1, 2501)}
    s = sender(client, fake_wb)
    await s.send([StockItem(i, i % 7) for i in range(1, 2501)])
    assert [len(c) for c in fake_wb.put_calls()] == [1000, 1000, 500]
    assert s.updated == 2500 and s.failures == []


async def test_409_with_item_list_resends_only_good_items(client, fake_wb):
    fake_wb.sizes = {1: ["111"], 2: ["222"], 3: ["333"]}
    s = sender(client, fake_wb)
    await s.send([StockItem(1, 5), StockItem(99, 1), StockItem(3, 0)])
    assert fake_wb.stocks == {1: 5, 3: 0}
    assert s.updated == 2
    assert [(f.chrt_id, f.reason) for f in s.failures] == [(99, "WB 409: NotFound Not found")]
    assert len(fake_wb.put_calls()) == 2  # пачка, затем пачка без плохого товара


async def test_opaque_error_is_isolated_by_bisection(client, fake_wb):
    fake_wb.sizes = {i: [f"b{i}"] for i in range(1, 17)}
    fake_wb.opaque_bad = {11}
    s = sender(client, fake_wb)
    await s.send([StockItem(i, 1) for i in range(1, 17)])
    assert [f.chrt_id for f in s.failures] == [11]
    assert s.updated == 15
    assert len(fake_wb.put_calls()) <= 2 * 4 + 1  # ~2·log2(16), а не 16 запросов


async def test_auth_error_aborts(client, fake_wb):
    fake_wb.scripted.append((401, {}, {"title": "unauthorized"}))
    with pytest.raises(WbRequestError):
        await sender(client, fake_wb).send([StockItem(1, 1)])


async def test_unavailable_marks_chunk_failed_and_continues(client, fake_wb):
    fake_wb.sizes = {1: ["111"], 2: ["222"]}
    fake_wb.scripted.extend([(503, {}, {})] * 3)  # первая пачка исчерпает попытки
    s = sender(client, fake_wb, batch_size=1)
    await s.send([StockItem(1, 1), StockItem(2, 2)])
    assert [f.chrt_id for f in s.failures] == [1]
    assert fake_wb.stocks == {2: 2}
