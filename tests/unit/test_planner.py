import os
import time

import pytest

from stock_sync.catalog import Catalog
from stock_sync.planner import build_plan, zero_all_plan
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


def test_two_barcodes_same_size_same_amount_sent_once():
    plan = build_plan({"222": 4, "223": 4}, CATALOG)
    assert plan.items == [StockItem(2, 4)]


def test_two_barcodes_same_size_different_amount_is_conflict():
    plan = build_plan({"222": 4, "223": 9}, CATALOG)
    assert plan.items == []
    assert {(i.kind, i.barcode, i.chrt_id) for i in plan.issues} == {("conflict", "222", 2), ("conflict", "223", 2)}


def test_zero_all_covers_every_size_once():
    assert zero_all_plan(CATALOG).items == [StockItem(1, 0), StockItem(2, 0), StockItem(3, 0)]


def test_read_stable_refuses_fresh_file(tmp_path):
    f = tmp_path / "stocks.csv"
    f.write_text("x")
    with pytest.raises(FileNotStable):
        read_stable(f, stable_seconds=60)
    old = time.time() - 120
    os.utime(f, (old, old))
    assert read_stable(f, stable_seconds=60) == b"x"
