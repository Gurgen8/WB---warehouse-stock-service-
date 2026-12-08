"""Уведомления: «остатки не обновляются» и heartbeat «сервис жив».

Ответы заказчика (08.12):
- нет файла или он пустой — ничего не трогать на WB и сразу сообщить;
- «как я узнаю, что сервис встал?» — три уровня:
  1. сервис жив, но проходы падают (WB недоступен, токен) — тревога после N неудачных проходов подряд;
  2. сервис завис — /health отвечает 503 (см. service.py);
  3. процесс умер — сам он об этом не скажет, поэтому после каждого рабочего прохода шлём heartbeat
     во внешний мониторинг (Healthchecks.io и т.п.), и тот пишет, если heartbeat пропал.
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


class Alerts:
    """Решает, когда слать уведомление, чтобы не спамить каждую минуту."""

    def __init__(self, notifier: Notifier, repeat_seconds: float, clock: Callable[[], float] = time.monotonic):
        self._notifier = notifier
        self._repeat = repeat_seconds
        self._clock = clock
        self._active_since: float | None = None
        self._last_sent = 0.0

    async def update(self, problem: str | None) -> None:
        now = self._clock()
        if problem:
            first = self._active_since is None
            if first:
                self._active_since = now
            if first or now - self._last_sent >= self._repeat:
                minutes = round((now - self._active_since) / 60)
                prefix = "⚠️ Остатки WB не обновляются" if first else f"⚠️ Всё ещё ({minutes} мин)"
                await self._notifier.send(f"{prefix}: {problem}")
                self._last_sent = now
        elif self._active_since is not None:
            self._active_since = None
            await self._notifier.send("✅ Снова всё в порядке: остатки на WB обновляются.")


class Heartbeat:
    """Сигнал «я жив» внешнему мониторингу после каждого рабочего прохода."""

    def __init__(self, url: str | None, transport: httpx.AsyncBaseTransport | None = None):
        self._url = url
        self._transport = transport

    async def ping(self) -> None:
        if not self._url:
            return
        try:
            async with httpx.AsyncClient(timeout=10, transport=self._transport) as http:
                await http.get(self._url)
        except httpx.HTTPError as e:
            # URL heartbeat — по сути секрет (по нему можно «оживить» монитор), не логируем.
            log.warning("Heartbeat не отправлен: %s", type(e).__name__)
