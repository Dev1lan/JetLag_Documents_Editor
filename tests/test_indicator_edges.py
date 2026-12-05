"""Adversarial source validation and workflow state transitions; no network calls."""
import importlib
import json
import re
import pytest
from fastapi.testclient import TestClient
from app import llm, verification
from app.indicator_flow import IndicatorSpec, occurrence, run
from app.pipeline import load_corpus, list_corpus, run_pipeline
from test_indicator_workflow import corpus, fake_provider


@pytest.fixture
def enum_source(tmp_path):
    q='Режим насоса X: ручной.'
    p=tmp_path/'repeat.txt'
    p.write_text(f'1.1 {q}\n\n1.2 {q}\n')
    return load_corpus([p])[0], q, IndicatorSpec(name='Режим',entity='насос X',attribute='режим',value_type='enum')


def test_duplicate_quote_without_position_is_rejected(enum_source):
    doc,q,spec=enum_source
    assert occurrence(doc,spec,'k',{'quote':q,'value_text':'ручной'},0,doc.text) is None


def test_duplicate_quote_with_exact_positions_preserves_both(enum_source):
    doc,q,spec=enum_source
    offsets=[m.start() for m in re.finditer(re.escape(q),doc.text)]
    mentions=[occurrence(doc,spec,'k',{'quote':q,'offset':i,'value_text':'ручной'},0,doc.text) for i in offsets]
    assert len(mentions)==2 and all(mentions)
    assert mentions[0].quote_start != mentions[1].quote_start
    assert mentions[0].clause=='1.1' and mentions[1].clause=='1.2'


@pytest.mark.parametrize('row', [None,{}, {'quote':12,'value_text':'ручной'},
    {'quote':'Режим насоса X: ручной.','value_text':None},
    {'quote':'Режим насоса X: ручной.','value_text':'автоматический'},
    {'quote':'Режим насоса X: ручной.','value_text':'ручной','offset':4,'condition':'при взлёте'}])
def test_invalid_occurrence_never_enters_analysis(enum_source,row):
    doc,q,spec=enum_source
    assert occurrence(doc,spec,'k',row,0,doc.text) is None


def test_repeated_value_needs_exact_value_offset(tmp_path):
    quote='Режим насоса X: ручной, резервный режим: ручной.'
    p=tmp_path/'repeated_value.txt';p.write_text('1.1 '+quote)
    doc=load_corpus([p])[0]
    spec=IndicatorSpec(name='Режим',entity='насос X',attribute='режим',value_type='enum')
    row={'quote':quote,'value_text':'ручной'}
    assert occurrence(doc,spec,'k',row,0,doc.text) is None
    c=occurrence(doc,spec,'k',{**row,'value_offset':quote.rindex('ручной')},0,doc.text)
    assert doc.text[c.value_start:c.value_end]=='ручной'
    assert c.value_start==doc.text.rindex('ручной')


@pytest.mark.parametrize('value', ['12','2'])
def test_numeric_value_cannot_silently_lose_unit_or_digits(tmp_path,value):
    quote='Масса изделия X: 12 кг.'
    p=tmp_path/'mass.txt';p.write_text('1.1 '+quote)
    doc=load_corpus([p])[0]
    spec=IndicatorSpec(name='Масса',entity='изделие X',attribute='масса')
    assert occurrence(doc,spec,'k',{'quote':quote,'value_text':value},0,doc.text) is None


def test_unitless_value_cannot_be_substring_of_number(tmp_path):
    quote='Количество изделий X: 12.'
    p=tmp_path/'count.txt';p.write_text('1.1 '+quote)
    doc=load_corpus([p])[0]
    spec=IndicatorSpec(name='Количество',entity='изделие X',attribute='количество')
    assert occurrence(doc,spec,'k',{'quote':quote,'value_text':'2'},0,doc.text) is None


@pytest.mark.parametrize('value,expected', [('10–12 кг',(10,12)),('не более 12 кг',(float('-inf'),12)),('12±2 кг',(10,14))])
def test_numeric_bounds_are_preserved(tmp_path,value,expected):
    quote=f'Масса изделия X: {value}.'
    p=tmp_path/'bounds.txt';p.write_text('1.1 '+quote)
    doc=load_corpus([p])[0]
    spec=IndicatorSpec(name='Масса',entity='изделие X',attribute='масса',units=['кг'])
    c=occurrence(doc,spec,'k',{'quote':quote,'value_text':value},0,doc.text)
    assert c and (c.lo,c.hi)==expected


