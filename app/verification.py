"""Recheck actual copies; decisions alone never prove consistency."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from .edits import PUBLIC_COPY_VERSION, apply_edits
from .ingest import load_document
from .pipeline import run_pipeline
from .recheck_report import build_report
from .table_review import TABLE_EDIT_ERROR, overlaps_table, schedule_tables
from . import privacy


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def signature(store, output):
    documents = store.all('documents')
    docs = sorted((d['doc_id'], d['sha256']) for d in documents)
    decisions = sorted((c['fingerprint'], c['status'], json.dumps(c.get('decision'), sort_keys=True, ensure_ascii=False))
                       for c in store.all('conflicts'))
    copies = []
    run = store.last_run() or {}
    for edit in store.edits():
        if edit.get('session_id') != run.get('session_id'):
            continue
        files = edit.get('files', {})
        paths = {key: output / files[key] for key in ('txt', 'pdf') if key in files}
        if edit.get('local_txt'):
            paths['local_txt'] = Path(edit['local_txt'])
        copies.append({key: hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None
                       for key, path in paths.items()})
    skipped = [item for item in run.get('workflow', {}).get('manual_review', []) if item.get('unreadable')]
    version = 8 if any(schedule_tables(d['text']) for d in documents) else 7
    payload = [version, docs, decisions, copies, run.get('backend'), run.get('analysis_date'), run.get('reference'), skipped,
               run.get('session_id')]
    return digest(json.dumps(payload, sort_keys=True, ensure_ascii=False))


def verify(store, output, backend=None, *, include_candidate=False):
    docs = [doc for doc in store.all('documents') if not doc.get('reference_only')]
    if not docs:
        raise ValueError('Сначала выполните анализ')
    run = store.last_run() or {}
    metadata_by_doc = privacy.register_stored_metadata(docs)
    g = privacy.guard()
    spans = {}
    for c in store.all('conflicts'):
        if c['status'] in ('accepted', 'edited'):
            sp = (c.get('decision') or {}).get('span')
            if not sp:
                raise ValueError('Для согласованного решения нет правки. Примените решения повторно')
            spans.setdefault(sp['doc_id'], []).append({**sp, 'conflict_id':c['conflict_id']})
    start_signature = signature(store, output)
    texts = {}
    sources = {}
    manual = []
    for doc in docs:
        original = doc['text']
        if doc['doc_id'] not in spans:
            texts[doc['doc_id']] = original
            continue
        if any(overlaps_table(schedule_tables(original), span['start'], span['end']) for span in spans[doc['doc_id']]):
            raise ValueError(TABLE_EDIT_ERROR)
        expected, applied = apply_edits(original, spans[doc['doc_id']])
        if any(e.get('skipped') for e in applied):
            # Identical sibling replacements are safe; conflicting overlaps are not.
            unique = {(e['start'], e['end'], e['new']) for e in spans[doc['doc_id']]}
            expected, applied = apply_edits(original, [dict(start=a,end=b,new=n) for a,b,n in unique])
            if any(e.get('skipped') for e in applied):
                raise ValueError('Есть пересекающиеся несовместимые правки; согласуйте их перед повторной сверкой')
        candidates = [e for e in store.edits() if e['doc_id'] == doc['doc_id']
                      and e.get('source_sha256') == doc['sha256']
                      and e.get('session_id') == run.get('session_id')
                      and e.get('privacy_version') == PUBLIC_COPY_VERSION]
        if not candidates:
            raise ValueError('Сначала запишите принятые правки в копии документов')
        safe_expected = g.redact(expected)
        for edit in reversed(candidates):
            public_path = output / edit['files']['txt']
            local_path = Path(edit['local_txt']) if edit.get('local_txt') else public_path
            if (local_path.is_file() and local_path.read_text('utf-8') == expected and public_path.is_file()
                    and public_path.read_text('utf-8') == safe_expected):
                break
        else:
            raise ValueError('Копия не соответствует текущим решениям. Повторно примените правки')
        if Path(doc['filename']).suffix.lower() == '.pdf':
            pdf = edit['files'].get('pdf')
            if not pdf:
                texts[doc['doc_id']] = original
                manual.extend(edit.get('manual_review') or [
                    {'doc_id': doc['doc_id'], 'filename': doc['filename'], 'reason': 'Правка PDF требует ручной проверки.'}])
                continue
            sources[doc['doc_id']] = output / pdf
        else:
            sources[doc['doc_id']] = local_path
        texts[doc['doc_id']] = expected
    backend = backend or run.get('backend', 'rules')
    with TemporaryDirectory(prefix='sborshchik-recheck-') as tmp:
        current = []
        for i, doc in enumerate(docs):
            p = Path(tmp) / f'{i:04d}.txt'
            p.write_text(texts[doc['doc_id']], 'utf-8')
            source = sources.get(doc['doc_id']) or Path(doc.get('path') or '')
            loaded = load_document(source, doc['doc_id']) if source.is_file() else load_document(p, doc['doc_id'])
            if loaded.text != texts[doc['doc_id']]:
                if doc['doc_id'] in sources:
                    raise ValueError('Содержимое сохранённой копии изменилось. Запишите правки повторно.')
                loaded = load_document(p, doc['doc_id'])
            if loaded.path == str(p):
                loaded.path = ''
            # Reuse source metadata and identifiers, but retain new positions/hash/text.
            for field in ('doc_id','title','doc_type','priority_level','version_date','effective_date',
                          'doc_code','revision','status','supersedes','superseded_by','basis','source_url','created_for_testing'):
                if field in doc:
                    setattr(loaded, field, doc[field])
            loaded.filename = doc['filename']
            metadata = metadata_by_doc[doc['doc_id']]
            if metadata:
                loaded.header['file_metadata'] = metadata
            for fr in loaded.fragments:
                fr.doc_id = loaded.doc_id
                fr.frag_id = f'{loaded.doc_id}:{fr.line_no}:{fr.start}'
            current.append(loaded)
        skipped = [item for item in run.get('workflow', {}).get('manual_review', []) if item.get('unreadable')]
        bank_ids = set(run.get('bank_reference_ids', []))
        bank = [entry for entry in store.reference_bank() if entry['id'] in bank_ids]
        result = run_pipeline([], backend=backend, analysis_date=run.get('analysis_date'),
                              reference=run.get('reference'), documents_override=current, unreadable_files=skipped,
                              confirmed_references=bank, additional_review=manual)
    if signature(store, output) != start_signature:
        raise ValueError('Документы или решения изменились во время сверки. Повторите проверку')
    remaining = [c for c in result['conflicts'] if not c.get('is_info')]
    complete = result['run']['workflow']['complete']
    verification = {'signature':start_signature, 'backend':result['run'].get('backend', backend),
            'requested_backend':backend, 'complete':complete,
            'remaining':len(remaining), 'all_resolved':not remaining and complete,
            'conflicts':remaining, 'claims':result['claims'],
            'compared_pairs':[{k: note[k] for k in ('claim_a', 'claim_b')}
                              for note in result.get('notes', ()) if note.get('claim_b')],
            'workflow':result['run']['workflow'], 'scope':'Загруженный набор и поддерживаемые проверки'}
    report = build_report(store.all('conflicts'), store.all('claims'), docs, verification)
    verification['unchecked_count'] = report['summary']['unchecked']
    if verification['unchecked_count']:
        verification['all_resolved'] = False
    return (verification, result) if include_candidate else verification
