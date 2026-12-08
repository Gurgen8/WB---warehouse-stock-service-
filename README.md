# stock-sync — остатки склада → Wildberries (FBS)

Раз в минуту читает `stocks.csv` (выгрузка складской программы: `баркод;остаток`) и обновляет
остатки на WB через API продавца. Страница статуса показывает последний проход, сколько товаров
обновлено и что не прошло.

Почему сделано именно так и чем это отличается от исходного ТЗ — **[DECISIONS.md](DECISIONS.md)**.

## Быстрый старт

```bash
cp .env.example .env      # вписать WB_TOKEN и WB_WAREHOUSE_ID
mkdir -p exchange         # сюда складская программа кладёт stocks.csv
```

### Через Docker
```bash
docker compose up -d --build                         # сервис + страница на http://localhost:8000
docker compose run --rm stock-sync check             # проверка без записи
docker compose run --rm stock-sync once              # один проход
```

### Локально (нужен [uv](https://docs.astral.sh/uv/))
```bash
uv sync
uv run python -m stock_sync check   # только чтение: токен, склад, каталог, разбор файла
uv run python -m stock_sync once    # один проход; код выхода 1, если проход завершился ошибкой
uv run python -m stock_sync serve   # проход раз в минуту + http://localhost:8000
```

## Настройки (`.env`)

| Переменная | По умолчанию | Что это |
|---|---|---|
| `WB_TOKEN` | — (обязательно) | Токен API продавца |
| `WB_WAREHOUSE_ID` | — (обязательно) | ID склада продавца (`check` покажет доступные) |
| `WB_CONTENT_URL` / `WB_MARKETPLACE_URL` / `WB_COMMON_URL` | учебный WB | Адреса API |
| `STOCKS_FILE` | `exchange/stocks.csv` | Путь к выгрузке |
| `MISSING_FILE_POLICY` | `skip` | Нет/пустой файл: `skip` — ничего не менять и показать ошибку; `zero_all` — обнулить все |
| `SYNC_INTERVAL_SECONDS` | `60` | Период прохода |
| `BATCH_SIZE` | `1000` | Позиций в одном PUT (максимум WB — 1000) |
| `MAX_ATTEMPTS` | `5` | Попыток на временную ошибку (429/5xx/сеть) |
| `FILE_STABLE_SECONDS` | `2` | Сколько файл должен не меняться перед чтением |
| `CATALOG_TTL_SECONDS` | `3600` | Как часто перечитывать каталог баркод → chrtId |
| `DATA_DIR` | `data` | История проходов (SQLite) и логи |

## Что где смотреть

- **Страница статуса**: `http://localhost:8000` (автообновление 15 с), JSON — `/api/status`, healthcheck — `/health`.
- **Лог**: `data/logs/stock_sync.log` — JSON-строки, каждый запрос и ответ WB целиком, токен замаскирован.
  `jq 'select(.status >= 400)' data/logs/stock_sync.log` — все ошибки WB.

## Как работает проход

1. Файл читается, только если не меняется (защита от недописанной выгрузки).
2. Строгий разбор: битые строки (`н/д`, `12,5`, `-1`, пустые, противоречивые дубли) отклоняются с причиной.
3. Баркоды переводятся в `chrtId` по карточкам WB (WB не принимает остатки по баркоду).
4. Отправка пачками до 1000. Если WB отверг часть товаров (409), они отмечаются как ошибки,
   остальные досылаются. Временные ошибки повторяются с паузой по `X-Ratelimit-Retry`.
5. Итог и все проблемные товары пишутся в историю и показываются на странице.

## Тесты

```bash
uv run pytest                      # 40 тестов, < 1 с
uv run pytest tests/unit           # парсер, план, чтение файла
uv run pytest tests/integration    # клиент WB и отправка против фейкового WB
uv run pytest tests/e2e            # файл → проход → WB → страница статуса
```

Фейковый WB (`tests/fake_wb.py`) повторяет реально наблюдённые ответы учебного WB: 409 со списком товаров,
`SKUUploadDisabled`, 429 с `X-Ratelimit-Retry`. Тест-кейсы парсера построены на настоящей выгрузке из ТЗ.

## Разработка с Claude Code

- `CLAUDE.md` — правила проекта для агента (что можно менять в WB, где секреты, как проверять).
- `.claude/hooks/block_secrets.py` — PreToolUse-хук: не даёт записать токен в код и закоммитить `.env`.
- PostToolUse-хук прогоняет `ruff` после каждой правки.
