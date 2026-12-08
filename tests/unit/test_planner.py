import os
import time

import pytest

from stock_sync.catalog import Catalog
from stock_sync.planner import build_plan
from stock_sync.sync import FileNotStable, read_stable
from stock_sync.wb_client import StockItem

CATALOG = Catalog.from_cards(
    [
        {"sizes": [{"chrtID": 1, "skus": ["111"]}, {"chrtID": 2, "skus": ["222", "223"]}]},
        {"sizes": [{"chrtID": 3, "skus": ["333"]}]},
    ]
)


def test_maps_barcodes_to_chrt_ids():
    plan = build_plan({"111": 5, "333": 0}, CATALOG)
    assert plan.items == [StockItem(1, 5), StockItem(3, 0)]
    assert plan.issues == []


def test_unknown_barcode_is_reported_not_sent():
    plan = build_plan({"111": 5, "999": 7}, CATALOG)
    assert plan.items == [StockItem(1, 5)]
    assert [(i.kind, i.barcode) for i in plan.issues] == [("unknown_barcode", "999")]


def test_two_barcodes_same_size_are_summed():
    # Ответ заказчика: один товар, лежат вместе — складываем
    assert build_plan({"222": 4, "223": 9}, CATALOG).items == [StockItem(2, 13)]


def test_equal_amounts_are_summed_too_not_deduplicated():
    assert build_plan({"222": 4, "223": 4}, CATALOG).items == [StockItem(2, 8)]


def test_second_barcode_absent_from_file_sends_present_one():
    assert build_plan({"222": 4}, CATALOG).items == [StockItem(2, 4)]


def test_size_with_broken_barcode_row_is_not_sent():
    plan = build_plan({"222": 4}, CATALOG, rejected_barcodes={"223"})
    assert plan.items == []
    assert [(i.kind, i.barcode, i.chrt_id) for i in plan.issues] == [("incomplete", "222", 2)]


def test_broken_row_of_other_size_does_not_block():
    assert build_plan({"111": 5}, CATALOG, rejected_barcodes={"223"}).items == [StockItem(1, 5)]


def test_read_stable_refuses_fresh_file(tmp_path):
    f = tmp_path / "stocks.csv"
    f.write_text("x")
    with pytest.raises(FileNotStable):
        read_stable(f, stable_seconds=60)
    old = time.time() - 120
    os.utime(f, (old, old))
    assert read_stable(f, stable_seconds=60) == b"x"


def test_subtract_reserved_orders():
    from stock_sync.planner import Plan, subtract_reserved

    plan = Plan(items=[StockItem(1, 10), StockItem(2, 1), StockItem(3, 5)])
    total = subtract_reserved(plan, {1: 3, 2: 2}, CATALOG)
    # 10-3=7; на полке 1, заказов 2 → 0 и предупреждение; без заказов — как есть
    assert plan.items == [StockItem(1, 7), StockItem(2, 0), StockItem(3, 5)]
    assert total == 3 + 1
    assert [(i.kind, i.chrt_id) for i in plan.issues] == [("overbooked", 2)]
    assert plan.issues[0].barcode == "222, 223"


def test_store_migrates_old_database(tmp_path):
    import sqlite3

    from stock_sync.storage import RunResult, Store

    db = tmp_path / "old.sqlite3"
    with sqlite3.connect(db) as c:  # схема до появления колонки reserved
        c.execute(
            "CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, started_at TEXT NOT NULL, finished_at TEXT,"
            " status TEXT NOT NULL, message TEXT NOT NULL DEFAULT '', file_rows INTEGER NOT NULL DEFAULT 0,"
            " planned INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0,"
            " failed INTEGER NOT NULL DEFAULT 0, skipped INTEGER NOT NULL DEFAULT 0)"
        )
        c.execute("INSERT INTO runs(started_at, status) VALUES ('2026-12-08T00:00:00+00:00', 'ok')")
    store = Store(db)
    run_id = store.start_run()
    store.finish_run(run_id, RunResult(status="ok", reserved=7))
    assert store.last_finished_run()["reserved"] == 7
    assert store.recent_runs()[-1]["reserved"] == 0  # старая запись получила значение по умолчанию


def test_mark_interrupted_leaves_live_runs_of_other_process(tmp_path):
    # Найдено на скриншоте: `once` рядом с `serve` помечал живой проход сервера «процесс прерван»
    from stock_sync.storage import Store

    store = Store(tmp_path / "db.sqlite3")
    live = store.start_run()
    store.mark_interrupted()
    assert store.recent_runs()[0]["id"] == live and store.recent_runs()[0]["status"] == "running"
    store.mark_interrupted(older_than_seconds=-1)  # «зависший» давно
    assert store.recent_runs()[0]["status"] == "failed"
