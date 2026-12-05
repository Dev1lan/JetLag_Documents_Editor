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
from . import privacy

SCHEMA = """
CREATE TABLE IF NOT EXISTS ontology_assignments (scope TEXT NOT NULL, concept_id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY (scope, concept_id));
CREATE TABLE IF NOT EXISTS verifications (id INTEGER PRIMARY KEY AUTOINCREMENT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS documents (doc_id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS claims (claim_id TEXT PRIMARY KEY, doc_id TEXT, indicator_id TEXT, kind TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS indicators (indicator_id TEXT PRIMARY KEY, grp TEXT, rank INTEGER, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS conflicts (conflict_id TEXT PRIMARY KEY, indicator_id TEXT, type TEXT, severity TEXT,
    status TEXT, fingerprint TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS notes (note_id TEXT PRIMARY KEY, indicator_id TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS decisions (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, conflict_id TEXT, fingerprint TEXT,
    action TEXT, value TEXT, comment TEXT, user TEXT, target_doc TEXT, old_value TEXT, new_value TEXT, active INTEGER DEFAULT 1,
    binding TEXT, session_id INTEGER);
CREATE TABLE IF NOT EXISTS runs (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS analysis_sessions (
    run_id INTEGER PRIMARY KEY REFERENCES runs(id), snapshot TEXT NOT NULL, review TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS edits (id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, doc_id TEXT, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS continuations (run_id INTEGER PRIMARY KEY REFERENCES runs(id),
    signature TEXT NOT NULL, candidate TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS document_reviews (run_id INTEGER, doc_id TEXT, status TEXT NOT NULL,
    PRIMARY KEY (run_id, doc_id));
CREATE TABLE IF NOT EXISTS reference_bank (id TEXT PRIMARY KEY, data TEXT NOT NULL);
"""


