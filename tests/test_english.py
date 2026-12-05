"""English and mixed-language requirements: anchors, scope, comparisons and actual copy recheck."""
from pathlib import Path
import pytest
from app import english, units, llm, indicator_flow
from app.extract import find_values, extract_document
from app.ingest import load_document
from app.pipeline import run_pipeline
from test_defense_workflow import client, post, analyze  # noqa: F401


def run_texts(tmp_path, *texts):
    paths=[]
    for i,text in enumerate(texts):
        p=tmp_path/f'english-{i}.txt';p.write_text(text,encoding='utf-8');paths.append(p)
    return run_pipeline(paths,analysis_date='2026-12-05')


@pytest.mark.parametrize('text,kind,n1,n2',[
    ('Pressure shall not exceed 5 MPa.','max',5,None),
    ('Pressure is no more than 5 MPa.','max',5,None),
    ('Pressure is at most 5 MPa.','max',5,None),
    ('Pressure is at least 5 MPa.','min',5,None),
    ('Pressure is not less than 5 MPa.','min',5,None),
    ('Pressure is between 4 and 6 MPa.','range',4,6),
    ('Pressure is from 4 to 6 MPa.','range',4,6),
    ('Length is 12 ± 0.5 mm.','tol',12,None),
    ('Inspection interval is twelve months.','eq',12,None),
    ('Revise the AMP within 12 months.','max',12,None),
])
def test_english_value_bounds(text,kind,n1,n2):
    values=find_values(text)
    assert len(values)==1
    assert (values[0]['bound'],values[0]['n1'],values[0]['n2'])==(kind,n1,n2)


@pytest.mark.parametrize('label,dim,value',[
    ('MPa','pressure',1),('kPa','pressure',.001),('kg','mass',1),('mm','length',1),
    ('cm','length',10),('years','calendar',12),('months','calendar',1),
    ('flight hours','flight_hours',1),('flight cycles','cycles',1),
    ('inches','length',25.4),('L/min','flow',1),('seconds','duration',1/3600),
])
def test_english_units(label,dim,value):
    u=units.lookup(label)
    assert u.dim==dim and units.to_base(1,u)==pytest.approx(value)


def test_en_en_conflict_literal_quotes(tmp_path):
    r=run_texts(tmp_path,'Operating pressure of pump P-1 shall not exceed 5 MPa.',
                'Operating pressure of pump P-1 shall not exceed 8 MPa.')
    assert len(r['conflicts'])==1
    docs={d['doc_id']:d for d in r['documents']}
    for c in r['claims']:
        text=docs[c['doc_id']]['text']
        assert text[c['quote_start']:c['quote_end']]==c['quote']
        assert text[c['value_start']:c['value_end']]==c['value_raw']
    assert all(d['language']=='en' for d in r['documents'])


def test_ru_en_same_indicator(tmp_path):
    r=run_texts(tmp_path,'Рабочее давление насоса P-1 — не более 5 МПа.',
                'Operating pressure of pump P-1 shall not exceed 8 MPa.')
    assert len(r['indicators'])==1 and len(r['conflicts'])==1


def test_equivalent_units_are_consistent(tmp_path):
    r=run_texts(tmp_path,'Mass of pump P-1 is 1 kg.','Масса насоса P-1 — 1000 г.')
    assert not r['conflicts']
    assert any(n['kind']=='consistent' for n in r['notes'])


def test_same_document_conflict(tmp_path):
    r=run_texts(tmp_path,'1.1 Pressure of pump P-1 is 5 MPa.\n1.2 Pressure of pump P-1 is 8 MPa.')
    assert len(r['conflicts'])==1 and r['conflicts'][0]['expert_required']


def test_modifications_not_conflated(tmp_path):
    r=run_texts(tmp_path,'Inspection interval of pump P-1 modification A is 12 months.',
                'Inspection interval of pump P-1 modification B is 24 months.')
    assert not r['conflicts'] and any(n['kind']=='compatible' for n in r['notes'])


def test_ru_en_modification_a(tmp_path):
    r=run_texts(tmp_path,'Интервал контроля насоса P-1 модификации А — 12 месяцев.',
                'Inspection interval of pump P-1 modification A is 24 months.')
    assert len(r['conflicts'])==1


def test_exception_retained(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is 5 MPa, except during emergency operation.',
                'Pressure of pump P-1 is 8 MPa.')
    en=next(c for c in r['claims'] if 'except' in c['quote'])
    assert 'except during emergency operation' in en['condition']
    assert not any(c['rule_applied']=='hierarchy' and not c['expert_required'] for c in r['conflicts'])


