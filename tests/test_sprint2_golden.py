"""Golden checks for units, applicability, evidence and safe decision transfer."""
from pathlib import Path
from types import SimpleNamespace as NS
import pytest
from fastapi.testclient import TestClient
from app.pipeline import ROOT, run_pipeline, list_corpus
from app.export import export_json
from app.detect import compare_numeric
from app.extract import find_values, _interval
from app.rules import pair_rule
from app import privacy


def state(result):
    return {**result,'decisions':[],'edits':[]}


def test_every_golden_finding_has_explicit_rule_and_source_evidence():
    result=run_pipeline(list_corpus(ROOT/'data/synthetic'),analysis_date='2026-12-05')
    report=export_json(state(result))
    assert report['findings']
    for f in report['findings']:
        for key in ('doc_a','section_a','doc_b','section_b','quote_a','quote_b','object','type','rule_applied','basis','unification'):
            assert f.get(key), (f['id'],key)
        assert f['source_a']['doc_id'] != '' and f['source_b']['doc_id'] != ''
        for support in f['supporting_sources']:
            assert support['doc_id'] not in (f['source_a']['doc_id'],f['source_b']['doc_id'])
            assert support['section'] and support['quote']


@pytest.mark.parametrize('inch,mm',[(1,25.4),(2,50.8)])
def test_physical_inches_to_mm_are_exact(inch,mm):
    vals=[find_values(f'Диаметр вала: {inch} дюйм.')[0],find_values(f'Диаметр вала: {mm} мм.')[0]]
    a,b=[NS(lo=_interval(v)[0],hi=_interval(v)[1],bound=v['bound'],unit_key=v['unit'].key) for v in vals]
    assert compare_numeric(a,b)[0]=='equal'


def test_real_difference_after_normalization_is_a_conflict():
    vals=[find_values('Диаметр вала: 2 дюйма.')[0],find_values('Диаметр вала: 25,4 мм.')[0]]
    a,b=[NS(lo=_interval(v)[0],hi=_interval(v)[1],bound=v['bound'],unit_key=v['unit'].key) for v in vals]
    assert compare_numeric(a,b)[0]=='conflict'


def test_value_inside_tolerance_is_compatible():
    vals=[find_values('Диаметр вала: 10±1 мм.')[0],find_values('Диаметр вала: 10,5 мм.')[0]]
    a,b=[NS(lo=_interval(v)[0],hi=_interval(v)[1],bound=v['bound'],unit_key=v['unit'].key) for v in vals]
    assert compare_numeric(a,b)[0]=='compatible'


def test_support_document_is_separate_from_direct_pair(tmp_path):
    inputs=[('A',1,'12 кг'),('B',4,'12 кг'),('C',4,'15 кг')]
    for doc,priority,value in inputs:
        (tmp_path/f'{doc}.txt').write_text(f'doc_id: {doc}\npriority_level: {priority}\n\n1.1 Масса насоса НП-89 — {value}.')
    result=run_pipeline(list_corpus(tmp_path),analysis_date='2026-12-05')
    report=export_json(state(result))
    bc=next(f for f in report['findings'] if {f['source_a']['doc_id'],f['source_b']['doc_id']}=={'B','C'})
    assert bc['supporting_sources'] and bc['supporting_sources'][0]['doc_id']=='A'
    assert bc['supporting_sources'][0]['section']=='1.1'


def test_unknown_nominal_pipe_requires_manual_criterion(tmp_path):
    (tmp_path/'A.txt').write_text('doc_id: A\n\n1.1 Номинальный диаметр трубы — 1 дюйм.')
    (tmp_path/'B.txt').write_text('doc_id: B\n\n1.1 Номинальный диаметр трубы — 25,4 мм.')
    result=run_pipeline(list_corpus(tmp_path))
    assert not result['run']['workflow']['complete']
    assert any('номинал' in x['reason'].lower() for x in result['run']['workflow']['manual_review'])


def test_plain_reference_does_not_invent_source_priority():
    from app.rules import links_to
    a=NS(doc_id='A',doc_code='ТУ-10',basis='',text='См. ПИ-20 для справки.')
    b=NS(doc_id='B',doc_code='ПИ-20',basis='',text='')
    assert not links_to(a,b)


