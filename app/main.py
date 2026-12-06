"""HTTP API и раздача одностраничного интерфейса «Сборщик правок»."""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from hashlib import file_digest
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from . import ontology

from . import llm, privacy
from .edits import PUBLIC_COPY_VERSION, apply_edits, edit_span, write_outputs
from .evidence import describe
from .export import export_docx, export_html, export_json
from .metrics import evaluate
from .rrj_metrics import evaluate_rrj
from .pipeline import SUPPORTED, list_corpus, run_pipeline
from .rules import SEV_ORDER
from .store import Store
from .table_review import TABLE_EDIT_ERROR, has_unverified_table_value, overlaps_table, schedule_tables
from .verification import verify, signature
from .recheck_report import build_report

ROOT = Path(__file__).resolve().parent.parent
WORK = Path(os.environ.get("SBORSHCHIK_WORKSPACE", ROOT / "workspace"))
OUTPUT = WORK / "output"
UPLOADS = WORK / "uploads"
GT_PATH = ROOT / "data" / "ground_truth.json"
CORPORA = {"synthetic": ROOT / "data" / "synthetic", "open": ROOT / "data" / "open",
           "English-demo": ROOT / "data" / "english" / "demo", "EASA-ATR72": ROOT / "data" / "english" / "easa",
           "Ontology-demo": ROOT / "data" / "ontology-demo"}
UPLOAD_METADATA = ".corpus.json"
UPLOAD_TIMEZONE = timezone(timedelta(hours=3), "MSK")
CORPUS_NAME_LIMIT = 120

app = FastAPI(title="Сборщик правок", version="0.1.0")
store = Store(WORK / "sborshchik.db")
app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")


def _code_version():
    try:
        result = subprocess.run(["git", "describe", "--always", "--dirty"], cwd=ROOT, capture_output=True,
                                text=True, timeout=2, check=True)
        return result.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return app.version


@app.get("/", response_class=HTMLResponse)
def index():
    return FileResponse(ROOT / "static" / "index.html")


# ------------------------------------------------------------------ состояние / запуск

def _default_upload_name(created: datetime) -> str:
    return created.astimezone(UPLOAD_TIMEZONE).strftime("Загрузка от %d.%m, %H:%M")


def _uploaded_name(folder: Path) -> str:
    try:
        metadata = json.loads((folder / UPLOAD_METADATA).read_text("utf-8"))
        if isinstance(metadata, dict) and isinstance(metadata.get("name"), str) and metadata["name"].strip():
            return metadata["name"]
    except (OSError, ValueError):
        pass
    try:
        return _default_upload_name(datetime.fromtimestamp(folder.stat().st_mtime, timezone.utc))
    except OSError:
        return folder.name


def _corpus_folders() -> dict:
    out = {}
    for k, p in CORPORA.items():
        if p.exists():
            out[k] = {"path": str(p), "files": [f.name for f in list_corpus(p)]}
    if "open" in out:
        files = [name for name in out["open"]["files"] if re.match(r"^OPEN-00[1-6]_rrj95_", name)]
        if len(files) == 6:
            out["RRJ-95"] = {"path": out["open"]["path"], "files": files}
    privacy_demo = ROOT / "fixtures" / "security"
    if privacy_demo.is_dir():
        out["privacy-demo"] = {"path": str(privacy_demo), "files": [p.name for p in list_corpus(privacy_demo)],
                               "name": "Демо обезличивания"}
    blind = ROOT / "data" / "blind"   # слепые контрольные наборы (рядом answer_key.json — эталон для scripts/eval.py)
    if blind.exists():
        for sub in sorted(blind.iterdir()):
            if sub.is_dir() and list_corpus(sub):
                out[f"blind/{sub.name}"] = {"path": str(sub), "files": [f.name for f in list_corpus(sub)]}
    if UPLOADS.exists():
        for sub in sorted(UPLOADS.iterdir(), reverse=True):
            if sub.name.startswith(".pending-") or not sub.is_dir():
                continue
            files = [f.name for f in list_corpus(sub)]
            if files:
                out[f"uploads/{sub.name}"] = {"path": str(sub), "files": files, "name": _uploaded_name(sub)}
    return out


def _named_run(run: dict, folders: dict) -> dict:
    corpus = run.get("corpus")
    return {**run, "corpus_name": run.get("corpus_name") or folders.get(corpus, {}).get("name") or corpus}


@app.get("/api/status")
def status():
    folders = _corpus_folders()
    run = store.last_run()
    return {"backends": llm.available_backends(), "default_backend": llm.resolve_backend(None),
            "anthropic_model": llm.ANTHROPIC_MODEL, "configured_model": os.environ.get("LLM_MODEL"),
            "corpora": folders, "last_run": _named_run(run, folders) if run else None,
            "today": date.today().isoformat()}


@app.post("/api/upload")
async def upload(files: list[UploadFile] = File(...), name: str = Form("")):
    name = " ".join(name.split())
    if len(name) > CORPUS_NAME_LIMIT:
        raise HTTPException(400, f"Название комплекта должно содержать не более {CORPUS_NAME_LIMIT} символов")
    now = datetime.now(UPLOAD_TIMEZONE)
    try:
        name = privacy.public(name) if name else _default_upload_name(now)
    except privacy.PrivacyError as exc:
        raise HTTPException(400, str(exc)) from exc
    UPLOADS.mkdir(parents=True, exist_ok=True)
    prefix = now.strftime("%Y%m%d-%H%M%S-%f-")
    with TemporaryDirectory(prefix=".pending-", dir=UPLOADS) as staging:
        folder = Path(staging)
        saved = []
        for f in files:
            filename = Path(f.filename or "file.txt").name
            if Path(filename).suffix.lower() not in SUPPORTED:
                continue
            (folder / filename).write_bytes(await f.read())
            saved.append(filename)
        if not saved:
            raise HTTPException(400, "Нет файлов поддерживаемых форматов (TXT, DOCX, PDF, XLSX)")
        (folder / UPLOAD_METADATA).write_text(json.dumps({"name": name}, ensure_ascii=False), "utf-8")
        upload_id = prefix + folder.name.removeprefix(".pending-")
        destination = UPLOADS / upload_id
        for attempt in range(4):
            try:
                folder.rename(destination)
                break
            except PermissionError as exc:
                if getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 3:
                    raise HTTPException(503, "Не удалось сохранить комплект. Повторите загрузку.") from exc
                await asyncio.sleep(0.05 * (attempt + 1))
    return {"corpus": f"uploads/{upload_id}", "corpus_name": name, "files": saved}


