"""Observed extraction gaps are review tasks, not precision/recall estimates."""
from collections import defaultdict
import re
from .english import is_english, comparison_attribute
from .extract import find_values
from .ingest import location_label


def observed_coverage(documents, claims):
    by_doc=defaultdict(list)
    for c in claims:
        if c.kind=='numeric':by_doc[c.doc_id].append(c)
    gaps=[];observed=confirmed=0
    for d in documents:
        for f in d.fragments:
            if f.is_header or not is_english(f.text):continue
            values=find_values(f.text)
            # Independent lexical observation catches units unsupported by the value parser.
            # This must run even when another measurement in the fragment was extracted.
            lexical = re.compile(r"(?<![\w./+-])(?:[+−-]?(?:\d+\s*/\s*\d+|(?:\d+(?:[.,]\d+)?|\.\d+)(?:[eE][+−-]?\d*)?))\s+(?:[|]\s*)?(?P<unit>[a-zA-Zµμ°%]+(?:\s*/\s*[a-zA-Z]+)?)(?![\w-])")
            for candidate in lexical.finditer(f.text):
                if any(v['start'] <= candidate.start() and candidate.end() <= v['end'] for v in values):
                    continue
                label=candidate['unit']
                if not (re.fullmatch(r"(?:[µμmkMG]?[AVWNH]|[mkMG]?Pa|[a-zA-Z]+/[a-zA-Z]+|kilowatts?|milliamperes?|amperes?)",label) or
                        re.search(r"\b(?:pressure|mass|current|power|length|diameter|speed|temperature)\b",f.text[:candidate.start()],re.I)
                        and label.casefold() not in {'and','or','is','of','for','to','the','in','at','after','before','during'}):
                    continue
                values.append({'start':candidate.start(),'bstart':candidate.start(),'end':candidate.end()})
            for v in values:
                observed+=1
                start=f.start+v['start'];end=f.start+v['end']
                if any(c.value_start<=start and end<=c.value_end for c in by_doc[d.doc_id]):
                    confirmed+=1;continue
                gaps.append({'doc_id':d.doc_id,'filename':d.filename,'location':location_label(f),
                             'clause':f.clause,'quote':f.text,'value':f.text[v['bstart']:v['end']],
                             'reason':'Найдена величина, но не подтверждено числовое требование. Уточните показатель и область применения.'})
    # Same identifier is a diagnostic anchor, not proof that two differently named objects are identical.
    groups=defaultdict(list)
    for c in claims:
        if c.kind=='numeric' and c.key_ids:
            code=re.sub(r'[^0-9a-zа-яё]','',c.key_ids.lower())
            groups[code,comparison_attribute(c)].append(c)
    names={d.doc_id:d.filename for d in documents}
    unresolved=[];seen=set()
    for (code,attr),members in groups.items():
        for i,a in enumerate(members):
            for b in members[i+1:]:
                if is_english(a.quote)==is_english(b.quote) or a.indicator_id==b.indicator_id:continue
                # Explicit, source-named systems distinguish reused codes (hydraulic P-1 vs fuel P-1).
                # These fields are set only from the entity, never from a guessed document context.
                if a.ontology_system and b.ontology_system and a.ontology_system != b.ontology_system:
                    continue
                key=tuple(sorted(((a.doc_id,a.quote_start),(b.doc_id,b.quote_start))))
                if key in seen:continue
                seen.add(key)
                unresolved.append({'code':code,'attribute':attr,
                    'reason':'Код объекта и параметр совпали, но названия не сопоставлены между языками. Нужна проверка объекта.',
                    'sources':[{'doc_id':c.doc_id,'filename':names.get(c.doc_id,''),'location':c.location,
                                'clause':c.clause,'quote':c.quote} for c in (a,b)]})
    return {'scope':'Наблюдаемые величины и коды, не оценка полноты всех требований',
            'observed_english_values':observed,'confirmed_english_values':confirmed,
            'unparsed_values':gaps,'unmatched_objects':unresolved,'needs_review':bool(gaps or unresolved)}


def review_tasks(coverage):
    tasks=list(coverage['unparsed_values'])
    for pair in coverage['unmatched_objects']:
        tasks.extend({**source,'reason':pair['reason']} for source in pair['sources'])
    unique={}
    for item in tasks:unique.setdefault((item['doc_id'],item['location'],item['reason']),item)
    return list(unique.values())
