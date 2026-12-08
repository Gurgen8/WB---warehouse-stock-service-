"""Настройки сервиса. Всё задаётся переменными окружения или файлом .env."""

from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingFilePolicy(StrEnum):
    # Ничего не отправлять на WB, показать тревогу на странице статуса.
    SKIP = "skip"
    # Обнулить остатки по всем товарам каталога (буквально по ТЗ).
    ZERO_ALL = "zero_all"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- WB API ---
    wb_token: SecretStr
    wb_content_url: str = "https://content-api.essentq.ru"
    wb_marketplace_url: str = "https://marketplace-api.essentq.ru"
    wb_common_url: str = "https://common-api.essentq.ru"
    # Без значения по умолчанию: у продавца несколько складов, ошибиться здесь нельзя.
    wb_warehouse_id: int

    # --- Файл обмена ---
    stocks_file: Path = Path("exchange/stocks.csv")
    # Файл должен не меняться столько секунд, прежде чем мы его прочитаем:
    # защищает от чтения недописанной выгрузки.
    file_stable_seconds: float = 2.0

    # --- Поведение ---
    sync_interval_seconds: int = 60
    missing_file_policy: MissingFilePolicy = MissingFilePolicy.SKIP
    # Пачка для PUT остатков. WB принимает до 1000 позиций за запрос.
    batch_size: int = Field(default=1000, ge=1, le=1000)
    # Повторы только для временных ошибок (429, 5xx, сеть).
    max_attempts: int = Field(default=5, ge=1)
    backoff_base_seconds: float = 1.0
    backoff_max_seconds: float = 30.0
    http_timeout_seconds: float = 30.0
    # Каталог баркод -> chrtId перечитывается не чаще, чем раз в N секунд.
    catalog_ttl_seconds: int = 3600

    # --- Хранилище и логи ---
    data_dir: Path = Path("data")
    log_level: str = "INFO"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "stock_sync.sqlite3"

    @property
    def log_path(self) -> Path:
        return self.data_dir / "logs" / "stock_sync.log"