@app.post("/api/analyze")
def analyze(payload: dict = Body(default={})):
    corpus = payload.get("corpus", "synthetic")
    folders = _corpus_folders()
    if corpus in folders:
        folder = Path(folders[corpus]["path"])
    elif payload.get("path"):
        folder = Path(payload["path"]).expanduser()
    else:
        raise HTTPException(404, f"Корпус {corpus} не найден")
    paths = list_corpus(folder)
    if corpus == "RRJ-95" and corpus in folders:
        selection = set(folders[corpus]["files"])
        paths = [path for path in paths if path.name in selection]
    if not paths:
        raise HTTPException(400, "В папке нет документов поддерживаемых форматов")
    manifest = []
    for path in paths:
        try:
            with path.open("rb") as stream:
                checksum = file_digest(stream, "sha256").hexdigest()
        except OSError:
            checksum = None
        manifest.append({"filename": path.name, "file_sha256": checksum})
    try:
        res = run_pipeline(paths, backend=payload.get("backend") or llm.resolve_backend(None),
                           analysis_date=payload.get("analysis_date") or None, log=lambda *_: None, reference=payload.get("reference"),
                           confirmed_references=store.reference_bank())
        res["run"].update(corpus=corpus, corpus_name=privacy.public(folders.get(corpus, {}).get("name") or corpus))
    except (llm.LLMError, ValueError, privacy.PrivacyError) as e:
        raise HTTPException(400, str(e)) from e
    res["run"]["code_version"] = _code_version()
    res["run"]["input_files"] = privacy.public(manifest)
    res["run"]["session_id"] = store.replace_analysis(
        res["documents"], res["claims"], res["indicators"], res["conflicts"], res["notes"], res["run"]
    )
    return {"run": res["run"], "dashboard": dashboard()}


# ------------------------------------------------------------------ чтение

def _claims() -> dict:
    return {c["claim_id"]: c for c in store.all("claims")}


def _docs() -> dict:
    return {d["doc_id"]: d for d in store.all("documents")}


def _register_source_metadata(docs):
    try:
        privacy.register_stored_metadata(docs)
    except privacy.PrivacyError as exc:
        raise HTTPException(409, str(exc)) from exc


@app.get("/api/documents")
def documents():
    out = []
    conflicts = store.all("conflicts")
    docs = _docs()
    session_id = (store.last_run() or {}).get("session_id")
    edits = defaultdict(list)
    for edit in store.edits():
        if edit.get("session_id") == session_id and edit.get("privacy_version") == PUBLIC_COPY_VERSION:
            edits[edit["doc_id"]].append(_download_info(edit, docs))
    for d in docs.values():
        x = {k: v for k, v in d.items() if k not in ("text", "_file_metadata", "path")}
        x["n_conflicts"] = sum(1 for c in conflicts if d["doc_id"] in (c["doc_a"], c["doc_b"]) and not c.get("is_info"))
        copies = [e for e in edits[d["doc_id"]] if e.get("source_sha256") == d["sha256"]]
        x["copy"] = privacy.public(copies[-1]) if copies else None
        spans = [span for c in conflicts if c["status"] in ("accepted", "edited")
                 and (span := (c.get("decision") or {}).get("span")) and span["doc_id"] == d["doc_id"]]
        tables = schedule_tables(d["text"])
        x["can_apply"] = bool(spans) and not any(
            overlaps_table(tables, span["start"], span["end"]) for span in spans
        )
        if x["can_apply"] and copies:
            _, proposed = apply_edits(d["text"], spans)
            saved = copies[-1].get("applied", [])
            keys = ("start", "end", "new", "skipped")
            x["can_apply"] = ({tuple(s.get(k) for k in keys) for s in proposed}
                              != {tuple(s.get(k) for k in keys) for s in saved})
        out.append(x)
    return out


@app.get("/api/documents/{doc_id}")
def document(doc_id: str):
    d = store.get("documents", "doc_id", doc_id)
    if not d:
        raise HTTPException(404, "Документ не найден")
    claims = store.all("claims", "WHERE doc_id=?", (doc_id,))
    conflicts = store.all("conflicts")
    status_by_claim: dict[str, list] = defaultdict(list)
    for c in conflicts:
        for k in ("claim_a", "claim_b"):
            if c.get(k):
                status_by_claim[c[k]].append({"conflict_id": c["conflict_id"], "severity": c["severity"],
                                              "status": c["status"], "type": c["type"]})
    marks = []
    for c in claims:
        cs = status_by_claim.get(c["claim_id"], [])
        open_cs = [x for x in cs if x["status"] in ("open", "expert")]
        marks.append({"claim_id": c["claim_id"], "indicator_id": c["indicator_id"], "start": c["value_start"],
                      "end": c["value_end"], "quote_start": c["quote_start"], "quote_end": c["quote_end"],
                      "kind": c["kind"], "conflicts": cs,
                      "state": "conflict" if open_cs else ("resolved" if cs else "ok"),
                      "severity": max((x["severity"] for x in cs), key=lambda s: SEV_ORDER[s], default=None)})
    available = [c for c in claims if _eligible_reference(c, d)]
    return {k: v for k, v in d.items() if k not in ("_file_metadata", "path")} | {
        "marks": marks, "reference_candidates": [
            {k: c[k] for k in ("claim_id", "quote", "location", "modification", "condition")} for c in available]}


class OntologyAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid")
    session_id: int
    direction: str = Field(min_length=1, max_length=120)
    subsystem: str = Field(default="", max_length=120)
    object_label: str = Field(min_length=1, max_length=300)
    label: str = Field(min_length=1, max_length=300)
    aliases: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("direction", "subsystem", "object_label", "label")
    @classmethod
    def tidy(cls, value):
        return " ".join(value.split())

    @field_validator("aliases")
    @classmethod
    def tidy_aliases(cls, value):
        out=[]
        for item in value:
            item=" ".join(item.split())
            if not item or len(item)>200:
                raise ValueError("Синоним должен содержать от 1 до 200 символов")
            if item not in out:out.append(item)
        return out

    @model_validator(mode="after")
    def validate_path(self):
        if not self.direction or not self.object_label or not self.label:
            raise ValueError("Укажите направление, объект и характеристику")
        path=[x.casefold() for x in (self.direction,self.subsystem,self.object_label) if x]
        if len(path)!=len(set(path)):
            raise ValueError("Уровни иерархии должны различаться")
        return self


def _ontology_graph(snapshot=None):
    if snapshot is None:
        run=store.last_run() or {}
        docs=store.all("documents")
        _register_source_metadata(docs)
        return ontology.build(indicators(),store.all("claims"),docs,store.all("conflicts"),
            store.ontology_assignments(ontology.scope_key(run)),run.get("session_id"))
    return ontology.build(snapshot["indicators"],snapshot["claims"],snapshot["documents"],snapshot["conflicts"],
                          snapshot.get("ontology_overrides",{}),snapshot["run"]["session_id"])


def _light_ontology(graph):
    return {**graph,"nodes":{key:{k:v for k,v in n.items() if k!="sources"} | {"source_count":len(n.get("sources",[]))}
                            for key,n in graph["nodes"].items()}}


@app.get("/api/ontology")
def ontology_tree(session_id: int | None = None):
    with store.lock:
        snapshot=store.session(session_id) if session_id is not None else None
        if session_id is not None and snapshot is None:
            raise HTTPException(404,"Сессия не найдена")
        return privacy.public(_light_ontology(_ontology_graph(snapshot)))


@app.get("/api/ontology/concepts/{concept_id}")
def ontology_concept(concept_id: str):
    with store.lock:
        graph=_ontology_graph();node=graph["nodes"].get(concept_id)
        if not node or node["kind"]!="indicator":raise HTTPException(404,"Показатель онтологии не найден")
        return privacy.public({**node,"session_id":graph["session_id"],
                               "variant_labels":[graph["nodes"][v]["label"] for v in node["variants"]]})


@app.put("/api/ontology/concepts/{concept_id}")
def assign_ontology(concept_id: str, payload: OntologyAssignment):
    with store.lock:
        _check_session(payload.model_dump())
        graph=_ontology_graph()
        node=graph["nodes"].get(concept_id)
        if not node or node["kind"]!="indicator":raise HTTPException(404,"Показатель онтологии не найден")
        data=privacy.public(payload.model_dump(exclude={"session_id"}))
        data["updated_at"]=datetime.now(timezone.utc).isoformat(timespec="seconds")
        store.set_ontology_assignment(ontology.scope_key(store.last_run()),concept_id,data)
        return {"saved":True,"concept_id":concept_id,"session_id":payload.session_id}


@app.delete("/api/ontology/concepts/{concept_id}")
def reset_ontology(concept_id: str, session_id: int):
    with store.lock:
        _check_session({"session_id":session_id})
        graph=_ontology_graph()
        node=graph["nodes"].get(concept_id)
        if not node or node["kind"]!="indicator":raise HTTPException(404,"Показатель онтологии не найден")
        store.set_ontology_assignment(ontology.scope_key(store.last_run()),concept_id,None)
        return {"saved":True,"concept_id":concept_id}


@app.get("/api/indicators")
def indicators(group: str | None = None, only_conflicts: bool = False):
    inds = store.all("indicators", "ORDER BY rank")
    conflicts = store.all("conflicts")
    by_ind = defaultdict(list)
    for c in conflicts:
        by_ind[c["indicator_id"]].append(c)
    out = []
    for i in inds:
        if group and i["group"] != group:
            continue
        cs = [c for c in by_ind.get(i["indicator_id"], []) if not c.get("is_info")]
        if only_conflicts and not cs:
            continue
        i["n_open"] = sum(1 for c in cs if c["status"] in ("open", "expert"))
        i["n_closed"] = sum(1 for c in cs if c["status"] in ("accepted", "edited", "rejected"))
        i["n_critical"] = sum(1 for c in cs if c["severity"] == "critical")
        out.append(i)
    return out


@app.get("/api/indicators/{ind_id}")
def indicator(ind_id: str):
    ind = store.get("indicators", "indicator_id", ind_id)
    if not ind:
        raise HTTPException(404, "Показатель не найден")
    cm = _claims()
    dm = _docs()
    mentions = []
    for cid in ind["claims"]:
        c = cm[cid]
        d = dm[c["doc_id"]]
        mentions.append({**c, "doc_title": d["title"], "doc_type_label": d["doc_type_label"],
                         "priority_level": d["priority_level"], "version_date": d["version_date"],
                         "doc_in_force": d["in_force"]})
    mentions.sort(key=lambda m: (m["priority_level"], not m["doc_in_force"], m["doc_id"]))
    conflicts = store.all("conflicts", "WHERE indicator_id=?", (ind_id,))
    conflicts.sort(key=lambda c: (-SEV_ORDER[c["severity"]], c["conflict_id"]))
    notes = [{**n, "passport": describe(n, cm, dm)}
             for n in store.all("notes", "WHERE indicator_id=?", (ind_id,))]
    return {"indicator": ind, "mentions": mentions, "conflicts": [_enrich(c, cm, dm) for c in conflicts],
            "consistent": [n for n in notes if n.get("kind") == "consistent"],
            "compatible": [n for n in notes if n.get("kind") == "compatible"]}


