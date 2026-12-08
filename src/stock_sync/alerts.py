"""Уведомления о проблемах с файлом выгрузки.

Ответ заказчика (08.12): если файла нет или он пустой — ничего не трогать на WB и сразу сообщить.
Проход раз в минуту, поэтому шлём не каждую минуту, а: при появлении проблемы, напоминание раз
в ALERT_REPEAT_MINUTES, пока проблема есть, и одно сообщение, когда всё снова в порядке.
"""

import logging
import time
from collections.abc import Callable
from typing import Protocol

import httpx

from stock_sync.config import Settings

log = logging.getLogger(__name__)


class Notifier(Protocol):
    async def send(self, text: str) -> None: ...


class TelegramNotifier:
    def __init__(self, bot_token: str, chat_id: str, transport: httpx.AsyncBaseTransport | None = None):
        self._url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        self._chat_id = chat_id
        self._transport = transport

    async def send(self, text: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=10, transport=self._transport) as http:
                resp = await http.post(self._url, json={"chat_id": self._chat_id, "text": text})
            if resp.status_code != 200:
                log.error("Telegram не принял уведомление: HTTP %s %s", resp.status_code, resp.text[:300])
        except httpx.HTTPError as e:
            # Не пишем str(e): в нём URL, а в URL — токен бота.
            log.error("Не удалось отправить уведомление в Telegram: %s", type(e).__name__)


class LogNotifier:
    """Если Telegram не настроен: тревога хотя бы в лог и на страницу статуса."""

    async def send(self, text: str) -> None:
        log.error("ТРЕВОГА: %s", text)


def make_notifier(settings: Settings) -> Notifier:
    if settings.telegram_bot_token and settings.telegram_chat_id:
        return TelegramNotifier(settings.telegram_bot_token.get_secret_value(), settings.telegram_chat_id)
    return LogNotifier()


class FileAlerts:
    """Решает, когда слать уведомление о файле, чтобы не спамить каждую минуту."""

    def __init__(self, notifier: Notifier, repeat_seconds: float, clock: Callable[[], float] = time.monotonic):
        self._notifier = notifier
        self._repeat = repeat_seconds
        self._clock = clock
        self._active_since: float | None = None
        self._last_sent = 0.0

    async def update(self, file_problem: str | None) -> None:
        now = self._clock()
        if file_problem:
            first = self._active_since is None
            if first:
                self._active_since = now
            if first or now - self._last_sent >= self._repeat:
                minutes = round((now - self._active_since) / 60)
                prefix = "⚠️ Остатки WB не обновляются" if first else f"⚠️ Всё ещё ({minutes} мин)"
                await self._notifier.send(f"{prefix}: {file_problem}. Остатки на WB не трогаю.")
                self._last_sent = now
        elif self._active_since is not None:
            self._active_since = None
            await self._notifier.send("✅ Файл выгрузки снова в порядке, остатки на WB обновляются.")
