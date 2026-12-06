import importlib
import json
import re
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from app import llm
from app.pipeline import run_pipeline, list_corpus, load_corpus
from app.indicator_flow import chunks, occurrence, IndicatorSpec, run


def fake_provider(monkeypatch, *, enum=True, fail=False):
    monkeypatch.setenv('LLM_ANALYSIS_STRATEGY', 'full')
    calls=[]
    spec = {'name':'Режим насоса X', 'entity':'насос X','attribute':'режим',
            'value_type':'enum','enum_values':['автоматический','ручной'],'units':[], 'group':'Режимы'} if enum else {
            'name':'Масса изделия X','entity':'изделие X','attribute':'масса','value_type':'numeric','units':['кг'],'group':'Масса'}
    def cached(backend, kind, system, user, cache_key, version=None):
        calls.append(kind)
        if fail:
            raise llm.LLMError('offline')
        if kind == 'catalog-discover':
            return {'indicators':[spec]},False
        assert kind == 'catalog-collect'
        text=user.split('\nТекст:\n',1)[1]
        found=[]
        pattern=r'Режим насоса X: (автоматический|ручной)\.' if enum else r'Масса изделия X: (\d+ кг)\.'
        for m in re.finditer(pattern,text):
            found.append({'quote':m.group(), 'offset':m.start(),'value_text':m.group(1),'condition':'','condition_known':True})
        return {'claims':found},False
    monkeypatch.setattr(llm, 'cached_json', cached)
    monkeypatch.setattr(llm, 'resolve_backend', lambda _: 'openai_compat')
    monkeypatch.setattr(llm, 'make_pair_checker', lambda _:None)
    return calls


def corpus(tmp_path, same_doc=False, enum=True):
    texts = ['Режим насоса X: автоматический.', 'Режим насоса X: ручной.'] if enum else ['Масса изделия X: 12 кг.', 'Масса изделия X: 15 кг.']
    if same_doc:
        texts=[' '.join(texts)]
    for i,text in enumerate(texts):
        (tmp_path/f'{i}.txt').write_text(f'doc_id: D{i}\npriority_level: {i+1}\n\n1.1 {text}\n')
    return list_corpus(tmp_path)


@pytest.mark.parametrize('same_doc',[False,True])
@pytest.mark.parametrize('enum',[False,True])
def test_catalog_first_then_all_mentions(tmp_path,monkeypatch,same_doc,enum):
    paths=corpus(tmp_path,same_doc,enum)
    calls=fake_provider(monkeypatch,enum=enum)
    result=run_pipeline(paths,backend='openai_compat')
    assert calls[:len(paths)] == ['catalog-discover']*len(paths)
    assert all(x=='catalog-collect' for x in calls[len(paths):])
    mentions=[c for c in result['claims'] if c['catalog_key']]
    assert len(mentions)==2
    assert len({c['indicator_id'] for c in mentions})==1
    assert len(result['conflicts'])==1
    conflict=result['conflicts'][0]
    assert conflict['type']==('internal' if same_doc else 'enum' if enum else 'numeric')
    if same_doc:
        assert conflict['expert_required']
    else:
        assert conflict['target_claim'] and conflict['proposed_value']
    assert all(c['quote'] in next(d['text'] for d in result['documents'] if d['doc_id']==c['doc_id']) for c in mentions)
    assert result['run']['workflow']['complete']


def test_errors_are_visible_and_rules_remain(tmp_path,monkeypatch):
    paths=corpus(tmp_path,enum=False)
    fake_provider(monkeypatch,fail=True)
    result=run_pipeline(paths,backend='openai_compat')
    assert not result['run']['workflow']['complete']
    assert len(result['run']['workflow']['errors'])==2
    assert result['claims']


def test_default_hybrid_does_not_send_requirements_already_extracted_by_rules(tmp_path, monkeypatch):
    paths = corpus(tmp_path, enum=False)
    monkeypatch.delenv('LLM_ANALYSIS_STRATEGY', raising=False)
    monkeypatch.setattr(llm, 'resolve_backend', lambda requested: requested)
    monkeypatch.setattr(llm, 'cached_json', lambda *args, **kwargs: pytest.fail('Unexpected model request'))

    baseline = run_pipeline(paths, backend='rules')
    hybrid = run_pipeline(paths, backend='openai_compat')

    assert hybrid['run']['workflow']['candidate_count'] == 0
    assert hybrid['claims'] == baseline['claims']
    assert hybrid['conflicts'] == baseline['conflicts']


