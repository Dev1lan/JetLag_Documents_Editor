"""Synthetic PII only; HTTP transport is replaced before any external request."""
import importlib
import io
import json
import re
import sqlite3
from pathlib import Path
from zipfile import ZipFile
import pytest
from fastapi.testclient import TestClient
from app import llm, privacy, indicator_flow
from app.pipeline import run_pipeline, load_corpus, list_corpus, ROOT
from app.export import export_json

PII=['Иванов Иван Иванович','pii.control@example.org','+7 (912) 345-67-89','4510 123456','123-456-789 00']


@pytest.fixture(autouse=True)
def local_guard(tmp_path,monkeypatch):
    privacy._guards.clear()
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path/'work'))
    monkeypatch.setenv('PII_HMAC_SECRET','synthetic-secret-for-tests-only-0123456789')
    monkeypatch.setattr(llm,'CACHE_DIR',tmp_path/'cache')


def assert_private(text):
    for value in PII:
        assert value not in text, f'Synthetic control value leaked: {value}'


def test_stable_hmac_and_secret_separation():
    a,b=privacy.Guard(b'a'*32),privacy.Guard(b'b'*32)
    text='; '.join(PII)
    safe=a.redact(text)
    assert_private(safe)
    assert safe==a.redact(text)==a.redact(safe)
    assert safe!=b.redact(text)
    assert '[PII_EMAIL_' in safe
    assert a.restore(safe)==text


def test_email_at_end_of_sentence_does_not_reach_provider_or_cache(http_model):
    address = 'new.control@example.org'
    llm.cached_json('openai_compat', 'probe', '', f'Электронная почта: {address}.', 'sentence')
    assert address not in http_model[0]['messages'][-1]['content']
    assert re.search(r'\[PII_EMAIL_[0-9a-f]{24}\]\.$', http_model[0]['messages'][-1]['content'])
    assert all(address not in path.read_text() for path in llm.CACHE_DIR.glob('*.json'))


def test_initial_scan_includes_embedded_docx_metadata(tmp_path):
    import docx
    doc=docx.Document();doc.add_paragraph('1.1 Масса изделия X: 12 кг.')
    doc.core_properties.author=PII[0];doc.core_properties.comments=PII[1]
    p=tmp_path/'metadata.docx';doc.save(p)
    docs=load_corpus([p])
    report=privacy.inspect_documents(docs)
    assert report['checked']
    assert_private(json.dumps(privacy.public(docs[0].header),ensure_ascii=False))


@pytest.fixture
def http_model(monkeypatch):
    monkeypatch.setenv('LLM_ANALYSIS_STRATEGY','full')
    captured=[]
    monkeypatch.setenv('LLM_BASE_URL','https://synthetic.invalid/v1')
    monkeypatch.setenv('LLM_MODEL','test-model')
    def urlopen(request,timeout=None):
        body=json.loads(request.data)
        captured.append(body)
        assert_private(json.dumps(body,ensure_ascii=False))
        user=body['messages'][-1]['content']
        if 'Составь каталог' in user:
            result={'indicators':[{'name':'Масса X','entity':'изделие X','attribute':'масса','units':['кг'],'value_type':'numeric'}]}
        elif '\nТекст:\n' in user:
            text=user.split('\nТекст:\n',1)[1]
            rows=[]
            for line in text.splitlines():
                m=re.search(r'(?:Масса|масса) изделия X: (\d+ кг)\.',line)
                if m:
                    quote=line
                    rows.append({'quote':quote,'offset':text.index(quote),'value_text':m.group(1),
                                 'value_offset':quote.index(m.group(1)), 'condition_known':True})
            result={'claims':rows}
        else:
            result={'contradiction':'unclear','conflict':False,'reason':'Тестовый ответ'}
        response={'choices':[{'message':{'content':json.dumps(result,ensure_ascii=False)}}]}
        return io.BytesIO(json.dumps(response,ensure_ascii=False).encode())
    monkeypatch.setattr(llm.urllib.request,'urlopen',urlopen)
    return captured


