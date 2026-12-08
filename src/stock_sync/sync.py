"""Один проход синхронизации: файл -> план -> WB -> история."""

import logging
import time
from collections.abc import Callable
from pathlib import Path

from stock_sync.catalog import Catalog, CatalogCache
from stock_sync.config import Settings
from stock_sync.csv_parser import StocksFileError, parse_stocks
from stock_sync.planner import Issue, Plan, build_plan, subtract_reserved
from stock_sync.reservations import fetch_reserved
from stock_sync.storage import RunResult, Store
from stock_sync.wb_client import StockItem, WbClient, WbRequestError, WbUnavailableError

log = logging.getLogger(__name__)

# Ошибки «в данных»: по ним можно найти и отсечь конкретный товар.
ITEM_LEVEL_STATUSES = {400, 409, 422}


class FileNotStable(Exception):
    """Файл сейчас дописывается складской программой."""


def read_stable(path: Path, stable_seconds: float, clock: Callable[[], float] = time.time) -> bytes:
    """Читает файл, только если он не менялся stable_seconds и не изменился во время чтения."""
    before = path.stat()
    if clock() - before.st_mtime < stable_seconds:
        raise FileNotStable(f"файл изменён {clock() - before.st_mtime:.1f} с назад")
    data = path.read_bytes()
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise FileNotStable("файл изменился во время чтения")
    return data


class StockSender:
    """Отправляет остатки пачками и точно определяет, какие товары не прошли."""

    def __init__(self, client: WbClient, warehouse_id: int, catalog: Catalog, batch_size: int):
        self._client = client
        self._warehouse_id = warehouse_id
        self._catalog = catalog
        self._batch_size = batch_size
        self.updated = 0
        self.failures: list[Issue] = []

    async def send(self, items: list[StockItem]) -> None:
        for start in range(0, len(items), self._batch_size):
            await self._send_chunk(items[start : start + self._batch_size])

    async def _send_chunk(self, chunk: list[StockItem]) -> None:
        try:
            await self._client.update_stocks(self._warehouse_id, chunk)
        except WbUnavailableError as e:
            for item in chunk:
                self._fail(item, f"WB недоступен: {e}")
            return
        except WbRequestError as e:
            if e.status not in ITEM_LEVEL_STATUSES:
                raise  # 401/403/404 и т.п.: дальше слать бессмысленно
            await self._handle_item_errors(chunk, e)
            return
        self.updated += len(chunk)

    async def _handle_item_errors(self, chunk: list[StockItem], e: WbRequestError) -> None:
        # 409 от WB перечисляет проблемные товары: [{"code","message","data":[{"chrtId",...}]}]
        bad = _bad_chrt_ids(e.body)
        chunk_ids = {i.chrt_id for i in chunk}
        if bad and bad.keys() <= chunk_ids:
            for item in chunk:
                if item.chrt_id in bad:
                    self._fail(item, f"WB {e.status}: {bad[item.chrt_id]}")
            rest = [i for i in chunk if i.chrt_id not in bad]
            if rest:
                # PUT идемпотентен: остальные товары безопасно отправить ещё раз.
                await self._send_chunk(rest)
            return
        if len(chunk) == 1:
            self._fail(chunk[0], f"WB {e.status}: {e.body}")
            return
        # WB не сказал, какой товар виноват: делим пачку пополам, пока не найдём.
        mid = len(chunk) // 2
        await self._send_chunk(chunk[:mid])
        await self._send_chunk(chunk[mid:])

    def _fail(self, item: StockItem, reason: str) -> None:
        barcodes = ", ".join(self._catalog.chrt_to_barcodes.get(item.chrt_id, [])) or "?"
        self.failures.append(Issue("failed", barcodes, reason, chrt_id=item.chrt_id, amount=str(item.amount)))