@pytest.mark.parametrize('response',[{}, {'indicators':None}, {'indicators':{}}, []])
def test_invalid_discovery_marks_run_incomplete(tmp_path,monkeypatch,response):
    paths=corpus(tmp_path)
    monkeypatch.setattr(llm,'cached_json',lambda *a,**k:(response,False))
    claims,catalog,stats=run(load_corpus(paths),'openai_compat')
    assert not stats['complete'] and not claims
    assert stats['errors'] and all(e['stage']=='discovery' for e in stats['errors'])


def test_invalid_catalog_entry_is_reported_not_silently_accepted(tmp_path,monkeypatch):
    paths=corpus(tmp_path)
    monkeypatch.setattr(llm,'cached_json',lambda *a,**k:({'indicators':[{'name':'x','entity':'','attribute':'mode'}]},False))
    claims,catalog,stats=run(load_corpus(paths),'openai_compat')
    assert stats['dropped']==2 and not stats['complete'] and not catalog


def test_collection_failure_keeps_discovered_indicator_visible(tmp_path,monkeypatch):
    paths=corpus(tmp_path)
    fake_provider(monkeypatch)
    original=llm.cached_json
    def call(*args,**kw):
        if args[1]=='catalog-collect':raise llm.LLMError('collection offline')
        return original(*args,**kw)
    monkeypatch.setattr(llm,'cached_json',call)
    result=run_pipeline(paths,backend='openai_compat')
    assert not result['run']['workflow']['complete']
    assert any(i.get('warning') and not i['claims'] for i in result['indicators'])


def test_unknown_scope_never_has_automatic_replacement(tmp_path,monkeypatch):
    paths=corpus(tmp_path)
    fake_provider(monkeypatch)
    original=llm.cached_json
    def call(*args,**kw):
        response,hit=original(*args,**kw)
        if args[1]=='catalog-collect':
            for c in response['claims']:c['condition_known']=False
        return response,hit
    monkeypatch.setattr(llm,'cached_json',call)
    result=run_pipeline(paths,backend='openai_compat')
    assert result['conflicts']
    assert all(c['expert_required'] and not c['proposed_value'] for c in result['conflicts'])


@pytest.fixture
def numeric_client(tmp_path,monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path/'work'))
    import app.main as main
    importlib.reload(main)
    inputs=tmp_path/'inputs';inputs.mkdir();corpus(inputs,enum=False)
    monkeypatch.setattr(main,'CORPORA',{'test':inputs})
    client=TestClient(main.app)
    assert client.post('/api/analyze',json={'corpus':'test','backend':'rules'}).status_code==200
    return client,main


def test_reopening_decision_invalidates_successful_recheck(numeric_client):
    client,main=numeric_client
    cf=next(c for c in client.get('/api/conflicts').json() if not c['is_info'])
    client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={'action':'accept'})
    client.post('/api/apply',json={})
    assert client.post('/api/recheck',json={}).json()['verification']['all_resolved']
    client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={'action':'reopen'})
    assert not client.get('/api/dashboard').json()['all_resolved']
    assert not client.post('/api/recheck',json={}).json()['verification']['all_resolved']


def test_recheck_without_analysis_is_conflict(tmp_path,monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path))
    import app.main as main
    importlib.reload(main)
    assert TestClient(main.app).post('/api/recheck',json={}).status_code==409


def test_incomplete_recheck_cannot_turn_dashboard_green(numeric_client,monkeypatch):
    client,main=numeric_client
    monkeypatch.setattr(verification,'run_pipeline',lambda *a,**k:{'conflicts':[], 'claims':[],
        'run':{'workflow':{'complete':False,'errors':[{'error':'offline'}]}}})
    r=client.post('/api/recheck',json={})
    assert r.status_code==200 and not r.json()['verification']['all_resolved']
    assert not client.get('/api/dashboard').json()['all_resolved']


def test_decision_change_during_recheck_is_rejected(numeric_client,monkeypatch):
    client,main=numeric_client
    cf=next(c for c in client.get('/api/conflicts').json() if not c['is_info'])
    original=verification.run_pipeline
    def during(*args,**kw):
        client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={'action':'reject'})
        return original(*args,**kw)
    monkeypatch.setattr(verification,'run_pipeline',during)
    r=client.post('/api/recheck',json={})
    assert r.status_code==409 and 'изменились' in r.json()['detail']
    assert not main.store.last_verification()


def test_export_keeps_context_and_positions(numeric_client):
    client,main=numeric_client
    r=client.get('/api/export/json')
    assert r.status_code==200
    for c in r.json()['claims']:
        doc=main.store.get('documents','doc_id',c['doc_id'])
        assert c['context'] and doc['text'][c['quote_start']:c['quote_end']]==c['quote']


