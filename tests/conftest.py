from pathlib import Path

import pytest

from stock_sync.config import Settings
from stock_sync.wb_client import WbClient
from tests.fake_wb import WAREHOUSE_ID, FakeWb

FIXTURES = Path(__file__).parent / "fixtures"


async def no_sleep(_: float) -> None:
    return None


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        _env_file=None,
        wb_token="test-token",
        wb_content_url="https://content.test",
        wb_marketplace_url="https://marketplace.test",
        wb_warehouse_id=WAREHOUSE_ID,
        stocks_file=tmp_path / "exchange" / "stocks.csv",
        file_stable_seconds=0,
        data_dir=tmp_path / "data",
        max_attempts=3,
    )


@pytest.fixture
def fake_wb() -> FakeWb:
    return FakeWb()


@pytest.fixture
async def client(settings: Settings, fake_wb: FakeWb):
    async with WbClient(settings, transport=fake_wb.transport, sleep=no_sleep) as c:
        yield c


def write_csv(path: Path, rows: list[tuple[str, str]], header: str = "баркод;остаток") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = [header] + [f"{b};{a}" for b, a in rows]
    path.write_bytes(("\r\n".join(lines) + "\r\n").encode("utf-8"))
