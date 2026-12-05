"""English technical extraction with literal source anchors and bounded bilingual vocabulary.

No document translation is substituted for the original. Unknown terminology stays distinct.
"""
from __future__ import annotations
import re
from . import nlp

# Canonical keys only; display names and source text remain untouched.
WORDS = {
    'pump':'насос', 'pumps':'насос', 'hydraulic':'гидравлический', 'hydraulics':'гидросистема',
    'filter':'фильтр', 'filters':'фильтр', 'engine':'двигатель', 'engines':'двигатель',
    'rotor':'ротор', 'shaft':'вал', 'oil':'масло', 'fuel':'топливо', 'fluid':'жидкость',
    'brake':'тормоз', 'brakes':'тормоз', 'wheel':'колесо', 'valve':'клапан', 'valves':'клапан',
    'bearing':'подшипник', 'aeroplane':'судно', 'aeroplanes':'судно', 'aircraft':'судно', 'system':'система', 'systems':'система',
    'pressure':'давление', 'temperature':'температура', 'mass':'масса', 'weight':'масса',
    'length':'длина', 'diameter':'диаметр', 'clearance':'зазор', 'thickness':'толщина',
    'width':'ширина', 'height':'высота', 'volume':'объем', 'torque':'момент', 'voltage':'напряжение',
    'current':'ток', 'power':'мощность', 'frequency':'частота', 'speed':'скорость', 'wear':'износ',
    'interval':'интервал', 'intervals':'интервал', 'periodicity':'периодичность', 'duration':'продолжительность',
    'time':'время', 'life':'ресурс', 'limit':'предел', 'inspection':'осмотр', 'inspect':'осмотр',
    'inspections':'осмотр', 'check':'контроль', 'checks':'контроль', 'checking':'контроль',
    'replacement':'замена', 'replace':'замена', 'lubrication':'смазка', 'maintenance':'обслуживание',
    'operating':'рабочий', 'nominal':'номинальный', 'rated':'номинальный',
    'maximum':'максимальный', 'minimum':'минимальный', 'normal':'штатный', 'emergency':'аварийный',
    'after':'после', 'before':'перед', 'during':'при', 'under':'при', 'when':'при', 'if':'если',
    'except':'кроме', 'unless':'кроме', 'cold':'холодный', 'hot':'горячий', 'operation':'эксплуатация',
    'status':'состояние', 'material':'материал', 'mode':'режим', 'service':'эксплуатация',
}
# Reviewed technical terms. Unknown words remain in identity keys instead of being discarded.
WORDS.update({
    'gas':'газ', 'receiver':'ресивер', 'receivers':'ресивер', 'tank':'бак', 'tanks':'бак',
    'reservoir':'резервуар', 'reservoirs':'резервуар', 'tube':'трубка', 'tubes':'трубка',
    'rod':'шток', 'rods':'шток', 'motor':'двигатель', 'motors':'двигатель',
    'spring':'пружина', 'springs':'пружина', 'bolt':'болт', 'bolts':'болт',
    'carriage':'каретка', 'carriages':'каретка', 'heater':'нагреватель', 'heaters':'нагреватель',
    'module':'модуль', 'modules':'модуль', 'unit':'блок', 'units':'блок',
    'assembly':'узел', 'assemblies':'узел', 'actuator':'привод', 'actuators':'привод',
    'handle':'рукоятка', 'handles':'рукоятка', 'mixture':'смесь', 'mixtures':'смесь',
    'impurity':'примесь', 'impurities':'примесь', 'radial':'радиальный', 'axial':'осевой',
    'compression':'сжатие', 'force':'усилие', 'tightening':'затяжка', 'travel':'перемещение',
    'rotational':'вращение', 'rotation':'поворот', 'supply':'питание', 'concentration':'концентрация',
    'fraction':'доля', 'angle':'угол', 'number':'количество', 'count':'количество',
    'warm-up':'прогрев', 'warmup':'прогрев', 'start-up':'запуск', 'startup':'запуск',
    'compressor':'компрессор', 'turbine':'турбина', 'sensor':'датчик', 'sensors':'датчик',
    'cable':'кабель', 'housing':'корпус', 'seal':'уплотнение', 'piston':'поршень',
    'cylinder':'цилиндр', 'gearbox':'редуктор', 'circuit':'цепь', 'relay':'реле',
    'fan':'вентилятор', 'connector':'разъем', 'drive':'привод',
    'cooling':'охлаждение', 'load':'нагрузка', 'heating':'нагрев',
    'shutdown':'остановка', 'shut-down':'остановка', 'flow':'расход',
})
ATTRIBUTE_PHRASES = {
    'rotation speed':'частота', 'rotational speed':'частота', 'rotation frequency':'частота', 'flow rate':'расход',
    'tightening torque':'момент затяжки', 'compression force':'усилие',
    'number of cycles':'количество', 'cycle count':'количество', 'warm-up duration':'продолжительность',
}

