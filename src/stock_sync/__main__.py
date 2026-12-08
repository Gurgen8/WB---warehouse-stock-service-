"""Точка входа.

python -m stock_sync once    # один проход (для «Проверки»), код выхода 1, если проход упал
python -m stock_sync serve   # проход раз в минуту и страница статуса
python -m stock_sync check   # только чтение: токен, склад, каталог, файл
"""

import argparse
import asyncio
import json
import logging
import sys

import uvicorn
from pydantic import ValidationError

from stock_sync.catalog import CatalogCache
from stock_sync.config import Settings
from stock_sync.csv_parser import parse_stocks
from stock_sync.logging_setup import setup_logging
from stock_sync.planner import build_plan, subtract_reserved
from stock_sync.reservations import fetch_reserved
from stock_sync.service import Syncer, create_app
from stock_sync.storage import Store
from stock_sync.wb_client import WbClient, WbError

log = logging.getLogger("stock_sync")


async def cmd_once(settings: Settings) -> int:
    store = Store(settings.db_path)
    async with WbClient(settings) as client:
        result = await Syncer(settings, store, client).run_once()
    print(
        json.dumps(
            {
                "status": result.status,
                "message": result.message,
                "file_rows": result.file_rows,
                "planned": result.planned,
                "updated": result.updated,
                "failed": result.failed,
                "skipped": result.skipped,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 1 if result.status == "failed" else 0


async def cmd_check(settings: Settings) -> int:
    """Проверка без записи: подходит ли конфигурация для боевого прохода."""
    ok = True
    async with WbClient(settings) as client:
        try:
            warehouses = await client.list_warehouses()
            names = {w["id"]: w["name"] for w in warehouses}
            if settings.wb_warehouse_id in names:
                print(f"[ok] склад {settings.wb_warehouse_id}: {names[settings.wb_warehouse_id]}")
            else:
                ok = False
                print(f"[!!] склада {settings.wb_warehouse_id} нет у продавца. Доступны: {names}")
            catalog = await CatalogCache(0).get(client)
            print(f"[ok] каталог: {len(catalog)} размеров, {len(catalog.barcode_to_chrt)} баркодов")
        except WbError as e:
            print(f"[!!] WB: {e}")
            return 1
    if not settings.stocks_file.exists():
        print(f"[!!] файла {settings.stocks_file} нет")
        return 1
    parsed = parse_stocks(settings.stocks_file.read_bytes())
    plan = build_plan(parsed.stocks, catalog, {r.barcode for r in parsed.rejected}, parsed.lines)
    if settings.subtract_unshipped_orders:
        async with WbClient(settings) as client:
            reserved = await fetch_reserved(client, settings.wb_warehouse_id, settings.orders_lookback_days)
        total = subtract_reserved(plan, reserved, catalog)
        print(f"[ok] несобранные заказы: {sum(reserved.values())} шт. по {len(reserved)} размерам, вычтено {total}")
    print(
        f"[ok] файл: {parsed.total_rows} строк, к отправке {len(plan.items)} размеров, "
        f"отклонено строк {len(parsed.rejected)}, прочих замечаний {len(plan.issues)}"
    )
    for r in parsed.rejected:
        print(f"     строка {r.line}: {r.barcode!r} {r.raw_amount!r} — {r.reason}")
    for i in plan.issues:
        print(f"     {i.kind}: {i.barcode} {i.amount} — {i.reason}")
    return 0 if ok else 1


def main() -> int:
    parser = argparse.ArgumentParser(prog="stock_sync")
    parser.add_argument("command", choices=["once", "serve", "check"])
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    try:
        settings = Settings()
    except ValidationError as e:
        print(
            "Ошибка конфигурации. Скопируйте .env.example в .env и заполните WB_TOKEN и WB_WAREHOUSE_ID.\n"
            f"Подробности:\n{e}",
            file=sys.stderr,
        )
        return 2
    setup_logging(settings.log_path, settings.log_level)

    if args.command == "once":
        return asyncio.run(cmd_once(settings))
    if args.command == "check":
        return asyncio.run(cmd_check(settings))
    uvicorn.run(create_app(settings), host=args.host, port=args.port, log_config=None)
    return 0


if __name__ == "__main__":
    sys.exit(main())
