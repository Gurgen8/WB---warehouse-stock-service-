"""Сборка сервиса: планировщик проходов и страница статуса в одном процессе."""

import asyncio
import contextlib
import logging
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates

from stock_sync.alerts import Alerts, Heartbeat, Notifier, make_notifier
from stock_sync.catalog import CatalogCache
from stock_sync.config import Settings
from stock_sync.storage import RunResult, Store
from stock_sync.sync import run_pass
from stock_sync.wb_client import WbClient

log = logging.getLogger(__name__)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


class Syncer:
    """Держит клиент WB и кеш каталога между проходами. Проходы никогда не пересекаются."""

    def __init__(
        self, settings: Settings, store: Store, client: WbClient | None = None, notifier: Notifier | None = None
    ):
        self.settings = settings
        self.store = store
        self.client = client or WbClient(settings)
        self.catalog_cache = CatalogCache(settings.catalog_ttl_seconds)
        self.alerts = Alerts(notifier or make_notifier(settings), settings.alert_repeat_minutes * 60)
        self.heartbeat = Heartbeat(settings.heartbeat_url.get_secret_value() if settings.heartbeat_url else None)
        self.failed_in_row = 0
        self.skipped_in_row = 0
        self._lock = asyncio.Lock()

    async def run_once(self) -> RunResult:
        async with self._lock:
            result = await run_pass(self.settings, self.client, self.catalog_cache, self.store)
            if result.status == "skipped":
                # Один пропуск («файл ещё пишется») — норма. Но если файл «пишется» постоянно
                # (перезаписывается каждые секунды, время файла в будущем), остатки тихо перестают
                # обновляться — это такая же поломка, как ошибка прохода.
                self.skipped_in_row += 1
                if self.skipped_in_row >= self.settings.alert_after_failed_passes:
                    await self.alerts.update(
                        f"{self.skipped_in_row} проходов подряд файл выгрузки «ещё пишется», остатки не обновляются. "
                        f"Последнее: {result.message}"
                    )
                return result  # heartbeat только после рабочего прохода
            self.skipped_in_row = 0
            await self.alerts.update(self._problem(result))
            if result.status != "failed":
                await self.heartbeat.ping()
            return result

    def _problem(self, result: RunResult) -> str | None:
        if result.status != "failed":
            self.failed_in_row = 0
            return None
        self.failed_in_row += 1
        if result.file_problem:  # о файле — сразу (ответ заказчика)
            return f"{result.file_problem}. Остатки на WB не трогаю."
        if self.failed_in_row >= self.settings.alert_after_failed_passes:
            return f"{self.failed_in_row} проходов подряд с ошибкой. Последняя: {result.message}"
        return None

    async def run_forever(self) -> None:
        interval = self.settings.sync_interval_seconds
        while True:
            started = time.monotonic()
            await self.run_once()
            # Ритм «раз в минуту» от начала прохода. Если проход шёл дольше минуты,
            # следующий начинается сразу, а не накапливается в очередь.
            await asyncio.sleep(max(0.0, interval - (time.monotonic() - started)))


def create_app(settings: Settings, syncer: Syncer | None = None, *, schedule: bool = True) -> FastAPI:
    store = syncer.store if syncer else Store(settings.db_path)
    syncer = syncer or Syncer(settings, store)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.mark_interrupted()
        task = asyncio.create_task(syncer.run_forever()) if schedule else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await syncer.client.__aexit__()

    app = FastAPI(title="WB stock sync", lifespan=lifespan)

    def status_payload() -> dict:
        last = store.last_finished_run()
        return {
            "warehouse_id": settings.wb_warehouse_id,
            "stocks_file": str(settings.stocks_file),
            "notifications": "Telegram" if settings.telegram_bot_token and settings.telegram_chat_id else "только лог",
            "interval_seconds": settings.sync_interval_seconds,
            "last_run": last,
            "issues": store.issues(last["id"]) if last else [],
            "recent_runs": store.recent_runs(),
        }

    @app.get("/", response_class=HTMLResponse)
    async def status_page(request: Request):
        return templates.TemplateResponse(request, "status.html", status_payload())

    @app.get("/api/status")
    async def status_api() -> dict:
        return status_payload()

    started_at = datetime.now(UTC)

    @app.get("/health")
    async def health() -> JSONResponse:
        """503, если проходов давно не было: планировщик завис или упал.

        Docker (HEALTHCHECK) и внешний uptime-мониторинг смотрят сюда.
        """
        last = store.last_finished_run()
        last_at = datetime.fromisoformat(last["finished_at"]) if last else None
        reference = max(started_at, last_at) if last_at else started_at
        silent = (datetime.now(UTC) - reference).total_seconds()
        ok = silent <= 3 * settings.sync_interval_seconds + 60
        body = {"ok": ok, "seconds_since_last_run": round(silent), "last_run_status": last["status"] if last else None}
        return JSONResponse(body, status_code=200 if ok else 503)

    return app