STOP = set('the a an of for to is are be been being shall must should may can will it its this that these those '
           'has have with and or every each once per at than no not more less exceeding required permitted '
           'prohibited allowed mandatory optional interval'.split())
# Bound words are removed from entity keys, never from the source text/condition.
ENTITY_STOP = STOP | {'least','most','up','from','between','within','on','in','by','maximum','minimum',
                      'inspection','check','inspect','replacement','replace','control','periodic','periodically','rate','within','following','greater','higher','lower','below','above','exceed','exceeds','exceeding','equal','equals','equaling','approximately','shall','must'}
ATTRS = {k: nlp.ATTRIBUTES.get(v, v) for k,v in WORDS.items() if v in nlp.ATTRIBUTES}
ATTRS.update({'interval':'периодичность','periodicity':'периодичность','life':'ресурс','flow':'расход',
              'status':'состояние','material':'материал','mode':'режим'})
MODIFICATION = re.compile(r'\b(?i:modification|variant|model)\s+([A-ZА-Я0-9][A-Za-zА-Яа-я0-9-]*)\b')
CONDITION = re.compile(r'\b(?:if|when|unless|except(?:\s+for)?|not\s+during|without|after|before|during|under|at\s+temperatures?)\b',re.I)
MODALS = [
    ('may_not',r'\b(?:need\s+not|not\s+required|not\s+mandatory|optional)\b'),
    ('prohibited',r'\b(?:no\s+(?:person|operator)\s+may|shall\s+not|must\s+not|may\s+not|prohibited|not\s+permitted|not\s+allowed)\b'),
    ('must',r'\b(?:shall|must|required|mandatory)\b'),
    ('may',r'\b(?:may|permitted|allowed)\b'),
]


def language(text):
    """Fragment/document script label, not a promise of coverage of arbitrary Latin languages."""
    cyr=len(re.findall(r'[А-Яа-яЁё]',text));lat=len(re.findall(r'[A-Za-z]',text))
    if not cyr and not lat:return 'und'
    if cyr and lat and min(cyr,lat)/(cyr+lat)>=.2:return 'mixed'
    return 'en' if lat>cyr else 'ru'


def is_english(text):
    # English prose can include Cyrillic equipment IDs. Russian prose with SI symbols stays Russian.
    return language(text)=='en'


def canonical_tokens(text, *, entity=False):
    result=[]
    for token,_,_ in nlp.tokens(text):
        low=token.lower().replace('ё','е')
        if low in (ENTITY_STOP if entity else STOP):continue
        result.extend(nlp.expand_lemmas(token))
    return sorted(set(x for x in result if x not in nlp.STOP and not re.fullmatch(r'\d+(?:[.,]\d+)?',x)))


def attribute(text, dim=None):
    if dim == 'pressure_rate' and re.search(r'\bpressure\b', text, re.I):
        return 'скорость изменения давления'
    for phrase, canon in ATTRIBUTE_PHRASES.items():
        if re.search(r'\b'+re.escape(phrase)+r'\b',text,re.I) and nlp.attr_fits(canon,dim):
            return canon
    for token,_,_ in nlp.tokens(text):
        low=token.lower()
        if low in ATTRS and nlp.attr_fits(ATTRS[low],dim):return ATTRS[low]
        canon=nlp.lemma(token)
        if canon in nlp.ATTRIBUTES and nlp.attr_fits(nlp.ATTRIBUTES[canon],dim):return nlp.ATTRIBUTES[canon]
    return text.casefold().strip()


