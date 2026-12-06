"""Экспорт: JSON (таблицы documents / indicators / claims / conflicts + журнал), HTML- и DOCX-отчёт."""
from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime
from urllib.parse import urlsplit
from . import privacy

from .detect import TYPE_LABEL
from .evidence import describe
from .ingest import DOC_TYPE_LABEL
from .rules import RULE_LABEL, SEV_LABEL

DISCLAIMER = ("Отчёт сформирован прототипом «Сборщик правок» для поддержки работы специалистов. "
              "Не является официальным экспертным заключением; решение по каждой правке принимает человек.")

STATUS_LABEL = {"open": "открыта", "accepted": "принята", "edited": "изменена", "rejected": "отклонена",
                "expert": "передана эксперту", "info": "информационная"}

CLAIM_FIELDS = ["claim_id", "doc_id", "location", "indicator_id", "entity", "attribute", "value_raw", "value_display",
                "context", "quote_start", "quote_end", "value_start", "value_end", "catalog_key", "ontology_system", "ontology_object", "enum_value", "scope_known", "modification", "unit_label", "dim", "bound", "modality", "condition", "quote", "source", "confidence", "in_force"]


def findings(state):
    cm={c['claim_id']:c for c in state['claims']}
    dm={d['doc_id']:d for d in state['documents']}
    result=[]
    def source(claim):
        if not claim:return None
        doc = dm.get(claim['doc_id'], {})
        return {'doc_id':claim['doc_id'], 'file':doc.get('filename',claim['doc_id']),
                'section':claim.get('clause') or claim.get('location'), 'location':claim.get('location'),
                'quote':claim['quote'], 'source_url':_source_url(doc, claim.get('location') or '')}
    for c in state['conflicts']:
        a,b=cm.get(c.get('claim_a')),cm.get(c.get('claim_b'))
        sa,sb=source(a),source(b)
        support=[source(cm[cid]) for cid in c.get('supporting_claims',[]) if cid in cm and cid not in (c.get('claim_a'),c.get('claim_b'))]
        support.extend(c.get('knowledge_sources', []))
        result.append({'id':c['conflict_id'], 'doc_a':sa['file'] if sa else None,
            'section_a':sa['section'] if sa else None, 'doc_b':sb['file'] if sb else None,
            'section_b':sb['section'] if sb else None, 'quote_a':sa['quote'] if sa else None,
            'quote_b':sb['quote'] if sb else None, 'object':(a or b or {}).get('entity',''),
            'type':c['type'], 'rule_applied':c['rule_applied'], 'basis':c['explanation'],
            'unification':c.get('proposal') or 'Требуется решение эксперта: недостаточно данных',
            'expert_required':c.get('expert_required',False), 'source_a':sa, 'source_b':sb,
            'source':c.get('source'), 'semantic_rule_id':c.get('semantic_rule_id'),
            'needs_confirmation':c.get('needs_confirmation',False),
            'supporting_sources':support})
    return result


def export_json(state: dict) -> dict:
    state = _with_passports(state)
    state = privacy.public(state)
    docs = [{k: d.get(k) for k in ("doc_id", "title", "filename", "doc_type", "doc_type_label", "version_date",
                                    "text", "effective_date", "priority_level", "doc_code", "revision", "status", "in_force", "force_note",
                                    "source_url", "retrieved", "created_for_testing", "sha256")} for d in state["documents"]]
    claims = [{k: c.get(k) for k in CLAIM_FIELDS} | {"value": c.get("value_num"), "unit": c.get("unit_label"), "position_basis":"local_original"}
              for c in state["claims"]]
    conflicts = [{k: c.get(k) for k in ("conflict_id", "indicator_id", "claim_a", "claim_b", "type", "type_label",
                                         "severity", "rule_applied", "rule_label", "explanation", "proposal",
                                         "proposed_value", "confidence", "status", "expert_required", "ocr_suspect", "winner_claim",
                                         "target_claim", "source", "needs_confirmation", "llm_reason", "llm_quotes",
                                         "decision", "passport", "semantic_rule_id", "confirmation_reason", "knowledge_sources")} for c in state["conflicts"]]
    return {"generated_at": datetime.now().isoformat(timespec="seconds"), "disclaimer": DISCLAIMER,
            "findings": findings(state), "privacy": (state.get("run") or {}).get("privacy"),
            "run": state.get("run"), "documents": docs, "indicators": state["indicators"], "claims": claims,
            "conflicts": conflicts, "compatible": state.get("notes", []), "decisions": state.get("decisions", []),
            "edits": state.get("edits", []), "metrics": state.get("metrics"), "dashboard": state.get("dashboard"),
            "document_reviews": state.get("document_reviews", {}), "rechecks": state.get("rechecks", []),
            "recheck_report": state.get("recheck_report"), "ontology": state.get("ontology")}


