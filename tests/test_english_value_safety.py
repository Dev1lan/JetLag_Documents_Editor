"""Regression cases from the independent English/ontology review."""
import pytest
import openpyxl
from app.extract import find_values
from app import units
from test_english import run_texts
from test_defense_workflow import client  # noqa: F401


@pytest.mark.parametrize('literal,value',[
    ('1.5e+3',1500),('2.0e+3',2000),('0.15e+4',1500),('5e3',5000),
    ('.5',.5),('-.5',-.5),('1e-3',.001),('1/2',.5),('1,500',1500),('1 500',1500),
])
def test_whole_numeric_literals(literal,value):
    text=f'Pressure of pump P-1 is {literal} kPa.'
    got=find_values(text)
    assert len(got)==1 and got[0]['n1']==pytest.approx(value)
    assert text[got[0]['start']:got[0]['end']]==literal+' kPa'


@pytest.mark.parametrize('text',[
    'Pressure of pump P-1 is 1e+ kPa.',
    'Pressure of pump P-1 is 1/0 inch.',
    'Pressure of pump P-1 is 1e999 kPa.',
    'Pressure of pump P-1 is 100 kPa/minute2.',
])
def test_no_tail_or_partial_unit_recovery(text):
    assert not find_values(text)


@pytest.mark.parametrize('label,dim,factor',[
    ('mA','current',.001),('milliamperes','current',.001),('kilowatts','power',1),
    ('kPa/s','pressure_rate',.001),('MPa/s','pressure_rate',1),
])
def test_additional_units(label,dim,factor):
    u,n=units.match_unit(label)
    assert (u.dim,u.factor,n)==(dim,factor,len(label))


@pytest.mark.parametrize('left,right,conflict',[
    ('1.5e+3 kPa','2.0e+3 kPa',True),
    ('1.5e+3 kPa','0.15e+4 kPa',False),
    ('1.5e+3 kPa','1.5 MPa',False),
    ('.5 MPa','500 kPa',False),
])
def test_numeric_literal_pipeline(tmp_path,left,right,conflict):
    r=run_texts(tmp_path,f'Pressure of pump P-1 is {left}.',f'Pressure of pump P-1 is {right}.')
    assert len(r['indicators'])==1
    assert bool(r['conflicts'])==conflict
    if not conflict:assert any(n['kind']=='consistent' for n in r['notes'])
    for c in r['claims']:
        d=next(d for d in r['documents'] if d['doc_id']==c['doc_id'])
        assert d['text'][c['value_start']:c['value_end']]==c['value_raw']


