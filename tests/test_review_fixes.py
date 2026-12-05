import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from app.ingest import Document, resolve_revisions
from app.pipeline import list_corpus, run_pipeline

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('day,old_active', [('2026-12-04', True), ('2026-12-05', False), ('2026-12-06', False)])
def test_future_supersedes(day, old_active):
    old = Document('OLD', 'old.txt', 'Old', 'standard', 2, '2025-01-01', doc_code='ABC-100', revision='1')
    new = Document('NEW', 'new.txt', 'New', 'standard', 2, '2026-11-01',
                   effective_date='2026-12-05', doc_code='ABC-100', revision='2', supersedes='OLD')
    resolve_revisions([old, new], day)
    assert old.in_force is old_active
    assert new.in_force is not old_active
    if not old_active:
        assert 'NEW' in old.force_note


def test_unknown_transition_date_preserves_old():
    old = Document('OLD', 'old.txt', 'Old', 'standard', 2, '2025-01-01')
    new = Document('NEW', 'new.txt', 'New', 'standard', 2, '', supersedes='OLD')
    resolve_revisions([old, new], '2026-12-05')
    assert old.in_force


@pytest.mark.parametrize('reverse', [False, True])
def test_confirmed_reference_demo(reverse):
    paths = list_corpus(ROOT / 'fixtures/demo')
    if reverse:
        paths.reverse()
    result = run_pipeline(paths, reference={'filename': '01-reference.txt', 'clause': '3.2', 'confirmed': True})
    claims = {c['claim_id']: c for c in result['claims']}
    automatic = [c for c in result['conflicts'] if c['rule_applied'] == 'operator_reference']
    assert len(automatic) == 2
    assert sorted(claims[c['target_claim']]['value_num'] for c in automatic) == [18, 24]
    assert all(c['proposed_value'] == '12 месяцев' and '3.2' in c['explanation'] for c in automatic)
    assert len([c for c in result['conflicts'] if c['expert_required']]) == 1
    assert any('Другая модификация' in n['note'] for n in result['notes'])
    with pytest.raises(ValueError, match='подтверждён'):
        run_pipeline(paths, reference={'filename': '01-reference.txt', 'confirmed': False})


