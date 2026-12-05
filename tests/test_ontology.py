"""Semantic identities, source links, safe comparison boundaries and persisted human grouping."""
from copy import deepcopy
from pathlib import Path
import pytest
from app import ontology
from app.pipeline import run_pipeline
from test_defense_workflow import client, post, analyze  # noqa: F401


def result(tmp_path,texts):
    paths=[]
    for i,text in enumerate(texts):
        p=tmp_path/f'doc-{i}.txt';p.write_text(text,'utf-8');paths.append(p)
    return run_pipeline(paths,analysis_date='2026-12-05')


def graph(r,overrides=None):
    return ontology.build(r['indicators'],r['claims'],r['documents'],r['conflicts'],overrides)


def leaves(g):return [n for n in g['nodes'].values() if n['kind']=='indicator']


def test_hierarchy_and_relations_with_bilingual_sources(tmp_path):
    r=result(tmp_path,['Pressure of hydraulic pump P-1 modification A is 5 MPa.',
                       'Давление гидронасоса P-1 модификации А — 8 МПа.'])
    assert len(r['conflicts'])==1
    g=graph(r);leaf,=leaves(g)
    assert leaf['semantic_path'][0]=='Гидравлическая система'
    assert leaf['semantic_path'][-1]=='Насос P-1'
    assert leaf['label']=='Давление' and 'Pressure' in leaf['aliases']
    assert len(leaf['sources'])==2 and leaf['stats']['conflicts']==1
    assert {'part_of','instance_of','has_property','variant_of'} <= {e['relation'] for e in g['relations']}
    for s in leaf['sources']:
        c=next(x for x in r['claims'] if x['claim_id']==s['claim_id'])
        assert s['quote']==c['quote'] and s['value']==c['value_raw']


def test_subsystem_and_separate_equipment(tmp_path):
    r=result(tmp_path,['Temperature of brake B-1 is 50 °C.','Pressure of tire T-1 is 5 MPa.'])
    g=graph(r)
    assert any(n['kind']=='subsystem' and n['label']=='Тормозная система' for n in g['nodes'].values())
    assert len([n for n in g['nodes'].values() if n['kind']=='equipment'])==2


def test_unknown_generic_pump_is_not_assumed_hydraulic(tmp_path):
    r=result(tmp_path,['Pressure of pump P-1 is 5 MPa.'])
    g=graph(r);leaf,=leaves(g)
    assert leaf['semantic_path'][0]=='Не классифицировано' and g['unclassified']==1


def test_explicit_systems_and_types_constrain_matching(tmp_path):
    r=result(tmp_path,['Pressure of hydraulic pump P-1 is 5 MPa.','Pressure of fuel pump P-1 is 8 MPa.',
                       'Pressure of hydraulic valve P-1 is 9 MPa.'])
    assert len(r['indicators'])==3 and not r['conflicts']


def test_ids_stable_after_reordering_and_changing_values(tmp_path):
    r=result(tmp_path,['Pressure of hydraulic pump P-1 is 5 MPa.','Mass of hydraulic pump P-1 is 1 kg.'])
    first=graph(r)
    reversed_result=deepcopy(r)
    for key in ('indicators','claims','documents','conflicts'):reversed_result[key].reverse()
    assert {n['id'] for n in leaves(first)}=={n['id'] for n in leaves(graph(reversed_result))}
    again=result(tmp_path,['Pressure of hydraulic pump P-1 is 7 MPa.','Mass of hydraulic pump P-1 is 2 kg.'])
    assert {n['id'] for n in leaves(first)}=={n['id'] for n in leaves(graph(again))}


def test_same_equipment_across_attributes_and_intervals(tmp_path):
    r=result(tmp_path,['Pressure of hydraulic pump P-1 is 5 MPa.',
                       'Inspection interval of hydraulic pump P-1 modification A is 12 months.'])
    g=graph(r)
    equipment=[n for n in g['nodes'].values() if n['kind']=='equipment']
    assert len(equipment)==1 and len(equipment[0]['children'])==2


def test_tree_acyclic_and_each_leaf_reachable_once(tmp_path):
    r=result(tmp_path,['Pressure of hydraulic pump P-1 is 5 MPa.','Mass of hydraulic pump P-1 is 1 kg.',
                       'Temperature of brake B-1 is 50 °C.'])
    g=graph(r);visited=set()
    def walk(nid,stack):
        assert nid not in stack and nid not in visited
        visited.add(nid)
        for child in g['nodes'][nid]['children']:walk(child,stack|{nid})
    walk(g['root_id'],set())
    assert {n['id'] for n in leaves(g)}<=visited


