"""Download the five public EASA sources named in the assignment and make traceable text copies."""
from __future__ import annotations
import argparse
import hashlib
import json
import ssl
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.ingest import load_document

CODES=('2021-0020','2021-0213','2022-0064','2022-0201','2024-0053')


def prepare(originals: Path, corpus: Path):
    corpus.mkdir(parents=True,exist_ok=True)
    rows=json.loads((originals/'sources.json').read_text('utf-8'))
    for row in rows:
        path=originals/row['file']
        if hashlib.sha256(path.read_bytes()).hexdigest()!=row['sha256']:raise ValueError('PDF hash mismatch')
        d=load_document(path,'EASA-'+row['id'])
        header={'doc_id':d.doc_id,'title':'EASA AD '+row['id'],'doc_type':'normative','doc_code':d.doc_code,
                'version_date':d.version_date,'effective_date':d.effective_date,'source_url':row['source_url'],
                'retrieved':row['retrieved_at'],'created_for_testing':'false'}
        text='\n'.join(f'{k}: {v}' for k,v in header.items())+'\n\n'+d.text
        name=row['id']+'.txt';(corpus/name).write_text(text,'utf-8')
        row['text_file']=name;row['text_sha256']=hashlib.sha256(text.encode()).hexdigest()
    (corpus/'sources.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2)+'\n','utf-8')
    return rows


def download(output: Path):
    output.mkdir(parents=True,exist_ok=True)
    try:
        import certifi
        context=ssl.create_default_context(cafile=certifi.where())
    except ImportError:context=ssl.create_default_context()
    rows=[]
    for code in CODES:
        name='EASA_AD_'+code.replace('-','_')+('_superseded' if code!='2024-0053' else '')+'.pdf'
        url='https://ad.easa.europa.eu/blob/'+name+'/AD_'+code+'_1'
        with urllib.request.urlopen(url,context=context,timeout=30) as response:data=response.read(10_000_001)
        if len(data)>10_000_000 or not data.startswith(b'%PDF'):raise ValueError('Expected a PDF up to 10 MB')
        (output/name).write_bytes(data)
        rows.append({'id':code,'file':name,'source_url':'https://ad.easa.europa.eu/ad/'+code,'pdf_url':url,
                     'sha256':hashlib.sha256(data).hexdigest(),'retrieved_at':datetime.now(timezone.utc).isoformat()})
    (output/'sources.json').write_text(json.dumps(rows,indent=2)+'\n','utf-8')


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--originals',type=Path,default=Path('workspace/easa-originals'))
    parser.add_argument('--corpus',type=Path,default=Path('data/english/easa'));parser.add_argument('--download',action='store_true')
    args=parser.parse_args()
    if args.download:download(args.originals)
    print('Prepared',len(prepare(args.originals,args.corpus)),'English documents with source hashes.')
