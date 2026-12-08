"""Сквозные сценарии: файл -> проход -> фейковый WB -> история -> страница статуса."""

import pytest
from fastapi.testclient import TestClient

from stock_sync.service import Syncer, create_app
from stock_sync.storage import Store
from tests.conftest import write_csv


class FakeNotifier:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


@pytest.fixture
def notifier():
    return FakeNotifier()


@pytest.fixture
def syncer(settings, client, notifier):
    return Syncer(settings, Store(settings.db_path), client, notifier)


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


@pytest.mark.parametrize(
    ("rows", "header", "problem"),
    [
        (None, None, "файл не найден"),
        ([], "баркод;остаток", "файл пустой"),
        ([("111", "5")], "sku,qty", "неверный формат"),
    ],
)
async def test_file_problem_never_touches_wb_and_alerts(settings, fake_wb, syncer, notifier, rows, header, problem):
    # Ответ заказчика: нет файла или пустой — ничего не трогать на WB и сразу сказать
    fake_wb.sizes = {1: ["111"]}
    fake_wb.stocks = {1: 50}
    if rows is not None:
        write_csv(settings.stocks_file, rows, header=header)
    result = await syncer.run_once()
    assert result.status == "failed"
    assert problem in result.message and "НЕ менялись" in result.message
    assert fake_wb.requests == []  # к WB даже не обращались
    assert fake_wb.stocks == {1: 50}
    assert len(notifier.sent) == 1 and problem in notifier.sent[0]


async def test_alert_not_repeated_every_minute_and_recovery_announced(settings, fake_wb, syncer, notifier):
    fake_wb.sizes = {1: ["111"]}
    await syncer.run_once()
    await syncer.run_once()
    assert len(notifier.sent) == 1  # второй проход через минуту — без повтора
    write_csv(settings.stocks_file, [("111", "5")])
    await syncer.run_once()
    assert len(notifier.sent) == 2 and "снова в порядке" in notifier.sent[1]
    assert fake_wb.stocks == {1: 5}


async def test_wrong_token_fails_pass_with_hint(settings, fake_wb, syncer):
    fake_wb.sizes = {1: ["111"]}
    write_csv(settings.stocks_file, [("111", "5")])
    syncer.catalog_cache._catalog = None
    fake_wb.scripted.append((200, {}, {"cards": [{"sizes": [{"chrtID": 1, "skus": ["111"]}]}], "cursor": {}}))
    fake_wb.scripted.append((401, {}, {"title": "unauthorized"}))
    result = await syncer.run_once()
    assert result.status == "failed"
    assert "проверьте токен" in result.message
