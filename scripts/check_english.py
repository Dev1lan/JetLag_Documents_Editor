"""Reproducible English smoke check. Network only with explicit --qwen."""
import argparse
import json
import os
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def check(qwen=False):
    from app import llm
    from app.pipeline import run_pipeline
    with TemporaryDirectory() as tmp:
        paths=[]
        for i,text in enumerate(['Mass of pump P-1 is 1 kg.','Масса насоса P-1 — 2 кг.']):
            p=Path(tmp)/f'{i}.txt';p.write_text(text,'utf-8');paths.append(p)
        old_cache=llm.CACHE_DIR;old_complete=llm._complete
        llm.CACHE_DIR=Path(tmp)/'cache'
        count=0;started=time.monotonic()
        def bounded(*a,**k):
            nonlocal count
            if count>=12 or time.monotonic()-started>180:raise llm.ProviderUnavailable('Лимит проверочного прогона')
            count+=1
            return old_complete(*a[:3],timeout=25)
        llm._complete=bounded
        try:
            result=run_pipeline(paths,backend='openai_compat' if qwen else 'rules',analysis_date='2026-12-05')
            w=result['run']['workflow'];transport=w.get('transport',{})
            return {'backend':result['run']['backend'],'model':result['run'].get('model'),
                    'duration_s':result['run']['duration_s'],'catalog_count':w.get('catalog_count'),
                    'mentions':w.get('mentions'),'complete':w.get('complete'),
                    'http_statuses':[x.get('status') for x in transport.get('requests',[])],
                    'input_tokens':transport.get('input_tokens'),'output_tokens':transport.get('output_tokens'),
                    'errors_count':len(w.get('errors',[])),
                    'llm_claims':sum(c.get('source')=='llm-catalog' for c in result['claims']),
                    'conflicts':len(result['conflicts']),'test':'synthetic RU–EN mass pair; empty cache'}
        finally:llm.CACHE_DIR=old_cache;llm._complete=old_complete


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--qwen',action='store_true');parser.add_argument('--env')
    parser.add_argument('--output',type=Path,default=Path('workspace/english-check.json'));args=parser.parse_args()
    if args.env:
        from scripts.run_rrj_with_env import load_provider_env
        load_provider_env(args.env)
    if args.qwen:
        import certifi
        os.environ.setdefault('SSL_CERT_FILE',certifi.where())
    result=check(args.qwen);args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n','utf-8')
    print(json.dumps(result,ensure_ascii=False))
    if not result['complete'] or result['conflicts']!=1 or args.qwen and result['llm_claims']!=2:sys.exit(1)