class Store:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.executescript(SCHEMA)
        if "binding" not in {row[1] for row in self.conn.execute("PRAGMA table_info(decisions)")}:
            self.conn.execute("ALTER TABLE decisions ADD COLUMN binding TEXT")
        if "session_id" not in {row[1] for row in self.conn.execute("PRAGMA table_info(decisions)")}:
            self.conn.execute("ALTER TABLE decisions ADD COLUMN session_id INTEGER")
        self.conn.commit()
        self._sanitize_legacy_journal()

    def _sanitize_legacy_journal(self):
        with self.lock, self.conn:
            for row in self.conn.execute("SELECT id, value, comment, user, target_doc, old_value, new_value, binding, fingerprint, conflict_id FROM decisions").fetchall():
                ident,*values,old_fingerprint,conflict_id = row
                from .pipeline import fingerprint as make_fingerprint
                import re
                current = self.get("conflicts", "conflict_id", conflict_id) if conflict_id else None
                safe_fingerprint = old_fingerprint
                if old_fingerprint and not re.fullmatch(r"[0-9a-f]{64}", old_fingerprint):
                    cm = {c["claim_id"]:c for c in self.all("claims")}
                    if current and current.get("fingerprint") == old_fingerprint and current.get("claim_a") in cm:
                        safe_fingerprint = make_fingerprint(current, cm)
                        current["fingerprint"] = safe_fingerprint
                        self.conn.execute("UPDATE conflicts SET fingerprint=?, data=? WHERE conflict_id=?", (safe_fingerprint,_j(current),conflict_id))
                    else:
                        safe_fingerprint = privacy.local_digest(["legacy-fingerprint",old_fingerprint])
                self.conn.execute("UPDATE decisions SET fingerprint=? WHERE id=?",(safe_fingerprint,ident))
                fields = dict(zip(("value","comment","user","target_doc","old_value","new_value","binding"),values))
                binding = json.loads(fields.pop("binding")) if fields.get("binding") else None
                if binding and isinstance(binding.get("context"),list):
                    binding["context"] = {"hmac":privacy.local_digest(binding["context"])}
                safe = privacy.public(fields)
                safe_binding = _j(privacy.public(binding)) if binding else None
                self.conn.execute("UPDATE decisions SET value=?,comment=?,user=?,target_doc=?,old_value=?,new_value=?,binding=? WHERE id=?",
                    (*[safe[k] for k in ("value","comment","user","target_doc","old_value","new_value")],safe_binding,ident))
            for ident,data in self.conn.execute("SELECT id,data FROM edits").fetchall():
                payload=json.loads(data)
                safe=privacy.public(payload)
                if payload.get("local_txt"): safe["local_txt"]=payload["local_txt"]
                self.conn.execute("UPDATE edits SET data=? WHERE id=?",(_j(safe),ident))

    def save_verification(self, data: dict, expected_session: int | None = None, candidate=None) -> None:
        with self.lock, self.conn:
            if expected_session is not None and (self.last_run() or {}).get("session_id") != expected_session:
                raise ValueError("Активная сессия изменилась. Повторите сверку.")
            self.conn.execute("INSERT INTO verifications(data) VALUES (?)", (_j(data),))
            if expected_session is not None:
                self.conn.execute("DELETE FROM continuations WHERE run_id=?", (expected_session,))
                if candidate is not None:
                    self.conn.execute("INSERT INTO continuations VALUES (?, ?, ?)",
                                      (expected_session, data["signature"], _j(candidate)))
            self._save_session_review(verification=data)

    def continuation(self, run_id, signature):
        with self.lock:
            row = self.conn.execute("SELECT candidate FROM continuations WHERE run_id=? AND signature=?",
                                    (run_id, signature)).fetchone()
        return json.loads(row[0]) if row else None

    def document_reviews(self, run_id):
        with self.lock:
            return dict(self.conn.execute("SELECT doc_id, status FROM document_reviews WHERE run_id=?", (run_id,)))

    def set_document_review(self, run_id, doc_id, status):
        with self.lock, self.conn:
            self.conn.execute("INSERT OR REPLACE INTO document_reviews VALUES (?, ?, ?)", (run_id, doc_id, status))
            self._save_session_review()

    def reference_bank(self):
        return self.all("reference_bank", "ORDER BY rowid")

    def add_reference(self, ident, entry):
        with self.lock, self.conn:
            self.conn.execute("INSERT OR IGNORE INTO reference_bank VALUES (?, ?)", (ident, _j(entry)))

    def ontology_assignments(self, scope):
        with self.lock:
            return {cid: json.loads(data) for cid,data in self.conn.execute(
                "SELECT concept_id,data FROM ontology_assignments WHERE scope=?", (scope,))}

    def set_ontology_assignment(self, scope, concept_id, data):
        with self.lock, self.conn:
            if data is None:
                self.conn.execute("DELETE FROM ontology_assignments WHERE scope=? AND concept_id=?", (scope,concept_id))
            else:
                self.conn.execute("INSERT OR REPLACE INTO ontology_assignments VALUES (?, ?, ?)", (scope,concept_id,_j(data)))
            run=self.last_run()
            if run:
                row=self.conn.execute("SELECT review FROM analysis_sessions WHERE run_id=?",(run['session_id'],)).fetchone()
                if row:
                    review=json.loads(row[0]);review['ontology_overrides']=self.ontology_assignments(scope)
                    self.conn.execute("UPDATE analysis_sessions SET review=? WHERE run_id=?",(_j(review),run['session_id']))

    def last_verification(self) -> dict | None:
        with self.lock:
            row = self.conn.execute("SELECT data FROM verifications ORDER BY id DESC LIMIT 1").fetchone()
        return json.loads(row[0]) if row else None

    # ---------------------------------------------------------- запись результатов анализа
    def replace_analysis(self, docs: list[dict], claims: list[dict], indicators: list[dict], conflicts: list[dict],
                         notes: list[dict], run: dict, *, carry_decisions: bool = True) -> int:
        with self.lock, self.conn:
            c = self.conn
            self._bind_legacy_decisions()
            if carry_decisions:
                self._reapply_decisions(docs, claims, conflicts)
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
            run_id = c.execute("INSERT INTO runs (ts, data) VALUES (?, ?)", (_now(), _j(run))).lastrowid
            snapshot = {"documents": docs, "claims": claims, "indicators": indicators, "notes": notes}
            c.execute("INSERT INTO analysis_sessions VALUES (?, ?, ?)", (run_id, _j(snapshot), "{}"))
            self._save_session_review()
            return run_id

    def _save_session_review(self, verification=None):
        run = self.last_run()
        if not run:
            return
        run_id = run["session_id"]
        previous = self.conn.execute("SELECT review FROM analysis_sessions WHERE run_id=?", (run_id,)).fetchone()
        if not previous:
            return
        previous = json.loads(previous[0])
        history = previous.get("rechecks", [])
        if not history and previous.get("verification"):
            history = [_recheck_summary(previous["verification"])]
        if verification:
            history.append(_recheck_summary(verification) | {"ts": _now()})
        conflicts = self.all("conflicts")
        fingerprints = {c["fingerprint"] for c in conflicts}
        doc_hashes = {d["doc_id"]: d["sha256"] for d in self.all("documents")}
        decisions = [d for d in self.decisions() if d["fingerprint"] in fingerprints
                     and d.get("session_id") == run_id]
        edits = [e for e in self.edits() if e.get("source_sha256") == doc_hashes.get(e["doc_id"])
                 and e.get("session_id") == run_id]
        from .ontology import scope_key
        review = {"conflicts": conflicts, "decisions": decisions, "edits": edits, "verification": verification, "rechecks": history,
                  "document_reviews": self.document_reviews(run_id),
                  "ontology_overrides": self.ontology_assignments(scope_key(run))}
        self.conn.execute("UPDATE analysis_sessions SET review=? WHERE run_id=?", (_j(review), run_id))

    def sessions(self):
        with self.lock:
            rows = self.conn.execute(
                "SELECT runs.id, runs.ts, runs.data, review FROM runs JOIN analysis_sessions ON runs.id=run_id ORDER BY runs.id DESC"
            ).fetchall()
        fields = ("corpus", "corpus_name", "analysis_date", "backend", "model", "n_docs", "n_conflicts",
                  "code_version", "parent_session_id")
        return [{"session_id": ident, "ts": ts, **{key: run.get(key) for key in fields},
                 "recheck": _recheck_summary(review["verification"]) if review.get("verification") else None,
                 "rechecks": review.get("rechecks") or ([_recheck_summary(review["verification"])] if review.get("verification") else [])}
                for ident, ts, run, review in
                ((ident, ts, json.loads(data), json.loads(review))
                 for ident, ts, data, review in rows)]

    def session(self, ident):
        with self.lock:
            row = self.conn.execute(
                "SELECT ts, data, snapshot, review FROM runs JOIN analysis_sessions ON runs.id=run_id WHERE run_id=?",
                (ident,),
            ).fetchone()
        if not row:
            return None
        return {**json.loads(row[2]), **json.loads(row[3]),
                "run": {**json.loads(row[1]), "session_id": ident, "ts": row[0]}}

    def _bind_legacy_decisions(self) -> None:
        rows = self.conn.execute(
            "SELECT id, conflict_id, fingerprint, action FROM decisions WHERE active=1 AND binding IS NULL ORDER BY id"
        ).fetchall()
        if not rows:
            return
        docs = {d["doc_id"]: d["sha256"] for d in self.all("documents")}
        claims = {c["claim_id"]: c for c in self.all("claims")}
        latest = {(cid, fp): (dec_id, action) for dec_id, cid, fp, action in rows}
        for conflict in self.all("conflicts"):
            decision = conflict.get("decision")
            match = latest.get((conflict["conflict_id"], conflict["fingerprint"]))
            if decision and match and decision["action"] == match[1]:
                binding = _bind(conflict, decision, docs, claims)
                self.conn.execute("UPDATE decisions SET binding=? WHERE id=?", (_j(binding), match[0]))

    def _reapply_decisions(self, docs, claims, conflicts) -> None:
        hashes = {d["doc_id"]: d["sha256"] for d in docs}
        by_id = {c["claim_id"]: c for c in claims}
        rows = self.conn.execute(
            "SELECT id, fingerprint, binding FROM decisions WHERE active=1 AND binding IS NOT NULL ORDER BY id"
        )
        last = {}
        for dec_id, fp, data in rows:
            binding = json.loads(data)
            last[fp, _j(binding["context"])] = (dec_id, binding)
        for conflict in conflicts:
            context = _context(conflict, hashes, by_id)
            match = last.get((conflict["fingerprint"], _j(context)))
            if not match:
                continue
            dec_id, binding = match
            decision = dict(binding["decision"])
            span = decision.get("span")
            if decision["action"] in ("accept", "choose", "edit"):
                if not span or binding["target_index"] is None:
                    continue
                side = ("claim_a", "claim_b")[binding["target_index"]]
                decision["span"] = {**span, "claim_id": conflict[side]}
                if decision.get("value"):
                    choice = ("claim_a", "claim_b")[binding["value_index"]] if binding["value_index"] is not None else None
                    decision["value"] = conflict[choice] if choice else None
            conflict["decision"] = decision
            conflict["status"] = STATUS_BY_ACTION.get(decision["action"], conflict["status"])
            self.conn.execute("UPDATE decisions SET conflict_id=? WHERE id=?", (conflict["conflict_id"], dec_id))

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
            r = self.conn.execute("SELECT id, ts, data FROM runs ORDER BY id DESC LIMIT 1").fetchone()
        return {**json.loads(r[2]), "session_id": r[0], "ts": r[1]} if r else None

    # ---------------------------------------------------------- решения
    def add_decision(self, conflict: dict, action: str, value: str | None, comment: str, user: str,
                     target_doc: str | None, old_value: str | None, new_value: str | None,
                     span: dict | None = None) -> dict:
        with self.lock, self.conn:
            safe = privacy.public({"value":value, "comment":comment, "user":user, "old_value":old_value,
                                   "new_value":new_value, "target_doc":target_doc, "span":span})
            value,comment,user,old_value,new_value,target_doc,span = (safe[k] for k in
                ("value","comment","user","old_value","new_value","target_doc","span"))
            ts = _now()
            decision = {"action": action, "value": value, "comment": comment, "new_value": new_value,
                        "target_doc": target_doc, "ts": ts, "span": span}
            session_id = (self.last_run() or {}).get("session_id")
            pair = (conflict["claim_a"], conflict["claim_b"])
            claims = {cid: self.get("claims", "claim_id", cid) for cid in pair if cid}
            docs = {}
            for claim in claims.values():
                doc = self.get("documents", "doc_id", claim["doc_id"])
                if doc:
                    docs[doc["doc_id"]] = doc["sha256"]
            binding = _bind(conflict, decision, docs, claims)
            cur = self.conn.execute(
                "INSERT INTO decisions (ts, conflict_id, fingerprint, action, value, comment, user, target_doc, old_value, new_value, binding, session_id)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (ts, conflict["conflict_id"], conflict["fingerprint"], action, value, comment, user, target_doc,
                 old_value, new_value, _j(binding), session_id))
            conflict["status"] = STATUS_BY_ACTION.get(action, conflict["status"])
            conflict["decision"] = decision
            self.conn.executemany("DELETE FROM document_reviews WHERE run_id=? AND doc_id=? AND status='reviewed'",
                                  [(session_id, conflict[key]) for key in ("doc_a", "doc_b")])
            self.conn.execute("UPDATE conflicts SET status=?, data=? WHERE conflict_id=?",
                              (conflict["status"], _j(conflict), conflict["conflict_id"]))
            self._save_session_review()
            return {"id": cur.lastrowid, **conflict["decision"]}

    def decisions(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT id, ts, conflict_id, fingerprint, action, value, comment, user, target_doc,"
                                     " old_value, new_value, active, session_id FROM decisions ORDER BY id").fetchall()
        keys = ["id", "ts", "conflict_id", "fingerprint", "action", "value", "comment", "user", "target_doc",
                "old_value", "new_value", "active", "session_id"]
        return [dict(zip(keys, r)) for r in rows]

    def reset_decisions(self) -> None:
        with self.lock:
            self.conn.execute("UPDATE decisions SET active=0")
            run = self.last_run() or {}
            self.conn.execute("DELETE FROM document_reviews WHERE run_id=?", (run.get("session_id"),))
            for r in self.conn.execute("SELECT conflict_id, data FROM conflicts").fetchall():
                d = json.loads(r[1])
                d["status"] = "info" if d.get("is_info") else "open"
                d.pop("decision", None)
                self.conn.execute("UPDATE conflicts SET status=?, data=? WHERE conflict_id=?", (d["status"], _j(d), r[0]))
            self._save_session_review()
            self.conn.commit()

    def add_edit(self, doc_id: str, data: dict) -> None:
        with self.lock:
            self.conn.execute("INSERT INTO edits (ts, doc_id, data) VALUES (?,?,?)",
                              (_now(), doc_id, _j(privacy.public(data) |
                               ({"local_txt": data["local_txt"]} if data.get("local_txt") else {}) |
                               {"session_id": (self.last_run() or {}).get("session_id")})))
            self._save_session_review()
            self.conn.commit()

    def edits(self) -> list[dict]:
        with self.lock:
            rows = self.conn.execute("SELECT ts, doc_id, data FROM edits ORDER BY id").fetchall()
        return [{"ts": r[0], "doc_id": r[1], **json.loads(r[2])} for r in rows]