def test_boolean_and_modality(tmp_path):
    r=run_texts(tmp_path,'Pump status: enabled.','Pump status: disabled.')
    assert len(r['conflicts'])==1 and all(c['kind']=='enum' for c in r['claims'])
    assert english.modality('Inspection shall be performed.')=='must'
    assert english.modality('Inspection must not be performed.')=='prohibited'
    assert english.modality('Inspection is not required.')=='may_not'
    assert english.modality('Inspection should be performed.')==''
    assert english.modality('No person may operate this aircraft.')=='prohibited'


def test_mixed_document_keeps_both_languages(tmp_path):
    r=run_texts(tmp_path,'1.1 Масса насоса P-1 — 1 кг.\n1.2 Mass of pump P-1 is 2 kg.')
    assert r['documents'][0]['language']=='mixed'
    assert len(r['conflicts'])==1


def test_llm_english_occurrence_and_fabricated_quote(tmp_path):
    p=tmp_path/'source.txt';p.write_text('Pressure of pump P-1 is at least 5 MPa.')
    doc=load_document(p,'D')
    spec=indicator_flow.IndicatorSpec(name='pressure',entity='pump P-1',attribute='pressure',units=['MPa'])
    row={'quote':doc.text,'offset':0,'value_text':'at least 5 MPa','condition_known':True}
    c=indicator_flow.occurrence(doc,spec,'key',row,0,doc.text)
    assert c and c.key_attr=='давление' and c.bound=='min' and 'насос' in c.key_entity
    assert indicator_flow.occurrence(doc,spec,'key',{**row,'quote':'Pressure is 99 MPa.'},0,doc.text) is None


def test_easa_metadata_and_deadline(tmp_path):
    text=('EASA AD No.: 2024-0053\nIssued: 23 February 2024\nEffective Date: 08 March 2024\n'
          'AMP Revision:\n(3) Within 12 months after the effective date of this AD, revise the approved AMP.')
    p=tmp_path/'ad.txt';p.write_text(text)
    d=load_document(p,'E')
    assert (d.doc_code,d.effective_date,d.version_date)==('2024-0053','2024-03-08','2024-02-23')
    assert d.doc_type=='normative'
    c=next(c for c in extract_document(d) if c.kind=='numeric')
    assert c.value_raw=='Within 12 months' and c.bound=='max'


def test_english_copy_and_recheck(client):
    docs=[('reference.txt',b'title: Pump standard\ndoc_type: standard\n\n1.1 Operating pressure of pump P-1 shall not exceed 5 MPa.'),
          ('instruction.txt',b'title: Pump instruction\ndoc_type: technical\n\n1.1 Operating pressure of pump P-1 shall not exceed 8 MPa.')]
    analyze(client,docs=docs,reference=False)
    cards=client.get('/api/conflicts').json()
    assert len(cards)==1 and cards[0]['proposed_value']=='5 MPa'
    post(client,'accept-all',json={});result=post(client,'apply',json={})
    links=result['results'][0]['files'];text=client.get('/api/output/'+links['txt']).text
    assert 'not exceed 5 MPa' in text and 'МПа' not in text
    v=post(client,'recheck',json={'backend':'rules'})['verification']
    assert v['complete'] and v['all_resolved']


def test_ru_to_en_replacement_uses_target_unit(client):
    docs=[('reference.txt','title: Эталон массы\ndoc_type: standard\n\n1.1 Масса насоса P-1 — 1 кг.'.encode()),
          ('instruction.txt',b'title: Pump mass\ndoc_type: technical\n\n1.1 Mass of pump P-1 is 2000 g.')]
    analyze(client,docs=docs,reference=False)
    card=client.get('/api/conflicts').json()[0]
    assert card['proposed_value']=='1000 g'
    post(client,'accept-all',json={});post(client,'apply',json={})
    assert post(client,'recheck',json={'backend':'rules'})['verification']['all_resolved']


@pytest.mark.parametrize('text,expected',[
    ('Pressure of pump P-1 is 1,000 kPa.',1000),
    ('Length of shaft S-1 is 12,000.5 mm.',12000.5),
    ('Temperature of oil is -40 °C.',-40),
])
def test_english_number_formats(text,expected):
    values=find_values(text)
    assert len(values)==1 and values[0]['n1']==expected