def _sample(client):
    analyze(client,docs=[('pump.txt',b'Pressure of hydraulic pump P-1 modification A is 5 MPa.'),
                         ('other.txt',b'Pressure of hydraulic pump P-1 modification A is 8 MPa.')],reference=False)
    g=client.get('/api/ontology').json()
    leaf=next(n for n in g['nodes'].values() if n['kind']=='indicator')
    return g,leaf


def assignment(g):
    return {'session_id':g['session_id'],'direction':'Испытательный стенд','subsystem':'Гидравлический контур',
            'object_label':'Насос P-1','label':'Давление насоса','aliases':['Operating pressure','Давление на стенде']}


def test_api_sources_light_tree_and_manual_save_reset(client):
    g,leaf=_sample(client);cid=leaf['id']
    assert 'sources' not in leaf and leaf['source_count']==2
    detail=client.get('/api/ontology/concepts/'+cid).json()
    assert len(detail['sources'])==2
    assert client.put('/api/ontology/concepts/'+cid,json=assignment(g)).status_code==200
    saved=client.get('/api/ontology').json()['nodes'][cid]
    assert saved['classification']['status']=='manual' and saved['semantic_path'][0]=='Испытательный стенд'
    assert 'Давление на стенде' in saved['aliases'] and saved['id']==cid
    assert client.delete('/api/ontology/concepts/'+cid,params={'session_id':g['session_id']}).status_code==200
    reset=client.get('/api/ontology').json()['nodes'][cid]
    assert reset['semantic_path'][0]=='Гидравлическая система' and not reset['manual']


def test_manual_grouping_survives_reanalysis_and_historic_snapshot_is_immutable(client):
    g,leaf=_sample(client);cid=leaf['id']
    assert client.put('/api/ontology/concepts/'+cid,json=assignment(g)).status_code==200
    corpus=client.get('/api/status').json()['last_run']['corpus']
    post(client,'analyze',json={'corpus':corpus,'backend':'rules'})
    latest=client.get('/api/ontology').json()
    assert latest['session_id']!=g['session_id']
    assert latest['nodes'][cid]['manual']
    changed=assignment(latest)|{'direction':'Новое направление'}
    assert client.put('/api/ontology/concepts/'+cid,json=changed).status_code==200
    historic=client.get('/api/ontology',params={'session_id':g['session_id']}).json()
    assert historic['nodes'][cid]['semantic_path'][0]=='Испытательный стенд'
    exported=client.get(f"/api/sessions/{g['session_id']}").json()
    assert exported['ontology']['nodes'][cid]['semantic_path'][0]=='Испытательный стенд'


def test_stale_session_rejected(client):
    g,leaf=_sample(client)
    bad=assignment(g)|{'session_id':g['session_id']+100}
    assert client.put('/api/ontology/concepts/'+leaf['id'],json=bad).status_code==409
    assert client.delete('/api/ontology/concepts/'+leaf['id'],params={'session_id':bad['session_id']}).status_code==409


@pytest.mark.parametrize('change',[{'direction':' '},{'aliases':['a'*201]},{'aliases':['x']*33},
                                   {'direction':'Насос P-1','object_label':'Насос P-1'},{'extra':'bad'}])
def test_invalid_manual_inputs(client,change):
    g,leaf=_sample(client)
    assert client.put('/api/ontology/concepts/'+leaf['id'],json=assignment(g)|change).status_code==422


def test_counts_unique_and_decisions_update_ancestors(client):
    g,leaf=_sample(client)
    assert g['summary']['conflicts']==1 and g['summary']['open']==1
    card=client.get('/api/conflicts').json()[0]
    post(client,'conflicts/'+card['conflict_id']+'/decision',json={'action':'reject'})
    after=client.get('/api/ontology').json()
    assert after['summary']['conflicts']==1 and after['summary']['open']==0 and after['summary']['closed']==1
    assert after['nodes'][leaf['id']]['stats']['closed']==1


def test_empty_and_missing_nodes(client):
    empty=client.get('/api/ontology').json()
    assert empty['summary']['indicators']==0
    assert client.get('/api/ontology/concepts/missing').status_code==404
    assert client.get('/api/ontology',params={'session_id':9999}).status_code==404