STATUS_BY_ACTION = {"accept": "accepted", "choose": "accepted", "edit": "edited", "reject": "rejected",
                    "expert": "expert", "reopen": "open"}


def _recheck_summary(data):
    return {key: data.get(key) for key in ("backend", "requested_backend", "complete", "remaining")}


def _context(conflict, docs, claims):
    pair_ids = [conflict[side] for side in ("claim_a", "claim_b")]
    pair = [claims.get(cid) for cid in pair_ids]
    sources = [
        [claim["doc_id"], docs.get(claim["doc_id"]), claim["quote"], claim["value_raw"],
         claim["quote_start"], claim["value_start"]] if claim else None
        for claim in pair
    ]
    roles = [pair_ids.index(cid) if cid and cid in pair_ids else None
             for cid in (conflict.get("winner_claim"), conflict.get("target_claim"))]
    return {"hmac": privacy.local_digest([sources, roles, conflict.get("rule_applied"), conflict.get("proposed_value"),
            conflict.get("expert_required"), conflict.get("needs_confirmation")])}


def _bind(conflict, decision, docs, claims):
    pair = (conflict["claim_a"], conflict["claim_b"])
    target = (decision.get("span") or {}).get("claim_id")
    value = decision.get("value")
    return {"context": _context(conflict, docs, claims), "decision": decision,
            "target_index": pair.index(target) if target and target in pair else None,
            "value_index": pair.index(value) if value and value in pair else None}


def _j(x) -> str:
    return json.dumps(x, ensure_ascii=False, default=str)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")