def modality(text):
    for name,pattern in MODALS:
        if re.search(pattern,text,re.I):return name
    return ''


def scope(text):
    """Return literal condition spans and modification; keep unparsed conditions for expert review."""
    spans=[]
    # Leading conditional ends at comma; trailing conditional extends to sentence end.
    for match in CONDITION.finditer(text):
        end=text.find(',',match.end())
        if end<0:end=len(text)
        spans.append((match.start(),end))
    return spans, (MODIFICATION.search(text).group(1).upper() if MODIFICATION.search(text) else '')


def _subject(text):
    text=re.sub(r'^\s*(?:(?:paragraph|section|clause)\s+)?\d+(?:\.\d+)*[.)]?\s*','',text,flags=re.I)
    text=MODIFICATION.sub('',text)
    text=re.sub(r'\bfor\s*$','',text,flags=re.I)
    return text.strip(' ,;:—–-|\t')


def extract_english(doc,fr):
    from .extract import Claim,find_values,_interval,value_display,id_key,_header_unit_values
    from .ingest import location_label
    s=fr.text
    common=dict(doc_id=doc.doc_id,frag_id=fr.frag_id,location=location_label(fr),clause=fr.clause,
                line_no=fr.line_no,quote=s,quote_start=fr.start,quote_end=fr.end,context=fr.paragraph,section=fr.section)
    term=re.match(r'^\s*(?:\d+(?:\.\d+)*[.)]?\s+)?([A-Za-z][A-Za-z -]{1,70}?)\s+(?:means|is defined as)\s+(.{8,})$',s,re.I)
    if term and term.group(1).strip().lower() not in {'this','it','that'}:
        name,definition=term.group(1).strip(),term.group(2)
        return [Claim('',kind='term',attribute='определение термина',attribute_surface=name,
                      entity=name,name=f'Термин «{name}»',key_attr='термин',key_entity=canonical_tokens(name),
                      definition=definition.rstrip('.'),value_raw=definition,
                      value_start=fr.start+term.start(2),value_end=fr.start+term.end(2),
                      value_type='text',dim='text',value_display=definition.rstrip('.'),**common)]
    spans,mod=scope(s)
    condition='; '.join(s[a:b].strip(' ,.') for a,b in spans)
    condkeys=canonical_tokens(condition)
    # Scope in a preceding paragraph/heading must not silently disappear.
    inherited=fr.paragraph[:max(0,fr.paragraph.find(s))] if s in fr.paragraph else ''
    known=not(bool(CONDITION.search(inherited)) and not condition)
    if re.search(r'\b(?:should|recommended|whichever|earlier|later)\b',s,re.I):known=False
    if len(find_values(s)) > 1 and re.search(r'\bor\b',s,re.I):known=False
    if condition and re.search(r'\d|\b(?:and|or)\b',condition,re.I):known=False
    clean=lambda t: _subject(t)
    values=find_values(s) or _header_unit_values(s)
    out=[]
    for v in values:
        if any(a<=v['start']<b for a,b in spans):continue
        left=s[:v['bstart']]
        for a,b in reversed(spans):
            if b<=v['bstart']:left=left[:a]+' '+left[b:]
        # Resolve an explicit second parameter in an English conjunction locally.
        pivots=list(re.finditer(r'(?:[,;]|\band\b)\s*(?:the\s+)?(?=(?:pressure|temperature|mass|current|power|length|diameter|voltage|speed)\b)',left,re.I))
        if pivots:
            previous=left[:pivots[-1].start()]
            local=left[pivots[-1].end():]
            subject=re.search(r'\bof\s+(.+?)\s+(?:is|shall|must)\b',previous,re.I)
            if subject and not re.search(r'\bof\b',local,re.I):
                local=re.sub(r'\s+(?:is|shall|must)\b', ' of '+subject[1]+' ',local,count=1,flags=re.I)
            left=local
        # Carry a table header only where it names a measurable property.
        left=clean(left)
        if re.fullmatch(r'(?i)(?:within|at least|no more than)?\s*',left):
            right=s[v['end']:]
            stop=CONDITION.search(right)
            left=clean(right.split(',',1)[1] if ',' in right and stop else (right[:stop.start()] if stop else right))
        if not left and fr.section:left=fr.section
        at=attribute(left,v['unit'].dim)
        if re.search(r'\bwithin\s*$',s[:v['start']],re.I):
            at='срок'
            right=s[v['end']:]
            if ',' in right:left=clean(right.split(',',1)[1])
        if at not in set(ATTRS.values()) | {'срок','скорость изменения давления'}:
            if v['unit'].dim in {'calendar','duration','flight_hours','cycles'} and re.search(r'\b(?:inspect|inspection|check|replace|replacement|every|interval)\b',s,re.I):
                at='периодичность'
            else:continue  # A number alone (dates, identifiers, references) is not a parameter.
        # Previous bounds are scaffolding, not the object of a second bound.
        identity_left = left
        for earlier in reversed(values):
            if not pivots and earlier['end'] <= v['bstart']:
                identity_left = identity_left[:earlier['bstart']] + ' ' + identity_left[earlier['end']:]
        ent=canonical_tokens(identity_left,entity=True)
        unit_words=set(canonical_tokens(v.get('unit_raw','')))
        ent=[word for word in ent if word not in unit_words]
        ent=[x for x in ent if x!=nlp.lemma(at) and x!=at and x not in {'интервал','периодичность','рабочий','номинальный','максимальный','минимальный'}]
        # Periodic task is part of identity: replacement and inspection are not interchangeable.
        if at=='периодичность':
            action=next((WORDS[x] for x in ['replacement','replace','inspection','inspect','check'] if re.search(r'\b'+x+r'\b',s,re.I)),None)
            if action:ent.append(action)
        if at=='момент затяжки':ent=[x for x in ent if x not in {'момент','затяжка'}]
        if at=='частота':ent=[x for x in ent if x not in {'скорость','поворот','вращение'}]
        if not ent:continue
        lo,hi,num=_interval(v)
        raw=s[v['bstart']:v['end']]
        shown=re.sub(r'\b(?:shall|must|is|are|be)\b','',left,flags=re.I)
        shown=re.sub(r'\s+',' ',shown).strip(' ,:')
        c=Claim('',kind='numeric',attribute=at,key_attr=at,attribute_surface=at,entity=shown,name=shown,
                key_entity=sorted(set(ent)),key_ids=id_key(left),condition=condition,condition_key=condkeys,
                scope_known=known,modification=mod,value_raw=raw,value_start=fr.start+v['bstart'],value_end=fr.start+v['end'],
                num_start=fr.start+v['start'],num_end=fr.start+v['end'],unit_raw=v['unit_raw'],
                unit_key=v['unit'].key,unit_label=v['unit_raw'],dim=v['unit'].dim,bound=v['bound'],lo=lo,hi=hi,
                lo_open=v.get('lo_open',False),hi_open=v.get('hi_open',False),
                value_num=num,num_raw=v['n1'],attr_known=True,**common)
        if modality(s)=='prohibited' and not re.search(r'\bnot\s+(?:exceed(?:ing)?|(?:be\s+)?(?:more|greater|higher|less|lower)\s+than)\b',s,re.I):
            c.scope_known=False
        c.quals=sorted({WORDS[x] for x in ('operating','nominal','rated') if re.search(r'\b'+x+r'\b',left,re.I)})
        c.value_display=value_display(c)
        if re.search(r'\b(?:whichever|earlier|later)\b',s,re.I):c.scope_known=False
        out.append(c)
    if out:return _combine_bounds(out,s)
    yn=re.match(r'^(.+?)\s*(?:[:|—–]|\bis\b|\bshall be\b|\bmust be\b)\s*(yes|no|true|false|enabled|disabled|on|off|available|unavailable|active|inactive|open|closed)\s*[.]?$',s,re.I)
    if yn:
        name=clean(yn.group(1)); val=yn.group(2)
        out.append(Claim('',kind='enum',attribute='состояние',key_attr='состояние',entity=name,name=name,
                         key_entity=canonical_tokens(name,entity=True),enum_value=enum_key(val),dim='enum',
                         value_type='enum',value_raw=val,value_display=val,value_start=fr.start+yn.start(2),
                         value_end=fr.start+yn.end(2),num_start=fr.start+yn.start(2),num_end=fr.start+yn.end(2),
                         modification=mod,condition=condition,condition_key=condkeys,scope_known=known,**common))
        return out
    listed=re.match(r'^(.{3,100}?)\s*(?:[:|—–]|\bis\b|\bshall be\b)\s*([A-Za-z][A-Za-z ,;/_-]{1,100})[.]?$',s)
    if listed and attribute(listed.group(1)) in {'режим','материал','состояние'}:
        name=clean(listed.group(1));value=listed.group(2).strip()
        return [Claim('',kind='enum',attribute=attribute(name),key_attr=attribute(name),entity=name,name=name,
                      key_entity=canonical_tokens(name,entity=True),enum_value=enum_key(value),dim='enum',
                      value_type='enum',value_raw=value,value_display=value,
                      value_start=fr.start+listed.start(2),value_end=fr.start+listed.start(2)+len(value),
                      num_start=fr.start+listed.start(2),num_end=fr.start+listed.start(2)+len(value),
                      modification=mod,condition=condition,condition_key=condkeys,scope_known=known,**common)]
    md=modality(s)
    # "should" is a recommendation; never silently turn it into a mandatory requirement.
    if md:
        body=s
        for _,pattern in MODALS:body=re.sub(pattern,' ',body,flags=re.I)
        body=clean(body)
        keys=canonical_tokens(body,entity=True)
        if keys:
            out.append(Claim('',kind='modality',attribute='требование',key_attr='модальность',entity=body,name=body,
                             key_entity=keys,head=keys[:1],modality=md,value_raw=s,value_display=s,value_type='enum',
                             dim='modality',value_start=fr.start,value_end=fr.end,num_start=fr.start,num_end=fr.end,
                             modification=mod,condition=condition,condition_key=condkeys,scope_known=known,**common))
    return out


