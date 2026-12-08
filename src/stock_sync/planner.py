"""Чистая логика: из выгрузки и каталога получаем, что именно отправить на WB.

Без сети и без IO, поэтому покрывается быстрыми unit-тестами.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from stock_sync.catalog import Catalog
from stock_sync.wb_client import StockItem


@dataclass(frozen=True)
class Issue:
    kind: str  # rejected | unknown_barcode | incomplete | overbooked | failed
    barcode: str
    reason: str
    chrt_id: int | None = None
    amount: str | None = None
    line: int | None = None


@dataclass
class Plan:
    items: list[StockItem] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)


def build_plan(
    stocks: dict[str, int],
    catalog: Catalog,
    rejected_barcodes: set[str] | None = None,
    lines: Mapping[str, int] | None = None,
) -> Plan:
    """Остаток размера = сумма остатков всех его баркодов из выгрузки.

    Ответ заказчика (08.12): несколько баркодов одного размера — один и тот же товар,
    лежат на складе вместе, поэтому остатки складываются.
    rejected_barcodes — баркоды с битыми строками в файле: если такой есть у размера,
    сумму не посчитать, и размер не отправляется.
    """
    rejected_barcodes = rejected_barcodes or set()
    lines = lines or {}
    plan = Plan()
    by_chrt: dict[int, dict[str, int]] = {}

    for barcode, amount in stocks.items():
        chrt_id = catalog.barcode_to_chrt.get(barcode)
        if chrt_id is None:
            plan.issues.append(
                Issue(
                    "unknown_barcode",
                    barcode,
                    "баркода нет в карточках WB",
                    amount=str(amount),
                    line=lines.get(barcode),
                )
            )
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
                        line=lines.get(barcode),
                    )
                )
            continue
        # Баркода размера нет в файле вовсе — считаем, что его остаток уже учтён в других
        # (или равен 0): сумма по присутствующим может только занизить остаток, не завысить.
        plan.items.append(StockItem(chrt_id, sum(amounts.values())))
    plan.items.sort(key=lambda i: i.chrt_id)
    return plan


def subtract_reserved(plan: Plan, reserved: Mapping[int, int], catalog: Catalog) -> int:
    """Вычитает из остатков размеров штуки в несобранных заказах. Возвращает, сколько штук вычтено.

    Если заказов больше, чем на полке, отправляем 0 и показываем это: значит, товар уже продан
    с перебором и заказчику надо разобраться (недостача или заказ не по тому складу).
    """
    total = 0
    items: list[StockItem] = []
    for item in plan.items:
        r = reserved.get(item.chrt_id, 0)
        if r > item.amount:
            barcodes = ", ".join(catalog.chrt_to_barcodes.get(item.chrt_id, [])) or "?"
            plan.issues.append(
                Issue(
                    "overbooked",
                    barcodes,
                    f"на полке {item.amount}, в несобранных заказах {r} — на WB отправлен 0",
                    chrt_id=item.chrt_id,
                    amount=str(item.amount),
                )
            )
        total += min(r, item.amount)
        items.append(StockItem(item.chrt_id, max(0, item.amount - r)))
    plan.items = items
    return total
