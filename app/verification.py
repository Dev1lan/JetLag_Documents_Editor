"""Recheck actual copies; decisions alone never prove consistency."""
from __future__ import annotations
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from .edits import PUBLIC_COPY_VERSION, apply_edits
from .ingest import load_document
from .pipeline import run_pipeline
from . import privacy


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def signature(store, output):
    docs = sorted((d['doc_id'], d['sha256']) for d in store.all('documents'))
    decisions = sorted((c['fingerprint'], c['status'], json.dumps(c.get('decision'), sort_keys=True, ensure_ascii=False))
                       for c in store.all('conflicts'))
    copies = []
    for edit in store.edits():
        name = edit.get('files', {}).get('txt')
        p = output / (name or '')
        local = Path(edit['local_txt']) if edit.get('local_txt') else p
        copies.append((name, digest(p.read_text('utf-8')) if name and p.is_file() else None,
                       digest(local.read_text('utf-8')) if local.is_file() else None))
    run = store.last_run() or {}
    skipped = [item for item in run.get('workflow', {}).get('manual_review', []) if item.get('unreadable')]
    payload = [6, docs, decisions, copies, run.get('backend'), run.get('analysis_date'), run.get('reference'), skipped,
               run.get('session_id')]
    return digest(json.dumps(payload, sort_keys=True, ensure_ascii=False))


def verify(store, output):
    docs = store.all('documents')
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
    for doc in docs:
        original = doc['text']
        if doc['doc_id'] not in spans:
            texts[doc['doc_id']] = original
            continue
        expected, applied = apply_edits(original, spans[doc['doc_id']])
        if any(e.get('skipped') for e in applied):
            # Identical sibling replacements are safe; conflicting overlaps are not.
            unique = {(e['start'], e['end'], e['new']) for e in spans[doc['doc_id']]}
            expected, applied = apply_edits(original, [dict(start=a,end=b,new=n) for a,b,n in unique])
            if any(e.get('skipped') for e in applied):
                raise ValueError('Есть пересекающиеся несовместимые правки; согласуйте их перед повторной сверкой')
        candidates = [e for e in store.edits() if e['doc_id'] == doc['doc_id']
                      and e.get('source_sha256') == doc['sha256']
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
        texts[doc['doc_id']] = expected
    backend = run.get('backend', 'rules')
    with TemporaryDirectory(prefix='sborshchik-recheck-') as tmp:
        current = []
        for i, doc in enumerate(docs):
            p = Path(tmp) / f'{i:04d}.txt'
            p.write_text(texts[doc['doc_id']], 'utf-8')
            loaded = load_document(p, doc['doc_id'])
            # Reuse source metadata and identifiers, but retain new positions/hash/text.
            for field in ('doc_id','title','doc_type','priority_level','version_date','effective_date',
                          'doc_code','revision','status','supersedes','superseded_by','basis','source_url'):
                if field in doc:
                    setattr(loaded, field, doc[field])
            loaded.filename = doc['filename']
            metadata = metadata_by_doc[doc['doc_id']]
            if metadata:
                loaded.header['file_metadata'] = metadata
            for fr in loaded.fragments:
                fr.doc_id = loaded.doc_id
                fr.frag_id = f'{loaded.doc_id}:{fr.frag_id}'
            current.append(loaded)
        skipped = [item for item in run.get('workflow', {}).get('manual_review', []) if item.get('unreadable')]
        result = run_pipeline([], backend=backend, analysis_date=run.get('analysis_date'),
                              reference=run.get('reference'), documents_override=current, unreadable_files=skipped)
    if signature(store, output) != start_signature:
        raise ValueError('Документы или решения изменились во время сверки. Повторите проверку')
    remaining = [c for c in result['conflicts'] if not c.get('is_info')]
    complete = result['run']['workflow']['complete']
    return {'signature':start_signature, 'backend':backend, 'complete':complete,
            'remaining':len(remaining), 'all_resolved':not remaining and complete,
            'conflicts':remaining, 'claims':result['claims'],
            'workflow':result['run']['workflow'], 'scope':'Загруженный набор и поддерживаемые проверки'}
