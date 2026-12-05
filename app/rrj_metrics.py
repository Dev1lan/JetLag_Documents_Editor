"""Metrics for a versioned, explicitly partial annotation; never score unlabelled pairs as negatives."""
import json
from pathlib import Path

ANNOTATIONS = Path(__file__).resolve().parents[1] / 'data/evaluation/rrj95.json'


def evaluate_rrj(documents, claims, conflicts, run, annotation_path=ANNOTATIONS):
    gt = json.loads(Path(annotation_path).read_text('utf-8'))
    dm = {d['doc_id']: d for d in documents}
    for expected in gt['documents']:
        doc = dm.get(expected['doc_id'])
        if not doc or doc.get('sha256') != expected['sha256']:
            return {'applicable':False,'reason':'Нужны те же шесть документов RRJ‑95: состав или контрольные суммы отличаются.'}
    if len(dm) != len(gt['documents']) or run.get('analysis_date') != gt['analysis_date']:
        return {'applicable':False,'reason':'Разметка относится к шести документам RRJ‑95 на дату 05.12.2026.'}
    for case in gt['cases']:
        for anchor in case['sources'] + case.get('support',[]):
            if dm[anchor['doc_id']]['text'][anchor['start']:anchor['end']] != anchor['quote']:
                return {'applicable':False,'reason':'Цитаты разметки не совпали с текущими текстами.'}
    cm = {c['claim_id']:c for c in claims}
    def side(c, anchor):
        if not c or c['doc_id'] != anchor['doc_id']:
            return False
        # Full-text overlap keeps matching independent of generated claim IDs and quote boundaries.
        return c.get('quote_start',-1) < anchor['end'] and c.get('quote_end',-1) > anchor['start']
    def match(f, case):
        a,b = cm.get(f.get('claim_a')), cm.get(f.get('claim_b'))
        x,y = case['sources']
        return (side(a,x) and side(b,y)) or (side(a,y) and side(b,x))
    rows=[];covered=set();tp=fp=fn=0
    for case in gt['cases']:
        hits=[f for f in conflicts if match(f,case)]
        covered.update(f['conflict_id'] for f in hits)
        real=[f for f in hits if not f.get('is_info')]
        positive=case['expected_outcome'] in ('conflict','expert')
        tp += bool(positive and real);fn += bool(positive and not real);fp += bool(not positive and real)
        expected=case['expected_outcome']
        action=('expert' if any(f.get('expert_required') for f in real) else 'conflict' if real
                else 'info' if hits else 'not_reported')
        rows.append({**case,'found':[f['conflict_id'] for f in hits], 'observed_outcome':action,
                     'outcome_ok':action==expected if expected!='compatible' else not real,
                     'rule_ok':any(f['rule_applied']==case['expected_rule'] for f in hits),
                     'false_positive':bool(not positive and real), 'missed':bool(positive and not real)})
    return {'applicable':True,'dataset_id':gt['dataset_id'],'dataset_title':gt['title'],
            'coverage':gt['coverage'],'review_status':gt['review_status'],'description':gt['description'],
            'backend':run.get('backend'),'model':run.get('model'),
            'llm_catalog_count':run.get('workflow',{}).get('catalog_count'), 'llm_mentions':run.get('workflow',{}).get('mentions'), 'analysis_date':run['analysis_date'],
            'duration_s':run.get('duration_s'),'complete':run.get('workflow',{}).get('complete',False),
            'precision':tp/(tp+fp) if tp+fp else None,'recall':tp/(tp+fn) if tp+fn else None,
            'outcomes_correct':sum(r['outcome_ok'] for r in rows),'case_count':len(rows),
            'tp':tp,'fp':fp,'fn':fn,'rows':rows,'unlabelled_findings':[f['conflict_id'] for f in conflicts if f['conflict_id'] not in covered],
            'confirmed_conflict_count':sum(c['expected_outcome']=='conflict' for c in gt['cases']),
            'metric_scope':'Обнаружение требующих проверки расхождений на размеченных парах, не качество на всём корпусе'}