def test_pressure_rate_not_pressure_even_with_identical_name(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is 100 kPa/s.','Pressure of pump P-1 is 5 MPa.')
    assert {c['dim'] for c in r['claims']}=={'pressure_rate','pressure'}
    assert not r['conflicts']


@pytest.mark.parametrize('left,right',[
    ('under load','under no load'),('during cooling','except during cooling'),
    ('during cooling','not during cooling'),('after cooling','before cooling'),
])
def test_opposite_conditions_never_get_priority_replacement(tmp_path,left,right):
    r=run_texts(tmp_path,f'doc_type: standard\n\nPressure of pump P-1 is 5 MPa {left}.',
                f'doc_type: technical\n\nPressure of pump P-1 is 8 MPa {right}.')
    assert len([c for c in r['claims'] if c['kind']=='numeric'])==2
    assert not r['conflicts']


def test_same_condition_still_conflicts(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is 5 MPa under load.','Pressure of pump P-1 is 8 MPa under load.')
    assert len(r['conflicts'])==1


@pytest.mark.parametrize('point,conflict',[(4,False),(5,True),(5.001,True)])
def test_strict_upper_boundary(tmp_path,point,conflict):
    r=run_texts(tmp_path,'Pressure of pump P-1 is less than 5 MPa.',f'Pressure of pump P-1 is {point} MPa.')
    assert bool(r['conflicts'])==conflict
    assert next(c for c in r['claims'] if c['bound']=='max')['hi_open']
    assert all(c['proposed_value'] is None for c in r['conflicts'])


@pytest.mark.parametrize('point,conflict',[(3,False),(1,True),(5,True),(6,True)])
def test_double_strict_bounds(tmp_path,point,conflict):
    r=run_texts(tmp_path,'Pressure of pump P-1 is more than 1 MPa and less than 5 MPa.',
                f'Pressure of pump P-1 is {point} MPa.')
    assert bool(r['conflicts'])==conflict
    numeric=[c for c in r['claims'] if c['kind']=='numeric']
    assert len(numeric)==2
    bound=next(c for c in numeric if c['bound']=='range')
    assert bound['lo']==1 and bound['hi']==5 and bound['lo_open'] and bound['hi_open']


@pytest.mark.parametrize('property,left,right',[
    ('Current','100 mA','200 mA'),('Power','2 kilowatts','3 kilowatts'),
    ('Length','1/2 inch','3/4 inch'),('Rotation speed','100 rpm','200 rpm'),
])
def test_previously_missing_properties(tmp_path,property,left,right):
    r=run_texts(tmp_path,f'{property} of pump P-1 is {left}.',f'{property} of pump P-1 is {right}.')
    assert len(r['conflicts'])==1


@pytest.mark.parametrize('text',[
    'Current of pump P-1 is 100 mA; mass of pump P-1 is 2 kg.',
    'Mass of pump P-1 is 2 kg and current is 100 mA.',
])
def test_multiple_properties_not_silently_skipped(tmp_path,text):
    r=run_texts(tmp_path,text)
    assert {'current','mass'} <= {c['dim'] for c in r['claims']} or r['run']['workflow']['coverage']['needs_review']


def test_unsupported_compound_is_incomplete_even_beside_known_value(tmp_path):
    r=run_texts(tmp_path,'Mass of pump P-1 is 2 kg and pressure is 100 kPa/min.')
    assert r['run']['workflow']['coverage']['unparsed_values']
    assert not r['run']['workflow']['complete']


@pytest.mark.parametrize('text,value',[
    ('Pump status is enabled.','включено'),('Pump status shall be disabled.','выключено'),
    ('Pump status — active.','активно'),('Valve status is open.','открыто'),
])
def test_declarative_status(tmp_path,text,value):
    r=run_texts(tmp_path,text)
    assert any(c['kind']=='enum' and c['enum_value']==value for c in r['claims'])


@pytest.mark.parametrize('rows',[
    [('Parameter','Value','Unit'),('Pressure of pump P-1',5,'MPa')],
    [('Parameter','Object','Value','Unit'),('Pressure','pump P-1',5,'MPa')],
    [('Pressure of pump P-1',5,'MPa')],
    [('Pressure of pump P-1, MPa',5)],
])
def test_xlsx_numeric_column_schemas(tmp_path,rows):
    from app.pipeline import run_pipeline
    a=tmp_path/'data.xlsx';wb=openpyxl.Workbook()
    for row in rows:wb.active.append(row)
    wb.save(a);wb.close()
    b=tmp_path/'other.txt';b.write_text('Pressure of pump P-1 is 8 MPa.')
    r=run_pipeline([a,b],analysis_date='2026-12-05')
    assert len(r['conflicts'])==1


@pytest.mark.parametrize('text',[
    'Pressure of pump P-1 is 1e+ kPa.',
    'Length of pump P-1 is 1/0 inch.',
    'Pressure of pump P-1 is 1e999 kPa.',
])
def test_malformed_measurements_are_not_complete(tmp_path,text):
    r=run_texts(tmp_path,text)
    assert r['run']['workflow']['coverage']['unparsed_values']
    assert not r['run']['workflow']['complete']


def test_scientific_range_is_not_reduced_to_last_endpoint():
    got=find_values('Pressure of pump P-1 is from 1.5e+3 to 2.0e+3 kPa.')
    assert len(got)==1 and (got[0]['bound'],got[0]['n1'],got[0]['n2'])==('range',1500,2000)


def test_different_strict_limits_are_detected(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is less than 4 MPa.','Pressure of pump P-1 is less than 5 MPa.')
    assert len(r['conflicts'])==1


def test_open_endpoint_not_lost_in_containment():
    from app.extract import Claim
    from app.detect import _within
    from types import SimpleNamespace as NS
    assert not _within(NS(lo=1,hi=5,lo_open=False,hi_open=False),NS(lo=1,hi=5,lo_open=False,hi_open=True))


def test_no_load_same_condition_still_compares(tmp_path):
    r=run_texts(tmp_path,'Pressure of pump P-1 is 5 MPa under no load.', 'Pressure of pump P-1 is 8 MPa under no load.')
    assert len(r['conflicts'])==1


def test_material_in_prose(tmp_path):
    r=run_texts(tmp_path,'Material of pump P-1 is steel.','Material of pump P-1 is aluminium.')
    assert len(r['conflicts'])==1 and all(c['kind']=='enum' for c in r['claims'])


def test_model_cannot_erase_strict_boundary(tmp_path):
    from app import indicator_flow
    from app.ingest import load_document
    p=tmp_path/'strict.txt';p.write_text('Pressure of pump P-1 is less than 5 MPa.')
    d=load_document(p,'D')
    spec=indicator_flow.IndicatorSpec(name='pressure',entity='pump P-1',attribute='pressure',units=['MPa'])
    row={'quote':d.text,'offset':0,'value_text':'less than 5 MPa','condition_known':True}
    c=indicator_flow.occurrence(d,spec,'key',row,0,d.text)
    assert c.hi_open and c.scope_known
    assert indicator_flow.occurrence(d,spec,'key',{**row,'value_text':'5 MPa'},0,d.text) is None


def test_model_cannot_take_exponent_tail_as_value(tmp_path):
    from app import indicator_flow
    from app.ingest import load_document
    p=tmp_path/'exp.txt';p.write_text('Pressure of pump P-1 is 1.5e+3 kPa.')
    d=load_document(p,'D')
    spec=indicator_flow.IndicatorSpec(name='pressure',entity='pump P-1',attribute='pressure',units=['kPa'])
    row={'quote':d.text,'offset':0,'value_text':'3 kPa','condition_known':True}
    assert indicator_flow.occurrence(d,spec,'key',row,0,d.text) is None


@pytest.mark.parametrize('point,conflict',[(3,False),(1,True),(5,True)])
def test_double_bounds_with_shared_unit(tmp_path,point,conflict):
    r=run_texts(tmp_path,'Pressure of pump P-1 is more than 1 and less than 5 MPa.',f'Pressure of pump P-1 is {point} MPa.')
    assert bool(r['conflicts'])==conflict
    assert any(c['bound']=='range' and c['lo']==1 and c['hi']==5 for c in r['claims'])


def test_second_property_keeps_its_object(tmp_path):
    r=run_texts(tmp_path,'Mass of pump P-1 is 2 kg and current is 100 mA.',
                'Current of pump P-1 is 200 mA.')
    assert len(r['conflicts'])==1
    current=[c for c in r['claims'] if c['dim']=='current']
    assert len(current)==2 and current[0]['indicator_id']==current[1]['indicator_id']


def test_scientific_value_actual_copy_and_recheck(client):
    from test_defense_workflow import analyze,post
    analyze(client,docs=[
        ('standard.txt',b'doc_type: standard\n\nPressure of pump P-1 is 1.5e+3 kPa.'),
        ('instruction.txt',b'doc_type: technical\n\nPressure of pump P-1 is 2.0e+3 kPa.')
    ],reference=False)
    conflicts=client.get('/api/conflicts').json()
    assert len(conflicts)==1 and '1500' in conflicts[0]['proposed_value']
    post(client,'accept-all',json={});post(client,'apply',json={})
    verification=post(client,'recheck',json={'backend':'rules'})['verification']
    assert verification['complete'] and verification['all_resolved']


def test_strict_boundary_visible_in_comparison_text(tmp_path):
    from app.detect import _interval_text
    from app.extract import extract_document
    from app.ingest import load_document
    p=tmp_path/'boundary.txt';p.write_text('Pressure of pump P-1 is less than 5 MPa.')
    c=extract_document(load_document(p,'D'))[0]
    assert _interval_text(c).startswith('< 5 ')
