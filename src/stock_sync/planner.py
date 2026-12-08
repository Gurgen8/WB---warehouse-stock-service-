"""Чистая логика: из выгрузки и каталога получаем, что именно отправить на WB.

Без сети и без IO, поэтому покрывается быстрыми unit-тестами.
"""

from dataclasses import dataclass, field

from stock_sync.catalog import Catalog
from stock_sync.wb_client import StockItem


@dataclass(frozen=True)
class Issue:
    kind: str  # rejected | unknown_barcode | conflict | failed
    barcode: str
    reason: str
    chrt_id: int | None = None
    amount: str | None = None
    line: int | None = None


@dataclass
class Plan:
    items: list[StockItem] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def build_plan(stocks: dict[str, int], catalog: Catalog) -> Plan:
    plan = Plan()
    by_chrt: dict[int, dict[str, int]] = {}

    for barcode, amount in stocks.items():
        chrt_id = catalog.barcode_to_chrt.get(barcode)
        if chrt_id is None:
            plan.issues.append(Issue("unknown_barcode", barcode, "баркода нет в карточках WB", amount=str(amount)))
            continue
        by_chrt.setdefault(chrt_id, {})[barcode] = amount

    for chrt_id, amounts in by_chrt.items():
        distinct = set(amounts.values())
        if len(distinct) == 1:
            plan.items.append(StockItem(chrt_id, distinct.pop()))
            continue
        # У размера несколько баркодов, и в выгрузке у них разные остатки.
        # Сумма или один из них — решает заказчик (вопрос задан). Пока не трогаем.
        for barcode, amount in amounts.items():
            plan.issues.append(
                Issue(
                    "conflict",
                    barcode,
                    "у размера несколько баркодов с разными остатками",
                    chrt_id=chrt_id,
                    amount=str(amount),
                )
            )
    plan.items.sort(key=lambda i: i.chrt_id)
    return plan


def zero_all_plan(catalog: Catalog) -> Plan:
    return Plan(items=[StockItem(chrt_id, 0) for chrt_id in sorted(catalog.chrt_to_barcodes)])