def _enrich(c: dict, cm: dict, dm: dict) -> dict:
    out = dict(c)
    if has_unverified_table_value(c, cm, dm):
        out["edit_block_reason"] = TABLE_EDIT_ERROR
    out["passport"] = describe(c, cm, dm)
    for k in ("claim_a", "claim_b"):
        x = cm.get(c.get(k) or "")
        if x:
            d = dm[x["doc_id"]]
            out[k + "_obj"] = {**x, "doc_title": d["title"], "priority_level": d["priority_level"],
                               "doc_type_label": d["doc_type_label"], "version_date": d["version_date"],
                               "doc_in_force": d["in_force"], "filename": d["filename"]}
    out['supporting_sources'] = []
    for cid in c.get('supporting_claims', []):
        if cid in cm:
            claim = cm[cid]
            out['supporting_sources'].append({**claim, 'filename':dm[claim['doc_id']]['filename']})
    out['knowledge_sources'] = c.get('knowledge_sources', [])
    return out


@app.get("/api/conflicts")
def conflicts(type: str | None = None, severity: str | None = None, status: str | None = None, doc: str | None = None,
              source: str | None = None):
    cm, dm = _claims(), _docs()
    inds = {i["indicator_id"]: i for i in store.all("indicators")}
    out = []
    for c in store.all("conflicts"):
        if type and c["type"] != type:
            continue
        if severity and c["severity"] != severity:
            continue
        if status and c["status"] != status:
            continue
        if doc and doc not in (c["doc_a"], c["doc_b"]):
            continue
        if source and c.get("source", "rules") != source:
            continue
        e = _enrich(c, cm, dm)
        e["indicator_name"] = inds.get(c["indicator_id"], {}).get("name")
        e["indicator_rank"] = inds.get(c["indicator_id"], {}).get("rank")
        out.append(e)
    out.sort(key=lambda c: (-SEV_ORDER[c["severity"]], c["indicator_rank"] or 999, c["conflict_id"]))
    return out


# ------------------------------------------------------------------ решения и правки

def _value_text(w: dict, l: dict) -> str:
    from .english import numeric_replacement, enum_replacement
    rendered = numeric_replacement(w, l) or enum_replacement(w, l)
    if rendered is not None:
        return rendered
    if w["kind"] != "numeric":
        return w["value_raw"]
    q = w["quote"]
    num_unit = q[w["num_start"] - w["quote_start"]:w["num_end"] - w["quote_start"]]
    src = num_unit if w.get("bound") == l.get("bound") else w["value_raw"]
    return src if src.endswith("мес.") else re.sub(r"[.\s]+$", "", src)


@app.post("/api/conflicts/{cid}/decision")
def decide(cid: str, payload: dict = Body(...)):
    with store.lock:
        _check_session(payload)
        return _decide(cid, payload)


def _check_session(payload):
    session_id = payload.get("session_id")
    if session_id is not None and session_id != (store.last_run() or {}).get("session_id"):
        raise HTTPException(409, "Активная сессия изменилась")


def _decide(cid, payload):
    c = store.get("conflicts", "conflict_id", cid)
    if not c:
        raise HTTPException(404, "Коллизия не найдена")
    action = payload.get("action")
    if action not in ("accept", "choose", "edit", "reject", "expert", "reopen"):
        raise HTTPException(400, "Неизвестное действие")
    if payload.get("review_doc_id") and payload["review_doc_id"] not in (c["doc_a"], c["doc_b"]):
        raise HTTPException(400, "Карточка не относится к текущему файлу")
    _register_source_metadata(store.all("documents"))
    cm = _claims()
    if action in ("accept", "choose", "edit") and has_unverified_table_value(c, cm, _docs()):
        raise HTTPException(409, TABLE_EDIT_ERROR)
    target = winner = None
    new_value = None
    if action == "accept":
        if not c.get("target_claim") or not c.get("proposed_value"):
            raise HTTPException(400, "Нет автоматического предложения (требуется решение эксперта): выберите значение или измените вручную")
        target, winner = cm[c["target_claim"]], cm.get(c.get("winner_claim") or "")
        new_value = c["proposed_value"]
        if target["kind"] == "modality" and winner:
            new_value = winner["quote"]
    elif action == "choose":
        chosen = payload.get("claim_id")
        if chosen not in (c["claim_a"], c["claim_b"]):
            raise HTTPException(400, "Выберите одно из двух утверждений коллизии")
        winner = cm[chosen]
        other = c["claim_b"] if chosen == c["claim_a"] else c["claim_a"]
        target = cm.get(other)
        if target is None or target.get("source") in ("registry", "reference-bank"):
            raise HTTPException(400, "Это утверждение нельзя править (запись реестра)")
        from .english import language, enum_replacement
        if winner["kind"] in ("modality", "term", "enum") and language(winner["quote"]) != language(target["quote"]):
            if winner["kind"] != "enum" or enum_replacement(winner,target) is None:
                raise HTTPException(400, "Для разных языков укажите правку на языке документа через «Изменить»")
        new_value = winner["quote"] if target["kind"] == "modality" else _value_text(winner, target)
    elif action == "edit":
        new_value = (payload.get("value") or "").strip()
        if not new_value:
            raise HTTPException(400, "Укажите новое значение")
        target_id = payload.get("claim_id") or c.get("target_claim") or c["claim_b"]
        if target_id not in (c["claim_a"], c["claim_b"]):
            raise HTTPException(400, "Выберите утверждение из этой карточки")
        target = cm.get(target_id)
        if target is None or target.get("source") in ("registry", "reference-bank"):
            raise HTTPException(400, "Это утверждение нельзя править")
    span = None
    if target is not None and new_value is not None:
        if target["source"] == "reference-bank":
            raise HTTPException(400, "Пункт базы эталонов доступен только для чтения")
        if payload.get("review_doc_id") and payload["review_doc_id"] != target["doc_id"]:
            raise HTTPException(400, "Выберите правку к текущему файлу")
        if action == "edit" and payload.get("whole_quote") is True:
            s, e, nv = target["quote_start"], target["quote_end"], new_value
            doc = store.get("documents", "doc_id", target["doc_id"])
            if not doc or not 0 <= s < e or doc["text"][s:e] != target["quote"]:
                raise HTTPException(409, "Не удалось сверить позицию цитаты в документе")
        else:
            s, e, nv = edit_span(c, target, winner, new_value, action)
        document = store.get("documents", "doc_id", target["doc_id"])
        if document and overlaps_table(schedule_tables(document["text"]), s, e):
            raise HTTPException(409, TABLE_EDIT_ERROR)
        span = {"start": s, "end": e, "new": nv, "doc_id": target["doc_id"], "claim_id": target["claim_id"],
                "location": target["location"]}
    dec = store.add_decision(c, action, payload.get("claim_id"), payload.get("comment", ""), payload.get("user", "эксперт"),
                             target["doc_id"] if target else None, target["value_raw"] if target else None, new_value, span)
    c = store.get("conflicts", "conflict_id", cid)
    # та же правка закрывает родственные коллизии (тот же исправляемый фрагмент, то же новое значение)
    siblings = []
    if span and action == "accept" and not payload.get("review_doc_id"):
        for o in store.all("conflicts"):
            if o["conflict_id"] == cid or o["status"] != "open":
                continue
            if (o.get("target_claim") != target["claim_id"] or o.get("expert_required")
                    or o.get("needs_confirmation") or not o.get("proposed_value")):
                continue
            sibling_winner = cm.get(o.get("winner_claim") or "")
            if edit_span(o, target, sibling_winner, o["proposed_value"], action) != (s, e, nv):
                continue
            store.add_decision(o, action, None, f"та же правка, что в {cid}", "авто",
                               target["doc_id"], target["value_raw"], new_value, span)
            siblings.append(o["conflict_id"])
    return {"decision": dec, "conflict": c, "siblings": siblings, "dashboard": dashboard()}