def test_review_rejection_is_not_resolution(tmp_path, monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE', str(tmp_path))
    import app.main as main
    importlib.reload(main)
    client = TestClient(main.app)
    assert client.post('/api/analyze', json={'corpus':'synthetic','backend':'rules'}).status_code == 200
    for c in client.get('/api/conflicts').json():
        if not c['is_info']:
            assert client.post(f"/api/conflicts/{c['conflict_id']}/decision", json={'action':'reject'}).status_code == 200
    dash = client.get('/api/dashboard').json()
    assert dash['review_complete'] and not dash['all_resolved']
    assert dash['fixed'] == dash['applied'] == 0
    report = client.get('/api/export/html').text
    assert 'ревью завершено' in report and 'Устранение не проверено' in report


def test_reference_equivalent_units_and_different_regime(tmp_path):
    for name, value in [('01-reference.txt', '12 месяцев'), ('02-regulation.txt', '1 год')]:
        text = (ROOT / 'fixtures/demo' / name).read_text(encoding='utf-8')
        if name.startswith('02'):
            text = text.replace('24 месяца', value)
        (tmp_path / name).write_text(text, encoding='utf-8')
    ref = {'filename':'01-reference.txt', 'confirmed': True}
    result = run_pipeline(list_corpus(tmp_path), reference=ref)
    assert not result['conflicts']
    p = tmp_path / '02-regulation.txt'
    text = p.read_text(encoding='utf-8').replace('штатном', 'аварийном').replace('1 год', '24 месяца')
    p.write_text(text, encoding='utf-8')
    result = run_pipeline(list_corpus(tmp_path), reference=ref)
    assert len(result['conflicts']) == 1 and result['conflicts'][0]['expert_required']


def test_future_cancellation_link(tmp_path):
    from app.pipeline import load_corpus
    from app.links import find_links, apply_cancellations
    old = tmp_path / 'old.txt'
    new = tmp_path / 'new.txt'
    old.write_text('doc_id: OLD\ndoc_code: ABC-100\nversion_date: 2025-01-01\n\n1.1 Интервал контроля — 12 месяцев.\n')
    new.write_text('doc_id: NEW\ndoc_code: DEF-200\nversion_date: 2026-11-01\neffective_date: 2026-12-05\n\n1.1 Отменяет ABC-100.\n')
    for day, active in [('2026-12-04', True), ('2026-12-05', False)]:
        docs = load_corpus([old, new])
        resolve_revisions(docs, day)
        links = find_links(docs)
        assert any(l.relation == 'cancels' for l in links)
        apply_cancellations(docs, links, day)
        assert docs[0].in_force is active
        if not active:
            assert 'NEW' in docs[0].force_note and '1.1' in docs[0].force_note


def test_reference_api_apply_and_pending_verification(tmp_path, monkeypatch):
    monkeypatch.setenv('SBORSHCHIK_WORKSPACE', str(tmp_path))
    import app.main as main
    importlib.reload(main)
    client = TestClient(main.app)
    files = [('files', (p.name, p.read_bytes(), 'text/plain')) for p in list_corpus(ROOT / 'fixtures/demo')]
    uploaded = client.post('/api/upload', files=files).json()
    response = client.post('/api/analyze', json={'corpus': uploaded['corpus'], 'backend':'rules',
        'reference': {'filename':'01-reference.txt', 'clause':'3.2', 'confirmed':True}})
    assert response.status_code == 200, response.text
    client.post('/api/accept-all', json={})
    dash = client.get('/api/dashboard').json()
    assert dash['approved'] == 2 and dash['applied'] == 0
    response = client.post('/api/apply', json={})
    assert response.status_code == 200, response.text
    for result in response.json()['results']:
        assert '12 месяцев' in client.get('/api/output/' + result['files']['txt']).text
    dash = client.get('/api/dashboard').json()
    assert dash['applied'] == 2 and dash['verification_status'] == 'pending_recheck'
    assert not dash['all_resolved']


def test_reference_preserves_conflicts_in_other_modification(tmp_path):
    other_b = tmp_path / '06-other-b.txt'
    other_b.write_text(
        '5.4 Для насоса Н-1 модификации Б в штатном режиме '
        'интервал периодического контроля составляет 30 месяцев.\n',
        encoding='utf-8',
    )
    paths = list_corpus(ROOT / 'fixtures/demo') + [other_b]
    reference = {'filename': '01-reference.txt', 'clause': '3.2', 'confirmed': True}
    result = run_pipeline(paths, backend='rules', reference=reference)
    claims = {c['claim_id']: c for c in result['claims']}
    b_pairs = [
        {a['value_num'], b['value_num']}
        for conflict in result['conflicts']
        if (a := claims[conflict['claim_a']])['modification'] == 'Б'
        and (b := claims.get(conflict['claim_b'], {})).get('modification') == 'Б'
    ]
    assert b_pairs == [{24, 30}]


@pytest.mark.parametrize('day, expected', [
    ('2025-12-31', {'A': True, 'B': False, 'C': False}),
    ('2026-12-04', {'A': False, 'B': True, 'C': False}),
    ('2026-12-05', {'A': False, 'B': False, 'C': True}),
])
def test_cancellation_survives_replacement_of_source(tmp_path, day, expected):
    docs = {
        'a.txt': 'doc_id: A\ndoc_code: ABC-100\nversion_date: 2025-01-01\n\n1.1 Требование действует.\n',
        'b.txt': 'doc_id: B\ndoc_code: DEF-200\nversion_date: 2026-01-01\n\n1.1 Отменяет ABC-100.\n',
        'c.txt': 'doc_id: C\ndoc_code: DEF-200\nversion_date: 2026-12-05\nsupersedes: B\n\n1.1 Новая редакция.\n',
    }
    for name, content in docs.items():
        (tmp_path / name).write_text(content, encoding='utf-8')
    result = run_pipeline(list_corpus(tmp_path), backend='rules', analysis_date=day)
    actual = {doc['doc_id']: doc for doc in result['documents']}
    assert {doc_id: doc['in_force'] for doc_id, doc in actual.items()} == expected
    if not expected['A']:
        assert 'документом B' in actual['A']['force_note']
        assert '1.1' in actual['A']['force_note']


def test_pdf_without_text_requires_manual_review(tmp_path, monkeypatch):
    from pypdf import PdfWriter

    monkeypatch.setenv('SBORSHCHIK_WORKSPACE', str(tmp_path / 'work'))
    import app.main as main
    importlib.reload(main)
    inputs = tmp_path / 'inputs'
    inputs.mkdir()
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.write(inputs / 'scan.pdf')
    client = TestClient(main.app)
    upload = client.post('/api/upload', files={'files': ('scan.pdf', (inputs / 'scan.pdf').read_bytes(), 'application/pdf')})
    assert upload.status_code == 200, upload.text
    response = client.post('/api/analyze', json={'corpus': upload.json()['corpus'], 'backend': 'rules'})
    assert response.status_code == 200, response.text
    analysis = response.json()
    assert not analysis['dashboard']['analysis_complete']
    assert not analysis['dashboard']['review_complete']
    manual = analysis['run']['workflow']['manual_review']
    assert len(manual) == 1 and manual[0]['filename'] == 'scan.pdf'
    assert client.get('/api/documents').json()[0]['needs_manual_review']
    recheck = client.post('/api/recheck')
    assert recheck.status_code == 200, recheck.text
    checked = recheck.json()
    assert checked['verification']['workflow']['manual_review'] == manual
    assert not checked['verification']['complete']
    assert not checked['verification']['all_resolved']
    assert checked['dashboard']['verification_status'] == 'incomplete'


def test_output_copies_with_same_stem_are_distinct(tmp_path):
    from app.edits import write_outputs

    edits = [{'start': 0, 'end': 1, 'new': 'P'}]
    docs = [
        {'doc_id': 'PDF', 'filename': 'part.pdf', 'text': 'part.pdf', 'title': 'PDF'},
        {'doc_id': 'DOCX', 'filename': 'part.docx', 'text': 'part.docx', 'title': 'DOCX'},
    ]
    first, second = [write_outputs(doc, edits, tmp_path) for doc in docs]
    for kind in ('txt', 'diff', 'docx'):
        assert first[kind] != second[kind]
        assert Path(first[kind]).is_file() and Path(second[kind]).is_file()
    assert Path(first['txt']).read_text('utf-8') == 'Part.pdf'
    assert Path(second['txt']).read_text('utf-8') == 'Part.docx'
