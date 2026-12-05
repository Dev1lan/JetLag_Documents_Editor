"""Integration of English extraction, bilingual matching, ontology and human review."""
from app import ontology
from app.pipeline import run_pipeline
from test_defense_workflow import client, post, analyze  # noqa: F401


def run_texts(tmp_path,*texts):
    files=[]
    for i,text in enumerate(texts):
        p=tmp_path/f'{i}.txt';p.write_text(text,'utf-8');files.append(p)
    return run_pipeline(files,analysis_date='2026-12-05')


def graph(r):
    return ontology.build(r['indicators'],r['claims'],r['documents'],r['conflicts'])


def test_ontology_class_does_not_erase_inlet_outlet_role(tmp_path):
    r=run_texts(tmp_path,'Pressure of inlet hydraulic pump P-9 is 5 MPa.',
                'Pressure of outlet hydraulic pump P-9 is 8 MPa.')
    assert len(r['indicators'])==2 and not r['conflicts']


def test_class_translation_still_links_real_synonyms(tmp_path):
    r=run_texts(tmp_path,'Pressure of shock absorber S-7 is 5 MPa.',
                'Давление амортизатора S-7 — 8 МПа.')
    assert len(r['indicators'])==1 and len(r['conflicts'])==1
    g=graph(r)
    assert len([n for n in g['nodes'].values() if n['kind']=='indicator'])==1
    assert g['summary']['mentions']==2


def test_bilingual_receiver_sources_all_represented(tmp_path):
    r=run_texts(tmp_path,'Давление газа в ресивере RX-8 при запуске — 6 МПа.',
                'Gas pressure in receiver RX-8 is 7 MPa during start-up.')
    assert len(r['conflicts'])==1 and r['run']['workflow']['complete']
    g=graph(r)
    leaves=[n for n in g['nodes'].values() if n['kind']=='indicator']
    assert {s['claim_id'] for n in leaves for s in n['sources']}=={c['claim_id'] for c in r['claims']}
    assert {i for n in leaves for i in n['indicator_ids']}=={i['indicator_id'] for i in r['indicators']}
    assert g['summary']['conflicts']==1


def test_coverage_gaps_survive_ontology_classification(tmp_path):
    r=run_texts(tmp_path,'Pressure of hydraulic pump P-9 is 5 MPa.\nUnknown property of hydraulic pump P-9 is 6 kg.')
    g=graph(r)
    assert g['summary']['mentions']>=1
    assert r['run']['workflow']['coverage']['unparsed_values']
    assert not r['run']['workflow']['complete']


def test_manual_tree_edit_copy_recheck_and_export_share_sources(client):
    docs=[('standard.txt','title: Стандарт\ndoc_type: standard\n\n1.1 Масса гидронасоса P-9 — 1 кг.'.encode()),
          ('instruction.txt',b'title: Instruction\ndoc_type: technical\n\n1.1 Mass of hydraulic pump P-9 is 2000 g.')]
    analyze(client,docs=docs,reference=False)
    assert len(client.get('/api/conflicts').json())==1
    g=client.get('/api/ontology').json()
    node=next(n for n in g['nodes'].values() if n['kind']=='indicator')
    payload={'session_id':g['session_id'],'direction':'Испытательный стенд','subsystem':'Гидравлика',
             'object_label':'Насос P-9','label':'Масса насоса','aliases':['Hydraulic pump mass']}
    assert client.put('/api/ontology/concepts/'+node['id'],json=payload).status_code==200
    post(client,'accept-all',json={});post(client,'apply',json={})
    v=post(client,'recheck',json={'backend':'rules'})['verification']
    assert v['complete'] and v['all_resolved']
    report=client.get('/api/export/json').json()
    assert report['ontology']['nodes'][node['id']]['manual']
    assert len(report['ontology']['nodes'][node['id']]['sources'])==2
    assert report['recheck_report']['summary']['fixed']==1
    assert report['ontology']['summary']['closed']==1


def test_russian_fraction_recognized_explicitly_inside_one_document(tmp_path):
    r=run_texts(tmp_path,'4.7 Доля примеси в смеси MX-3 — 0,02 %.\n6.7 Доля примеси в смеси MX-3 — 0,03 %.')
    assert len(r['conflicts'])==1 and r['conflicts'][0]['type']=='internal'
    assert all(c['attr_known'] and c['key_attr']=='доля' and c['dim']=='percent' for c in r['claims'])


def test_russian_electric_current_recognized_explicitly_inside_one_document(tmp_path):
    r=run_texts(tmp_path,'4.26 Сила тока модуля EL-8 — 5 А.\n6.26 Сила тока модуля EL-8 — 6 А.')
    assert len(r['conflicts'])==1 and r['conflicts'][0]['type']=='internal'
    assert all(c['attr_known'] and c['key_attr']=='ток' and c['dim']=='current' for c in r['claims'])


def test_russian_compound_attributes_do_not_merge_distinct_objects(tmp_path):
    r=run_texts(tmp_path,'1.1 Сила тока модуля EL-8 — 5 А.\n1.2 Сила тока модуля EL-9 — 6 А.\n'
                        '2.1 Доля примеси смеси MX-3 — 0,02 %.\n2.2 Доля примеси смеси MX-4 — 0,03 %.')
    assert len(r['indicators'])==4 and not r['conflicts']


def test_compound_attribute_dimension_checks():
    from app.extract import _attr_entity
    from app import nlp
    assert nlp.attr_fits('доля','percent') and not nlp.attr_fits('доля','mass')
    assert _attr_entity('Сила тока модуля EL-8','current')[0]=='ток'
    assert _attr_entity('Сила тока модуля EL-8','force')[0]!='ток'
