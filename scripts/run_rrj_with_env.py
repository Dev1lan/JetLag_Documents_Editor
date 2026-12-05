"""Read only allowlisted provider settings as data; never source a shell file or copy credentials."""
import argparse
import os
import shlex
import time
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))


def load_provider_env(path):
    allowed={'LLM_BASE_URL','LLM_MODEL','LLM_API_KEY','LLM_COLLECTION_BATCH_SIZE','LLM_BACKEND'}
    for line in Path(path).read_text('utf-8-sig').splitlines():
        line=line.strip()
        if not line or line.startswith('#'):continue
        if line.startswith('export '):line=line[7:]
        key,sep,value=line.partition('=')
        if sep and key.strip() in allowed:
            values=shlex.split(value,comments=True)
            if len(values)==1:os.environ[key.strip()]=values[0]


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--env',required=True);parser.add_argument('--output',required=True)
    parser.add_argument('--max-requests',type=int,default=120);parser.add_argument('--max-seconds',type=int,default=900)
    args=parser.parse_args();load_provider_env(args.env)
    # Some standalone macOS Python builds lack a usable default CA bundle.
    # Keep certificate verification enabled and use the installed public CA bundle.
    if not os.environ.get('SSL_CERT_FILE'):
        try:
            import certifi
            os.environ['SSL_CERT_FILE']=certifi.where()
        except ImportError:
            pass
    from app import llm
    from scripts.compare_rrj import compare
    original=llm._complete;started=time.monotonic();count=[0]
    def bounded(*a,**k):
        if count[0]>=args.max_requests or time.monotonic()-started>args.max_seconds:
            raise llm.ProviderUnavailable('Достигнут лимит контрольного прогона; анализ неполный')
        count[0]+=1
        return original(*a,**k)
    llm._complete=bounded
    import json
    result=compare(True)
    # Record reproducibility limits, not provider credentials or endpoint.
    result['limits']={'max_requests':args.max_requests,'max_seconds':args.max_seconds}
    p=Path(args.output);p.parent.mkdir(parents=True,exist_ok=True)
    p.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n','utf-8')
    print('Сравнение записано. Настройки и ключи не выведены.')