@app.post("/api/accept-all")
def accept_all(payload: dict = Body(default={})):
    with store.lock:
        _check_session(payload)
        return _accept_all(payload)


def _accept_all(payload):
    """Принять по умолчанию все автоматические предложения: значение заменяется на значение из документа
    более высокого приоритета (иерархия / новая редакция). Коллизии, где нужен эксперт, не трогаются."""
    accepted, skipped = [], []
    doc_id = payload.get("doc_id")
    selected = payload.get("conflict_ids")
    if selected is not None and (not isinstance(selected, list) or not all(isinstance(x, str) for x in selected)):
        raise HTTPException(400, "Укажите список карточек")
    dm = _docs()
    if doc_id and doc_id not in dm:
        raise HTTPException(404, "Документ не найден")
    cm = _claims()
    for c in store.all("conflicts"):
        if selected is not None and c["conflict_id"] not in selected:
            continue
        if doc_id and cm.get(c.get("target_claim"), {}).get("doc_id") != doc_id:
            continue
        cur = store.get("conflicts", "conflict_id", c["conflict_id"])
        if cur["status"] != "open" or cur.get("is_info"):
            continue
        if cur.get("expert_required") or cur.get("needs_confirmation") or not cur.get("target_claim") \
                or not cur.get("proposed_value") or has_unverified_table_value(cur, cm, dm):
            skipped.append(cur["conflict_id"])
            continue
        _decide(cur["conflict_id"], {"action": "accept", "user": payload.get("user", "эксперт"),
                                    "review_doc_id": doc_id,
                                    "comment": "принято пакетно: значение документа более высокого приоритета"})
        accepted.append(cur["conflict_id"])
    return {"accepted": accepted, "skipped_expert": skipped, "dashboard": dashboard()}


@app.get("/api/file-review")
def file_review():
    run = store.last_run() or {}
    rows = store.document_reviews(run.get("session_id"))
    cards = [c for c in store.all("conflicts") if not c.get("is_info")]
    queue = []
    for d in _docs().values():
        if d.get("reference_only"):
            continue
        mine = [c for c in cards if d["doc_id"] in (c["doc_a"], c["doc_b"])]
        pending = sum(c["status"] in ("open", "expert") for c in mine)
        status = rows.get(d["doc_id"], "pending")
        if status == "reviewed" and (pending or d.get("needs_manual_review")):
            status = "pending"
        queue.append({"doc_id": d["doc_id"], "filename": d["filename"], "open": pending, "status": status,
                      "warning": d.get("warning") if d.get("needs_manual_review") else None})
    for item in run.get("workflow", {}).get("manual_review", []):
        if item.get("unreadable"):
            queue.append({"doc_id": item["doc_id"], "filename": item["filename"], "open": 0,
                          "status": rows.get(item["doc_id"], "pending"), "warning": item["reason"], "unreadable": True})
    return {"session_id": run.get("session_id"), "documents": queue}


@app.post("/api/file-review/{doc_id}")
def set_file_review(doc_id: str, payload: dict = Body(...)):
    with store.lock:
        queue = file_review()
        if payload.get("session_id") != queue["session_id"]:
            raise HTTPException(409, "Активная сессия изменилась")
        item = next((d for d in queue["documents"] if d["doc_id"] == doc_id), None)
        if not item:
            raise HTTPException(404, "Документ не найден в очереди ревью")
        status = payload.get("status")
        if status not in ("reviewed", "deferred", "pending"):
            raise HTTPException(400, "Неизвестный статус ревью")
        if status == "reviewed" and (item["open"] or item.get("warning")):
            raise HTTPException(409, "У документа есть открытые вопросы. Его можно отложить.")
        store.set_document_review(queue["session_id"], doc_id, status)
        return file_review()


def _eligible_reference(claim, doc):
    start, end = claim.get("quote_start", -1), claim.get("quote_end", -1)
    return (claim.get("kind") == "numeric" and claim.get("scope_known") and claim.get("key_entity")
            and claim.get("attr_known") and doc["in_force"] and not doc.get("reference_only") and claim.get("clause")
            and 0 <= start < end and doc["text"][start:end] == claim["quote"])


@app.get("/api/reference-bank")
def list_reference_bank():
    return privacy.public([{k: e[k] for k in ("id", "confirmed_at", "session_id")} |
                           {"filename": e["document"]["filename"], "claim": {k: e["claim"].get(k)
                            for k in ("quote", "location", "modification", "condition")}} for e in store.reference_bank()])


