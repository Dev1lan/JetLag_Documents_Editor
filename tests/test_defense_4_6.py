import copy
import json
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from app.pipeline import ROOT, list_corpus, run_pipeline
from app.rrj_metrics import evaluate_rrj, ANNOTATIONS
from app.store import Store
from app import main
from scripts.run_rrj_with_env import load_provider_env
from scripts.defense_demo import exercise


@pytest.fixture(scope='module')
def rrj_result():
    return run_pipeline(list_corpus(ROOT/'data/open')[:6],backend='rules',analysis_date='2026-12-05')


def test_annotation_sources_are_exact_and_coverage_is_explicit(rrj_result):
    r=rrj_result
    m=evaluate_rrj(r['documents'],r['claims'],r['conflicts'],r['run'])
    assert m['applicable'] and m['coverage']=='partial'
    assert m['review_status']=='text_reviewed_domain_expert_pending'
    assert len(m['rows'])==8 and m['confirmed_conflict_count']==0
    assert {row['expected_outcome'] for row in m['rows']}=={'expert','info','compatible'}
    assert any(not row['outcome_ok'] for row in m['rows']), 'Wrong automatic decisions must remain visible'


@pytest.mark.parametrize('change',['hash','missing','extra','date','text'])
def test_metrics_refuse_different_sources(rrj_result,change):
    r=copy.deepcopy(rrj_result)
    if change=='hash':r['documents'][0]['sha256']='changed'
    if change=='missing':r['documents'].pop()
    if change=='extra':r['documents'].append({**r['documents'][0],'doc_id':'extra'})
    if change=='date':r['run']['analysis_date']='2020-01-01'
    if change=='text':r['documents'][0]['text']='changed'
    m=evaluate_rrj(r['documents'],r['claims'],r['conflicts'],r['run'])
    assert not m['applicable']


def test_empty_detector_has_misses_and_no_invented_precision(rrj_result):
    r=rrj_result;m=evaluate_rrj(r['documents'],r['claims'],[],r['run'])
    assert m['fn']==2 and m['tp']==0 and m['precision'] is None and m['recall']==0


def test_unlabelled_findings_are_not_assumed_false(rrj_result):
    r=copy.deepcopy(rrj_result)
    r['conflicts'].append({'conflict_id':'UNLABELLED','claim_a':'unknown','claim_b':None,'is_info':False})
    m=evaluate_rrj(r['documents'],r['claims'],r['conflicts'],r['run'])
    assert 'UNLABELLED' in m['unlabelled_findings']
    assert m['fp']==0


def test_metrics_and_exports_use_same_corpus_and_mode(tmp_path):
    old=main.store;main.store=Store(tmp_path/'test.db')
    try:
        with TestClient(main.app) as c:
            assert c.post('/api/analyze',json={'corpus':'RRJ-95','backend':'rules','analysis_date':'2026-12-05'}).status_code==200
            m=c.get('/api/metrics').json()
            assert m['applicable'] and m['backend']=='rules' and m['dataset_id'].startswith('rrj95')
            assert c.get('/api/export/html').status_code==200
            assert c.get('/api/export/docx').status_code==200
            report=c.get('/api/export/json').json()
            assert report['metrics']['dataset_id']==m['dataset_id']
            sid=main.store.last_run()['session_id']
            assert c.get(f'/api/sessions/{sid}').json()['metrics']['dataset_id']==m['dataset_id']
            assert c.get('/api/benchmarks/rrj95').status_code==200
    finally:
        main.store.conn.close();main.store=old


def test_env_is_data_and_only_provider_keys_are_loaded(tmp_path,monkeypatch):
    monkeypatch.delenv('LLM_MODEL',raising=False)
    monkeypatch.setenv('PATH','unchanged')
    p=tmp_path/'env';p.write_text('LLM_MODEL="test-model"\nPATH=changed\nLLM_API_KEY="literal-$(touch impossible)"\n')
    monkeypatch.delenv('LLM_API_KEY',raising=False)
    load_provider_env(p)
    import os
    assert os.environ['LLM_MODEL']=='test-model' and os.environ['PATH']=='unchanged'
    assert os.environ['LLM_API_KEY']=='literal-$(touch impossible)'


def test_final_api_demo_produces_downloadable_reports(tmp_path):
    steps=exercise(tmp_path)
    assert len(steps)==3 and all(s['result']=='passed' for s in steps)
    assert (tmp_path/'demo-report.html').is_file() and (tmp_path/'rrj-report.html').is_file()
    assert steps[1]['remaining']>=1
