"""История проходов в SQLite: для страницы статуса и разбора инцидентов."""

import sqlite3
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from stock_sync.planner import Issue

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL,      -- running | ok | partial | failed | skipped
    message     TEXT NOT NULL DEFAULT '',
    file_rows   INTEGER NOT NULL DEFAULT 0,
    planned     INTEGER NOT NULL DEFAULT 0,
    updated     INTEGER NOT NULL DEFAULT 0,
    failed      INTEGER NOT NULL DEFAULT 0,
    skipped     INTEGER NOT NULL DEFAULT 0,
    reserved    INTEGER NOT NULL DEFAULT 0  -- вычтено под несобранные заказы
);
CREATE TABLE IF NOT EXISTS run_issues (
    run_id  INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    kind    TEXT NOT NULL,
    barcode TEXT NOT NULL,
    chrt_id INTEGER,
    amount  TEXT,
    line    INTEGER,
    reason  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS run_issues_run ON run_issues(run_id);
"""

KEEP_RUNS = 2000  # ~1.5 суток при проходе раз в минуту


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class RunResult:
    status: str = "running"
    message: str = ""
    file_rows: int = 0
    planned: int = 0
    updated: int = 0
    failed: int = 0
    skipped: int = 0
    reserved: int = 0
    issues: list[Issue] = field(default_factory=list)
    # Текст проблемы с файлом выгрузки (нет / пустой / неверный формат), иначе None
    file_problem: str | None = None


class Store:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        with self._conn() as c:
            c.executescript(SCHEMA)
            self._migrate(c)

    @staticmethod
    def _migrate(c: sqlite3.Connection) -> None:
        # Базы, созданные до появления колонки: CREATE TABLE IF NOT EXISTS её не добавит.
        columns = {row["name"] for row in c.execute("PRAGMA table_info(runs)")}
        if "reserved" not in columns:
            c.execute("ALTER TABLE runs ADD COLUMN reserved INTEGER NOT NULL DEFAULT 0")

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")  # страница читает, пока проход пишет
        return conn

    def start_run(self) -> int:
        with self._conn() as c:
            cur = c.execute("INSERT INTO runs(started_at, status) VALUES (?, 'running')", (now_iso(),))
            return int(cur.lastrowid)

    def finish_run(self, run_id: int, r: RunResult) -> None:
        with self._conn() as c:
            c.execute(
                """UPDATE runs SET finished_at=?, status=?, message=?, file_rows=?, planned=?,
                   updated=?, failed=?, skipped=?, reserved=? WHERE id=?""",
                (
                    now_iso(),
                    r.status,
                    r.message,
                    r.file_rows,
                    r.planned,
                    r.updated,
                    r.failed,
                    r.skipped,
                    r.reserved,
                    run_id,
                ),
            )
            c.executemany(
                """INSERT INTO run_issues(run_id, kind, barcode, chrt_id, amount, line, reason)
                   VALUES (:run_id, :kind, :barcode, :chrt_id, :amount, :line, :reason)""",
                [{"run_id": run_id, **asdict(i)} for i in r.issues],
            )
            c.execute("DELETE FROM runs WHERE id <= ?", (run_id - KEEP_RUNS,))

    def mark_interrupted(self, older_than_seconds: int = 600) -> None:
        """Проходы, оставшиеся в 'running' после падения процесса.

        Только старые: живой проход другого процесса (например, `once` рядом с `serve`) не трогаем.
        """
        cutoff = (datetime.now(UTC) - timedelta(seconds=older_than_seconds)).isoformat(timespec="seconds")
        with self._conn() as c:
            c.execute(
                "UPDATE runs SET status='failed', message='процесс прерван', finished_at=? "
                "WHERE status='running' AND started_at < ?",
                (now_iso(), cutoff),
            )

    def recent_runs(self, limit: int = 30) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [dict(r) for r in rows]

    def last_finished_run(self) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM runs WHERE status != 'running' ORDER BY id DESC LIMIT 1").fetchone()
            return dict(row) if row else None

    def issues(self, run_id: int) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                # По важности: сначала то, что WB отверг, потом битые строки файла, потом остальное
                """SELECT * FROM run_issues WHERE run_id=?
                   ORDER BY CASE kind WHEN 'failed' THEN 0 WHEN 'rejected' THEN 1 WHEN 'overbooked' THEN 2
                                      WHEN 'incomplete' THEN 3 WHEN 'unknown_barcode' THEN 4 ELSE 5 END,
                            line IS NULL, line, barcode""",
                (run_id,),
            ).fetchall()
            return [dict(r) for r in rows]
