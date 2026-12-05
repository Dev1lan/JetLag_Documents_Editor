"""Cross-language regressions and broad external benchmark floors; no live model required."""
from pathlib import Path
import json
import subprocess
import sys
import pytest
from app.pipeline import run_pipeline
from app.english import canonical_tokens

ROOT=Path(__file__).resolve().parents[1]


def pair(tmp_path,ru,en):
    paths=[]
    for i,text in enumerate([ru,en]):
        p=tmp_path/f'{i}.txt';p.write_text(text,'utf-8');paths.append(p)
    return run_pipeline(paths,backend='rules',analysis_date='2026-12-05')


@pytest.mark.parametrize('ru,en',[
    ('Давление газа в ресивере RX-72 — 6 МПа.','Gas pressure in receiver RX-72 is 7 MPa.'),
    ('Усилие сжатия пружины SP-51 — 500 Н.','Compression force of spring SP-51 is 600 N.'),
    ('Угол поворота рукоятки H-4 — 20 °.','Rotation angle of handle H-4 is 25 degrees.'),
    ('Число циклов привода AC-8 — 300 циклов.','Number of cycles of actuator AC-8 is 320 cycles.'),
    ('Частота вращения ротора RT-6 — 900 об/мин.','Rotational speed of rotor RT-6 is 1000 r/min.'),
    ('Расход масла насоса O-3 — 3 л/мин.','Oil flow rate of pump O-3 is 4000 mL/min.'),
    ('Диаметр корпуса HS-9 — 40 мм.','Diameter of housing HS-9 is 45 mm.'),
    ('Напряжение питания реле RL-3 — 24 В.','Supply voltage of relay RL-3 is 28 V.'),
])
def test_new_objects_and_parameters(tmp_path,ru,en):
    r=pair(tmp_path,ru,en)
    assert len(r['conflicts'])==1
    assert r['run']['workflow']['coverage']['confirmed_english_values']==1
    docs={d['doc_id']:d['text'] for d in r['documents']}
    for c in r['claims']:
        assert docs[c['doc_id']][c['quote_start']:c['quote_end']]==c['quote']


def test_startup_and_shutdown_are_not_same_condition(tmp_path):
    same=pair(tmp_path,'Масса насоса P-3 при запуске — 6 кг.',
              'Mass of pump P-3 is 7 kg during start-up.')
    assert len(same['conflicts'])==1
    different=pair(tmp_path,'Масса насоса P-3 при запуске — 6 кг.',
                   'Mass of pump P-3 is 7 kg during shutdown.')
    assert not different['conflicts']
    assert canonical_tokens('during start-up')!=canonical_tokens('during shutdown')


def test_same_identifier_is_not_permission_to_merge_objects(tmp_path):
    r=pair(tmp_path,'Давление газа в ресивере X-5 — 6 МПа.',
           'Pressure of valve X-5 is 7 MPa.')
    assert not r['conflicts']
    cov=r['run']['workflow']['coverage']
    assert len(cov['unmatched_objects'])==1 and cov['needs_review']
    assert not r['run']['workflow']['complete']


def test_same_identifier_different_parameters(tmp_path):
    r=pair(tmp_path,'Рабочее давление насоса P-3 — 5 МПа.',
           'Temperature of pump P-3 is 70 °C.')
    assert not r['conflicts'] and not r['run']['workflow']['coverage']['unmatched_objects']


def test_dimensions_checked_before_extracting(tmp_path):
    r=pair(tmp_path,'Давление насоса P-3 — 5 МПа.','Pressure of pump P-3 is 6 kg.')
    cov=r['run']['workflow']['coverage']
    assert cov['unparsed_values'] and not r['run']['workflow']['complete']
    assert not r['conflicts']


def test_unknown_attribute_not_silently_skipped(tmp_path):
    r=pair(tmp_path,'Масса насоса P-3 — 5 кг.',
           'Mass of pump P-3 is 5 kg.\nUncatalogued property of housing Z-8 is 6 MPa.')
    cov=r['run']['workflow']['coverage']
    assert cov['observed_english_values']==2 and cov['confirmed_english_values']==1
    assert cov['unparsed_values'][0]['quote'].endswith('6 MPa.')
    assert not r['run']['workflow']['complete'] and not r['conflicts']


def test_unknown_translation_stays_visible(tmp_path):
    r=pair(tmp_path,'Давление емкости V-4 — 6 МПа.','Pressure of vessel V-4 is 7 MPa.')
    cov=r['run']['workflow']['coverage']
    assert cov['unmatched_objects'] and not r['conflicts']
    assert not r['run']['workflow']['complete']


@pytest.mark.parametrize('cohort,minimum',[('ru-ru',196),('en-en',198),('ru-en',198)])
def test_external_benchmark_no_false_cards_and_no_missing_extraction(tmp_path,cohort,minimum):
    command=[sys.executable,str(ROOT/'scripts/benchmark_precision_recall.py')]
    if cohort!='ru-ru':command=[sys.executable,str(ROOT/'scripts/benchmark_english.py'),'--cohort',cohort]
    out=tmp_path/cohort
    result=subprocess.run(command+['--out',str(out)],cwd=ROOT,capture_output=True,text=True,timeout=90)
    assert result.returncode==0,result.stdout+result.stderr
    summary=json.loads((out/'summary.json').read_text())
    assert summary['tp']>=minimum and summary['fp']==0
    assert summary['fn_missing_numeric_claim']==0
    assert summary['controls_with_both_sides_extracted']==200


@pytest.mark.parametrize('condition',['before start-up','after start-up','except during start-up'])
def test_different_event_phases_do_not_become_same_scope(tmp_path,condition):
    r=pair(tmp_path,'Масса насоса P-3 при запуске — 6 кг.',
           f'Mass of pump P-3 is 7 kg {condition}.')
    assert not r['conflicts']


def test_new_coverage_fields_do_not_leak_contacts(tmp_path):
    contact='engineer@example.test'
    r=pair(tmp_path,'Масса насоса P-3 — 5 кг.',
           f'Mass of pump P-3 is 5 kg.\nUncatalogued property for {contact} is 6 MPa.')
    assert r['run']['workflow']['coverage']['unparsed_values']
    assert contact not in json.dumps(r['run'],ensure_ascii=False)