RECHECK_GROUPS = (("fixed", "Устранено"), ("remaining", "Осталось"), ("new", "Появилось"), ("unchecked", "Не проверено"))


def _side_text(side):
    if not side:
        return ""
    where = " · ".join(x for x in (side.get("doc"), side.get("clause")) if x)
    return f"{where}: «{side.get('quote') or side.get('value') or ''}»"


def recheck_report_lines(report):
    """Раздел «Что изменилось после правок»: [(заголовок группы, [строки])] для HTML и DOCX."""
    if not report or not report.get("available"):
        return []
    groups = []
    for key, label in RECHECK_GROUPS:
        items = report.get(key) or []
        if not items and key == "unchecked":
            continue
        lines = []
        for it in items:
            before, after = it.get("before"), it.get("after")
            head = it.get("title") or it.get("id")
            if before and after and key == "fixed":
                head += f": {before.get('value')} → {after.get('value')}"
            parts = [f"{it.get('id')} · {head}"]
            if before:
                parts.append("До: " + _side_text(before))
            if after:
                parts.append(("Сейчас: " if key != "fixed" else "После: ") + _side_text(after))
            if it.get("reference"):
                parts.append("Эталон: " + _side_text(it["reference"]))
            if it.get("question"):
                parts.append("Нужно решить: " + it["question"])
            if it.get("reason"):
                parts.append(it["reason"])
            lines.append(parts)
        groups.append((f"{label}: {len(items)}", lines))
    return groups


def _with_passports(state):
    claims = {c["claim_id"]: c for c in state["claims"]}
    docs = {d["doc_id"]: d for d in state["documents"]}
    return {**state, **{key: [{**row, "passport": describe(row, claims, docs)} for row in state.get(key, [])]
                       for key in ("conflicts", "notes")}}


def _passport_lines(passport):
    for source in passport["sources"]:
        status = "цитата сверена с источником" if source["quote_check"] == "verified" else "позицию цитаты нужно сверить"
        yield f"{source['filename'] or source['doc_id']} · {source['location'] or 'пункт не определён'} · {status}"
    for quantity in passport["quantities"]:
        yield f"{quantity['original']} → {quantity['normalized']}"
    yield {"comparable": "Единицы сопоставимы", "needs_expert": "Приведение единиц требует проверки",
           "not_applicable": "Сопоставление единиц не требуется"}[passport["units"]]
    yield {"assessed": "Условия применения учтены", "different": "Области применения различаются",
           "needs_expert": "Применимость требует уточнения",
           "not_applicable": "Для оценки применимости нужна пара утверждений"}[passport["applicability"]]
    if passport["rule"]:
        yield "Правило — " + passport["rule"]
    if passport["question"]:
        yield passport["question"]


def _passport_html(passport):
    return "<details><summary>Паспорт проверки</summary><ul>" + "".join(
        f"<li>{_e(line)}</li>" for line in _passport_lines(passport)) + "</ul></details>"


def _recheck_mode(verification):
    mode = {"rules": "Без ИИ — правила", "openai_compat": "С ИИ — Qwen"}.get(verification.get("backend"), verification.get("backend"))
    if verification.get("requested_backend") == "openai_compat" and verification.get("backend") == "rules":
        mode = f"{mode} (был выбран Qwen)"
    return mode


def _e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def _source_url(doc, location=""):
    value = doc.get("source_url") or ""
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    page = re.search(r"стр\.\s*(\d+)", location)
    return parsed._replace(fragment=f"page={page[1]}").geturl() if page and parsed.path.lower().endswith(".pdf") else value


def _mark(quote: str, value: str) -> str:
    q = _e(quote)
    v = _e(value)
    return q.replace(v, f"<mark>{v}</mark>", 1) if v and v in q else q