def enum_key(value):
    return {'yes':'да','true':'да','no':'нет','false':'нет','enabled':'включено','disabled':'выключено',
            'on':'включено','off':'выключено','active':'активно','inactive':'неактивно',
            'available':'доступно','unavailable':'недоступно','open':'открыто','closed':'закрыто'}.get(value.strip().lower(),value.strip().casefold())


def numeric_replacement(winner, loser):
    """Render a numeric replacement in an English target's original unit, not translated prose."""
    from . import units
    from types import SimpleNamespace
    w=SimpleNamespace(**winner) if isinstance(winner,dict) else winner
    l=SimpleNamespace(**loser) if isinstance(loser,dict) else loser
    if not is_english(l.quote) or w.kind!='numeric' or l.kind!='numeric':return None
    unit=next((u for _,u in units._UNIT_TABLE if u.key==l.unit_key),None)
    if not unit or unit.dim!=w.dim:return None
    number=lambda x: f'{units.from_base(x,unit):.10g}'
    label=l.unit_raw or l.unit_label
    if w.bound=='range':body=f'{number(w.lo)}–{number(w.hi)} {label}'
    elif w.bound=='tol':
        center=(w.lo+w.hi)/2
        body=f'{number(center)} ± {(w.hi-w.lo)/(2*unit.factor):.10g} {label}'
    else:
        val=w.hi if w.bound=='max' else w.lo
        body=f'{number(val)} {label}'
    if w.bound!=l.bound:
        body={'max':'no more than ','min':'at least '}.get(w.bound,'')+body
    return body