def test_easa_corpus_provenance_and_current_revision():
    import json,hashlib
    root=Path(__file__).resolve().parents[1]/'data/english/easa'
    rows=json.loads((root/'sources.json').read_text())
    assert len(rows)==5
    for row in rows:
        p=root/row['text_file']
        assert hashlib.sha256(p.read_bytes()).hexdigest()==row['text_sha256']
        assert row['source_url']=='https://ad.easa.europa.eu/ad/'+row['id']
    r=run_pipeline(sorted(root.glob('*.txt')),analysis_date='2026-12-05')
    assert [d['doc_code'] for d in r['documents'] if d['in_force']]==['2024-0053']
    deadlines=[c for c in r['claims'] if c['kind']=='numeric' and c['value_raw']=='Within 12 months']
    assert len(deadlines)==5 and all(c['bound']=='max' for c in deadlines)


def test_unknown_conditions_cannot_offer_automatic_replacement(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is 5 MPa at temperatures below -20 °C.',
                'Pressure of pump P-1 is 8 MPa.')
    assert r['conflicts'] and all(c['expert_required'] for c in r['conflicts'])


def test_distinct_objects_not_merged(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is 5 MPa.','Pressure of pump P-2 is 8 MPa.')
    assert len(r['indicators'])==2 and not r['conflicts']


def test_compound_units_before_single_symbols():
    assert units.lookup('N·m').dim=='torque'
    assert units.lookup('N m').dim=='torque'
    assert units.lookup('m/s').dim=='speed'
    assert units.lookup('kg/h').dim=='mass_flow'


def test_english_table_units_in_header(tmp_path):
    r=run_texts(tmp_path,'Operating pressure of pump P-1, MPa | 5',
                'Operating pressure of pump P-1 is 8 MPa.')
    assert len(r['indicators'])==1 and len(r['conflicts'])==1


def test_cross_language_unknown_prose_not_automatically_translated():
    from app.english import enum_replacement
    assert enum_replacement({'kind':'enum','enum_value':'да'},{'quote':'Pump enabled: no.','value_raw':'no'})=='yes'
    assert enum_replacement({'kind':'enum','enum_value':'неизвестный материал'},{'quote':'Material: steel.','value_raw':'steel'}) is None


def test_negative_numeric_requirement_needs_expert(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 must not be 5 MPa.','Pressure of pump P-1 is 8 MPa.')
    assert r['conflicts'] and all(c['expert_required'] for c in r['conflicts'])


def test_model_cannot_drop_bound_from_english_quote(tmp_path):
    p=tmp_path/'source.txt';p.write_text('Pressure of pump P-1 shall not exceed 5 MPa.')
    d=load_document(p,'D')
    spec=indicator_flow.IndicatorSpec(name='pressure',entity='pump P-1',attribute='pressure',units=['MPa'])
    row={'quote':d.text,'value_text':'5 MPa','offset':0,'condition_known':True}
    assert indicator_flow.occurrence(d,spec,'key',row,0,d.text) is None


@pytest.mark.parametrize('suffix',['.docx','.xlsx','.pdf'])
def test_english_non_txt_inputs(tmp_path,suffix):
    path=tmp_path/('english'+suffix)
    if suffix=='.docx':
        from docx import Document
        d=Document();d.add_paragraph('Pressure of pump P-1 is 5 MPa.');d.save(path)
    elif suffix=='.xlsx':
        from openpyxl import Workbook
        w=Workbook();w.active.append(['Pressure of pump P-1 is 5 MPa.']);w.save(path)
    else:
        from test_pdf_copy import make_pdf
        make_pdf(path)
    doc=load_document(path,'EN')
    claims=extract_document(doc)
    numeric=[c for c in claims if c.kind=='numeric']
    assert numeric
    assert all(doc.text[c.quote_start:c.quote_end]==c.quote for c in numeric)


def test_english_definitions_keep_source(tmp_path):
    r=run_texts(tmp_path,'1.1 Pressure means force applied per unit area.')
    c=r['claims'][0]
    assert c['kind']=='term' and c['key_entity']==['давление']
    assert c['definition']=='force applied per unit area'
    assert r['documents'][0]['text'][c['value_start']:c['value_end']]==c['value_raw']


def test_english_list_values(tmp_path):
    r=run_texts(tmp_path,'Operating mode: automatic.','Operating mode: manual.')
    assert len(r['conflicts'])==1 and all(c['kind']=='enum' for c in r['claims'])