def test_real_http_boundary_cache_and_local_offsets(http_model):
    result=run_pipeline([ROOT/'fixtures/security/personal-data-control.txt'],backend='openai_compat')
    assert http_model and result['run']['privacy']['checked']
    assert result['run']['workflow']['complete'], result['run']['workflow']
    raw=next(d['text'] for d in result['documents'])
    assert all(value in raw for value in PII)
    model_claims=[c for c in result['claims'] if c['catalog_key']]
    assert len(model_claims)==2
    assert any(PII[1] in c['quote'] for c in model_claims)
    for c in model_claims:
        assert raw[c['quote_start']:c['quote_end']]==c['quote']
        assert raw[c['value_start']:c['value_end']]==c['value_raw']
    for p in llm.CACHE_DIR.glob('*.json'):
        assert_private(p.read_text())
    assert_private(json.dumps(result['run'],ensure_ascii=False))
    calls=len(http_model)
    again=run_pipeline([ROOT/'fixtures/security/personal-data-control.txt'],backend='openai_compat')
    assert len(http_model)==calls  # sanitized cache hit restores local evidence
    assert again['claims']==result['claims']


def test_filter_failure_blocks_before_provider_and_cache(tmp_path,monkeypatch,http_model):
    def broken(*a,**k):raise RuntimeError('scanner failed '+PII[1])
    monkeypatch.setattr(privacy.Guard,'spans',broken)
    with pytest.raises(privacy.PrivacyError) as exc:
        run_pipeline([ROOT/'fixtures/security/personal-data-control.txt'],backend='openai_compat')
    assert not http_model and not list(llm.CACHE_DIR.glob('*.json'))
    assert_private(str(exc.value))


def test_unreadable_document_blocks_analysis_before_provider(tmp_path, monkeypatch, http_model):
    import app.main as main

    importlib.reload(main)
    (tmp_path / 'broken.docx').write_bytes(b'Not a Word document')
    monkeypatch.setattr(main, 'CORPORA', {'control': tmp_path})
    response = TestClient(main.app).post('/api/analyze', json={'corpus': 'control', 'backend': 'openai_compat'})
    assert response.status_code == 400
    assert 'Внешняя отправка заблокирована' in response.json()['detail']
    assert not http_model
    assert not list(llm.CACHE_DIR.glob('*.json'))


def test_direct_gateway_is_also_fail_closed(monkeypatch,http_model):
    monkeypatch.setattr(privacy.Guard,'spans',lambda *a: (_ for _ in ()).throw(ValueError(PII[1])))
    with pytest.raises(privacy.PrivacyError):
        llm.cached_json('openai_compat','probe','',PII[1],PII[1])
    assert not http_model


def test_provider_error_does_not_echo_originals(monkeypatch):
    monkeypatch.setattr(llm,'_complete',lambda *a,**k: (_ for _ in ()).throw(ValueError(PII[1])))
    with pytest.raises(llm.LLMError) as exc:
        llm.cached_json('openai_compat','probe','',PII[1],PII[1])
    assert_private(str(exc.value))
    assert not list(llm.CACHE_DIR.glob('*.json'))


def test_secret_failure_blocks_gateway(monkeypatch,http_model):
    monkeypatch.setenv('PII_HMAC_SECRET','short')
    with pytest.raises(privacy.PrivacyError):llm.complete('openai_compat','',PII[1])
    assert not http_model


def test_sanitized_cache_identity_includes_model(monkeypatch,http_model):
    llm.cached_json('openai_compat','probe','',PII[1],PII[1])
    monkeypatch.setenv('LLM_MODEL','other-test-model')
    llm.cached_json('openai_compat','probe','',PII[1],PII[1])
    assert len(http_model)==2


