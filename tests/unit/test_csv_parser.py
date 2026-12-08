import pytest

from stock_sync.csv_parser import StocksFileError, parse_stocks
from tests.conftest import FIXTURES


def csv(*rows: str, header: str = "баркод;остаток") -> bytes:
    return ("\r\n".join([header, *rows]) + "\r\n").encode("utf-8")


def test_real_export_from_customer():
    """Настоящая выгрузка из ТЗ: все найденные проблемы отлавливаются."""
    parsed = parse_stocks((FIXTURES / "stocks_real.csv").read_bytes())

    assert parsed.total_rows == 3038
    reasons = {(r.line, r.barcode): r.reason for r in parsed.rejected}
    assert reasons == {
        (192, "2042763859752"): "пустой остаток",
        (943, "2052296992185"): "остаток не целое число",  # н/д
        (1531, "2022160735613"): "остаток не целое число",  # 12,5
        (1708, "2087249817925"): "отрицательный остаток",
        (2352, "2048094781373"): "отрицательный остаток",
        (2293, "2011304689028"): "дубль баркода с другим остатком",  # 40
        (2967, "2011304689028"): "дубль баркода с другим остатком",  # 0
    }
    # Точные дубли схлопываются, конфликтный баркод не отправляется вовсе
    assert parsed.stocks["2033589179292"] == 117
    assert "2011304689028" not in parsed.stocks
    assert len(parsed.stocks) == 3038 - 5 - 2 - 2  # минус битые, минус дубли


@pytest.mark.parametrize("raw", [b"", b"   \r\n", "баркод;остаток\r\n".encode()])
def test_empty_file_is_empty(raw: bytes):
    assert parse_stocks(raw).is_empty


def test_wrong_header_is_error_not_empty():
    # Иначе смена формата выгрузки обнулила бы весь магазин при MISSING_FILE_POLICY=zero_all
    with pytest.raises(StocksFileError):
        parse_stocks(csv("123;5", header="barcode,qty"))


def test_bom_and_cp1251():
    assert parse_stocks(b"\xef\xbb\xbf" + csv("111;5")).stocks == {"111": 5}
    assert parse_stocks("баркод;остаток\n111;7\n".encode("cp1251")).stocks == {"111": 7}


def test_header_case_and_spaces_tolerated():
    assert parse_stocks(csv("111;5", header=" Баркод ; Остаток ")).stocks == {"111": 5}


def test_three_way_conflict_rejects_all_lines():
    parsed = parse_stocks(csv("111;1", "111;2", "111;1"))
    assert parsed.stocks == {}
    assert [r.line for r in parsed.rejected] == [2, 3, 4]


def test_extra_column_rejected():
    parsed = parse_stocks(csv("111;5;x", "222;3"))
    assert parsed.stocks == {"222": 3}
    assert parsed.rejected[0].reason == "ожидали 2 колонки"


@pytest.mark.parametrize("amount", ["1e3", "5.0", " ", "+5", "０"])
def test_non_integer_amounts_rejected(amount: str):
    parsed = parse_stocks(csv(f"111;{amount}"))
    assert parsed.stocks == {}
    assert len(parsed.rejected) == 1