def test_frequency_in_golden_set_is_an_expert_hint_with_third_source():
    result=run_pipeline(list_corpus(ROOT/'data/synthetic'),analysis_date='2026-12-05')
    report=export_json(state(result))
    selected=[f for f in report['findings'] if 'Подсказка' in f['basis']]
    assert selected and all(f['rule_applied']=='expert_required' and f['supporting_sources'] for f in selected)


def test_majority_does_not_authorize_an_edit(tmp_path):
    for doc_id, value in zip("ABC", (12, 24, 24)):
        (tmp_path / f"{doc_id}.txt").write_text(
            f"doc_id: {doc_id}\npriority_level: 4\n\n1.1 Масса изделия X: {value} кг.\n", encoding="utf-8"
        )
    result = run_pipeline(list_corpus(tmp_path), backend="rules")
    assert len(result["conflicts"]) == 2
    assert all(c["expert_required"] and not c["proposed_value"] and not c["target_claim"]
               and "Подсказка" in c["explanation"] for c in result["conflicts"])


def test_lower_tier_reference_conflict_requires_expert(tmp_path):
    for doc_id, priority, value in (("REF", 4, 12), ("NORM", 1, 24)):
        (tmp_path / f"{doc_id}.txt").write_text(
            f"doc_id: {doc_id}\npriority_level: {priority}\n\n"
            f"3.2 Для насоса Н-1 модификации А в штатном режиме интервал контроля составляет {value} месяцев.\n",
            encoding="utf-8",
        )
    result = run_pipeline(list_corpus(tmp_path), backend="rules",
                          reference={"filename": "REF.txt", "clause": "3.2", "confirmed": True})
    finding, = export_json(state(result))["findings"]
    assert finding["rule_applied"] == "expert_required"
    assert "более высокого уровня" in finding["basis"]
    assert finding["unification"].endswith("?")


def test_expert_card_is_not_closed_by_sibling_auto_accept(tmp_path,monkeypatch):
    import app.main as main
    from app.store import Store
    db=Store(tmp_path/'cards.db')
    monkeypatch.setattr(main,'store',db)
    result=run_pipeline(list_corpus(ROOT/'data/synthetic'),analysis_date='2026-12-05')
    db.replace_analysis(result['documents'],result['claims'],result['indicators'],result['conflicts'],result['notes'],result['run'])
    original=next(c for c in db.all('conflicts') if c.get('target_claim') and c.get('proposed_value') and not c['is_info'])
    expert={**original,'conflict_id':'EXPERT-CARD','fingerprint':'expert-fingerprint','expert_required':True,
            'proposed_value':None,'target_claim':None,'rule_applied':'expert_required'}
    sibling = {**original, 'conflict_id': 'SIBLING-CARD', 'fingerprint': 'sibling-fingerprint'}
    import json
    with db.conn:
        for card in (expert, sibling):
            db.conn.execute('INSERT INTO conflicts VALUES (?,?,?,?,?,?,?)',
                (card['conflict_id'],card['indicator_id'],card['type'],card['severity'],'open',card['fingerprint'],json.dumps(card)))
    with TestClient(main.app) as client:
        route = f"/api/conflicts/{original['conflict_id']}/decision"
        edited = client.post(route, json={'action': 'edit', 'claim_id': original['target_claim'], 'value': '7'})
        assert edited.status_code == 200 and 'SIBLING-CARD' not in edited.json()['siblings']
        assert db.get('conflicts','conflict_id','SIBLING-CARD')['status'] == 'open'
        accepted = client.post(route, json={'action': 'accept'})
        assert accepted.status_code==200
        assert 'SIBLING-CARD' in accepted.json()['siblings']
        assert db.get('conflicts','conflict_id','EXPERT-CARD')['status']=='open'
        alien=next(c for c in result['claims'] if c['claim_id'] not in (original['claim_a'],original['claim_b']))
        response=client.post(f"/api/conflicts/{original['conflict_id']}/decision",json={'action':'edit','claim_id':alien['claim_id'],'value':'1'})
        assert response.status_code==400
    db.conn.close()


