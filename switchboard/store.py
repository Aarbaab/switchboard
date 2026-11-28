"""SQLite storage for calls, per-call events, settings and test runs."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEMA = """
CREATE TABLE IF NOT EXISTS calls (
    call_sid TEXT PRIMARY KEY,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    duration_s REAL,
    local_date TEXT,
    caller_hash TEXT,
    caller_masked TEXT,
    variant TEXT,
    prompt_version TEXT,
    config_fingerprint TEXT,
    status TEXT DEFAULT 'ringing',
    exposed INTEGER DEFAULT 0,
    vertical TEXT,
    zone TEXT,
    qualification TEXT,
    auction TEXT,
    buyer_id TEXT,
    buyer_name TEXT,
    payout REAL,
    billable INTEGER,
    outcome TEXT,
    end_reason TEXT,
    flags TEXT DEFAULT '[]',
    summary TEXT,
    is_synthetic INTEGER DEFAULT 0,
    channel TEXT DEFAULT 'phone',
    metrics TEXT,
    source TEXT,
    campaign TEXT,
    cost REAL,
    language TEXT,
    unmet TEXT,
    visitor TEXT
);
CREATE INDEX IF NOT EXISTS idx_calls_date ON calls(local_date);
CREATE INDEX IF NOT EXISTS idx_calls_caller ON calls(caller_hash);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_sid TEXT NOT NULL,
    t REAL NOT NULL,
    kind TEXT NOT NULL,
    text TEXT,
    data TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_call ON events(call_sid);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS scenario_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_at TEXT, model TEXT, passed INTEGER, total INTEGER, results TEXT
);
CREATE TABLE IF NOT EXISTS feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    call_sid TEXT NOT NULL, verdict TEXT NOT NULL, note TEXT, reviewer TEXT, created_at TEXT
);
"""

JSON_FIELDS = {"qualification", "auction", "flags", "metrics", "unmet"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_caller(number: str | None, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{number or 'unknown'}".encode()).hexdigest()[:16]


class Store:
    def __init__(self, path: str, tz: str = "America/Vancouver"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.tz = ZoneInfo(tz)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(calls)")}
            for col, ddl in (("channel", "TEXT DEFAULT 'phone'"), ("metrics", "TEXT"), ("source", "TEXT"),
                             ("campaign", "TEXT"), ("cost", "REAL"), ("language", "TEXT"), ("unmet", "TEXT"),
                             ("visitor", "TEXT")):
                if col not in cols:   # upgrade databases created by earlier versions
                    self._db.execute(f"ALTER TABLE calls ADD COLUMN {col} {ddl}")
            self._db.execute("CREATE INDEX IF NOT EXISTS idx_calls_visitor ON calls(visitor)")
            self._db.commit()

    # ------------------------------------------------------------ helpers
    def local_date(self, when: datetime) -> str:
        return when.astimezone(self.tz).strftime("%Y-%m-%d")

    def _row(self, row: sqlite3.Row | None) -> dict | None:
        if row is None:
            return None
        out = dict(row)
        for key in JSON_FIELDS:
            if key in out and isinstance(out[key], str):
                out[key] = json.loads(out[key])
        return out

    # -------------------------------------------------------------- calls
    def create_call(self, call_sid: str, *, started_at: datetime, caller_hash: str, caller_masked: str,
                    variant: str, prompt_version: str, config_fingerprint: str,
                    is_synthetic: bool = False, status: str = "ringing", channel: str = "phone",
                    source: str | None = None) -> None:
        if source is None:
            source = {"web_voice": "Web demo", "web_text": "Web demo (typed)", "scenario": "Test scenario"}.get(channel, "Phone")
        with self._lock:
            self._db.execute(
                """INSERT OR IGNORE INTO calls (call_sid, started_at, local_date, caller_hash, caller_masked,
                   variant, prompt_version, config_fingerprint, status, is_synthetic, channel, source, cost)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,0)""",
                (call_sid, started_at.isoformat(), self.local_date(started_at), caller_hash, caller_masked,
                 variant, prompt_version, config_fingerprint, status, int(is_synthetic), channel, source),
            )
            self._db.commit()

    def update_call(self, call_sid: str, **fields) -> None:
        if not fields:
            return
        cols, vals = [], []
        for key, value in fields.items():
            if key in JSON_FIELDS and value is not None:
                value = json.dumps(value)
            if isinstance(value, bool):
                value = int(value)
            cols.append(f"{key} = ?")
            vals.append(value)
        with self._lock:
            self._db.execute(f"UPDATE calls SET {', '.join(cols)} WHERE call_sid = ?", (*vals, call_sid))
            self._db.commit()

    def add_flag(self, call_sid: str, flag: str) -> None:
        call = self.get_call(call_sid)
        if call and flag not in call["flags"]:
            self.update_call(call_sid, flags=call["flags"] + [flag])

    def get_call(self, call_sid: str) -> dict | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM calls WHERE call_sid = ?", (call_sid,)).fetchone()
        return self._row(row)

    def list_calls(self, *, synthetic: bool | None = None, limit: int | None = None,
                   since: datetime | None = None, visitor: str | None = None) -> list[dict]:
        sql, args = "SELECT * FROM calls WHERE 1=1", []
        if synthetic is not None:
            sql += " AND is_synthetic = ?"
            args.append(int(synthetic))
        if visitor is not None:
            sql += " AND visitor = ?"
            args.append(visitor)
        if since is not None:
            sql += " AND started_at >= ?"
            args.append(since.isoformat())
        sql += " ORDER BY started_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        with self._lock:
            rows = self._db.execute(sql, args).fetchall()
        return [self._row(r) for r in rows]

    def count_calls(self, *, local_date: str, caller_hash: str | None = None, visitor: str | None = None) -> int:
        sql = "SELECT COUNT(*) FROM calls WHERE is_synthetic = 0 AND local_date = ?"
        args: list = [local_date]
        if caller_hash:
            sql += " AND caller_hash = ?"
            args.append(caller_hash)
        if visitor:
            sql += " AND visitor = ?"
            args.append(visitor)
        with self._lock:
            return self._db.execute(sql, args).fetchone()[0]

    def transfers_today(self, local_date: str) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute(
                """SELECT buyer_id, COUNT(*) FROM calls WHERE is_synthetic = 0 AND local_date = ?
                   AND outcome = 'transferred_buyer' GROUP BY buyer_id""", (local_date,)).fetchall()
        return {r[0]: r[1] for r in rows}

    def recent_buyers_for_caller(self, caller_hash: str, days: int, now: datetime) -> set[str]:
        since = (now - timedelta(days=days)).isoformat()
        with self._lock:
            rows = self._db.execute(
                """SELECT DISTINCT buyer_id FROM calls WHERE is_synthetic = 0 AND caller_hash = ?
                   AND outcome = 'transferred_buyer' AND started_at >= ?""", (caller_hash, since)).fetchall()
        return {r[0] for r in rows if r[0]}

    def open_live_calls(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT call_sid, status, started_at, channel FROM calls WHERE is_synthetic = 0 AND status != 'completed'"
            ).fetchall()
        return [dict(r) for r in rows]

    def has_synthetic_history(self) -> bool:
        with self._lock:
            return self._db.execute("SELECT 1 FROM calls WHERE is_synthetic = 1 LIMIT 1").fetchone() is not None

    def latest_synthetic_date(self) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT MAX(local_date) FROM calls WHERE is_synthetic = 1").fetchone()
        return row[0] if row else None

    # ----------------------------------------------------------- feedback
    def add_feedback(self, call_sid: str, verdict: str, note: str = "", reviewer: str = "") -> dict:
        with self._lock:
            cur = self._db.execute(
                "INSERT INTO feedback (call_sid, verdict, note, reviewer, created_at) VALUES (?,?,?,?,?)",
                (call_sid, verdict, note[:500], reviewer[:60], utcnow().isoformat()))
            self._db.commit()
            return dict(self._db.execute("SELECT * FROM feedback WHERE id = ?", (cur.lastrowid,)).fetchone())

    def list_feedback(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute("SELECT * FROM feedback ORDER BY id DESC").fetchall()]

    def clear_live_calls(self) -> int:
        """Delete every live (non-synthetic) call and its events. The synthetic history stays."""
        with self._lock:
            n = self._db.execute("SELECT COUNT(*) FROM calls WHERE is_synthetic = 0").fetchone()[0]
            self._db.execute("DELETE FROM events WHERE call_sid IN (SELECT call_sid FROM calls WHERE is_synthetic=0)")
            self._db.execute("DELETE FROM calls WHERE is_synthetic = 0")
            self._db.execute("DELETE FROM feedback WHERE call_sid NOT IN (SELECT call_sid FROM calls)")
            self._db.commit()
        return n

    def delete_live_calls_before(self, cutoff: datetime) -> int:
        """Delete finished live calls (and their events) that started before the cutoff."""
        where = "is_synthetic = 0 AND status = 'completed' AND started_at < ?"
        with self._lock:
            n = self._db.execute(f"SELECT COUNT(*) FROM calls WHERE {where}", (cutoff.isoformat(),)).fetchone()[0]
            if n:
                self._db.execute(f"DELETE FROM events WHERE call_sid IN (SELECT call_sid FROM calls WHERE {where})",
                                 (cutoff.isoformat(),))
                self._db.execute(f"DELETE FROM calls WHERE {where}", (cutoff.isoformat(),))
                self._db.execute("DELETE FROM feedback WHERE call_sid NOT IN (SELECT call_sid FROM calls)")
                self._db.commit()
        return n

    def bulk_insert_calls(self, rows: list[dict]) -> None:
        if not rows:
            return
        cols = list(rows[0].keys())
        values = []
        for r in rows:
            values.append(tuple(json.dumps(r[c]) if c in JSON_FIELDS and r[c] is not None else r[c] for c in cols))
        with self._lock:
            self._db.executemany(
                f"INSERT OR REPLACE INTO calls ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", values)
            self._db.commit()

    def clear_synthetic(self) -> None:
        with self._lock:
            self._db.execute("DELETE FROM events WHERE call_sid IN (SELECT call_sid FROM calls WHERE is_synthetic=1)")
            self._db.execute("DELETE FROM calls WHERE is_synthetic = 1")
            self._db.commit()

    # ------------------------------------------------------------- events
    def add_event(self, call_sid: str, t: float, kind: str, text: str | None = None, data: dict | None = None) -> None:
        with self._lock:
            self._db.execute(
                "INSERT INTO events (call_sid, t, kind, text, data) VALUES (?,?,?,?,?)",
                (call_sid, round(t, 2), kind, text, json.dumps(data) if data is not None else None))
            self._db.commit()

    def events(self, call_sid: str) -> list[dict]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM events WHERE call_sid = ? ORDER BY t, id", (call_sid,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["data"] = json.loads(d["data"]) if d["data"] else None
            out.append(d)
        return out

    # ----------------------------------------------------------------- kv
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
        return row[0] if row else default

    def set_kv(self, key: str, value: str) -> None:
        with self._lock:
            self._db.execute("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, value))
            self._db.commit()

    # ------------------------------------------------------- scenario runs
    def save_scenario_run(self, model: str, results: list[dict]) -> None:
        passed = sum(1 for r in results if r["passed"])
        with self._lock:
            self._db.execute(
                "INSERT INTO scenario_runs (run_at, model, passed, total, results) VALUES (?,?,?,?,?)",
                (utcnow().isoformat(), model, passed, len(results), json.dumps(results)))
            self._db.commit()

    def latest_scenario_run(self) -> dict | None:
        """The newest result for every scenario, across all runs. On a free tier the suite is run a few
        scenarios at a time, so the Governance grid combines those batches. If a scenario was repeated in
        one run (--repeat), it counts as passed only if every repeat passed."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM scenario_runs ORDER BY id").fetchall()
        if not rows:
            return None
        latest: dict[str, dict] = {}
        for row in rows:
            batch: dict[str, dict] = {}
            for r in json.loads(row["results"]):
                r = dict(r, run_at=row["run_at"])
                prev = batch.get(r["id"])
                if prev is None or (prev["passed"] and not r["passed"]):
                    batch[r["id"]] = r
            latest.update(batch)
        last = dict(rows[-1])
        results = list(latest.values())
        return {"run_at": last["run_at"], "model": last["model"], "runs": len(rows),
                "passed": sum(1 for r in results if r["passed"]), "total": len(results), "results": results}
