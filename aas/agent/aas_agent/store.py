"""Durable local state on SQLite (WAL mode).

v3 change: tanks are GLOBAL per fluid (the 7 source tanks are shared by both
nodes), while daily caps and dose history stay per (node, fluid) — the cap
protects each plant individually even though the supply is shared.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone, timedelta
from pathlib import Path

BANGKOK = timezone(timedelta(hours=7))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tanks (
    fluid    TEXT PRIMARY KEY,
    level_ml REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS daily_usage (
    day     TEXT NOT NULL,
    node_id TEXT NOT NULL,
    fluid   TEXT NOT NULL,
    ml      REAL NOT NULL,
    PRIMARY KEY (day, node_id, fluid)
);
CREATE TABLE IF NOT EXISTS dose_log (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    node_id TEXT NOT NULL,
    fluid   TEXT NOT NULL,
    ml      REAL NOT NULL,
    reason  TEXT NOT NULL,
    ok      INTEGER NOT NULL,
    detail  TEXT
);
CREATE TABLE IF NOT EXISTS telemetry_buffer (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts      TEXT NOT NULL,
    topic   TEXT NOT NULL,
    payload TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS idempotency (
    key    TEXT PRIMARY KEY,
    ts     TEXT NOT NULL,
    result TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS rail_visits (
    node_id    TEXT PRIMARY KEY,
    last_visit TEXT NOT NULL
);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def _local_day() -> str:
    """Daily caps roll over at midnight farm-local time, not UTC."""
    return datetime.now(BANGKOK).strftime("%Y-%m-%d")


class Store:
    def __init__(self, data_dir: str, fluid_initial_ml: dict[str, float]):
        Path(data_dir).mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(
            str(Path(data_dir) / "agent.db"), check_same_thread=False
        )
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=NORMAL")
        self._db.executescript(_SCHEMA)
        self._lock = threading.Lock()
        with self._lock, self._db:
            for fluid, ml in fluid_initial_ml.items():
                self._db.execute(
                    "INSERT OR IGNORE INTO tanks (fluid, level_ml) VALUES (?, ?)",
                    (fluid, ml),
                )

    # ---- tanks (global, shared across nodes) --------------------------------
    def tank_levels(self) -> dict[str, float]:
        with self._lock:
            rows = self._db.execute("SELECT fluid, level_ml FROM tanks").fetchall()
        return {f: lvl for f, lvl in rows}

    def set_tank(self, fluid: str, level_ml: float) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO tanks (fluid, level_ml) VALUES (?, ?) "
                "ON CONFLICT(fluid) DO UPDATE SET level_ml = excluded.level_ml",
                (fluid, max(0.0, level_ml)),
            )

    def draw_from_tank(self, fluid: str, ml: float) -> bool:
        """Atomically subtract; refuses to go below zero. Returns success."""
        with self._lock, self._db:
            cur = self._db.execute(
                "UPDATE tanks SET level_ml = level_ml - ? "
                "WHERE fluid = ? AND level_ml >= ?",
                (ml, fluid, ml),
            )
            return cur.rowcount == 1

    # ---- daily usage caps (per node, per fluid) -------------------------------
    def daily_usage(self, node_id: str, fluid: str) -> float:
        with self._lock:
            row = self._db.execute(
                "SELECT ml FROM daily_usage WHERE day = ? AND node_id = ? AND fluid = ?",
                (_local_day(), node_id, fluid),
            ).fetchone()
        return row[0] if row else 0.0

    def add_daily_usage(self, node_id: str, fluid: str, ml: float) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO daily_usage (day, node_id, fluid, ml) VALUES (?, ?, ?, ?) "
                "ON CONFLICT(day, node_id, fluid) DO UPDATE SET ml = ml + excluded.ml",
                (_local_day(), node_id, fluid, ml),
            )

    # ---- dose audit log -----------------------------------------------------------
    def log_dose(self, node_id: str, fluid: str, ml: float, reason: str,
                ok: bool, detail: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO dose_log (ts, node_id, fluid, ml, reason, ok, detail) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (_utcnow(), node_id, fluid, ml, reason, int(ok), detail),
            )

    def last_dose_ts(self, node_id: str, fluid: str) -> datetime | None:
        with self._lock:
            row = self._db.execute(
                "SELECT ts FROM dose_log WHERE node_id = ? AND fluid = ? AND ok = 1 "
                "ORDER BY id DESC LIMIT 1",
                (node_id, fluid),
            ).fetchone()
        return datetime.fromisoformat(row[0]) if row else None

    # ---- rail visit history ---------------------------------------------------------
    def record_rail_visit(self, node_id: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO rail_visits (node_id, last_visit) VALUES (?, ?) "
                "ON CONFLICT(node_id) DO UPDATE SET last_visit = excluded.last_visit",
                (node_id, _utcnow()),
            )

    def last_visit_map(self) -> dict[str, str]:
        with self._lock:
            rows = self._db.execute(
                "SELECT node_id, last_visit FROM rail_visits").fetchall()
        return {n: ts for n, ts in rows}

    # ---- offline telemetry buffer ----------------------------------------------------
    def buffer_put(self, topic: str, payload: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO telemetry_buffer (ts, topic, payload) VALUES (?, ?, ?)",
                (_utcnow(), topic, json.dumps(payload)),
            )
            self._db.execute(
                "DELETE FROM telemetry_buffer WHERE id NOT IN "
                "(SELECT id FROM telemetry_buffer ORDER BY id DESC LIMIT 10000)"
            )

    def buffer_take(self, limit: int = 100) -> list[tuple[int, str, dict]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, topic, payload FROM telemetry_buffer ORDER BY id LIMIT ?",
                (limit,),
            ).fetchall()
        return [(i, t, json.loads(p)) for i, t, p in rows]

    def buffer_delete(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._lock, self._db:
            self._db.executemany(
                "DELETE FROM telemetry_buffer WHERE id = ?", [(i,) for i in ids]
            )

    # ---- idempotency -----------------------------------------------------------
    def idem_get(self, key: str) -> dict | None:
        with self._lock:
            row = self._db.execute(
                "SELECT result FROM idempotency WHERE key = ?", (key,)
            ).fetchone()
        return json.loads(row[0]) if row else None

    def idem_put(self, key: str, result: dict) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO idempotency (key, ts, result) VALUES (?, ?, ?)",
                (key, _utcnow(), json.dumps(result)),
            )
            self._db.execute(
                "DELETE FROM idempotency WHERE ts < ?",
                ((datetime.now(timezone.utc) - timedelta(days=2)).isoformat(),),
            )

    def close(self) -> None:
        self._db.close()
