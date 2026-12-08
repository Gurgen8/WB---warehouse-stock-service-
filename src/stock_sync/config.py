"""Настройки сервиса. Всё задаётся переменными окружения или файлом .env."""

from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    # Нет/пустой файл: на WB ничего не трогаем (ответ заказчика 08.12), а сразу уведомляем.
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    alert_repeat_minutes: int = Field(default=60, ge=1)
    # Сколько неудачных проходов подряд (WB недоступен, токен) — повод для тревоги.
    # Один сбой не тревожим: следующий проход через минуту, скорее всего, пройдёт.
    alert_after_failed_passes: int = Field(default=3, ge=1)
    # Внешний мониторинг «сервис жив» (например, https://hc-ping.com/<uuid>). Пинг после каждого
    # рабочего прохода; если пинги пропали — мониторинг сам сообщит. Это единственный способ узнать,
    # что процесс умер: мёртвый процесс сам ничего не отправит.
    heartbeat_url: SecretStr | None = None
    # Вычитать несобранные заказы FBS (new/confirm) из остатка с полки — ответ заказчика 08.12.
    subtract_unshipped_orders: bool = True
    # За сколько дней смотреть сборочные задания (несобранные старше — практически не бывают).
    orders_lookback_days: int = Field(default=30, ge=1, le=30)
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