def test_public_outputs_journal_and_recheck(tmp_path,monkeypatch,http_model):
    import app.main as main
    importlib.reload(main)
    client=TestClient(main.app)
    corpus=tmp_path/'inputs';corpus.mkdir()
    source=corpus/'control.txt';source.write_bytes((ROOT/'fixtures/security/personal-data-control.txt').read_bytes())
    # Add a priority document so there is a concrete cross-document proposal.
    (corpus/'reference.txt').write_text('doc_id: REF\npriority_level: 1\n\n1.1 Масса изделия X: 12 кг.')
    monkeypatch.setattr(main,'CORPORA',{'control':corpus})
    response=client.post('/api/analyze',json={'corpus':'control','backend':'openai_compat'})
    assert response.status_code==200,response.text
    findings=[c for c in client.get('/api/conflicts').json() if c.get('target_claim') and c.get('proposed_value')]
    assert findings
    cf=findings[0]
    response=client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={
        'action':'accept','comment':'; '.join(PII),'user':PII[0]})
    assert response.status_code==200,response.text
    applied=client.post('/api/apply',json={})
    assert applied.status_code==200,applied.text
    assert_private(applied.text)
    for ep in ['/api/journal','/api/export/json','/api/export/html','/api/export/journal.csv']:
        r=client.get(ep);assert r.status_code==200,r.text
        assert_private(r.text)
    # Journal table and bindings contain no source contacts or original name.
    rows=main.store.conn.execute('SELECT * FROM decisions').fetchall()
    assert_private(json.dumps(rows,ensure_ascii=False))
    for output in applied.json()['results']:
        for kind,name in output['files'].items():
            r=client.get('/api/output/'+name);assert r.status_code==200
            if kind=='docx':
                with ZipFile(io.BytesIO(r.content)) as z:
                    for n in z.namelist():
                        if n.endswith('.xml'):assert_private(z.read(n).decode())
            else:assert_private(r.text)
    r=client.get('/api/export/docx');assert r.status_code==200
    with ZipFile(io.BytesIO(r.content)) as z:assert_private(z.read('word/document.xml').decode())
    before=len(http_model)
    result=client.post('/api/recheck',json={})
    assert result.status_code==200,result.text
    assert len(http_model)>before
    for body in http_model:assert_private(json.dumps(body,ensure_ascii=False))
    assert_private(json.dumps(main.store.decisions(),ensure_ascii=False))
    # Original evidence remains available only through the local document view.
    docs=client.get('/api/documents').json()
    original=client.get('/api/documents/PII-CONTROL').json()['text']
    assert all(value in original for value in PII)


@pytest.mark.parametrize('key,value', [('passport','4510123456'),('snils',12345678900),('author','Иванов И.И.'),
    ('phone','+1 (202) 555-0199'),('email','nested.control@example.org')])
def test_structured_metadata_fields_are_pseudonymized(key,value):
    g=privacy.Guard(b's'*32)
    safe=g.public({'metadata':{key:value}, 'copy':str(value)})
    assert str(value) not in json.dumps(safe,ensure_ascii=False)


def test_missing_secret_is_generated_locally_and_stable(tmp_path,monkeypatch):
    monkeypatch.delenv('PII_HMAC_SECRET')
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE',str(tmp_path))
    first=privacy.guard().redact(PII[1])
    privacy._guards.clear()
    assert privacy.guard().redact(PII[1])==first
    import os
    if os.name == 'nt':
        key = tmp_path / 'private/pii-hmac.key.dpapi'
        assert key.read_bytes() != privacy.secret()
        assert len(privacy.secret()) == 32
    else:
        key = tmp_path / 'private/pii-hmac.key'
        assert key.exists() and key.stat().st_mode & 0o077 == 0
        assert len(key.read_bytes()) == 32


def test_repeated_token_with_different_phone_format_preserves_source_offsets(monkeypatch,http_model):
    g=privacy.guard()
    first='+7 (912) 345-67-89';second='+7 912 345 67 89'
    text=f'Телефон {first}; число 12 кг.\nТелефон {second}; число 15 кг.'
    safe,mapping=g.redact_with_spans(text)
    assert g.redact(first)==g.redact(second)
    lines=safe.splitlines()
    response={'claims':[{'quote':line,'offset':safe.index(line),'value_text':value,'value_offset':line.index(value)}
                        for line,value in zip(lines,['12 кг','15 кг'])]}
    restored=g.restore_response(response,'prompt\nТекст:\n'+text)
    assert restored['claims'][0]['quote']==text.splitlines()[0]
    assert restored['claims'][1]['quote']==text.splitlines()[1]
    for c in restored['claims']:
        assert text[c['offset']:c['offset']+len(c['quote'])]==c['quote']


def test_recheck_failure_of_filter_never_sends(tmp_path,monkeypatch,http_model):
    import app.main as main
    importlib.reload(main)
    client=TestClient(main.app)
    monkeypatch.setattr(main,'CORPORA',{'control':ROOT/'fixtures/security'})
    assert client.post('/api/analyze',json={'corpus':'control','backend':'rules'}).status_code==200
    monkeypatch.setattr(privacy,'inspect_documents',lambda *_: (_ for _ in ()).throw(privacy.PrivacyError()))
    response=client.post('/api/recheck',json={})
    assert response.status_code==409
    assert not http_model


