"""SQLite journal: controls, strategy versions, backtest reports, holdout usage, paper journal.

Agents never write risk settings here; those live only in config/risk.toml.
If the controls cannot be read, `read_controls` returns paused + kill switch
engaged (fail closed).
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .agents.risk import Controls

SCHEMA = """
CREATE TABLE IF NOT EXISTS controls (key TEXT PRIMARY KEY, value INTEGER NOT NULL, updated_utc TEXT, actor TEXT);
CREATE TABLE IF NOT EXISTS strategy_versions (
  label TEXT PRIMARY KEY, params TEXT NOT NULL, parent_label TEXT, status TEXT NOT NULL,
  created_utc TEXT NOT NULL, created_by TEXT NOT NULL, notes TEXT, report_id INTEGER,
  approved_utc TEXT, approved_by TEXT);
CREATE TABLE IF NOT EXISTS version_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, label TEXT, event TEXT, actor TEXT, time_utc TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS backtest_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, version_label TEXT, origin TEXT, fingerprint TEXT,
  created_utc TEXT, verdict TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS holdout_uses (
  fingerprint TEXT, version_label TEXT, params_hash TEXT, created_utc TEXT, report_id INTEGER,
  PRIMARY KEY (fingerprint, params_hash));
CREATE TABLE IF NOT EXISTS reviews (id INTEGER PRIMARY KEY AUTOINCREMENT, version_label TEXT, created_utc TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS paper_state (session TEXT PRIMARY KEY, body TEXT, updated_utc TEXT);
CREATE TABLE IF NOT EXISTS journal (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session TEXT, kind TEXT, time_utc TEXT, symbol TEXT, origin TEXT, body TEXT);
CREATE TABLE IF NOT EXISTS api_calls (day TEXT PRIMARY KEY, count INTEGER);
"""

VERSION_STATUSES = ("draft", "validated", "rejected", "approved", "retired")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._mem = sqlite3.connect(":memory:", check_same_thread=False) if self.path == ":memory:" else None
        with self.tx() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def tx(self):
        con = self._mem or sqlite3.connect(self.path, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            if self._mem is None:
                con.close()

    # ------------------------------------------------------------ controls
    def set_control(self, key: str, value: bool, actor: str = "human") -> None:
        if key not in ("paused", "kill_switch"):
            raise ValueError(key)
        with self.tx() as c:
            c.execute("INSERT INTO controls VALUES (?,?,?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value,"
                      " updated_utc=excluded.updated_utc, actor=excluded.actor",
                      (key, int(value), utcnow().isoformat(), actor))

    def read_controls(self) -> Controls:
        try:
            with self.tx() as c:
                rows = {r["key"]: bool(r["value"]) for r in c.execute("SELECT key, value FROM controls")}
            return Controls(paused=rows.get("paused", False), kill_switch=rows.get("kill_switch", False))
        except Exception:
            return Controls(paused=True, kill_switch=True)   # fail closed

    # ------------------------------------------------------------ strategy versions
    def add_version(self, label: str, params: dict, created_by: str, parent: str | None = None,
                    notes: str = "") -> None:
        with self.tx() as c:
            c.execute("INSERT INTO strategy_versions (label, params, parent_label, status, created_utc, created_by,"
                      " notes) VALUES (?,?,?,?,?,?,?)",
                      (label, json.dumps(params, sort_keys=True), parent, "draft", utcnow().isoformat(),
                       created_by, notes))
            self._event(c, label, "created", created_by, notes)

    def _event(self, c, label, event, actor, note=""):
        c.execute("INSERT INTO version_events (label, event, actor, time_utc, note) VALUES (?,?,?,?,?)",
                  (label, event, actor, utcnow().isoformat(), note))

    def versions(self) -> list[dict]:
        with self.tx() as c:
            return [dict(r) | {"params": json.loads(r["params"])}
                    for r in c.execute("SELECT * FROM strategy_versions ORDER BY created_utc, label")]

    def version(self, label: str) -> dict | None:
        with self.tx() as c:
            r = c.execute("SELECT * FROM strategy_versions WHERE label=?", (label,)).fetchone()
        return dict(r) | {"params": json.loads(r["params"])} if r else None

    def events(self) -> list[dict]:
        with self.tx() as c:
            return [dict(r) for r in c.execute("SELECT * FROM version_events ORDER BY id")]

    def record_validation(self, label: str, verdict: str, report_id: int) -> None:
        status = "validated" if verdict == "PASS" else "rejected"
        with self.tx() as c:
            cur = c.execute("SELECT status FROM strategy_versions WHERE label=?", (label,)).fetchone()
            if cur is None:
                raise ValueError(f"unknown version {label}")
            if cur["status"] in ("approved", "retired"):
                return   # never downgrade history silently; validation of a live version is informational
            c.execute("UPDATE strategy_versions SET status=?, report_id=? WHERE label=?", (status, report_id, label))
            self._event(c, label, status, "backtester", f"report #{report_id} verdict {verdict}")

    def approve(self, label: str, actor: str, confirm: bool) -> None:
        """Human gate. Only a validated version can be approved, and only with explicit confirmation."""
        if not confirm:
            raise PermissionError("approval needs explicit human confirmation")
        if actor.strip().lower() in ("", "agent", "reviewer", "strategist", "backtester", "system"):
            raise PermissionError("approval must be made by a named human")
        with self.tx() as c:
            r = c.execute("SELECT status FROM strategy_versions WHERE label=?", (label,)).fetchone()
            if r is None:
                raise ValueError(f"unknown version {label}")
            if r["status"] != "validated":
                raise PermissionError(f"{label} is '{r['status']}'; only 'validated' versions can be approved")
            c.execute("UPDATE strategy_versions SET status='approved', approved_utc=?, approved_by=? WHERE label=?",
                      (utcnow().isoformat(), actor, label))
            self._event(c, label, "approved", actor)
            self._event(c, label, "activated", actor)

    def active_version(self) -> dict | None:
        with self.tx() as c:
            rows = c.execute("SELECT label, event FROM version_events WHERE event IN ('activated','deactivated')"
                             " ORDER BY id").fetchall()
        stack: list[str] = []
        for r in rows:
            if r["event"] == "activated":
                stack.append(r["label"])
            elif stack and stack[-1] == r["label"]:
                stack.pop()
        for label in reversed(stack):
            v = self.version(label)
            if v and v["status"] == "approved":
                return v
        return None

    def rollback(self, actor: str, confirm: bool) -> dict | None:
        """Retire the active version and fall back to the previously active approved one (or none)."""
        if not confirm:
            raise PermissionError("rollback needs explicit human confirmation")
        cur = self.active_version()
        if cur is None:
            raise ValueError("no active version to roll back")
        with self.tx() as c:
            c.execute("UPDATE strategy_versions SET status='retired' WHERE label=?", (cur["label"],))
            self._event(c, cur["label"], "deactivated", actor, "rollback")
            self._event(c, cur["label"], "retired", actor, "rollback")
        return self.active_version()

    # ------------------------------------------------------------ backtests and holdout
    def save_report(self, report) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO backtest_reports (version_label, origin, fingerprint, created_utc, verdict,"
                            " body) VALUES (?,?,?,?,?,?)",
                            (report.strategy_version, report.origin.value, report.dataset_fingerprint,
                             report.created_utc.isoformat(), report.verdict, report.model_dump_json()))
            return int(cur.lastrowid)

    def reports(self) -> list[dict]:
        with self.tx() as c:
            return [dict(r) | {"body": json.loads(r["body"])}
                    for r in c.execute("SELECT * FROM backtest_reports ORDER BY id DESC")]

    def holdout_uses(self, fingerprint: str) -> list[dict]:
        with self.tx() as c:
            return [dict(r) for r in c.execute("SELECT * FROM holdout_uses WHERE fingerprint=?", (fingerprint,))]

    def register_holdout(self, fingerprint: str, label: str, params_hash: str) -> None:
        with self.tx() as c:
            c.execute("INSERT OR IGNORE INTO holdout_uses VALUES (?,?,?,?,NULL)",
                      (fingerprint, label, params_hash, utcnow().isoformat()))

    # ------------------------------------------------------------ reviews
    def save_review(self, review) -> int:
        with self.tx() as c:
            cur = c.execute("INSERT INTO reviews (version_label, created_utc, body) VALUES (?,?,?)",
                            (review.strategy_version, review.created_utc.isoformat(), review.model_dump_json()))
            return int(cur.lastrowid)

    def reviews(self) -> list[dict]:
        with self.tx() as c:
            return [dict(r) | {"body": json.loads(r["body"])} for r in c.execute("SELECT * FROM reviews ORDER BY id DESC")]

    # ------------------------------------------------------------ paper journal
    def save_paper_state(self, session: str, body: dict) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO paper_state VALUES (?,?,?) ON CONFLICT(session) DO UPDATE SET body=excluded.body,"
                      " updated_utc=excluded.updated_utc", (session, json.dumps(body), utcnow().isoformat()))

    def load_paper_state(self, session: str) -> dict | None:
        with self.tx() as c:
            r = c.execute("SELECT body FROM paper_state WHERE session=?", (session,)).fetchone()
        return json.loads(r["body"]) if r else None

    def clear_paper(self, session: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM paper_state WHERE session=?", (session,))
            c.execute("DELETE FROM journal WHERE session=?", (session,))

    def log(self, session: str, kind: str, time_utc: datetime, symbol: str | None, origin: str, body: dict) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO journal (session, kind, time_utc, symbol, origin, body) VALUES (?,?,?,?,?,?)",
                      (session, kind, time_utc.isoformat(), symbol, origin, json.dumps(body, default=str)))

    def journal(self, session: str, kind: str | None = None) -> list[dict]:
        q, args = "SELECT * FROM journal WHERE session=?", [session]
        if kind:
            q, args = q + " AND kind=?", args + [kind]
        with self.tx() as c:
            return [dict(r) | {"body": json.loads(r["body"])} for r in c.execute(q + " ORDER BY id", args)]

    # ------------------------------------------------------------ API budget
    def take_api_call(self, limit: int) -> bool:
        day = utcnow().strftime("%Y-%m-%d")
        with self.tx() as c:
            r = c.execute("SELECT count FROM api_calls WHERE day=?", (day,)).fetchone()
            n = r["count"] if r else 0
            if n >= limit:
                return False
            c.execute("INSERT INTO api_calls VALUES (?,1) ON CONFLICT(day) DO UPDATE SET count=count+1", (day,))
            return True