def _bad_chrt_ids(body: object) -> dict[int, str]:
    bad: dict[int, str] = {}
    if not isinstance(body, list):
        return bad
    for err in body:
        if not isinstance(err, dict):
            continue
        reason = f"{err.get('code', '')} {err.get('message', '')}".strip()
        for d in err.get("data") or []:
            if isinstance(d, dict) and isinstance(d.get("chrtId"), int):
                bad[d["chrtId"]] = reason
    return bad


async def run_pass(settings: Settings, client: WbClient, catalog_cache: CatalogCache, store: Store) -> RunResult:
    run_id = store.start_run()
    result = RunResult()
    try:
        await _run(settings, client, catalog_cache, result)
    except Exception as e:  # проход не должен ронять сервис; всё пишем в историю
        log.exception("Проход завершился ошибкой")
        result.status = "failed"
        result.message = f"{type(e).__name__}: {e}"
        if isinstance(e, WbRequestError) and e.status in (401, 403):
            result.message += " (проверьте токен)"
    finally:
        store.finish_run(run_id, result)
    log.info(
        "Проход #%d: %s, обновлено %d из %d, ошибок %d, пропущено %d. %s",
        run_id,
        result.status,
        result.updated,
        result.planned,
        result.failed,
        result.skipped,
        result.message,
    )
    return result


async def _run(settings: Settings, client: WbClient, catalog_cache: CatalogCache, result: RunResult) -> None:
    path = settings.stocks_file
    try:
        raw = read_stable(path, settings.file_stable_seconds)
    except FileNotFoundError:
        raw = None
    except FileNotStable as e:
        result.status, result.message = "skipped", f"Выгрузка ещё пишется ({e}), ждём следующего прохода"
        return

    # Нет файла, пустой или неизвестный формат — на WB ничего не трогаем и сразу сообщаем
    # (ответ заказчика 08.12: не обнулять).
    try:
        parsed = parse_stocks(raw) if raw is not None else None
    except StocksFileError as e:
        problem = f"{path}: неверный формат выгрузки ({e})"
    else:
        problem = None
        if parsed is None:
            problem = f"{path}: файл не найден"
        elif parsed.is_empty:
            problem = f"{path}: файл пустой"
    if problem or parsed is None:
        result.status = "failed"
        result.file_problem = problem
        result.message = f"{problem}. Остатки на WB НЕ менялись"
        return

    result.file_rows = parsed.total_rows
    catalog = await catalog_cache.get(client)
    plan = build_plan(parsed.stocks, catalog, {r.barcode for r in parsed.rejected}, parsed.lines)
    if settings.subtract_unshipped_orders:
        # Не получилось узнать заказы — проход падает, а не отправляет остаток с полки:
        # иначе вернём в продажу уже проданное. Устаревший остаток на WB безопаснее.
        reserved = await fetch_reserved(client, settings.wb_warehouse_id, settings.orders_lookback_days)
        result.reserved = subtract_reserved(plan, reserved, catalog)
    plan.issues[:0] = [
        Issue("rejected", r.barcode, r.reason, amount=r.raw_amount, line=r.line) for r in parsed.rejected
    ]

    await _send(settings, client, catalog, plan, result)


async def _send(settings: Settings, client: WbClient, catalog: Catalog, plan: Plan, result: RunResult) -> None:
    result.planned = len(plan.items)
    result.issues = list(plan.issues)
    result.skipped = len(plan.issues)
    sender = StockSender(client, settings.wb_warehouse_id, catalog, settings.batch_size)
    try:
        await sender.send(plan.items)
    except WbRequestError as e:
        result.updated = sender.updated
        result.failed = result.planned - sender.updated
        result.issues += sender.failures
        result.status = "failed"
        result.message = (result.message + f" Проход остановлен: WB {e.status} {e.body}").strip()
        if e.status in (401, 403):
            result.message += " (проверьте токен)"
        return
    result.updated = sender.updated
    result.failed = len(sender.failures)
    result.issues += sender.failures
    result.status = "ok" if not result.issues else "partial"
