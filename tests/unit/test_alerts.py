import httpx

from stock_sync.alerts import Alerts, Heartbeat, TelegramNotifier


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


class Collect:
    def __init__(self):
        self.sent: list[str] = []

    async def send(self, text: str) -> None:
        self.sent.append(text)


async def test_alert_once_then_hourly_reminder_then_recovery():
    clock, out = Clock(), Collect()
    alerts = Alerts(out, repeat_seconds=3600, clock=clock)

    await alerts.update(None)
    assert out.sent == []  # всё хорошо — молчим

    await alerts.update("файл не найден")
    assert len(out.sent) == 1 and "файл не найден" in out.sent[0]

    for minute in range(1, 60):
        clock.t = minute * 60
        await alerts.update("файл не найден")
    assert len(out.sent) == 1  # не спамим каждую минуту

    clock.t = 3600
    await alerts.update("файл не найден")
    assert len(out.sent) == 2 and "60 мин" in out.sent[1]

    await alerts.update(None)
    assert len(out.sent) == 3 and "в порядке" in out.sent[2]
    await alerts.update(None)
    assert len(out.sent) == 3


async def test_telegram_request_and_token_not_logged(caplog):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        raise httpx.ConnectError("boom", request=request)

    notifier = TelegramNotifier("123:SECRET", "42", transport=httpx.MockTransport(handler))
    await notifier.send("тест")  # сетевая ошибка не роняет проход
    assert seen[0].url.path == "/bot123:SECRET/sendMessage"
    assert b'"chat_id":"42"' in seen[0].content.replace(b" ", b"")
    assert "SECRET" not in caplog.text


async def test_heartbeat_pings_url_and_survives_network_error(caplog):
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        raise httpx.ConnectError("boom", request=request)

    await Heartbeat("https://hc.example/secret-uuid", transport=httpx.MockTransport(handler)).ping()
    assert seen == ["https://hc.example/secret-uuid"]
    assert "secret-uuid" not in caplog.text
    await Heartbeat(None).ping()  # не настроен — ничего не делает
