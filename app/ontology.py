"""Source-grounded semantic hierarchy. Unknown classifications stay explicit; operator edits are scoped.

Graph relations: part_of, instance_of, has_property, variant_of. Numeric values never identify a concept.
"""
from __future__ import annotations
import re
from collections import defaultdict
from . import nlp, privacy

SYSTEMS = {
    'hydraulic': ('Гидравлическая система', ('hydraulic','hydraulics','гидравлическ','гидросистем','гидронасос')),
    'landing': ('Шасси', ('landing gear','шасси','тормоз','brake','амортизатор','shock absorber','шина','tyre','tire')),
    'fuel': ('Топливная система', ('fuel','топлив')),
    'electrical': ('Электросистема', ('electrical','electric power','электрическ','электросистем','электропитан')),
    'engine': ('Силовая установка', ('engine','двигател','турбин','компрессор','apu','всу')),
    'flight_controls': ('Управление полётом', ('flight control','управлени полет','управления полет','элерон','aileron','rudder','руль')),
    'air': ('Кондиционирование и герметизация', ('air conditioning','pressurization','кондиционирован','герметизац')),
    'fire': ('Противопожарная система', ('fire protection','fire extinguish','пожар','огнетуш')),
}
OBJECTS = {
    'pump': ('Насос', ('pump','насос','гидронасос','hydropump')),
    'filter': ('Фильтр', ('filter','фильтр')),
    'brake': ('Тормоз', ('brake','тормоз')),
    'wheel': ('Колесо', ('wheel','колес')),
    'tire': ('Шина', ('tire','tyre','шина','шины')),
    'shock': ('Амортизатор', ('shock absorber','амортизатор')),
    'valve': ('Клапан', ('valve','клапан')),
    'engine': ('Двигатель', ('engine','двигател')),
    'bearing': ('Подшипник', ('bearing','подшипник')),
    'shaft': ('Вал', ('shaft','вала','вал ')),
    'sensor': ('Датчик', ('sensor','датчик')),
    'battery': ('Аккумулятор', ('battery','батаре','аккумулятор')),
    'extinguisher': ('Огнетушитель', ('fire extinguisher','огнетушител')),
    'actuator': ('Привод', ('actuator','привод')),
}
NORMAL = {'гидронасос':('гидравлический','насос'), 'hydropump':('гидравлический','насос'),
          'hydraulicpump':('гидравлический','насос'), 'топливный':('топливо',)}
PROPERTY_ALIASES = {
    'давление':['Pressure','давление'], 'температура':['Temperature','температура'],
    'масса':['Mass','Weight','масса','вес'], 'периодичность':['Inspection interval','Check interval','интервал контроля','периодичность'],
    'расход':['Flow rate','расход'], 'длина':['Length','длина'], 'диаметр':['Diameter','диаметр'],
    'износ':['Wear','износ'], 'момент затяжки':['Tightening torque','момент затяжки'],
    'состояние':['Status','состояние'], 'режим':['Mode','режим'], 'материал':['Material','материал'],
}


def ident(kind,*parts):
    return 'ONT-'+kind+'-'+privacy.local_digest(['ontology-v1',*parts])[:20]


def scope_key(run):
    return privacy.local_digest(['ontology-scope-v1',(run or {}).get('corpus') or (run or {}).get('files') or 'default'])


def _hits(text,terms):
    t=text.lower().replace('ё','е')
    return [term for term in terms if re.search(r'(?<!\w)'+re.escape(term)+
            (r'(?:s|es)?(?![a-z])' if re.fullmatch(r'[a-z ]+',term) else ''),t)]


