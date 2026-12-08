"""Каталог товаров WB: баркод -> chrtId.

Остатки WB принимает только по chrtId (загрузка по sku отключена: SKUUploadDisabled),
а склад выгружает баркоды. Каталог строим из карточек и кешируем: карточки
меняются редко, а лимит запросов у WB жёсткий.
"""

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from stock_sync.wb_client import WbClient, WbError

log = logging.getLogger(__name__)


@dataclass
class Catalog:
    barcode_to_chrt: dict[str, int] = field(default_factory=dict)
    chrt_to_barcodes: dict[int, list[str]] = field(default_factory=dict)

    @classmethod
    def from_cards(cls, cards: list[dict]) -> "Catalog":
        cat = cls()
        for card in cards:
            for size in card.get("sizes") or []:
                chrt_id = size.get("chrtID")
                if chrt_id is None:
                    continue
                for sku in size.get("skus") or []:
                    cat.barcode_to_chrt[sku] = chrt_id
                    cat.chrt_to_barcodes.setdefault(chrt_id, []).append(sku)
        return cat

    def __len__(self) -> int:
        return len(self.chrt_to_barcodes)


class CatalogCache:
    def __init__(self, ttl_seconds: int, clock: Callable[[], float] = time.monotonic):
        self._ttl = ttl_seconds
        self._clock = clock
        self._catalog: Catalog | None = None
        self._loaded_at = 0.0

    def invalidate(self) -> None:
        self._loaded_at = 0.0

    async def get(self, client: WbClient) -> Catalog:
        fresh = self._catalog is not None and self._clock() - self._loaded_at < self._ttl
        if fresh:
            return self._catalog  # type: ignore[return-value]
        try:
            cards = [c async for c in client.iter_cards()]
        except WbError:
            if self._catalog is None:
                raise
            # Лучше устаревший каталог, чем пропущенный проход: карточки меняются редко.
            log.warning("Не удалось обновить каталог WB, используем прежний", exc_info=True)
            return self._catalog
        self._catalog = Catalog.from_cards(cards)
        self._loaded_at = self._clock()
        log.info(
            "Каталог WB загружен: %d карточек, %d размеров, %d баркодов",
            len(cards),
            len(self._catalog),
            len(self._catalog.barcode_to_chrt),
        )
        return self._catalog