def test_hybrid_links_local_values_by_id_and_preserves_exact_source(tmp_path, monkeypatch):
    path = tmp_path / 'input.txt'
    path.write_text('1.1 Масса изделия X: 12 кг.\n\n1.2 Коэффициент изделия X: 0,42.\n', encoding='utf-8')
    docs = load_corpus([path])
    rules = [claim for claim in run_pipeline([path], backend='rules')['claims']]
    assert any('12 кг' in c['value_raw'] for c in rules)

    def cached(backend, kind, system, user, cache_key, version=None, *, expected_list=None):
        assert kind == 'catalog-link-values'
        assert expected_list == 'links'
        candidates = json.loads(user.split('Кандидаты:\n', 1)[1])
        assert len(candidates) == 1 and candidates[0]['value'] == '0,42'
        assert '12 кг' not in user
        return {'links': [{'id': candidates[0]['id'], 'entity': 'изделие X', 'attribute': 'коэффициент',
                           'quote': 'выдуманная цитата', 'value_text': '0,12'}]}, False

    monkeypatch.delenv('LLM_ANALYSIS_STRATEGY', raising=False)
    monkeypatch.setattr(llm, 'resolve_backend', lambda requested: requested)
    monkeypatch.setattr(llm, 'cached_json', cached)
    result = run_pipeline([path], backend='openai_compat')

    claim, = [c for c in result['claims'] if c['catalog_key']]
    text = docs[0].text
    assert claim['value_raw'] == text[claim['value_start']:claim['value_end']] == '0,42'
    assert claim['quote'] == text[claim['quote_start']:claim['quote_end']]
    assert not claim['scope_known']


@pytest.mark.parametrize('dataset', ['privacy-demo', 'RRJ-95', 'synthetic', 'EASA-ATR72'])
def test_hybrid_does_not_send_metadata_or_values_already_in_conditions(dataset, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    if dataset == 'privacy-demo':
        paths = list_corpus(root / 'fixtures' / 'security')
    elif dataset == 'RRJ-95':
        paths = [path for path in list_corpus(root / 'data' / 'open')
                 if re.match(r'^OPEN-00[1-6]_rrj95_', path.name)]
    else:
        paths = list_corpus(root / 'data' / ('english/easa' if dataset == 'EASA-ATR72' else 'synthetic'))
    monkeypatch.delenv('LLM_ANALYSIS_STRATEGY', raising=False)
    monkeypatch.setattr(llm, 'resolve_backend', lambda requested: requested)
    monkeypatch.setattr(llm, 'make_pair_checker', lambda _: None)
    monkeypatch.setattr(llm, 'cached_json', lambda *args, **kwargs: pytest.fail('Unexpected model request'))

    baseline = run_pipeline(paths, backend='rules', analysis_date='2026-12-05')
    result = run_pipeline(paths, backend='openai_compat', analysis_date='2026-12-05')

    assert result['run']['workflow']['candidate_count'] == 0
    assert result['conflicts'] == baseline['conflicts']
    if dataset == 'privacy-demo':
        assert result['run']['workflow']['complete']
        assert result['run']['privacy']['counts'].get('EMAIL')
    elif dataset == 'RRJ-95':
        manual = result['run']['workflow']['manual_review']
        assert not result['run']['workflow']['complete']
        assert any(item.get('scope') == 'table' and item['doc_id'] == 'OPEN-002' for item in manual)
    else:
        assert result['run']['workflow']['complete']


@pytest.mark.parametrize("repair_succeeds", [True, False])
def test_link_stage_repairs_wrong_cached_and_live_responses(tmp_path, monkeypatch, repair_succeeds):
    path = tmp_path / 'input.txt'
    path.write_text('1.1 Масса изделия X: 12 кг.\n\n1.2 Коэффициент изделия X: 0,42.\n', encoding='utf-8')
    cache = tmp_path / 'cache'
    cache.mkdir()
    stale = cache / 'primary.json'
    stale.write_text('{"response":{}}', encoding='utf-8')
    responses = iter(('{}', '{"links":[]}' if repair_succeeds else '{}'))
    calls = []

    def complete(backend, system, prompt):
        calls.append(prompt)
        return next(responses)

    monkeypatch.delenv('LLM_ANALYSIS_STRATEGY', raising=False)
    monkeypatch.setattr(llm, 'resolve_backend', lambda requested: requested)
    monkeypatch.setattr(llm, 'CACHE_DIR', cache)
    monkeypatch.setattr(llm, '_cache_path', lambda *args: stale)
    monkeypatch.setattr(llm, 'complete', complete)
    monkeypatch.setattr(llm, 'make_pair_checker', lambda _: None)

    workflow = run_pipeline([path], backend='openai_compat')['run']['workflow']
    assert workflow['complete'] == repair_succeeds
    assert len(workflow['errors']) == (0 if repair_succeeds else 1)
    assert workflow['candidate_count'] == 1
    assert workflow['transport']['cache_hits'] == 0
    assert len(calls) == 2
    if repair_succeeds:
        assert json.loads(stale.read_text('utf-8'))['response'] == {'links': []}
        repeated = run_pipeline([path], backend='openai_compat')['run']['workflow']
        assert repeated['complete'] and repeated['transport']['cache_hits'] == 1
        assert len(calls) == 2
    else:
        assert json.loads(stale.read_text('utf-8'))['response'] == {}


def test_quote_validation_and_duplicate_positions(tmp_path):
    paths=corpus(tmp_path,same_doc=True)
    doc=load_corpus(paths)[0]
    spec=IndicatorSpec(name='Режим',entity='насос X',attribute='режим',value_type='enum')
    assert occurrence(doc,spec,'key',{'quote':'Выдумано','value_text':'Выдумано'},0,doc.text) is None
    q='Режим насоса X: ручной.'
    assert occurrence(doc,spec,'key',{'quote':q,'value_text':'да'},0,doc.text) is None
    text='abcdefghij'*3000
    slices=list(chunks(text,1200))
    assert all(len(t)<=1200 for _,t in slices)
    covered=set()
    for start,t in slices: covered.update(range(start,start+len(t)))
    assert len(covered)==len(text)


def test_recheck_conflicts_and_invalidation(tmp_path,monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path/'work'))
    import app.main as main
    importlib.reload(main)
    inputs=tmp_path/'inputs';inputs.mkdir()
    paths=corpus(inputs,enum=False)
    # Exercise real rules with two numeric requirements and existing priority logic.
    monkeypatch.setattr(main,'CORPORA',{'test':inputs})
    client=TestClient(main.app)
    assert client.post('/api/analyze',json={'corpus':'test','backend':'rules'}).status_code==200
    conflicts=client.get('/api/conflicts').json()
    real=[c for c in conflicts if not c['is_info']]
    assert real
    for c in real:
        assert client.post(f"/api/conflicts/{c['conflict_id']}/decision",json={'action':'accept'}).status_code==200
    assert client.post('/api/recheck',json={}).status_code==409
    assert client.post('/api/apply',json={}).status_code==200
    checked=client.post('/api/recheck',json={})
    assert checked.status_code==200,checked.text
    assert checked.json()['verification']['all_resolved']
    assert client.get('/api/dashboard').json()['all_resolved']
    # A changed copy invalidates the green dashboard, without changing the journal.
    edit=main.store.edits()[-1]
    output=main.OUTPUT/edit['files']['txt']
    output.write_text(output.read_text()+'\nchanged')
    assert not client.get('/api/dashboard').json()['all_resolved']
    assert client.post('/api/recheck',json={}).status_code==409


