"""Audit the latest user archive while retaining ancestry of the three original feature trees."""
from pathlib import Path
from hashlib import sha256
import argparse
import json
import subprocess

ROOT=Path(__file__).resolve().parents[1]
SOURCES={
    'feature/english-documents':'ff61247281f8d2d2bb903b1cdeb7b16ef639347b',
    'fix/bilingual-matching':'d544b8446f443adaac011204b192f90d4d007b8f',
    'feature/indicator-ontology':'cfe7625070776df16c086a398e0e1ef4e4ddbe87',
    'latest-user-archive':'7874d03041408da6bb5f57348850cfb20ff6cde9',
}
INTEGRATED_FILES={
    'app/detect.py':'Combined matching constraints; preserve ontology synonyms and distinguish object roles.',
    'app/pipeline.py':'Ontology annotation and extraction-coverage diagnostics both run.',
    'static/app.js':'Ontology navigation and coverage warning retained; persisted decision highlights and tree-return controls added.',
    'app/extract.py':'Explicit Russian electric-current compound with dimension check.',
    'app/nlp.py':'Explicit fraction attribute restricted to percent dimension.',
    'app/english.py':'Whole numeric literals, condition polarity, strict and compound bounds, prose status extraction.',
    'app/units.py':'Additional English units and pressure-rate dimensions; reject partial compound units.',
    'app/coverage.py':'Independent lexical observation retained; explicitly different source-named systems distinguish reused equipment codes.',
    'app/indicator_flow.py':'Reject truncated model values and preserve literal conditions and strict boundaries.',
    'app/ingest.py':'Preserve XLSX cell positions and explicit parameter/value/unit headers.',
    'static/index.html':'Integrate handoff controls and illustration while retaining ontology markup and scripts.',
    'static/theme.js':'Use the handoff theme button with persisted preference and accessible state.',
    'static/ontology.js':'Single all-indicators control, compact full-title labels and return to saved tree navigation state.',
    'static/ui-refinements.css':'Persisted decision styles, compact labels and sticky return control.',
    'scripts/check_integration.py':'Audit the latest archive baseline and retain original feature ancestry.',
    'scripts/defense_browser.cjs':'Adapt theme checks to the new button while retaining system-theme and review/copy/recheck acceptance.',
    'scripts/ontology_browser.cjs':'Adapt theme checks to the new button while retaining ontology source/edit/search/reset acceptance.',
}


def git(*args):return subprocess.check_output(['git',*args],cwd=ROOT)
def names(*args):return {n for n in git(*args).decode().split('\0') if n}


def audit():
    files=set().union(*(names('ls-tree','-rz','--name-only',ref) for ref in SOURCES.values()))
    missing=[];unexpected=[];exact=[];integrated=[]
    for name in sorted(files):
        path=ROOT/name
        if not path.is_file():missing.append(name);continue
        actual=sha256(path.read_bytes()).hexdigest()
        ref=SOURCES['latest-user-archive']
        expected=sha256(git('show',ref+':'+name)).hexdigest()
        if actual==expected:
            exact.append(name)
        elif name in INTEGRATED_FILES:
            integrated.append({'path':name,'sha256':actual,'reason':INTEGRATED_FILES[name]})
        else:
            unexpected.append(name)
    ancestors={name:subprocess.run(['git','merge-base','--is-ancestor',ref,'HEAD'],cwd=ROOT).returncode==0
               for name,ref in SOURCES.items()}
    return {'checked_commit':git('rev-parse','HEAD').decode().strip(),'sources':SOURCES,
            'source_file_count':len(files),'exact_files':len(exact),'integrated_files':integrated,
            'source_tests_preserved':all(name in exact for name in files if name.startswith('tests/')),
            'missing_files':missing,'unexpected_changes':unexpected,'all_sources_are_ancestors':all(ancestors.values()),
            'source_ancestry':ancestors,'passed':not missing and not unexpected and all(ancestors.values())}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--output',type=Path,default=Path('workspace/integration-audit.json'))
    args=parser.parse_args();data=audit();args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n','utf-8')
    print(json.dumps({k:data[k] for k in ['passed','source_file_count','exact_files','source_tests_preserved','missing_files','unexpected_changes','all_sources_are_ancestors']},ensure_ascii=False))
    raise SystemExit(0 if data['passed'] else 1)
