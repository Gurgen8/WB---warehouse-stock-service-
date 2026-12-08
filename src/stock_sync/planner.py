"""Чистая логика: из выгрузки и каталога получаем, что именно отправить на WB.

Без сети и без IO, поэтому покрывается быстрыми unit-тестами.
"""

from dataclasses import dataclass, field

from stock_sync.catalog import Catalog
from stock_sync.wb_client import StockItem


@dataclass(frozen=True)
class Issue:
    kind: str  # rejected | unknown_barcode | incomplete | failed
    barcode: str
    reason: str
    chrt_id: int | None = None
    amount: str | None = None
    line: int | None = None


@dataclass
class Plan:
    items: list[StockItem] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def build_plan(stocks: dict[str, int], catalog: Catalog, rejected_barcodes: set[str] | None = None) -> Plan:
    """Остаток размера = сумма остатков всех его баркодов из выгрузки.

    Ответ заказчика (08.12): несколько баркодов одного размера — один и тот же товар,
    лежат на складе вместе, поэтому остатки складываются.
    rejected_barcodes — баркоды с битыми строками в файле: если такой есть у размера,
    сумму не посчитать, и размер не отправляется.
    """
    rejected_barcodes = rejected_barcodes or set()
    plan = Plan()
    by_chrt: dict[int, dict[str, int]] = {}

    for barcode, amount in stocks.items():
        chrt_id = catalog.barcode_to_chrt.get(barcode)
        if chrt_id is None:
            plan.issues.append(Issue("unknown_barcode", barcode, "баркода нет в карточках WB", amount=str(amount)))
            continue
        by_chrt.setdefault(chrt_id, {})[barcode] = amount

    for chrt_id, amounts in by_chrt.items():
        broken = [b for b in catalog.chrt_to_barcodes.get(chrt_id, []) if b in rejected_barcodes]
        if broken:
            # Неизвестна часть суммы. Отправить только известную — занизить остаток наугад.
            for barcode, amount in amounts.items():
                plan.issues.append(
                    Issue(
                        "incomplete",
                        barcode,
                        f"у размера есть баркод с ошибкой в файле ({', '.join(broken)}), сумму не посчитать",
                        chrt_id=chrt_id,
                        amount=str(amount),
                    )
                )
            continue
        # Баркода размера нет в файле вовсе — считаем, что его остаток уже учтён в других
        # (или равен 0): сумма по присутствующим может только занизить остаток, не завысить.
        plan.items.append(StockItem(chrt_id, sum(amounts.values())))
    plan.items.sort(key=lambda i: i.chrt_id)
    return plan


def zero_all_plan(catalog: Catalog) -> Plan:
    return Plan(items=[StockItem(chrt_id, 0) for chrt_id in sorted(catalog.chrt_to_barcodes)])
