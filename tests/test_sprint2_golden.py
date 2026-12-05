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


def test_corroboration_in_golden_set_includes_third_source():
    result=run_pipeline(list_corpus(ROOT/'data/synthetic'),analysis_date='2026-12-05')
    report=export_json(state(result))
    selected=[f for f in report['findings'] if f['rule_applied']=='corroboration']
    assert selected and all(f['supporting_sources'] for f in selected)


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
    import json
    with db.conn:
        db.conn.execute('INSERT INTO conflicts VALUES (?,?,?,?,?,?,?)',
            (expert['conflict_id'],expert['indicator_id'],expert['type'],expert['severity'],'open',expert['fingerprint'],json.dumps(expert)))
    with TestClient(main.app) as client:
        accepted=client.post(f"/api/conflicts/{original['conflict_id']}/decision",json={'action':'accept'})
        assert accepted.status_code==200
        assert db.get('conflicts','conflict_id','EXPERT-CARD')['status']=='open'
        alien=next(c for c in result['claims'] if c['claim_id'] not in (original['claim_a'],original['claim_b']))
        response=client.post(f"/api/conflicts/{original['conflict_id']}/decision",json={'action':'edit','claim_id':alien['claim_id'],'value':'1'})
        assert response.status_code==400
    db.conn.close()