def test_synonym_catalog_is_consolidated_before_collection(tmp_path,monkeypatch):
    paths=corpus(tmp_path,enum=False)
    calls=[]
    def cached(backend,kind,system,user,key,version=None):
        calls.append(kind)
        if kind=='catalog-discover':
            attribute='масса' if len(calls)==1 else 'вес'
            return {'indicators':[{'name':attribute+' X','entity':'изделие X','attribute':attribute,'units':['кг']}]},False
        if kind=='catalog-normalize':
            import json
            payload=json.loads(user[user.index('\n')+1:])
            return {'groups':[list(payload)]},False
        text=user.split('\nТекст:\n',1)[1]
        m=re.search(r'Масса изделия X: (\d+ кг)\.',text)
        return {'claims':[{'quote':m.group(),'value_text':m.group(1),'offset':m.start(),'condition_known':True}]},False
    monkeypatch.setattr(llm,'cached_json',cached)
    claims,catalog,stats=run(load_corpus(paths),'openai_compat')
    assert calls[:3]==['catalog-discover','catalog-discover','catalog-normalize']
    assert len(catalog)==1 and len(claims)==2 and stats['complete']


def test_numeric_without_unit(tmp_path):
    (tmp_path/'count.txt').write_text('1.1 Количество изделий X: 12.')
    doc=load_corpus(list_corpus(tmp_path))[0]
    spec=IndicatorSpec(name='Количество',entity='изделие X',attribute='количество')
    q='Количество изделий X: 12.'
    c=occurrence(doc,spec,'k',{'quote':q,'value_text':'12','condition_known':True},0,doc.text)
    assert c.value_num==12 and c.unit_key=='unitless'


def test_recheck_does_not_treat_rejection_as_fix(tmp_path,monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path/'work'))
    import app.main as main
    importlib.reload(main)
    inputs=tmp_path/'inputs';inputs.mkdir();corpus(inputs,enum=False)
    monkeypatch.setattr(main,'CORPORA',{'test':inputs})
    client=TestClient(main.app)
    client.post('/api/analyze',json={'corpus':'test','backend':'rules'})
    for cf in client.get('/api/conflicts').json():
        if not cf['is_info']:
            client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={'action':'reject'})
    result=client.post('/api/recheck',json={}).json()
    assert result['dashboard']['review_complete']
    assert not result['verification']['all_resolved'] and result['verification']['remaining']>0
