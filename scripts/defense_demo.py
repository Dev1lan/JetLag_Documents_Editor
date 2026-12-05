"""Repeatable acceptance for remaining-work items 4–6; actual API, actual downloads, no model mock."""
import argparse
import hashlib
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from app import main, privacy
from app.pipeline import ROOT
from app.store import Store


def exercise(output):
    output=Path(output);output.mkdir(parents=True,exist_ok=True)
    database=Store(output/'demo.sqlite')
    saved=(main.store,main.OUTPUT,main.CORPORA)
    main.store=database;main.OUTPUT=output/'copies';main.CORPORA={**main.CORPORA,'demo':ROOT/'fixtures/demo'}
    originals={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'fixtures/demo').glob('*.txt')}
    steps=[]
    def post(client,path,data=None):
        r=client.post('/api/'+path,json=data or {});r.raise_for_status();return r.json()
    try:
        with TestClient(main.app) as client:
            analyzed=post(client,'analyze',{'corpus':'demo','backend':'rules','analysis_date':'2026-12-05',
                'reference':{'filename':'01-reference.txt','clause':'3.2','confirmed':True}})
            cards=client.get('/api/conflicts').json()
            automatic=[c for c in cards if c['rule_applied']=='operator_reference']
            assert len(automatic)==2 and all(c['proposed_value']=='12 месяцев' for c in automatic)
            assert any(c['expert_required'] for c in cards)
            steps.append({'step':'five_txt','result':'passed','automatic_proposals':2,'expert_questions':sum(c['expert_required'] for c in cards)})
            for c in automatic:post(client,f"conflicts/{c['conflict_id']}/decision",{'action':'accept'})
            assert client.post('/api/recheck',json={}).status_code==409
            copies=post(client,'apply')['results']
            for item in copies:
                for name in item['files'].values():assert client.get('/api/output/'+name).status_code==200
            # Re-enter via the persistent journal, without relying on the apply modal.
            journal=client.get('/api/journal').json()
            for item in journal['edits']:
                assert item['downloadable']
                for name in item['files'].values():assert client.get('/api/output/'+name).status_code==200
            checked=post(client,'recheck')['verification']
            assert checked['remaining']>=1 and not checked['all_resolved']
            steps.append({'step':'approve_download_recheck','result':'passed','copies':len(copies),'remaining':checked['remaining']})
            (output/'demo-report.html').write_text(client.get('/api/export/html').text,'utf-8')
            post(client,'analyze',{'corpus':'RRJ-95','backend':'rules','analysis_date':'2026-12-05'})
            findings=client.get('/api/export/json').json()['findings']
            assert findings and all(f['quote_a'] and f['quote_b'] for f in findings)
            metrics=client.get('/api/metrics').json();assert metrics['applicable']
            (output/'rrj-report.html').write_text(client.get('/api/export/html').text,'utf-8')
            steps.append({'step':'rrj_sources','result':'passed','findings':len(findings),'annotation_cases':len(metrics['rows'])})
            (output/'acceptance.json').write_text(json.dumps(privacy.public({'steps':steps,'qwen':'See separate live comparison; this API demo uses rules.'}),ensure_ascii=False,indent=2)+'\n','utf-8')
        assert originals=={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (ROOT/'fixtures/demo').glob('*.txt')}
        return steps
    finally:
        main.store,main.OUTPUT,main.CORPORA=saved;database.conn.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',default='workspace/defense-demo')
    args=parser.parse_args();print(json.dumps(exercise(args.output),ensure_ascii=False))
