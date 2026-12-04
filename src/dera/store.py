"""SQLite persistence: versioned source records, agent runs, append-only audit log, decisions.

Source records are never updated in place; a change is a new (record_id, version) row.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .models import Record

SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    scenario_id TEXT NOT NULL, record_id TEXT NOT NULL, version INTEGER NOT NULL,
    type TEXT NOT NULL, source_system TEXT, effective_at TEXT,
    keys_json TEXT NOT NULL, data_json TEXT NOT NULL,
    PRIMARY KEY (scenario_id, record_id, version)
);
CREATE TABLE IF NOT EXISTS applied_updates (
    scenario_id TEXT NOT NULL, update_id TEXT NOT NULL, applied_at TEXT NOT NULL,
    PRIMARY KEY (scenario_id, update_id)
);
CREATE TABLE IF NOT EXISTS runs (
    run_id TEXT PRIMARY KEY, scenario_id TEXT NOT NULL, parent_run_id TEXT,
    trigger_json TEXT NOT NULL, sim_now TEXT NOT NULL, llm_provider TEXT NOT NULL,
    status TEXT NOT NULL, outcome TEXT, result_json TEXT,
    started_at TEXT NOT NULL, finished_at TEXT
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts TEXT NOT NULL,
    actor TEXT NOT NULL, kind TEXT NOT NULL, payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, ts TEXT NOT NULL,
    decided_by TEXT NOT NULL, role TEXT NOT NULL, decision TEXT NOT NULL,
    option_id TEXT, comment TEXT, outstanding_approvals_json TEXT NOT NULL
);
"""


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _keys_match(record_keys: dict[str, Any], wanted: dict[str, Any]) -> bool:
    return all(record_keys.get(k) == v for k, v in wanted.items())


