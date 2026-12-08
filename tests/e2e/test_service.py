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
    assert {i["barcode"]: i["line"] for i in api["issues"]} == {"222": 3, "444": 5}  # строка файла у каждой проблемы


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
    assert len(notifier.sent) == 2 and "в порядке" in notifier.sent[1]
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


async def test_wb_failures_alert_only_after_three_in_row(settings, fake_wb, syncer, notifier):
    # «Как я узнаю, что сервис встал?» — уровень 1: сервис жив, но WB не принимает
    fake_wb.sizes = {1: ["111"]}
    write_csv(settings.stocks_file, [("111", "5")])
    await syncer.catalog_cache.get(syncer.client)
    for _ in range(3):
        fake_wb.scripted.append((401, {}, {"title": "unauthorized"}))
        await syncer.run_once()
    assert len(notifier.sent) == 1 and "3 проходов подряд" in notifier.sent[0]
    await syncer.run_once()  # WB снова в порядке
    assert "снова всё в порядке" in notifier.sent[-1].lower()


async def test_heartbeat_only_after_working_pass(settings, fake_wb, syncer):
    pings: list[int] = []

    class CountingHeartbeat:
        async def ping(self):
            pings.append(1)

    syncer.heartbeat = CountingHeartbeat()
    fake_wb.sizes = {1: ["111"]}
    await syncer.run_once()  # нет файла — не рабочий проход
    assert pings == []
    write_csv(settings.stocks_file, [("111", "5")])
    await syncer.run_once()
    assert pings == [1]


async def test_health_503_when_no_passes_for_long(settings, fake_wb, syncer):
    # Уровень 2: планировщик завис — /health отвечает 503, Docker/мониторинг это видят
    fake_wb.sizes = {1: ["111"]}
    write_csv(settings.stocks_file, [("111", "5")])
    await syncer.run_once()
    app = page(settings, syncer)
    assert app.get("/health").status_code == 200
    settings.sync_interval_seconds = -1000  # «прошло» больше трёх интервалов
    resp = app.get("/health")
    assert resp.status_code == 503 and resp.json()["ok"] is False


async def test_file_constantly_rewritten_alerts_instead_of_silently_skipping(settings, fake_wb, syncer, notifier):
    # Найдено на самопроверке: файл «всё время пишется» — проходы тихо пропускались, тревоги не было
    settings.file_stable_seconds = 3600  # любой свежий файл считается «ещё пишется»
    pings: list[int] = []

    class CountingHeartbeat:
        async def ping(self):
            pings.append(1)

    syncer.heartbeat = CountingHeartbeat()
    write_csv(settings.stocks_file, [("111", "5")])
    for _ in range(3):
        assert (await syncer.run_once()).status == "skipped"
    assert len(notifier.sent) == 1 and "ещё пишется" in notifier.sent[0]
    assert pings == []  # мониторинг тоже должен заметить
    assert fake_wb.requests == []


async def test_unshipped_orders_subtracted_from_shelf_stock(settings, fake_wb, syncer):
    # Ответ заказчика: в выгрузке — что на полке; несобранные заказы ещё там, но уже проданы
    fake_wb.sizes = {1: ["111"], 2: ["222"]}
    fake_wb.orders = [(10, 1, "new", 615903), (11, 1, "confirm", 615903), (12, 1, "complete", 615903)]
    write_csv(settings.stocks_file, [("111", "5"), ("222", "3")])
    result = await syncer.run_once()
    assert fake_wb.stocks == {1: 3, 2: 3}
    assert result.reserved == 2
    assert page(settings, syncer).get("/api/status").json()["last_run"]["reserved"] == 2


async def test_orders_unavailable_fails_pass_without_sending_shelf_stock(settings, fake_wb, syncer):
    # Не знаем заказы — не отправляем остаток с полки (вернули бы в продажу проданное)
    fake_wb.sizes = {1: ["111"]}
    fake_wb.stocks = {1: 2}
    write_csv(settings.stocks_file, [("111", "5")])
    await syncer.catalog_cache.get(syncer.client)
    fake_wb.scripted.extend([(503, {}, {})] * 3)  # GET /api/v3/orders исчерпывает попытки
    result = await syncer.run_once()
    assert result.status == "failed"
    assert fake_wb.put_calls() == []
    assert fake_wb.stocks == {1: 2}