@pytest.fixture
def api(tmp_path, monkeypatch):
    from app import main
    from app.store import Store

    store = Store(tmp_path / 'audit.db')
    monkeypatch.setattr(main, 'store', store)
    monkeypatch.setattr(main, 'OUTPUT', tmp_path / 'output')
    monkeypatch.setattr(main, 'UPLOADS', tmp_path / 'uploads')
    with TestClient(main.app) as client:
        yield client
    store.conn.close()


def upload_and_analyze(api, files, reference=None):
    uploaded = api.post('/api/upload', files=[
        ('files', (name, value.encode(), 'text/plain')) for name, value in files.items()
    ])
    assert uploaded.status_code == 200
    response = api.post('/api/analyze', json={'corpus': uploaded.json()['corpus'], 'backend': 'rules',
                                            'analysis_date': '2026-12-05', 'reference': reference})
    assert response.status_code == 200
    return response.json()


def test_partial_extraction_does_not_confirm_resolution(api):
    response = upload_and_analyze(api, {
        'one.txt': 'doc_id: ONE\n\n1.1 Режим насоса X: автоматический.\n',
        'two.txt': 'doc_id: TWO\n\n1.1 Режим насоса X: ручной.\n',
        'mass.txt': 'doc_id: MASS\n\n1.1 Масса изделия Р-3: 12 кг.\n',
    })
    assert not response['dashboard']['analysis_complete']
    checked = api.post('/api/recheck').json()
    assert checked['dashboard']['verification_status'] == 'incomplete'
    assert not checked['verification']['all_resolved']
    assert {row['filename'] for row in checked['verification']['workflow']['manual_review']} == {'one.txt', 'two.txt'}


def test_marked_replacement_preserves_cancellation_and_explanation(tmp_path):
    files = {
        'a.txt': 'doc_id: A\ndoc_code: ABC-100\nversion_date: 2025-01-01\n\n1.1 Требование действует.\n',
        'b.txt': 'doc_id: B\ndoc_code: DEF-200\nrevision: 1\neffective_date: 2026-01-01\n'
                 'status: заменён редакцией 2\n\n3.2 Отменяет ABC-100.\n',
        'c.txt': 'doc_id: C\ndoc_code: DEF-200\nrevision: 2\neffective_date: 2026-12-05\n'
                 'supersedes: B\n\n1.1 Новая редакция.\n',
    }
    for filename, body in files.items():
        (tmp_path / filename).write_text(body, encoding='utf-8')
    result = run_pipeline(list_corpus(tmp_path), analysis_date='2026-12-06')
    docs = {d['doc_id']: d for d in result['documents']}
    assert not docs['B']['in_force']
    assert not docs['A']['in_force']
    assert '3.2' in docs['A']['force_note']
    cancellation = next(c for c in result['conflicts'] if c['type'] == 'supersession' and c['doc_a'] == 'B')
    assert cancellation['rule_applied'] == 'valid_revision'
    assert 'A не действует' in cancellation['explanation']


def test_journal_links_keep_each_applied_copy(api):
    files = {path.name: path.read_text('utf-8') for path in list_corpus(ROOT / 'fixtures/demo')}
    upload_and_analyze(api, files, {'filename': '01-reference.txt', 'clause': '3.2', 'confirmed': True})
    finding = next(c for c in api.get('/api/conflicts').json() if c['rule_applied'] == 'operator_reference')
    decision = f"/api/conflicts/{finding['conflict_id']}/decision"
    assert api.post(decision, json={'action': 'accept'}).status_code == 200
    first = api.post('/api/apply').json()['results'][0]['files']
    assert api.post(decision, json={'action': 'edit', 'claim_id': finding['target_claim'],
                                    'value': '15 месяцев'}).status_code == 200
    second = api.post('/api/apply').json()['results'][0]['files']
    entries = api.get('/api/journal').json()['edits']
    assert [entry['files'] for entry in entries] == [first, second]
    assert all(first[kind] != second[kind] for kind in first)
    assert '12 месяцев' in api.get('/api/output/' + first['txt']).text
    assert '15 месяцев' in api.get('/api/output/' + second['txt']).text
    assert api.post(decision, json={'action': 'accept'}).status_code == 200
    checked = api.post('/api/recheck')
    assert checked.status_code == 200
