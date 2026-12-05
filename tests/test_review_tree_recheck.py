"""Reproduce the user's four unchecked findings on the mixed ontology demo."""
from pathlib import Path
import pytest
from test_defense_workflow import client, analyze, post  # noqa: F401
from app.pipeline import run_pipeline

ROOT=Path(__file__).resolve().parents[1]


def test_ontology_demo_copies_recheck_all_four_findings(client):
    docs=[(p.name,p.read_bytes()) for p in sorted((ROOT/'data/ontology-demo').glob('*.txt'))]
    analyze(client,docs=docs,reference=False)
    before=client.get('/api/conflicts').json()
    assert len(before)==4
    assert len(post(client,'accept-all',json={})['accepted'])==4
    post(client,'apply',json={})
    checked=post(client,'recheck',json={'backend':'rules'})['verification']
    report=client.get('/api/recheck/report').json()
    assert checked['complete'],checked['workflow']['manual_review']
    assert checked['all_resolved'] and checked['unchecked_count']==0
    assert report['summary']=={'fixed':4,'remaining':0,'new':0,'unchecked':0}
    assert all(item['after'] and item['after']['value'] for item in report['fixed'])
    assert client.get('/api/dashboard').json()['verification']['all_resolved']


def test_explicit_systems_distinguish_reused_object_code(tmp_path):
    texts=['Давление гидронасоса P-1 — 5 МПа.','Pressure of fuel pump P-1 is 8 MPa.']
    paths=[]
    for i,text in enumerate(texts):
        p=tmp_path/f'{i}.txt';p.write_text(text);paths.append(p)
    r=run_pipeline(paths,analysis_date='2026-12-05')
    assert not r['conflicts']
    assert not r['run']['workflow']['coverage']['unmatched_objects']
    assert r['run']['workflow']['complete']


def test_unknown_translation_with_same_code_still_requires_review(tmp_path):
    paths=[]
    for i,text in enumerate(['Давление емкости V-4 — 6 МПа.','Pressure of vessel V-4 is 7 MPa.']):
        p=tmp_path/f'{i}.txt';p.write_text(text);paths.append(p)
    r=run_pipeline(paths,analysis_date='2026-12-05')
    assert r['run']['workflow']['coverage']['unmatched_objects']
    assert not r['run']['workflow']['complete']
