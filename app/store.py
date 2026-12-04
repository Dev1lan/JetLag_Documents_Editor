"""Хранилище SQLite: таблицы documents / claims / indicators / conflicts / notes / decisions / runs / edits.

Строки хранятся как JSON + ключевые колонки для фильтров. Журнал решений не очищается при повторном
анализе: решения переносятся на новые коллизии по «отпечатку» (тип + места + значения).
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS verifications (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims (claim_id TEXT PRIMARY KEY, doc_id TEXT, indicator_id TEXT, kind TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS indicators (indicator_id TEXT PRIMARY KEY, grp TEXT, rank INTEGER, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conflicts (conflict_id TEXT PRIMARY KEY, indicator_id TEXT, type TEXT, severity TEXT,
    status TEXT, fingerprint TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notes (note_id TEXT PRIMARY KEY, indicator_id TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, conflict_id TEXT, fingerprint TEXT,
    action TEXT, value TEXT, comment TEXT, user TEXT, target_doc TEXT, old_value TEXT, new_value TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edits (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, doc_id TEXT, data TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    def save_verification(self, data: dict) -> None:
        with self.lock:
            self.conn.execute("INSERT INTO verifications(data) VALUES (?)", (_j(data),))
            self.conn.commit()

    def last_verification(self) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT data FROM verifications ORDER BY id DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None

    # ---------------------------------------------------------- запись результатов анализа
    def replace_analysis(self, docs: list[dict], claims: list[dict], indicators: list[dict], conflicts: list[dict],
                         notes: list[dict], run: dict) -> None:
        with self.lock:
            c = self.conn
            for t in ("documents", "claims", "indicators", "conflicts", "notes"):
                c.execute(f"DELETE FROM {t}")
            c.executemany("INSERT INTO documents VALUES (?, ?)", [(d["doc_id"], _j(d)) for d in docs])
            c.executemany("INSERT INTO claims VALUES (?, ?, ?, ?, ?)",
                          [(x["claim_id"], x["doc_id"], x["indicator_id"], x["kind"], _j(x)) for x in claims])
            c.executemany("INSERT INTO indicators VALUES (?, ?, ?, ?)",
                          [(i["indicator_id"], i["group"], i.get("rank", 0), _j(i)) for i in indicators])
            c.executemany("INSERT INTO conflicts VALUES (?, ?, ?, ?, ?, ?, ?)",
                          [(x["conflict_id"], x["indicator_id"], x["type"], x["severity"], x["status"],
                            x["fingerprint"], _j(x)) for x in conflicts])
            c.executemany("INSERT INTO notes VALUES (?, ?, ?)", [(n["note_id"], n["indicator_id"], _j(n)) for n in notes])
            c.execute("INSERT INTO runs (ts, data) VALUES (?, ?)", (_now(), _j(run)))
            c.commit()
            self._reapply_decisions()

    def _reapply_decisions(self) -> None:
        rows = self.conn.execute("SELECT fingerprint, action FROM decisions WHERE active=1 ORDER BY id").fetchall()
        last = {}
        for fp, action in rows:
            last[fp] = action
        for fp, action in last.items():
            r = self.conn.execute("SELECT conflict_id, data FROM conflicts WHERE fingerprint=?", (fp,)).fetchone()
            if r:
                d = json.loads(r[1])
                d["status"] = STATUS_BY_ACTION.get(action, d["status"])
                self.conn.execute("UPDATE conflicts SET status=?, data=? WHERE conflict_id=?", (d["status"], _j(d), r[0]))
                self.conn.execute("UPDATE decisions SET conflict_id=? WHERE fingerprint=? AND active=1", (r[0], fp))
        self.conn.commit()

    # ---------------------------------------------------------- чтение
    def all(self, table: str, where: str = "", args: tuple = ()) -> list[dict]:
        with self.lock:
            rows = self.conn.execute(f"SELECT data FROM {table} {where}", args).fetchall()
        return [json.loads(r[0]) for r in rows]

    def get(self, table: str, key: str, value: str) -> dict | None:
        with self.lock:
            r = self.conn.execute(f"SELECT data FROM {table} WHERE {key}=?", (value,)).fetchone()
        return json.loads(r[0]) if r else None

    def last_run(self) -> dict | None:
        with self.lock:
            r = self.conn.execute("SELECT ts, data FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return {"ts": r[0], **json.loads(r[1])} if r else None

    # ---------------------------------------------------------- решения
    def add_decision(self, conflict: dict, action: str, value: str | None, comment: str, user: str,
                     target_doc: str | None, old_value: str | None, new_value: str | None) -> dict:
        with self.lock:
            cur = self.conn.execute(
                "INSERT INTO decisions (ts, conflict_id, fingerprint, action, value, comment, user, target_doc, old_value, new_value)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (_now(), conflict["conflict_id"], conflict["fingerprint"], action, value, comment, user, target_doc,
                 old_value, new_value))
            conflict["status"] = STATUS_BY_ACTION.get(action, conflict["status"])
            conflict["decision"] = {"action": action, "value": value, "comment": comment, "new_value": new_value,
                                    "target_doc": target_doc, "ts": _now()}
            self.conn.execute("UPDATE conflicts SET status=?, data=? WHERE conflict_id=?",
                              (conflict["status"], _j(conflict), conflict["conflict_id"]))
            self.conn.commit()
            return {"id": cur.lastrowid, **conflict["decision"]}

    def decisions(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT id, ts, conflict_id, fingerprint, action, value, comment, user, target_doc,"
                                     " old_value, new_value, active FROM decisions ORDER BY id").fetchall()
        keys = ["id", "ts", "conflict_id", "fingerprint", "action", "value", "comment", "user", "target_doc",
                "old_value", "new_value", "active"]
        return [dict(zip(keys, r)) for r in rows]

    def reset_decisions(self) -> None:
        with self.lock:
            self.conn.execute("UPDATE decisions SET active=0")
            for r in self.conn.execute("SELECT conflict_id, data FROM conflicts").fetchall():
                d = json.loads(r[1])
                d["status"] = "info" if d.get("is_info") else "open"
                d.pop("decision", None)
                self.conn.execute("UPDATE conflicts SET status=?, data=? WHERE conflict_id=?", (d["status"], _j(d), r[0]))
            self.conn.commit()

    def add_edit(self, doc_id: str, data: dict) -> None:
        with self.lock:
            self.conn.execute("INSERT INTO edits (ts, doc_id, data) VALUES (?,?,?)", (_now(), doc_id, _j(data)))
            self.conn.commit()

    def edits(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT ts, doc_id, data FROM edits ORDER BY id").fetchall()
        return [{"ts": r[0], "doc_id": r[1], **json.loads(r[2])} for r in rows]


STATUS_BY_ACTION = {"accept": "accepted", "choose": "accepted", "edit": "edited", "reject": "rejected",
                    "expert": "expert", "reopen": "open"}


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")
