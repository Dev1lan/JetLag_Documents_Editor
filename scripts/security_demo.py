"""Offline acceptance demo: fake HTTP provider, real pipeline/API/cache/export paths."""
from pathlib import Path
from contextlib import ExitStack
import argparse
import io
import json
import os
import re
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def demonstrate():
    from fastapi.testclient import TestClient
    from app import llm, main, privacy
    from app.pipeline import run_pipeline, list_corpus
    from app.export import export_json
    from app.metrics import evaluate
    from app.store import Store
    controls=['Иванов Иван Иванович','pii.control@example.org','+7 (912) 345-67-89','4510 123456','123-456-789 00']
    requests=[]
    def clean(text):
        assert all(value not in text for value in controls), 'Synthetic PII leak'
    def provider(request,timeout=None):
        body=json.loads(request.data);clean(json.dumps(body,ensure_ascii=False));requests.append(body)
        user=body['messages'][-1]['content']
        if 'Составь каталог' in user:
            data={'indicators':[{'name':'Масса изделия X','entity':'изделие X','attribute':'масса','units':['кг'],'value_type':'numeric'}]}
        elif '\nТекст:\n' in user:
            text=user.split('\nТекст:\n',1)[1];rows=[]
            for line in text.splitlines():
                match=re.search(r'(?:Масса|масса) изделия X: (\d+ кг)\.',line)
                if match:
                    rows.append({'quote':line,'offset':text.index(line),'value_text':match.group(1),
                                 'value_offset':line.index(match.group(1)),'condition_known':True})
            data={'claims':rows}
        else:
            data={'contradiction':'unclear','conflict':False,'reason':'Offline test provider'}
        return io.BytesIO(json.dumps({'choices':[{'message':{'content':json.dumps(data,ensure_ascii=False)}}]}).encode())
    with TemporaryDirectory(prefix='sprint2-proof-') as temp, ExitStack() as cleanup, patch.dict(os.environ,{
        'SBORSHCHIK_WORKSPACE':temp,'LLM_BASE_URL':'https://offline.invalid/v1','LLM_MODEL':'offline-test-model',
        'LLM_ANALYSIS_STRATEGY':'full'}):
        with patch.object(llm,'CACHE_DIR',Path(temp)/'cache'),patch.object(llm.urllib.request,'urlopen',provider):
            workspace = Path(temp)
            store = Store(workspace / "sborshchik.db")
            cleanup.callback(store.conn.close)
            cleanup.enter_context(patch.object(main, "store", store))
            cleanup.enter_context(patch.object(main, "OUTPUT", workspace / "output"))
            cleanup.enter_context(patch.object(main, "UPLOADS", workspace / "uploads"))
            client=cleanup.enter_context(TestClient(main.app))
            files=[('files',('control.txt',(ROOT/'fixtures/security/personal-data-control.txt').read_bytes(),'text/plain')),
                   ('files',('reference.txt',b'doc_id: REF\npriority_level: 1\n\n1.1 '+ 'Масса изделия X: 12 кг.'.encode(),'text/plain'))]
            uploaded=client.post('/api/upload',files=files);uploaded.raise_for_status()
            spec={'corpus':uploaded.json()['corpus'],'backend':'openai_compat','analysis_date':'2026-12-05'}
            response=client.post('/api/analyze',json=spec);response.raise_for_status()
            finding=next(c for c in client.get('/api/conflicts').json() if c.get('target_claim') and c.get('proposed_value') and not c.get('is_info'))
            decision=client.post(f"/api/conflicts/{finding['conflict_id']}/decision",json={'action':'accept','comment':'; '.join(controls),'user':controls[0]})
            decision.raise_for_status()
            applied=client.post('/api/apply',json={});applied.raise_for_status();clean(applied.text)
            exports={}
            for route in ('json','html','journal.csv','docx'):
                r=client.get('/api/export/'+route);r.raise_for_status()
                if route=='docx':
                    with ZipFile(io.BytesIO(r.content)) as z:
                        for name in z.namelist():
                            if name.endswith('.xml'):clean(z.read(name).decode())
                else:clean(r.text)
                exports[route]=True
            for item in applied.json()['results']:
                for kind,name in item['files'].items():
                    r=client.get('/api/output/'+name);r.raise_for_status()
                    if kind=='docx':
                        with ZipFile(io.BytesIO(r.content)) as z:
                            for member in z.namelist():
                                if member.endswith('.xml'):clean(z.read(member).decode())
                    else:clean(r.text)
            rechecked=client.post('/api/recheck',json={});rechecked.raise_for_status()
            clean(client.get('/api/journal').text)
            clean(json.dumps(main.store.conn.execute('SELECT * FROM decisions').fetchall(),ensure_ascii=False))
            for path in llm.CACHE_DIR.glob('*.json'):clean(path.read_text())
            count=len(requests)
            with patch.object(privacy,'inspect_documents',side_effect=privacy.PrivacyError()):
                blocked=client.post('/api/analyze',json=spec)
                blocked_recheck=client.post('/api/recheck',json={})
            assert blocked.status_code==400 and blocked_recheck.status_code==409 and len(requests)==count
            golden=run_pipeline(list_corpus(ROOT/'data/synthetic'),backend='rules',analysis_date='2026-12-05')
            metrics=evaluate(ROOT/'data/ground_truth.json',golden['documents'],golden['claims'],golden['conflicts'])
            golden_findings=export_json({**golden,'decisions':[],'edits':[]})['findings']
            result={'provider':'offline HTTP substitute; no external network',
                    'checks':{'http_requests':True,'cache':True,'journal_storage':True,'public_exports':exports,
                              'public_copies':True,'recheck':True,'fail_closed_initial':True,'fail_closed_recheck':True},
                    'request_count':len(requests), 'sanitized_request_example':requests[0],
                    'local_originals_preserved':all(v in client.get('/api/documents/PII-CONTROL').json()['text'] for v in controls),
                    'recheck_remaining':rechecked.json()['verification']['remaining'],
                    'golden_metrics':{k:metrics[k] for k in ('precision','recall','f1','rule_accuracy')},
                    'golden_findings':golden_findings}
            clean(json.dumps(result,ensure_ascii=False))
            return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    result=demonstrate();args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),'utf-8')
    print('PASS: requests, cache, journal, exports, copies, recheck, fail-closed; Golden Set checked')