def classify(entity,quote='',title=''):
    """Prefer a named entity over context. Ambiguous systems are never guessed."""
    obj_hits=[k for k,(_,terms) in OBJECTS.items() if _hits(entity,terms)]
    object_origin='entity' if len(obj_hits)==1 else 'context'
    if not obj_hits:obj_hits=[k for k,(_,terms) in OBJECTS.items() if _hits(quote,terms)]
    obj=obj_hits[0] if len(obj_hits)==1 else ''
    system='';evidence='';origin='unknown'
    for text,where in [(entity,'entity'),(quote,'context'),(title,'title')]:
        hits=[(k,_hits(text,terms)) for k,(_,terms) in SYSTEMS.items() if _hits(text,terms)]
        if len(hits)==1:
            system=hits[0][0];evidence=hits[0][1][0];origin=where;break
        if len(hits)>1:break
    subsystem=''
    if system=='landing':
        if obj=='brake' or _hits(entity,('brake','тормоз')):subsystem='Тормозная система'
        elif obj in ('tire','wheel'):subsystem='Колёса и шины'
        elif obj=='shock':subsystem='Амортизация'
    return {'system_key':system,'direction':SYSTEMS[system][0] if system else 'Не классифицировано',
            'subsystem':subsystem,'object_key':obj,'object_type':OBJECTS[obj][0] if obj else 'Объект не определён',
            'origin':origin,'object_origin':object_origin,'evidence':evidence,
            'reason':f'Термин «{evidence}» найден в '+{'entity':'названии объекта','context':'цитате','title':'названии документа'}.get(origin,'')
                if evidence else 'Направление не установлено по источнику; уточните группировку вручную.'}


def semantic_entity(keys,instance_id=""):
    out=[]
    for word in keys:out.extend(NORMAL.get(word,(word,)))
    if instance_id:
        canonical=re.sub(r'[^\w]','',instance_id.casefold())
        out=[word for word in out if re.sub(r'[^\w]','',word.casefold())!=canonical]+[canonical]
    return sorted(set(out))


def annotate_claims(claims,documents):
    """Normalise a bounded vocabulary; explicit systems/object types constrain comparisons."""
    for c in claims:
        keys=[]
        for word in c.key_entity:keys.extend(NORMAL.get(word,(word,)))
        if c.kind in ('numeric','enum','modality'):
            from .extract import id_key
            named=id_key(c.entity)
            if named:c.key_ids=named
            elif not c.key_ids:
                source_ids={re.sub(r'[^\w]','',m.group(0).casefold()) for m in re.finditer(
                    r'[A-Za-zА-Яа-яЁё]+[-‑–]\d+[A-Za-zА-Яа-яЁё0-9-]*',c.quote)}
                if len(source_ids)==1:c.key_ids=next(iter(source_ids))
                elif len(source_ids)>1:c.scope_known=False
            if c.key_ids:
                c.key_ids=re.sub(r'[^\w]','',c.key_ids.casefold())
                has_id=any(re.sub(r'[^\w]','',word.casefold())==c.key_ids for word in keys)
                keys=[word for word in keys if re.sub(r'[^\w]','',word.casefold())!=c.key_ids]
                if has_id or c.source=='llm-catalog':keys.append(c.key_ids)
        c.key_entity=sorted(set(keys))
        doc=documents.get(c.doc_id)
        result=classify(c.entity,c.quote,getattr(doc,'title','') if doc else '')
        # Context-only inference organises navigation, but does not suppress possible collisions.
        c.ontology_system=result['system_key'] if result['origin']=='entity' else ''
        c.ontology_object=result['object_key'] if result['object_origin']=='entity' else ''


def _property(ind,claims):
    attr=ind.get('attribute') or 'Показатель'
    from .english import attribute
    attr=attribute(attr)
    quals=sorted({q for c in claims for q in c.get('quals',[])})
    if attr=='давление' and 'рабочий' in quals:label='Рабочее давление'
    elif attr=='температура' and 'рабочий' in quals:label='Рабочая температура'
    elif attr=='периодичность':
        label='Интервал замены' if any('замена' in c.get('key_entity',[]) for c in claims) else 'Интервал контроля'
    else:label=attr[:1].upper()+attr[1:]
    if ind.get('kind')=='term':label='Определение: '+(ind.get('entity') or ind.get('name') or attr)
    aliases=list(PROPERTY_ALIASES.get(attr,[]))
    if label=='Рабочее давление':aliases=['Operating pressure','Working pressure','рабочее давление']
    return attr,quals,label,aliases