def test_recheck_loads_embedded_metadata_after_restart(tmp_path, monkeypatch, http_model):
    import docx
    import app.main as main

    importlib.reload(main)
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    person = 'Example Demo'
    doc = docx.Document()
    doc.core_properties.author = person
    doc.add_paragraph(f'1.1 {person}: Масса изделия X: 12 кг.')
    doc.save(inputs / 'test.docx')
    monkeypatch.setattr(main, 'CORPORA', {'control': inputs})
    client = TestClient(main.app)
    response = client.post('/api/analyze', json={'corpus': 'control', 'backend': 'openai_compat'})
    assert response.status_code == 200
    assert http_model
    assert person not in json.dumps(http_model, ensure_ascii=False)
    assert 'file_metadata' not in client.get('/api/documents').text
    doc.core_properties.author = 'Replacement Author'
    doc.save(inputs / 'test.docx')
    privacy._guards.clear()
    assert person not in client.get('/api/export/json').text
    privacy._guards.clear()
    http_model.clear()
    for path in llm.CACHE_DIR.glob('*.json'):
        path.unlink()
    response = client.post('/api/recheck', json={})
    assert response.status_code == 200
    assert http_model
    assert person not in json.dumps(http_model, ensure_ascii=False)
    assert person not in response.text


def test_pre_redaction_copy_must_be_regenerated(tmp_path):
    import app.main as main

    importlib.reload(main)
    main.OUTPUT.mkdir()
    old_copy = main.OUTPUT / 'legacy.txt'
    old_copy.write_text(PII[1], encoding='utf-8')
    main.store.add_edit('LEGACY', {'files': {'txt': old_copy.name}, 'applied': []})
    with TestClient(main.app) as client:
        assert not client.get('/api/journal').json()['edits'][0]['downloadable']
        assert client.get('/api/output/legacy.txt').status_code == 404


def test_uppercase_metadata_is_masked_but_counts_do_not_corrupt_text():
    g=privacy.Guard(b'x'*32)
    safe=g.public({'PASSPORT':4510123456,'SNILS':12345678900,'counts':{'EMAIL':1,'PHONE':2},'parameter':'12 кг'})
    assert '4510123456' not in json.dumps(safe) and '12345678900' not in json.dumps(safe)
    assert safe['parameter']=='12 кг'
    assert g.redact('Диаметр 25,4 мм')=='Диаметр 25,4 мм'


def test_legacy_journal_is_sanitized_on_open(tmp_path):
    from app.store import Store
    path=tmp_path/'legacy.db'
    db=Store(path)
    with db.conn:
        db.conn.execute('INSERT INTO decisions(fingerprint,action,comment,user,binding) VALUES (?,?,?,?,?)',
                        (PII[1],'reject',PII[1],PII[0],json.dumps({'context':[PII[1]],'decision':{'action':'reject','comment':PII[1]}})))
    db.conn.close()
    reopened=Store(path)
    rows=reopened.conn.execute('SELECT comment,user,binding,fingerprint FROM decisions').fetchall()
    assert_private(json.dumps(rows,ensure_ascii=False))
    binding=json.loads(rows[0][2]);assert 'hmac' in binding['context']
    reopened.conn.close()


def test_sensitive_document_ids_and_filenames_remain_usable(tmp_path,monkeypatch):
    import app.main as main
    importlib.reload(main)
    inputs=tmp_path/'sensitive-metadata';inputs.mkdir()
    (inputs/(PII[1]+'.txt')).write_text(f'doc_id: {PII[1]}\npriority_level: 4\n\n1.1 Масса изделия X: 15 кг.')
    (inputs/'reference.txt').write_text('doc_id: REF\npriority_level: 1\n\n1.1 Масса изделия X: 12 кг.')
    monkeypatch.setattr(main,'CORPORA',{'control':inputs})
    client=TestClient(main.app)
    response=client.post('/api/analyze',json={'corpus':'control','backend':'rules'})
    assert response.status_code==200,response.text
    assert_private(json.dumps(response.json()['run'],ensure_ascii=False))
    docs=client.get('/api/documents').json()
    masked=next(d for d in docs if d['doc_id']!='REF')
    assert masked['doc_id'].startswith('[PII_EMAIL_') and masked['filename'].endswith('.txt')
    cf=next(c for c in client.get('/api/conflicts').json() if c.get('proposed_value'))
    assert client.post(f"/api/conflicts/{cf['conflict_id']}/decision",json={'action':'accept'}).status_code==200
    r=client.post('/api/apply',json={});assert r.status_code==200,r.text
    assert_private(client.get('/api/journal').text)
    r=client.post('/api/recheck',json={});assert r.status_code==200,r.text
    assert r.json()['verification']['all_resolved']
