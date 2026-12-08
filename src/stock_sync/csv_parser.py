"""Разбор выгрузки stocks.csv со склада.

Принцип: строки, в которых мы не уверены, не угадываем, а отклоняем с понятной причиной.
Отклонённый товар на WB не трогаем. Лучше старый остаток, чем выдуманный.
"""

import csv
import io
import re
from dataclasses import dataclass, field

EXPECTED_HEADER = ("баркод", "остаток")
_INT_RE = re.compile(r"^[0-9]+$")  # не \d: он пропускает «０» и прочие Unicode-цифры


class StocksFileError(Exception):
    """Файл нельзя разобрать целиком (например, неверный заголовок). Проход прерывается."""


@dataclass(frozen=True)
class RejectedRow:
    line: int
    barcode: str
    raw_amount: str
    reason: str


@dataclass
class ParsedStocks:
    # баркод -> остаток, только валидные и непротиворечивые строки
    stocks: dict[str, int] = field(default_factory=dict)
    rejected: list[RejectedRow] = field(default_factory=list)
    # баркод -> номер строки в файле (первое вхождение), чтобы показывать проблемы со ссылкой на строку
    lines: dict[str, int] = field(default_factory=dict)
    total_rows: int = 0

    @property
    def is_empty(self) -> bool:
        return self.total_rows == 0


def decode(raw: bytes) -> str:
    # Складские программы часто выгружают в cp1251. utf-8-sig заодно снимает BOM.
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def parse_stocks(raw: bytes) -> ParsedStocks:
    text = decode(raw)
    result = ParsedStocks()
    if not text.strip():
        return result

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=";")
    header = next(reader, None)
    normalized = tuple(h.strip().lower() for h in header or ())
    if normalized != EXPECTED_HEADER:
        # Неизвестный формат не считаем пустым файлом: иначе политика
        # «пустой файл -> обнулить» обнулила бы весь магазин из-за смены формата.
        raise StocksFileError(f"Неожиданный заголовок: {header!r}, ожидали {EXPECTED_HEADER!r}")

    seen: dict[str, tuple[int, int]] = {}  # баркод -> (строка, остаток)
    conflicted: set[str] = set()

    for line_no, row in enumerate(reader, start=2):
        if not row or all(not c.strip() for c in row):
            continue  # пустые строки (в т.ч. хвостовой перевод строки)
        result.total_rows += 1

        if len(row) != 2:
            result.rejected.append(RejectedRow(line_no, row[0].strip(), ";".join(row[1:]), "ожидали 2 колонки"))
            continue

        barcode, raw_amount = row[0].strip(), row[1].strip()
        reason = _validate(barcode, raw_amount)
        if reason:
            result.rejected.append(RejectedRow(line_no, barcode, raw_amount, reason))
            continue

        amount = int(raw_amount)
        if barcode in conflicted:
            result.rejected.append(RejectedRow(line_no, barcode, raw_amount, "дубль баркода с другим остатком"))
        elif barcode in seen:
            first_line, first_amount = seen[barcode]
            if first_amount != amount:
                # Не знаем, какая строка верная. Не отправляем ни одну.
                conflicted.add(barcode)
                del result.stocks[barcode]
                result.rejected.append(
                    RejectedRow(first_line, barcode, str(first_amount), "дубль баркода с другим остатком")
                )
                result.rejected.append(RejectedRow(line_no, barcode, raw_amount, "дубль баркода с другим остатком"))
            # Точный дубль (тот же остаток) безвреден: берём одно значение.
        else:
            seen[barcode] = (line_no, amount)
            result.lines[barcode] = line_no
            result.stocks[barcode] = amount

    return result


def _validate(barcode: str, raw_amount: str) -> str | None:
    if not barcode:
        return "пустой баркод"
    if any(c.isspace() for c in barcode):
        return "пробел в баркоде"
    if raw_amount == "":
        return "пустой остаток"
    if raw_amount.startswith("-") and _INT_RE.match(raw_amount[1:]):
        return "отрицательный остаток"
    if not _INT_RE.match(raw_amount):
        return "остаток не целое число"
    return None