@app.post("/api/reference-bank")
def confirm_reference(payload: dict = Body(...)):
    with store.lock:
        run = store.last_run() or {}
        if payload.get("session_id") != run.get("session_id"):
            raise HTTPException(409, "Активная сессия изменилась")
        if payload.get("confirmed") is not True:
            raise HTTPException(400, "Подтвердите выбранный пункт и его область применения")
        claim = _claims().get(payload.get("claim_id"))
        doc = _docs().get(claim["doc_id"]) if claim else None
        if not doc or not _eligible_reference(claim, doc):
            raise HTTPException(400, "Выберите точную цитату числового требования с известной применимостью")
        if not any(d["doc_id"] == doc["doc_id"] and d["status"] == "reviewed" for d in file_review()["documents"]):
            raise HTTPException(409, "Сначала завершите ревью файла")
        _register_source_metadata([doc])
        if privacy.guard().redact(claim["quote"]) != claim["quote"]:
            raise HTTPException(409, "Для базы эталонов выберите пункт без персональных данных")
        ident = privacy.local_digest([doc["doc_id"], doc["sha256"], claim["quote_start"], claim["value_start"]])
        store.add_reference(ident, {"id": ident, "session_id": run["session_id"], "claim": claim,
            "document": {k: v for k, v in doc.items() if k not in ("text", "path", "_file_metadata")},
            "confirmed_at": datetime.now().isoformat(timespec="seconds")})
        return {"id": ident}


@app.post("/api/apply")
def apply(payload: dict = Body(default={})):
    with store.lock:
        _check_session(payload)
        return _apply(payload)


def _apply(payload):
    only = payload.get("doc_id")
    dm = _docs()
    _register_source_metadata(dm.values())
    by_doc = defaultdict(list)
    for c in store.all("conflicts"):
        d = c.get("decision") or {}
        sp = d.get("span")
        if c["status"] in ("accepted", "edited") and sp:
            by_doc[sp["doc_id"]].append({**sp, "conflict_id": c["conflict_id"]})
    if only:
        by_doc = {only: by_doc.get(only, [])}
    for doc_id, eds in by_doc.items():
        if eds and any(overlaps_table(schedule_tables(dm[doc_id]["text"]), span["start"], span["end"]) for span in eds):
            raise HTTPException(409, TABLE_EDIT_ERROR)
    results = []
    for doc_id, eds in by_doc.items():
        if not eds:
            continue
        r = write_outputs(dm[doc_id], eds, OUTPUT)
        files = {k: Path(r[k]).name for k in ("txt", "diff", "docx", "pdf") if r.get(k)}
        store.add_edit(doc_id, {"local_txt": r["local_txt"], "privacy_version": PUBLIC_COPY_VERSION,
                                "source_sha256": dm[doc_id].get("sha256"), "files": files, "applied": r["applied"],
                                "filename": dm[doc_id]["filename"], "manual_review": r.get("manual_review", [])})
        results.append({"doc_id": doc_id, "files": files, "applied": r["applied"], "diff": r["diff_text"],
                        "manual_review": r.get("manual_review", [])})
    if not results:
        raise HTTPException(400, "Нет принятых решений с правками")
    return privacy.public({"results": results, "note": "Исходные файлы не изменены; публичные копии обезличены (папка output/)."})


@app.get("/api/output/{name}")
def output_file(name: str):
    # Older workspaces may contain downloadable copies written before redaction existed.
    edit = next((e for e in reversed(store.edits()) if e.get("privacy_version") == PUBLIC_COPY_VERSION
                 and name in e.get("files", {}).values()), None)
    if not edit:
        raise HTTPException(404, "Публичная копия не найдена. Сформируйте её заново.")
    if not _download_info(edit, _session_documents(edit.get("session_id")))["downloadable"]:
        raise HTTPException(409, TABLE_EDIT_ERROR)
    p = (OUTPUT / name).resolve()
    if OUTPUT.resolve() not in p.parents or not p.exists():
        raise HTTPException(404, "Файл не найден")
    return FileResponse(p, filename=p.name)


@app.get("/api/journal")
def journal():
    documents_by_session = {}
    edits = []
    for edit in store.edits():
        session_id = edit.get("session_id")
        if session_id not in documents_by_session:
            documents_by_session[session_id] = _session_documents(session_id)
        edits.append(_download_info(edit, documents_by_session[session_id]))
    return privacy.public({"decisions": store.decisions(), "edits": edits})


def _session_documents(session_id):
    session = store.session(session_id) if session_id is not None else None
    return {d["doc_id"]: d for d in session["documents"]} if session else {}


def _download_info(edit, documents):
    doc = documents.get(edit["doc_id"])
    tables = schedule_tables(doc["text"]) if doc and doc.get("sha256") == edit.get("source_sha256") else ()
    blocked = tables and any(not span.get("skipped") and overlaps_table(tables, span["start"], span["end"])
                             for span in edit.get("applied", []))
    return {**edit, "downloadable": not blocked and edit.get("privacy_version") == PUBLIC_COPY_VERSION,
            **({"download_block_reason": TABLE_EDIT_ERROR} if blocked else {})}


@app.post("/api/journal/reset")
def journal_reset():
    store.reset_decisions()
    return {"ok": True}


# ------------------------------------------------------------------ дашборд / метрики / экспорт