def export_html(state: dict) -> str:
    state = privacy.public(_with_passports(state))
    cm = {c["claim_id"]: c for c in state["claims"]}
    dm = {d["doc_id"]: d for d in state["documents"]}
    im = {i["indicator_id"]: i for i in state["indicators"]}
    dash = state.get("dashboard") or {}
    met = state.get("metrics") or {}
    types = Counter(c["type"] for c in state["conflicts"])
    out = [f"""<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>Сборщик правок — отчёт</title>
<style>body{{font:14px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif;max-width:1100px;margin:24px auto;color:#191919;padding:0 16px}}
h1{{font-size:24px}}h2{{font-size:18px;margin-top:32px;border-bottom:1px solid #e7e7e7}}table{{border-collapse:collapse;width:100%;margin:8px 0}}
td,th{{border:1px solid #e7e7e7;padding:4px 8px;text-align:left;vertical-align:top;font-size:13px}}th{{background:#f9f9f9}}
mark{{background:#fde68a}}.sev-critical{{color:#b91c1c;font-weight:600}}.sev-high{{color:#c2410c;font-weight:600}}
.q{{background:#f9f9f9;border-left:3px solid #c2c2c2;padding:4px 8px;margin:4px 0}}.small{{color:#666;font-size:12px}}
.card{{border:1px solid #e7e7e7;border-radius:8px;padding:12px;margin:12px 0}}</style></head><body>
<h1>Сборщик правок — отчёт по смысловым коллизиям</h1>
<p class="small">{_e(DISCLAIMER)}<br>Сформирован: {datetime.now():%Y-%m-%d %H:%M}. Бэкенд извлечения: {_e((state.get('run') or {}).get('backend'))}.
Дата анализа (для действующих редакций): {_e((state.get('run') or {}).get('analysis_date'))}.
Версия: {_e((state.get('run') or {}).get('code_version') or '—')}.</p>
<h2>Итог</h2><table><tr><th>Документов</th><th>Показателей</th><th>Коллизий</th><th>Критичных</th><th>Карточек обработано</th><th>Ревью и проверка устранения</th></tr>
<tr><td>{len(state['documents'])}</td><td>{len(state['indicators'])}</td><td>{dash.get('conflicts_total', 0)}</td>
<td>{dash.get('critical', 0)}</td><td>{dash.get('closed', 0)}</td><td><b>{'ревью завершено' if dash.get('review_complete') else 'ревью не завершено'}</b>; {_e(dash.get('resolution_label', 'Устранение не проверено'))}</td></tr></table>
<h2>Используемые документы и источники</h2><table><tr><th>ID</th><th>Документ</th><th>Тип / уровень</th><th>Редакция</th><th>Статус</th><th>Источник</th></tr>"""]
    for d in state["documents"]:
        url = _source_url(d)
        src = f'<a href="{_e(url)}" rel="noopener noreferrer">Открыть источник</a>' if url else "—"
        if d.get("retrieved"):
            src += f" (получено {_e(d['retrieved'])})"
        if d.get("created_for_testing"):
            src += " · created_for_testing: true"
        out.append(f"<tr><td>{_e(d['doc_id'])}</td><td>{_e(d['title'])}<div class='small'>{_e(d['filename'])}</div></td>"
                   f"<td>{_e(DOC_TYPE_LABEL.get(d['doc_type'], d['doc_type']))} / {d['priority_level']}</td>"
                   f"<td>{_e(d.get('doc_code'))} ред. {_e(d.get('revision'))} от {_e(d.get('version_date'))}</td>"
                   f"<td>{'действует' if d.get('in_force') else 'не действует: ' + _e(d.get('force_note'))}</td><td>{src}</td></tr>")
    out.append("</table><h2>Типы противоречий</h2><table><tr><th>Тип</th><th>Количество</th></tr>")
    for t, n in types.most_common():
        out.append(f"<tr><td>{_e(TYPE_LABEL.get(t, t))}</td><td>{n}</td></tr>")
    out.append("</table>")
    pending = (state.get("run") or {}).get("workflow", {}).get("manual_review", [])
    if pending:
        out.append("<h2>Требуется ручная проверка</h2><ul>")
        for item in pending:
            out.append(f"<li>{_e(item.get('filename'))}: {_e(item.get('reason'))}</li>")
        out.append("</ul>")
    if met.get("applicable") and met.get("dataset_id", "").startswith("rrj95"):
        out.append(f"<h2>Качество: {_e(met['dataset_title'])}</h2><p>{_e(met['description'])}</p>"
                   f"<p>Режим: {_e(met.get('backend'))}. Дата: {_e(met.get('analysis_date'))}. "
                   f"Ложных находок на контрольных парах: {met['fp']}; пропусков: {met['fn']}. "
                   f"Выборка частичная; вне разметки: {len(met['unlabelled_findings'])} находок.</p>")
    elif met.get("applicable"):
        out.append(f"<h2>Метрики качества (размеченный синтетический корпус)</h2><p>Precision {met['precision']:.2f}, "
                   f"Recall {met['recall']:.2f}, F1 {met['f1']:.2f}; верное правило выбора: {met['rule_accuracy']:.0%}; "
                   f"совместимые случаи не помечены как коллизии: {met['compatible_ok']} из {met['compatible_total']}.</p>")
    out.append("<h2>Коллизии</h2>")
    for c in state["conflicts"]:
        a, b = cm.get(c["claim_a"]), cm.get(c["claim_b"])
        ind = im.get(c["indicator_id"], {})
        out.append(f"<div class='card'><b>{_e(c['conflict_id'])}</b> · {_e(ind.get('name'))} ({_e(c['indicator_id'])}) · "
                   f"{_e(c['type_label'])} · <span class='sev-{c['severity']}'>{_e(SEV_LABEL[c['severity']])}</span> · "
                   f"уверенность {c['confidence']:.2f} · статус: {_e(STATUS_LABEL.get(c['status'], c['status']))}"
                   + (" · вероятно OCR/опечатка — сверить с оригиналом" if c.get("ocr_suspect") else "")
                   + (f" · <b>{_e(c.get('confirmation_reason') or 'LLM-пара: подтвердить экспертом')}</b>" if c.get("needs_confirmation") else ""))
        for side in (a, b):
            if not side:
                continue
            d = dm.get(side["doc_id"], {})
            url = _source_url(d, side["location"])
            out.append(f"<div class='q'><b>{_e(side['doc_id'])}</b> «{_e(d.get('title', ''))[:90]}», {_e(side['location'])} "
                       f"(уровень {d.get('priority_level')}):<br>«{_mark(side['quote'], side['value_raw'])}»"
                       + (f"<div class='small'>Условие: {_e(side['condition'])}</div>" if side.get("condition") else "")
                       + (f'<br><a href="{_e(url)}" rel="noopener noreferrer">Источник цитаты</a>' if url else "")
                       + "</div>")
        out.append(f"<div><b>Правило:</b> {_e(c['rule_label'])} — {_e(c['explanation'])}</div>"
                   f"<div><b>Предложение:</b> {_e(c['proposal'])}</div>")
        out.append(_passport_html(c["passport"]))
        if c.get("decision"):
            dd = c["decision"]
            out.append(f"<div class='small'>Решение: {_e(dd.get('action'))} {_e(dd.get('new_value') or '')} {_e(dd.get('comment') or '')}</div>")
        out.append("</div>")
    comp = [n for n in state.get("notes", []) if n.get("kind") in ("compatible", "consistent")]
    if comp:
        out.append("<h2>Почему это не конфликт</h2><table><tr><th>Показатель</th><th>Источники</th><th>Основание</th></tr>")
        for n in comp:
            locs = "".join(f"<p>{_e(s['filename'] or s['doc_id'])} · {_e(s['location'])}<br>«{_e(s['quote'])}»</p>"
                           for s in n["passport"]["sources"])
            out.append(f"<tr><td>{_e(im.get(n['indicator_id'], {}).get('name'))}</td><td>{locs}</td>"
                       f"<td>{_e(n['note'])}{_passport_html(n['passport'])}</td></tr>")
        out.append("</table>")
    decs = state.get("decisions", [])
    if decs:
        out.append("<h2>Журнал решений</h2><table><tr><th>Время</th><th>Коллизия</th><th>Действие</th><th>Значение</th><th>Комментарий</th></tr>")
        for d in decs:
            out.append(f"<tr><td>{_e(d['ts'])}</td><td>{_e(d['conflict_id'])}</td><td>{_e(d['action'])}</td>"
                       f"<td>{_e(d.get('new_value') or d.get('value') or '')}</td><td>{_e(d.get('comment') or '')}</td></tr>")
        out.append("</table>")
    out.append("<h2>Правила выбора варианта</h2><ol>" + "".join(f"<li><b>{_e(v)}</b> ({_e(k)})</li>" for k, v in RULE_LABEL.items()) + "</ol>")
    verification = dash.get("verification")
    if verification:
        out.append(f"<h2>Повторная сверка</h2><p>{_e(dash.get('resolution_label'))} · {_e(_recheck_mode(verification))}</p>")
        for finding in verification.get("conflicts", []):
            out.append(f"<p>{_e(finding.get('explanation'))}</p>")
    report = state.get("recheck_report")
    if report and report.get("available"):
        out.append(f"<h2>Что изменилось после правок</h2><p><b>{_e(report.get('mode_label'))}</b>"
                   f" · {_e(report.get('checked_at') or '')}</p>")
        for title, lines in recheck_report_lines(report):
            out.append(f"<h3>{_e(title)}</h3><ul>")
            for parts in lines:
                out.append("<li><b>" + _e(parts[0]) + "</b>" + "".join(f"<br>{_e(p)}" for p in parts[1:]) + "</li>")
            out.append("</ul>")
    if state.get("edits"):
        out.append("<h2>Сохранённые копии</h2><ul>")
        for edit in state["edits"]:
            links = " · ".join(f'<a href="/api/output/{_e(name)}">{_e(kind)}</a>'
                               for kind, name in edit.get("files", {}).items())
            out.append(f"<li>{_e(edit.get('doc_id'))} · {_e(edit.get('ts'))} · {links}</li>")
            for item in edit.get("manual_review", []):
                out.append(f"<li>{_e(item.get('filename'))} · {_e(item.get('location'))} · «{_e(item.get('quote'))}» · "
                           f"{_e(item.get('reason'))} Предложение — «{_e(item.get('replacement'))}».</li>")
        out.append("</ul>")
    out.append("<h2>Правила и документы-основания</h2>")
    for finding in findings(state):
        out.append(f"<p><b>{_e(finding['id'])}: {_e(finding['rule_applied'])}</b> — {_e(finding['basis'])}</p>")
        for source in finding['supporting_sources']:
            out.append(f"<blockquote>{_e(source['file'])}, {_e(source['section'])}: «{_e(source['quote'])}» "
                       f"{_e(source.get('source_url') or '')} {_e(source.get('limitation') or '')}</blockquote>")
    out.append("</body></html>")
    return "\n".join(out)


