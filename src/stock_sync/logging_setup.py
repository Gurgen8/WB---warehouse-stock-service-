"""Логи: JSON-строки в файл с ротацией и краткий вывод в консоль.

Тела запросов к WB пишутся целиком (до 1000 позиций в пачке), поэтому
ротация обязательна: иначе диск заполнится за несколько дней.
"""

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        data = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        payload = getattr(record, "payload", None)
        if payload is not None:
            data |= payload
        if record.exc_info:
            data["exc"] = self.formatException(record.exc_info)
        return json.dumps(data, ensure_ascii=False, default=str)


class ConsoleFilter(logging.Filter):
    # В консоль не выводим полные HTTP-тела: они есть в файле.
    def filter(self, record: logging.LogRecord) -> bool:
        return record.name != "stock_sync.http" or record.levelno >= logging.WARNING


def setup_logging(log_path: Path, level: str = "INFO") -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    for h in list(root.handlers):
        root.removeHandler(h)

    file_handler = RotatingFileHandler(log_path, maxBytes=50 * 1024 * 1024, backupCount=10, encoding="utf-8")
    file_handler.setFormatter(JsonFormatter())
    root.addHandler(file_handler)

    console = logging.StreamHandler(sys.stderr)
    console.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    console.addFilter(ConsoleFilter())
    root.addHandler(console)

    logging.getLogger("httpx").setLevel(logging.WARNING)  # иначе дублирует наш http-лог
