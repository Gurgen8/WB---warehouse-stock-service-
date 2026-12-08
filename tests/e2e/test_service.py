"""Сквозные сценарии: файл -> проход -> фейковый WB -> история -> страница статуса."""

import pytest
from fastapi.testclient import TestClient

from stock_sync.config import MissingFilePolicy
from stock_sync.service import Syncer, create_app
from stock_sync.storage import Store
from tests.conftest import write_csv


@pytest.fixture
def syncer(settings, client):
    return Syncer(settings, Store(settings.db_path), client)


def page(settings, syncer) -> TestClient:
    return TestClient(create_app(settings, syncer, schedule=False))


async def test_full_pass_and_status_page(settings, fake_wb, syncer):
    fake_wb.sizes = {1: ["111"], 2: ["222"], 3: ["333"]}
    write_csv(settings.stocks_file, [("111", "5"), ("222", "н/д"), ("333", "0"), ("444", "9")])

    result = await syncer.run_once()

    assert result.status == "partial"
    assert (result.file_rows, result.planned, result.updated, result.failed, result.skipped) == (4, 2, 2, 0, 2)
    assert fake_wb.stocks == {1: 5, 3: 0}  # 222 с «н/д» не тронут

    api = page(settings, syncer).get("/api/status").json()
    assert api["last_run"]["status"] == "partial"
    # Битые строки файла — первыми, раньше «нет на WB»
    assert [(i["kind"], i["barcode"]) for i in api["issues"]] == [("rejected", "222"), ("unknown_barcode", "444")]
    html = page(settings, syncer).get("/").text
    assert "Последний проход" in html and "444" in html
    assert "Ошибка в строке файла: <b>1</b>" in html


async def test_clean_pass_is_ok(settings, fake_wb, syncer):
    fake_wb.sizes = {1: ["111"]}
    write_csv(settings.stocks_file, [("111", "5")])
    assert (await syncer.run_once()).status == "ok"


async def test_missing_file_default_does_not_touch_wb(settings, fake_wb, syncer):
    fake_wb.sizes = {1: ["111"]}
    fake_wb.stocks = {1: 50}
    result = await syncer.run_once()
    assert result.status == "failed"
    assert "НЕ менялись" in result.message
    assert fake_wb.put_calls() == []
    assert fake_wb.stocks == {1: 50}


async def test_empty_file_zero_all_policy(settings, fake_wb, syncer):
    settings.missing_file_policy = MissingFilePolicy.ZERO_ALL
    fake_wb.sizes = {1: ["111"], 2: ["222", "223"]}
    fake_wb.stocks = {1: 50, 2: 7}
    write_csv(settings.stocks_file, [])
    result = await syncer.run_once()
    assert result.status == "ok"
    assert fake_wb.stocks == {1: 0, 2: 0}


async def test_bad_header_never_zeroes(settings, fake_wb, syncer):
    settings.missing_file_policy = MissingFilePolicy.ZERO_ALL
    fake_wb.sizes = {1: ["111"]}
    write_csv(settings.stocks_file, [("111", "5")], header="sku,qty")
    result = await syncer.run_once()
    assert result.status == "failed"
    assert fake_wb.put_calls() == []


async def test_wrong_token_fails_pass_with_hint(settings, fake_wb, syncer):
    fake_wb.sizes = {1: ["111"]}
    write_csv(settings.stocks_file, [("111", "5")])
    syncer.catalog_cache._catalog = None
    fake_wb.scripted.append((200, {}, {"cards": [{"sizes": [{"chrtID": 1, "skus": ["111"]}]}], "cursor": {}}))
    fake_wb.scripted.append((401, {}, {"title": "unauthorized"}))
    result = await syncer.run_once()
    assert result.status == "failed"
    assert "проверьте токен" in result.message