def export_docx(state: dict, path) -> None:
    state = privacy.public(_with_passports(state))
    import docx
    from docx.shared import Pt, RGBColor

    cm = {c["claim_id"]: c for c in state["claims"]}
    dm = {d["doc_id"]: d for d in state["documents"]}
    im = {i["indicator_id"]: i for i in state["indicators"]}
    dash = state.get("dashboard") or {}
    met = state.get("metrics") or {}
    d = docx.Document()
    st = d.styles["Normal"]
    st.font.name = "Calibri"
    st.font.size = Pt(10)
    d.add_heading("Сборщик правок — отчёт по смысловым коллизиям", 0)
    p = d.add_paragraph(DISCLAIMER)
    p.runs[0].italic = True
    run = state.get("run") or {}
    d.add_paragraph(f"Дата анализа: {run.get('analysis_date')}. Бэкенд извлечения: {run.get('backend')}. "
                    f"Документов: {len(state['documents'])}, показателей: {len(state['indicators'])}, "
                    f"коллизий: {dash.get('conflicts_total', 0)} (критичных {dash.get('critical', 0)}), "
                    f"карточек обработано: {dash.get('closed', 0)}. Ревью завершено: {'да' if dash.get('review_complete') else 'нет'}. {dash.get('resolution_label', 'Устранение не проверено')}.")
    if met.get("applicable") and met.get("dataset_id", "").startswith("rrj95"):
        d.add_paragraph(f"Качество: {met['dataset_title']}. {met['description']} "
                        f"Режим: {met.get('backend')}; дата: {met.get('analysis_date')}; "
                        f"ложных находок на контрольных парах: {met['fp']}; пропусков: {met['fn']}.")
    elif met.get("applicable"):
        d.add_paragraph(f"Метрики на размеченном корпусе: precision {met['precision']:.2f}, recall {met['recall']:.2f}, "
                        f"F1 {met['f1']:.2f}; верное правило: {met['rule_accuracy']:.0%}; совместимые случаи: "
                        f"{met['compatible_ok']} из {met['compatible_total']}.")
    d.add_heading("Документы и источники", 1)
    t = d.add_table(rows=1, cols=5)
    t.style = "Light Grid Accent 1"
    for i, h in enumerate(["ID", "Документ", "Тип / уровень", "Редакция / статус", "Источник"]):
        t.rows[0].cells[i].text = h
    for x in state["documents"]:
        r = t.add_row().cells
        r[0].text = x["doc_id"]
        r[1].text = x["title"]
        r[2].text = f"{DOC_TYPE_LABEL.get(x['doc_type'], x['doc_type'])} / {x['priority_level']}"
        r[3].text = f"{x.get('doc_code')} ред. {x.get('revision')} от {x.get('version_date')}; " + \
                    ("действует" if x.get("in_force") else f"не действует ({x.get('force_note')})")
        r[4].text = (x.get("source_url") or "—") + (f", получено {x['retrieved']}" if x.get("retrieved") else "")
    d.add_heading("Коллизии", 1)
    for c in state["conflicts"]:
        ind = im.get(c["indicator_id"], {})
        h = d.add_paragraph()
        rr = h.add_run(f"{c['conflict_id']} · {ind.get('name')} · {c['type_label']} · {SEV_LABEL[c['severity']]} · "
                       f"уверенность {c['confidence']:.2f} · {STATUS_LABEL.get(c['status'], c['status'])}")
        rr.bold = True
        if c["severity"] in ("critical", "high"):
            rr.font.color.rgb = RGBColor(0xB9, 0x1C, 0x1C)
        for side in (cm.get(c["claim_a"]), cm.get(c["claim_b"])):
            if not side:
                continue
            dd = dm.get(side["doc_id"], {})
            q = d.add_paragraph(style="Intense Quote")
            q.add_run(f"{side['doc_id']} ({dd.get('title', '')[:70]}), {side['location']}: ").bold = True
            quote = side["quote"]
            v = side.get("value_raw") or ""
            k = quote.find(v) if v else -1
            if k >= 0:
                q.add_run("«" + quote[:k])
                hv = q.add_run(v)
                hv.bold = True
                hv.font.highlight_color = 7  # жёлтый
                q.add_run(quote[k + len(v):] + "»")
            else:
                q.add_run(f"«{quote}»")
            if side.get("condition"):
                q.add_run(f"  [условие: {side['condition']}]").italic = True
        if c.get("needs_confirmation"):
            d.add_paragraph(c.get('confirmation_reason') or "Источник: вспомогательная проверка пары LLM — подтвердить экспертом.").runs[0].bold = True
        d.add_paragraph(f"Правило: {c['rule_label']} — {c['explanation']}")
        d.add_paragraph(f"Предложение: {c['proposal']}")
        d.add_paragraph("Паспорт проверки").runs[0].bold = True
        for line in _passport_lines(c["passport"]):
            d.add_paragraph(line, style="List Bullet")
    if state.get("notes"):
        d.add_heading("Почему это не конфликт", 1)
        for note in state["notes"]:
            for s in note["passport"]["sources"]:
                d.add_paragraph(f"{s['filename'] or s['doc_id']} · {s['location']} · «{s['quote']}»")
            d.add_paragraph(note["note"])
            for line in _passport_lines(note["passport"]):
                d.add_paragraph(line, style="List Bullet")
    if dash.get("verification"):
        d.add_heading("Повторная сверка", 1)
        d.add_paragraph(f"{dash.get('resolution_label')} · {_recheck_mode(dash['verification'])}")
    report = state.get("recheck_report")
    if report and report.get("available"):
        d.add_heading("Что изменилось после правок", 1)
        d.add_paragraph(f"{report.get('mode_label')} · {report.get('checked_at') or ''}")
        for title, lines in recheck_report_lines(report):
            d.add_heading(title, 2)
            for parts in lines:
                d.add_paragraph(parts[0], style="List Bullet")
                for p in parts[1:]:
                    d.add_paragraph(p)
    decs = state.get("decisions", [])
    if decs:
        d.add_heading("Журнал решений", 1)
        for x in decs:
            d.add_paragraph(f"{x['ts']} · {x['conflict_id']} · {x['action']} · {x.get('new_value') or x.get('value') or ''} "
                            f"{x.get('comment') or ''}", style="List Bullet")
    d.add_heading("Правила и документы-основания", 1)
    for finding in findings(state):
        d.add_paragraph(f"{finding['id']}: {finding['rule_applied']} — {finding['basis']}")
        for source in finding['supporting_sources']:
            d.add_paragraph(f"{source['file']}, {source['section']}: «{source['quote']}» "
                            f"{source.get('source_url') or ''} {source.get('limitation') or ''}")
    d.save(str(path))