def infer_easa_metadata(doc):
    """Recognise anchored EASA AD fields; a standalone SUPERSEDED watermark gives no effective date."""
    match=re.search(r'\bEASA\s+AD\s+No\.?\s*:\s*(\d{4}-\d{4}(?:R\d+)?)\b',doc.text,re.I)
    if not match:return
    if not doc.doc_code:doc.doc_code=match.group(1)
    if doc.doc_type=='unknown':doc.doc_type,doc.priority_level='normative',1
    if not doc.source_url:doc.source_url='https://ad.easa.europa.eu/ad/'+match.group(1)
    months={m:i for i,m in enumerate('january february march april may june july august september october november december'.split(),1)}
    from datetime import date
    for field,label in [('version_date','Issued'),('effective_date','Effective Date')]:
        m=re.search(r'\b'+label+r'\s*:\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\b',doc.text,re.I)
        if m and not getattr(doc,field):
            try:setattr(doc,field,date(int(m[3]),months[m[2].lower()],int(m[1])).isoformat())
            except (KeyError,ValueError):pass


def enum_replacement(winner,loser):
    """Translate only explicitly known enum values; never replace English prose with Russian prose."""
    get=lambda obj,key: obj.get(key) if isinstance(obj,dict) else getattr(obj,key,None)
    if get(winner,'kind')!='enum' or not is_english(get(loser,'quote') or ''):return None
    value=enum_key(get(winner,'enum_value') or get(winner,'value_raw') or '')
    current=(get(loser,'value_raw') or '').strip().lower()
    families=[({'да':'yes','нет':'no'},{'yes','no'}),({'да':'true','нет':'false'},{'true','false'}),
              ({'включено':'enabled','выключено':'disabled'},{'enabled','disabled'}),
              ({'включено':'on','выключено':'off'},{'on','off'})]
    return next((mapping[value] for mapping,labels in families if current in labels and value in mapping),None)