def test_llm_catalog_cannot_merge_distinct_equipment_ids(tmp_path,monkeypatch):
    from app import llm
    import re
    def response(backend,kind,system,user,key,version=None):
        if kind=='catalog-discover':
            return {'indicators':[{'name':'Pump pressure','entity':'pump','attribute':'pressure','units':['MPa']}]},False
        if kind=='catalog-collect':
            text=user.split('\nТекст:\n')[1]
            value=re.search(r'\d+ MPa',text).group()
            return {'claims':[{'quote':text,'offset':0,'value_text':value,'condition_known':True}]},False
        return {'conflict':False},False
    monkeypatch.setenv('LLM_BASE_URL','https://test.invalid/v1');monkeypatch.setenv('LLM_MODEL','test')
    monkeypatch.setattr(llm,'cached_json',response)
    paths=[]
    for i,text in enumerate(['Pressure of hydraulic pump P-1 is 5 MPa.','Pressure of hydraulic pump P-2 is 8 MPa.']):
        p=tmp_path/f'{i}.txt';p.write_text(text);paths.append(p)
    r=run_pipeline(paths,backend='openai_compat')
    assert {c['key_ids'] for c in r['claims']}=={'p1','p2'}
    assert len(r['indicators'])==2 and not r['conflicts']
    assert len(leaves(graph(r)))==2


def test_grouping_does_not_invalidate_saved_verification(client):
    analyze(client)
    post(client,'accept-all',json={});post(client,'apply',json={});post(client,'recheck',json={'backend':'rules'})
    g=client.get('/api/ontology').json();leaf=next(n for n in g['nodes'].values() if n['kind']=='indicator')
    assert client.put('/api/ontology/concepts/'+leaf['id'],json=assignment(g)).status_code==200
    report=client.get(f"/api/sessions/{g['session_id']}").json()
    assert report['dashboard']['verification'] is not None


def test_empty_catalog_indicator_still_has_node():
    ind={'indicator_id':'I','entity':'pump P-1','name':'Pressure','attribute':'давление','kind':'numeric','unit':'МПа'}
    g=ontology.build([ind],[],[],[])
    leaf,=leaves(g)
    assert leaf['sources']==[] and leaf['stats']['mentions']==0


def test_known_object_class_links_bilingual_phrasings(tmp_path):
    r=result(tmp_path,['Pressure of shock absorber S-1 is 5 MPa.','Давление амортизатора S-1 — 8 МПа.'])
    assert len(r['indicators'])==1 and len(r['conflicts'])==1
    g=graph(r);leaf,=leaves(g)
    assert leaf['semantic_path'][0]=='Шасси' and leaf['semantic_path'][1]=='Амортизация'


def test_ontology_matching_preserves_working_vs_nominal(tmp_path):
    r=result(tmp_path,['Operating pressure of hydraulic pump P-1 is 5 MPa.',
                       'Nominal pressure of hydraulic pump P-1 is 8 MPa.'])
    assert len(r['indicators'])==2 and not r['conflicts']


def test_manual_classification_is_scoped_to_corpus(client):
    g,leaf=_sample(client)
    client.put('/api/ontology/concepts/'+leaf['id'],json=assignment(g))
    next_graph,next_leaf=_sample(client)
    assert next_leaf['id']==leaf['id'] and not next_leaf['manual']
    assert next_graph['session_id']!=g['session_id']


def test_assignments_persist_across_store_restart(tmp_path):
    from app.store import Store
    db=tmp_path/'persist.db';s=Store(db)
    s.set_ontology_assignment('scope','concept',{'direction':'Гидравлическая система'})
    s.conn.close();s=Store(db)
    assert s.ontology_assignments('scope')['concept']['direction']=='Гидравлическая система'
    s.conn.close()


def test_general_requirement_is_not_lost_by_inferred_instance_id(tmp_path):
    r=result(tmp_path,[
        'Контроль массы заряда ручных огнетушителей выполняется каждые 6 месяцев.',
        'Масса заряда огнетушителя ОХ-2С — 1500 г; контроль массы выполнять ежегодно.'
    ])
    assert any(c['type']=='date_term' for c in r['conflicts'])


def test_graph_references_and_full_source_coverage(tmp_path):
    r=result(tmp_path,['Pressure of hydraulic pump P-1 modification A is 5 MPa.',
                       'Mass of hydraulic pump P-1 is 1 kg.'])
    g=graph(r)
    assert {iid for n in leaves(g) for iid in n['indicator_ids']}=={i['indicator_id'] for i in r['indicators']}
    assert {s['claim_id'] for n in leaves(g) for s in n['sources']}=={c['claim_id'] for c in r['claims']}
    assert all(n['equipment_id'] in g['nodes'] for n in leaves(g))
    assert all(e['source'] in g['nodes'] and e['target'] in g['nodes'] for e in g['relations'])


def test_english_class_names_do_not_match_inside_unrelated_words():
    result=ontology.classify('Engineering documentation')
    assert not result['system_key'] and not result['object_key']