def build(indicators,claims,documents,conflicts,overrides=None,session_id=None):
    """Build graph + navigation tree from the same analysis snapshot. Count conflict IDs uniquely."""
    overrides=overrides or {};dm={d['doc_id']:d for d in documents};by_ind=defaultdict(list)
    for c in claims:by_ind[c.get('indicator_id')].append(c)
    nodes={};edges={};leaves={};root='ONT-project'
    def node(nid,kind,label,**data):
        nodes.setdefault(nid,{'id':nid,'kind':kind,'label':label,'children':[],**data});return nodes[nid]
    def edge(source,rel,target):edges[(source,rel,target)]={'source':source,'relation':rel,'target':target}
    def attach(parent,child):
        if child not in nodes[parent]['children']:nodes[parent]['children'].append(child)
        nodes[child]['parent_id']=parent
    node(root,'project','Технический проект')
    for ind in indicators:
        cs=by_ind[ind['indicator_id']]
        results=[classify(c.get('entity',''),c.get('quote',''),dm.get(c['doc_id'],{}).get('title','')) for c in cs]
        result=results[0] if results else classify(ind.get('entity',''))
        systems={x['system_key'] for x in results if x['system_key']}
        if len(systems)>1:result={**result,'system_key':'','direction':'Не классифицировано','origin':'unknown',
                                 'reason':'Упоминания относятся к нескольким направлениям. Уточните группировку.'}
        elif systems and not result['system_key']:result=next(x for x in results if x['system_key'])
        attr,quals,label,aliases=_property(ind,cs)
        keys=sorted({k for c in cs for k in c.get('key_entity',[]) if k not in set(nlp.ATTRIBUTES) | set(quals) | {'состояние','режим','материал'}}) or nlp.content_lemmas(ind.get('entity',''))
        instance_ids=sorted({re.sub(r'[^\w]','',c['key_ids'].casefold()) for c in cs if c.get('key_ids')})
        object_identity=instance_ids or keys or [ind.get('entity') or ind.get('name') or ind['indicator_id']]
        equipment=ident('equipment',result['system_key'],result['object_key'],object_identity)
        cid=ident('property',equipment,attr,quals,ind.get('kind',''))
        override=overrides.get(cid,{})
        direction=override.get('direction') or result['direction'];subsystem=override.get('subsystem',result['subsystem'])
        surfaces={m.group(0) for c in cs for m in re.finditer(r'[A-Za-zА-Яа-яЁё]+[-‑–]\d+[A-Za-zА-Яа-яЁё0-9-]*',c.get('entity','')+' '+c.get('quote',''))
                  if re.sub(r'[^\w]','',m.group(0).casefold()) in instance_ids}
        surface_by_id={}
        for surface in sorted(surfaces,key=lambda x:(x.casefold(),x)):
            surface_by_id.setdefault(re.sub(r'[^\w]','',surface.casefold()),surface)
        code=' / '.join(surface_by_id[k] for k in sorted(surface_by_id)) or ' / '.join(instance_ids)
        equipment_label=(result['object_type']+' '+code).strip() if result['object_key'] else (ind.get('entity') or 'Неизвестный объект')
        equipment_label=override.get('object_label') or equipment_label
        system_node=ident('system',direction);node(system_node,'system',direction);attach(root,system_node);edge(system_node,'part_of',root)
        parent=system_node
        if subsystem:
            sid=ident('subsystem',direction,subsystem);node(sid,'subsystem',subsystem);attach(parent,sid);edge(sid,'part_of',parent);parent=sid
        # Operator relocation must not leave an equipment node under two parents.
        placed_equipment=ident('placement',equipment,direction,subsystem,equipment_label)
        node(equipment,'entity',equipment_label)
        node(placed_equipment,'equipment',equipment_label,semantic_id=equipment);attach(parent,placed_equipment);edge(placed_equipment,'part_of',parent)
        edge(placed_equipment,'represents',equipment);edge(equipment,'part_of',parent)
        if result['object_key']:
            cls=ident('class',result['object_key']);node(cls,'class',result['object_type']);edge(equipment,'instance_of',cls)
        leaf=node(cid,'indicator',override.get('label') or label,indicator_ids=[],aliases=[],units=[],value_types=[],sources=[],variants=[],
                  classification={**result,'direction':direction,'subsystem':subsystem,'object_label':equipment_label,
                                  'status':'manual' if override else ('inferred' if result['system_key'] else 'unknown')},
                  assignment_updated_at=override.get('updated_at'),manual_aliases=override.get('aliases',[]),attribute=attr,equipment_id=equipment,semantic_path=[direction,*([subsystem] if subsystem else []),equipment_label],manual=bool(override))
        attach(placed_equipment,cid);edge(equipment,'has_property',cid)
        leaf['indicator_ids']=sorted(set(leaf['indicator_ids']+[ind['indicator_id']]))
        leaf['aliases']=sorted(set(leaf['aliases']+aliases+[ind.get('name','')]+ind.get('aliases',[])+override.get('aliases',[]))-{''})
        leaf['units']=sorted(set(leaf['units']+([ind['unit']] if ind.get('unit') else [])))
        leaf['value_types']=sorted(set(leaf['value_types']+[ind.get('value_type') or ind.get('kind') or 'unknown']))
        for c in cs:
            d=dm.get(c['doc_id'],{})
            source={'claim_id':c['claim_id'],'indicator_id':ind['indicator_id'],'doc_id':c['doc_id'],'filename':d.get('filename'),
                    'clause':c.get('clause'),'location':c.get('location'),'quote':c.get('quote'),'context':c.get('context'),
                    'value':c.get('value_raw'),'modification':c.get('modification'),'doc_type':d.get('doc_type_label'),
                    'priority_level':d.get('priority_level')}
            leaf['sources'].append(source)
            if c.get('modification'):
                vid=ident('variant',equipment,c['modification']);node(vid,'variant','Модификация '+c['modification'])
                edge(vid,'variant_of',equipment);edge(vid,'has_property',cid)
                if vid not in leaf['variants']:leaf['variants'].append(vid)
        leaves[cid]=leaf
    # Count current decisions, not stale n_conflicts from an earlier pipeline run.
    by_conf={c['conflict_id']:c for c in conflicts if not c.get('is_info')}
    conflict_index=defaultdict(set)
    for cid,c in by_conf.items():conflict_index[c['indicator_id']].add(cid)
    def aggregate(nid):
        n=nodes[nid]
        for child in n['children']:aggregate(child)
        descendant={nid} if n['kind']=='indicator' else {x for child in n['children'] for x in nodes[child]['concept_ids']}
        indids={x for lid in descendant for x in leaves[lid]['indicator_ids']}
        ids={cid for iid in indids for cid in conflict_index[iid]}
        n['concept_ids']=sorted(descendant)
        n['stats']={'indicators':len(descendant),'source_indicators':len(indids),'mentions':sum(len(leaves[x]['sources']) for x in descendant),
                    'conflicts':len(ids),'open':sum(by_conf[x]['status'] in ('open','expert') for x in ids),
                    'critical':sum(by_conf[x]['severity']=='critical' for x in ids),
                    'closed':sum(by_conf[x]['status'] in ('accepted','edited','rejected') for x in ids)}
        n['conflict_ids']=sorted(ids)
        n['children'].sort(key=lambda x:(nodes[x]['label']=='Не классифицировано',nodes[x]['label'].casefold(),x))
    aggregate(root)
    return {'version':1,'session_id':session_id,'root_id':root,'nodes':nodes,'relations':list(edges.values()),
            'directions':sorted(label for label,_ in SYSTEMS.values()),'summary':nodes[root]['stats'],'unclassified':sum(x['classification']['direction']=='Не классифицировано' for x in leaves.values()),
            'notice':'Группировка предложена по терминам источников и может быть уточнена оператором.'}