class Store:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    # ---- source records -------------------------------------------------
    def load_scenario(self, scenario: dict[str, Any]) -> None:
        """(Re)load a scenario's base records and forget its runs and applied updates."""
        sid = scenario["scenario_id"]
        with self.conn:
            run_ids = [r["run_id"] for r in self.conn.execute("SELECT run_id FROM runs WHERE scenario_id=?", (sid,))]
            for table in ("records", "applied_updates", "runs"):
                self.conn.execute(f"DELETE FROM {table} WHERE scenario_id=?", (sid,))  # noqa: S608 - fixed table names
            for run_id in run_ids:
                self.conn.execute("DELETE FROM audit_log WHERE run_id=?", (run_id,))
                self.conn.execute("DELETE FROM decisions WHERE run_id=?", (run_id,))
            for rec in scenario["records"]:
                self._insert_record(sid, rec)

    def insert_record(self, scenario_id: str, rec: dict[str, Any]) -> None:
        """Add one new record version (used for manual what-if input). Never overwrites."""
        with self.conn:
            self._insert_record(scenario_id, rec)

    def _insert_record(self, scenario_id: str, rec: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO records VALUES (?,?,?,?,?,?,?,?)",
            (
                scenario_id,
                rec["record_id"],
                rec["version"],
                rec["type"],
                rec.get("source_system", ""),
                rec.get("effective_at", ""),
                json.dumps(rec.get("keys", {}), sort_keys=True),
                json.dumps(rec["data"], sort_keys=True),
            ),
        )

    def apply_update(self, scenario_id: str, update: dict[str, Any]) -> list[dict[str, Any]]:
        """Store an update's records as new versions and return the (record_id, version) actually stored.

        An update may carry a version number that a manual what-if edit already used. Versions are
        append-only, so the update is stored as the next free version instead of colliding.
        """
        stored = []
        with self.conn:
            for rec in update["records"]:
                version = max(rec["version"], self._latest_version(scenario_id, rec["record_id"]) + 1)
                self._insert_record(scenario_id, {**rec, "version": version})
                stored.append({"record_id": rec["record_id"], "version": version})
            self.conn.execute(
                "INSERT INTO applied_updates VALUES (?,?,?)", (scenario_id, update["update_id"], _now_iso())
            )
        return stored

    def _latest_version(self, scenario_id: str, record_id: str) -> int:
        row = self.conn.execute(
            "SELECT MAX(version) AS v FROM records WHERE scenario_id=? AND record_id=?", (scenario_id, record_id)
        ).fetchone()
        return row["v"] or 0

    def applied_update_ids(self, scenario_id: str) -> list[str]:
        rows = self.conn.execute("SELECT update_id FROM applied_updates WHERE scenario_id=?", (scenario_id,))
        return [r["update_id"] for r in rows]

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> Record:
        return Record(
            record_id=row["record_id"],
            version=row["version"],
            type=row["type"],
            source_system=row["source_system"],
            effective_at=row["effective_at"],
            keys=json.loads(row["keys_json"]),
            data=json.loads(row["data_json"]),
        )

    def all_latest(self, scenario_id: str, record_type: str, **keys: Any) -> list[Record]:
        """Latest version of every record of a type whose keys match."""
        rows = self.conn.execute(
            "SELECT * FROM records WHERE scenario_id=? AND type=? ORDER BY record_id, version",
            (scenario_id, record_type),
        )
        latest: dict[str, Record] = {}
        for row in rows:
            rec = self._row_to_record(row)
            if _keys_match(rec.keys, keys):
                latest[rec.record_id] = rec
        return list(latest.values())

    def latest(self, scenario_id: str, record_type: str, **keys: Any) -> Record | None:
        found = self.all_latest(scenario_id, record_type, **keys)
        if not found:
            return None
        return max(found, key=lambda r: (r.effective_at, r.version))

    def get_record(self, scenario_id: str, record_id: str, version: int) -> Record | None:
        row = self.conn.execute(
            "SELECT * FROM records WHERE scenario_id=? AND record_id=? AND version=?",
            (scenario_id, record_id, version),
        ).fetchone()
        return self._row_to_record(row) if row else None

    def record_versions(self, scenario_id: str, record_id: str) -> list[Record]:
        rows = self.conn.execute(
            "SELECT * FROM records WHERE scenario_id=? AND record_id=? ORDER BY version", (scenario_id, record_id)
        )
        return [self._row_to_record(r) for r in rows]

    # ---- runs ----------------------------------------------------------
    def create_run(
        self, scenario_id: str, trigger: dict[str, Any], sim_now: str, llm_provider: str, parent_run_id: str | None
    ) -> str:
        run_id = f"RUN-{uuid.uuid4().hex[:8]}"
        with self.conn:
            self.conn.execute(
                "INSERT INTO runs (run_id, scenario_id, parent_run_id, trigger_json, sim_now, llm_provider,"
                " status, started_at) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, scenario_id, parent_run_id, json.dumps(trigger), sim_now, llm_provider, "RUNNING", _now_iso()),
            )
        return run_id

    def finish_run(self, run_id: str, status: str, outcome: str, result: dict[str, Any]) -> None:
        with self.conn:
            self.conn.execute(
                "UPDATE runs SET status=?, outcome=?, result_json=?, finished_at=? WHERE run_id=?",
                (status, outcome, json.dumps(result), _now_iso(), run_id),
            )

    def set_status(self, run_id: str, status: str) -> None:
        with self.conn:
            self.conn.execute("UPDATE runs SET status=? WHERE run_id=?", (status, run_id))

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        row = self.conn.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            return None
        run = dict(row)
        run["trigger"] = json.loads(run.pop("trigger_json"))
        run["result"] = json.loads(run.pop("result_json") or "{}")
        return run

    def list_runs(self, scenario_id: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT run_id, scenario_id, parent_run_id, status, outcome, sim_now, started_at FROM runs"
        params: tuple[Any, ...] = ()
        if scenario_id:
            sql += " WHERE scenario_id=?"
            params = (scenario_id,)
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY started_at DESC, rowid DESC", params)]

    # ---- audit + decisions (append-only) ------------------------------
    def audit(self, run_id: str, actor: str, kind: str, payload: dict[str, Any]) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO audit_log (run_id, ts, actor, kind, payload_json) VALUES (?,?,?,?,?)",
                (run_id, _now_iso(), actor, kind, json.dumps(payload, default=str)),
            )

    def audit_log(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM audit_log WHERE run_id=? ORDER BY id", (run_id,))
        return [{**dict(r), "payload": json.loads(r["payload_json"])} for r in rows]

    def add_decision(
        self,
        run_id: str,
        decided_by: str,
        role: str,
        decision: str,
        option_id: str | None,
        comment: str,
        outstanding: list[str],
    ) -> None:
        with self.conn:
            self.conn.execute(
                "INSERT INTO decisions (run_id, ts, decided_by, role, decision, option_id, comment,"
                " outstanding_approvals_json) VALUES (?,?,?,?,?,?,?,?)",
                (run_id, _now_iso(), decided_by, role, decision, option_id, comment, json.dumps(outstanding)),
            )

    def decisions(self, run_id: str) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM decisions WHERE run_id=? ORDER BY id", (run_id,))
        return [{**dict(r), "outstanding_approvals": json.loads(r["outstanding_approvals_json"])} for r in rows]