def comparison_attribute(claim):
    """Percent/ppm concentration is comparable with a fraction only in the same substance context."""
    attr=claim.key_attr
    if claim.dim=='percent' and attr in {'концентрация','содержание','доля'}:
        return 'доля'
    return attr


def comparison_entity(claim):
    """Remove parameter scaffolding, never object identity, position or operating qualifiers."""
    keys=set()
    for word in claim.key_entity:
        keys.update(nlp.expand_lemmas(word))
    attr=comparison_attribute(claim)
    redundant={
        'объём':{'объем'}, 'ток':{'сила','ток'}, 'доля':{'доля','концентрация','содержание'},
        'момент затяжки':{'момент','затяжка'}, 'расход':{'расход','rate'},
    }.get(attr,set())
    if claim.modification:
        redundant=redundant | {'модификация',claim.modification.casefold()}
    return keys-redundant


def condition_phases(claim):
    """Explicit event phase must survive set-subset matching of ordinary condition words."""
    text=claim.condition.casefold()
    events=set(canonical_tokens(text,entity=True)) - {'кроме','при','после','перед','если'}
    if not events:return {}
    if re.search(r'\b(?:before|prior to|перед|до)\b',text):phase='before'
    elif re.search(r'\b(?:after|после)\b',text):phase='after'
    elif re.search(r'\b(?:during|under|on|when|if|unless|without|при|если|во время)\b',text):phase='during'
    else:return {}
    excluded=bool(re.search(r'\b(?:except|unless|кроме|not|no|without|без|не)\b',text))
    return {event:(phase,excluded) for event in events}


def _combine_bounds(claims, text):
    """Intersect complementary limits in one explicit conjunction; keep one literal span."""
    if len(claims) != 2:
        return claims
    a,b=claims
    if ({a.bound,b.bound} != {'min','max'} or a.key_attr != b.key_attr or
            a.key_entity != b.key_entity or a.dim != b.dim or
            not re.fullmatch(r'\s*,?\s*and\s*', text[a.value_end-a.quote_start:b.value_start-b.quote_start], re.I)):
        return claims
    low,high=(a,b) if a.bound=='min' else (b,a)
    if low.lo > high.hi:
        return claims
    a.bound='range'; a.lo=low.lo; a.hi=high.hi
    a.lo_open=low.lo_open; a.hi_open=high.hi_open
    a.value_end=b.value_end; a.num_end=b.num_end
    a.value_raw=text[a.value_start-a.quote_start:a.value_end-a.quote_start]
    # Composite constraints must retain both operators during any replacement.
    a.num_start=a.value_start
    from .extract import value_display
    a.value_display=value_display(a)
    return [a]