@pytest.mark.parametrize('source,value', [('12.5','12'),('12,5','5'),('-12','12'),('+12','12'),('120','12')])
def test_partial_signed_or_decimal_number_is_rejected(tmp_path,source,value):
    quote=f'Количество изделий X: {source}.'
    p=tmp_path/'partial.txt';p.write_text('1.1 '+quote)
    doc=load_corpus([p])[0]
    spec=IndicatorSpec(name='Количество',entity='изделие X',attribute='количество')
    assert occurrence(doc,spec,'k',{'quote':quote,'value_text':value},0,doc.text) is None


def test_enum_value_cannot_be_part_of_word(tmp_path):
    quote='Передача насоса X: передача.'
    p=tmp_path/'word.txt';p.write_text('1.1 '+quote)
    doc=load_corpus([p])[0]
    spec=IndicatorSpec(name='Состояние',entity='насос X',attribute='состояние',value_type='enum')
    assert occurrence(doc,spec,'k',{'quote':quote,'value_text':'да'},0,doc.text) is None


@pytest.mark.parametrize('bad_groups',[[], [['unknown']], [['duplicate','duplicate']], None])
def test_broken_normalization_preserves_original_catalog(tmp_path,monkeypatch,bad_groups):
    paths=corpus(tmp_path)
    def call(backend,kind,system,user,key,version=None):
        if kind=='catalog-discover':
            return {'indicators':[
                {'name':'Масса X','entity':'X','attribute':'масса'},
                {'name':'Режим X','entity':'X','attribute':'режим','value_type':'enum'}]},False
        if kind=='catalog-normalize':return {'groups':bad_groups},False
        return {'claims':[]},False
    monkeypatch.setattr(llm,'cached_json',call)
    claims,catalog,stats=run(load_corpus(paths),'openai_compat')
    assert len(catalog)==2 and not stats['complete']
    assert any(e['stage']=='normalization' for e in stats['errors'])


def test_normalization_keeps_valid_groups_when_another_group_mixes_types(tmp_path, monkeypatch):
    rows = [
        {'name': 'Масса X', 'entity': 'X', 'attribute': 'масса'},
        {'name': 'Режим X', 'entity': 'X', 'attribute': 'режим', 'value_type': 'enum'},
        {'name': 'Длина X', 'entity': 'X', 'attribute': 'длина'},
        {'name': 'Продольный размер X', 'entity': 'X', 'attribute': 'продольный размер'},
    ]

    def call(backend, kind, system, user, cache_key, version=None):
        if kind == 'catalog-discover':
            return {'indicators': rows}, False
        if kind == 'catalog-normalize':
            keys = list(json.loads(user.split('\n', 1)[1]))
            return {'groups': [keys[:2], keys[2:]]}, False
        return {'claims': []}, False

    monkeypatch.setattr(llm, 'cached_json', call)
    _, catalog, stats = run(load_corpus(corpus(tmp_path)), 'openai_compat')
    assert {row['name'] for row in catalog} == {'Масса X', 'Режим X', 'Длина X'}
    assert next(row for row in catalog if row['name'] == 'Длина X')['aliases'] == ['Продольный размер X']
    assert stats['normalization_skipped_groups'] == 1
    assert stats['complete'] and not stats['errors']


def test_enum_decision_apply_and_recheck_end_to_end(tmp_path,monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path/'work'))
    import app.main as main
    importlib.reload(main)
    inputs=tmp_path/'inputs';inputs.mkdir();paths=corpus(inputs)
    before={p.name:p.read_bytes() for p in paths}
    fake_provider(monkeypatch)
    monkeypatch.setattr(main,'CORPORA',{'test':inputs})
    client=TestClient(main.app)
    response=client.post('/api/analyze',json={'corpus':'test','backend':'openai_compat'})
    assert response.status_code==200,response.text
    cf=next(c for c in client.get('/api/conflicts').json() if c['type']=='enum')
    assert cf['proposed_value']=='автоматический'
    assert client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={'action':'accept'}).status_code==200
    applied=client.post('/api/apply',json={})
    assert applied.status_code==200,applied.text
    output=main.OUTPUT/applied.json()['results'][0]['files']['txt']
    assert 'Режим насоса X: автоматический.' in output.read_text(encoding="utf-8")
    checked=client.post('/api/recheck',json={})
    assert checked.status_code==200,checked.text
    assert checked.json()['verification']['all_resolved']
    assert {p.name:p.read_bytes() for p in paths}==before
