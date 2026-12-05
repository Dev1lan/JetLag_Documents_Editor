"""Run equal inputs through rules and optionally a configured Qwen provider; no fabricated AI results."""
import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.pipeline import ROOT, run_pipeline, list_corpus
from app.rrj_metrics import evaluate_rrj
from app import llm, privacy


def compare(include_qwen=False):
    paths=list_corpus(ROOT/'data/open')[:6]
    records=[]
    for backend in ['rules'] + (['openai_compat'] if include_qwen else []):
        if not llm.available_backends().get(backend):
            records.append({'backend':backend,'status':'not_configured'});continue
        result=run_pipeline(paths,backend=backend,analysis_date='2026-12-05')
        workflow=result['run'].get('workflow',{})
        transport=workflow.get('transport',{})
        diagnostics={'error_count':len(workflow.get('errors',[])), 'error_stages':[e.get('stage') for e in workflow.get('errors',[])],
                     'requests':[{'status':q.get('status'),'duration_s':q.get('duration_s')} for q in transport.get('requests',[])],
                     'catalog_count':workflow.get('catalog_count'), 'mentions':workflow.get('mentions'), 'discovery_calls':workflow.get('discovery_calls'), 'collection_calls':workflow.get('collection_calls'), 'cache_hits':transport.get('cache_hits'), 'dropped':workflow.get('dropped',0), 'input_tokens':transport.get('input_tokens'),
                     'output_tokens':transport.get('output_tokens')}
        # Error classification is allowlisted: never publish raw exception text, credentials or endpoints.
        markers=['CERTIFICATE_VERIFY_FAILED','401','403','404','429','502','503','504','nodename','timed out']
        diagnostics['failure_codes']=sorted({m for e in workflow.get('errors',[]) for m in markers if m in str(e.get('error',''))})
        records.append({'backend':backend,'status':'completed' if workflow.get('complete') else 'incomplete',
                        'diagnostics':diagnostics,'metrics':evaluate_rrj(
            result['documents'],result['claims'],result['conflicts'],result['run'])})
    if not include_qwen:
        records.append({'backend':'openai_compat','status':'not_run','reason':'Живой прогон Qwen не запрошен.'})
    return privacy.public({'generated_at':datetime.now(timezone.utc).isoformat(),'runs':records,
        'note':'Разметка частичная, по текстовым копиям; требуется предметная экспертная проверка. Кэш LLM используется штатно; это не холодный замер.'})


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--qwen',action='store_true');parser.add_argument('--output',required=True)
    args=parser.parse_args();p=Path(args.output);p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(compare(args.qwen),ensure_ascii=False,indent=2)+'\n','utf-8')
    print(f'Результаты записаны: {p}')