@app.post("/api/recheck")
def recheck(payload: dict = Body(default={})):
    try:
        _check_session(payload)
        session_id = (store.last_run() or {}).get("session_id")
        backend = payload.get("backend")
        if backend is not None and backend not in ("rules", "openai_compat"):
            raise ValueError("Выберите режим повторной сверки")
        result, candidate = verify(store, OUTPUT, backend, include_candidate=True)
        result = privacy.public(result) | {"verification_id": os.urandom(16).hex(),
                                           "checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with store.lock:
            if result["signature"] != signature(store, OUTPUT):
                raise ValueError("Документы или решения изменились. Повторите сверку.")
            store.save_verification(result, expected_session=session_id,
                                    candidate=candidate if result["remaining"] else None)
    except (ValueError, llm.LLMError, privacy.PrivacyError) as e:
        raise HTTPException(409, str(e)) from e
    return {"verification": result, "dashboard": dashboard()}


def _recheck_report():
    return build_report(store.all("conflicts"), store.all("claims"), store.all("documents"),
                        store.last_verification(), current_signature=signature(store, OUTPUT),
                        reference_doc=((store.last_run() or {}).get("reference") or {}).get("filename"))


@app.get("/api/recheck/report")
def recheck_report():
    """Экран «Что изменилось после правок»: устранено / осталось / появилось / не проверено."""
    with store.lock:
        return privacy.public(_recheck_report())


@app.post("/api/continue")
def continue_review(payload: dict = Body(...)):
    with store.lock:
        parent = store.last_run() or {}
        session_id = parent.get("session_id")
        if not session_id or payload.get("session_id") != session_id:
            raise HTTPException(409, "Активная сессия изменилась. Откройте её повторную сверку.")
        current = signature(store, OUTPUT)
        verification = store.last_verification() or {}
        candidate = store.continuation(session_id, current)
        if (not candidate or payload.get("signature") != current
                or payload.get("verification_id") != verification.get("verification_id")):
            raise HTTPException(409, "Повторно сверьте текущие копии: доступного прохода с коллизиями нет.")
        target = None
        if (conflict_id := payload.get("conflict_id")) is not None:
            target = next((c for c in candidate["conflicts"]
                           if c["conflict_id"] == conflict_id and not c.get("is_info")), None)
            if target is None:
                raise HTTPException(404, "Карточка не найдена в повторной сверке.")
        run = candidate["run"]
        parent = _named_run(parent, {} if parent.get("corpus_name") else _corpus_folders())
        run.update(corpus=parent.get("corpus"), corpus_name=parent.get("corpus_name"),
                   parent_session_id=session_id, code_version=_code_version())
        run["input_files"] = [{"filename": d["filename"], "text_sha256": d["sha256"]}
                              for d in candidate["documents"] if not d.get("reference_only")]
        run["session_id"] = store.replace_analysis(candidate["documents"], candidate["claims"], candidate["indicators"],
                                                   candidate["conflicts"], candidate["notes"], run, carry_decisions=False)
        response = {"run": run, "dashboard": dashboard()}
        if target is not None:
            response["conflict_id"] = target["conflict_id"]
            response["indicator_id"] = target["indicator_id"]
        return response


@app.get("/api/sessions")
def sessions():
    rows = store.sessions()
    folders = _corpus_folders() if any(not row.get("corpus_name") for row in rows) else {}
    return privacy.public([_named_run(row, folders) for row in rows])


def _session_state(session_id):
    snapshot = store.session(session_id)
    if not snapshot:
        raise HTTPException(404, "Сессия не найдена")
    if not snapshot["run"].get("corpus_name"):
        snapshot["run"] = _named_run(snapshot["run"], _corpus_folders())
    _register_source_metadata(snapshot["documents"])
    snapshot["ontology"] = _ontology_graph(snapshot)
    real = [card for card in snapshot["conflicts"] if not card.get("is_info")]
    closed = sum(card["status"] in ("accepted", "edited", "rejected") for card in real)
    verification = snapshot.get("verification")
    label = "Устранение не проверено"
    if verification:
        label = (f"Осталось находок: {verification['remaining']}" if verification["complete"]
                 else "Сверка неполная")
    snapshot["dashboard"] = {
        "conflicts_total": len(real), "critical": sum(c["severity"] == "critical" for c in real),
        "closed": closed, "review_complete": closed == len(real) and snapshot["run"]["workflow"]["complete"],
        "resolution_label": label, "verification": verification,
    }
    if snapshot['run'].get('corpus') == 'RRJ-95':
        snapshot['metrics'] = evaluate_rrj(snapshot['documents'],snapshot['claims'],snapshot['conflicts'],snapshot['run'])
    return snapshot


@app.get("/api/sessions/{session_id}")
def session_report(session_id: int):
    return export_json(_session_state(session_id))


@app.get("/api/sessions/{session_id}/html", response_class=HTMLResponse)
def session_html(session_id: int):
    return export_html(_session_state(session_id))


@app.get("/api/dashboard")
def dashboard():
    inds = store.all("indicators")
    cs = store.all("conflicts")
    docs = store.all("documents")
    real = [c for c in cs if not c.get("is_info")]
    st = Counter(c["status"] for c in real)
    approved = st["accepted"] + st["edited"]
    # Only edits matching the current decision and current source count as applied.
    applied = set()
    edited_documents = set()
    run = store.last_run() or {}
    docs_by_id = {d["doc_id"]: d for d in docs}
    claims = _claims()
    legacy_table_cards = any(has_unverified_table_value(card, claims, docs_by_id) for card in real)
    for edit in store.edits():
        if edit.get("session_id") != run.get("session_id") or edit.get("manual_review"):
            continue
        edited_doc = docs_by_id.get(edit["doc_id"])
        if not edited_doc or edit.get("source_sha256") != edited_doc.get("sha256"):
            continue
        tables = schedule_tables(edited_doc["text"])
        for span in edit.get("applied", []):
            if span.get("skipped") or (tables and overlaps_table(tables, span["start"], span["end"])):
                continue
            for c in real:
                current = (c.get("decision") or {}).get("span")
                if c["status"] in ("accepted", "edited") and current and all(
                    current.get(k) == span.get(k) for k in ("doc_id", "start", "end", "new")
                ):
                    applied.add(c["conflict_id"])
                    edited_documents.add(edit["doc_id"])
    fixed = len(applied)
    closed = approved + st["rejected"]
    groups = {}
    for i in inds:
        g = groups.setdefault(i["group"], {"group": i["group"], "indicators": 0, "with_conflicts": 0, "conflicts": 0,
                                           "critical": 0, "closed": 0, "open": 0})
        g["indicators"] += 1
        mine = [c for c in real if c["indicator_id"] == i["indicator_id"]]
        if mine:
            g["with_conflicts"] += 1
        g["conflicts"] += len(mine)
        g["critical"] += sum(1 for c in mine if c["severity"] == "critical")
        g["closed"] += sum(1 for c in mine if c["status"] in ("accepted", "edited", "rejected"))
        g["open"] += sum(1 for c in mine if c["status"] in ("open", "expert"))
    per_doc = []
    for d in docs:
        mine = [c for c in real if d["doc_id"] in (c["doc_a"], c["doc_b"])]
        per_doc.append({"doc_id": d["doc_id"], "title": d["title"], "priority_level": d["priority_level"],
                        "in_force": d["in_force"], "claims": d.get("n_claims", 0), "conflicts": len(mine),
                        "open": sum(1 for c in mine if c["status"] in ("open", "expert")),
                        "critical": sum(1 for c in mine if c["severity"] == "critical")})
    by_type = Counter(c["type"] for c in cs)
    by_sev = Counter(c["severity"] for c in real)
    total = len(real)
    workflow = run.get("workflow", {})
    needs_manual_review = bool(workflow.get("manual_review")) or any(not d["text"].strip() for d in docs)
    verification = store.last_verification()
    verified = bool(not legacy_table_cards and verification and verification.get("signature") == signature(store, OUTPUT))
    recheck_summary = (build_report(cs, claims.values(), docs, verification)["summary"] if verified else None)
    unchecked = recheck_summary["unchecked"] if recheck_summary else None
    recheck_complete = verified and verification["complete"] and not unchecked
    resolved = recheck_complete and verification.get("all_resolved", False)
    label = ("В сохранённом анализе есть карточки из неподтверждённой таблицы. Запустите анализ исходных файлов заново."
             if legacy_table_cards
             else "Коллизии не обнаружены при повторной сверке (в рамках поддерживаемых проверок)" if resolved
             else f"Повторная сверка: осталось {verification['remaining']} находок" if recheck_complete
             else "Сверка неполная: проверьте документы и ошибки извлечения" if verified
             else "Ожидает повторной сверки" if fixed else "Устранение не проверено")
    return privacy.public({
        "analysis_complete": workflow.get("complete", False) and not needs_manual_review and not legacy_table_cards,
        "workflow": workflow,
        "verification": verification if verified else None,
        "recheck_summary": recheck_summary,
        "indicators_total": len(inds), "indicators_with_conflicts": sum(g["with_conflicts"] for g in groups.values()),
        "conflicts_total": total, "critical": by_sev["critical"], "high": by_sev["high"],
        "fixed": fixed, "rejected": st["rejected"], "expert": st["expert"], "open": st["open"], "closed": closed,
        "info": len(cs) - total, "progress": round(closed / total, 3) if total else 1.0,
        "review_complete": bool(run) and not needs_manual_review and not legacy_table_cards and st["open"] + st["expert"] == 0,
        "approved": approved, "applied": fixed, "pending_application": approved - fixed,
        "verification_status": (
            ("verified" if recheck_complete else "incomplete") if verified
            else "pending_recheck" if fixed else "not_verified"
        ),
        "resolution_label": label,
        "all_resolved": bool(resolved),
        "groups": sorted(groups.values(), key=lambda g: (-g["conflicts"], g["group"])),
        "by_type": dict(by_type), "by_severity": dict(by_sev), "by_status": dict(st), "per_doc": per_doc,
        "compatible": len([n for n in store.all("notes") if n.get("kind") == "compatible"]),
        "edits": len(edited_documents), "run": run,
    })


@app.get("/api/benchmarks/rrj95")
def rrj_benchmark():
    path = ROOT / "docs" / "evidence" / "rrj95-comparison.json"
    if not path.exists():
        return {"runs": [], "note": "Сравнительный прогон ещё не выполнен"}
    return privacy.public(json.loads(path.read_text("utf-8")))


@app.get("/api/metrics")
def metrics():
    run = store.last_run() or {}
    if run.get("corpus") == "RRJ-95":
        return privacy.public(evaluate_rrj(store.all("documents"), list(_claims().values()), store.all("conflicts"), run))
    m = evaluate(GT_PATH, store.all("documents"), list(_claims().values()), store.all("conflicts"))
    if m and m.get("applicable"):
        m.update(dataset_title="Синтетический комплект", dataset_id="synthetic", backend=run.get("backend"),
                 analysis_date=run.get("analysis_date"), duration_s=run.get("duration_s"))
    return m or {"applicable": False, "reason": "Нет разметки"}


def _state() -> dict:
    docs = store.all("documents")
    _register_source_metadata(docs)
    return {"documents": docs, "claims": list(_claims().values()),
            "indicators": store.all("indicators", "ORDER BY rank"),
            "conflicts": sorted(store.all("conflicts"), key=lambda c: (-SEV_ORDER[c["severity"]], c["conflict_id"])),
            "notes": store.all("notes"), "decisions": store.decisions(), "edits": store.edits(),
            "run": store.last_run(), "dashboard": dashboard(), "metrics": metrics(),
            "document_reviews": {d["doc_id"]: d["status"] for d in file_review()["documents"]},
            "recheck_report": _recheck_report(), "ontology": _ontology_graph()}


@app.get("/api/export/json")
def export_json_ep():
    return JSONResponse(export_json(_state()), headers={"Content-Disposition": 'attachment; filename="sborshchik_report.json"'})


@app.get("/api/export/html")
def export_html_ep(download: bool = False):
    h = export_html(_state())
    headers = {"Content-Disposition": 'attachment; filename="sborshchik_report.html"'} if download else {}
    return HTMLResponse(h, headers=headers)


@app.get("/api/export/docx")
def export_docx_ep():
    OUTPUT.mkdir(parents=True, exist_ok=True)
    p = OUTPUT / "sborshchik_report.docx"
    export_docx(_state(), p)
    return FileResponse(p, filename=p.name)


@app.get("/api/export/journal.csv")
def export_journal_csv():
    import csv
    import io
    buf = io.StringIO()
    rows = privacy.public(store.decisions())
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()) if rows else ["id"])
    w.writeheader()
    for r in rows:
        w.writerow(r)
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="journal.csv"'})
