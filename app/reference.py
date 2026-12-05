"""Explicit operator-confirmed reference; never infer authority from a filename."""
import re
from .detect import _mk_conflict, _mk_note, rank_indicators, compare_numeric


def enrich_scope(claims):
    for c in claims:
        text = c.quote
        mod = re.search(r'(?i:модификаци\w*)\s+([A-ZА-ЯЁ0-9][A-ZА-ЯЁ0-9-]*)\b', text)
        c.modification = mod.group(1).upper() if mod else ''
        # Named technical object, rather than the grammatical tail before the number.
        obj = re.search(r'([А-Яа-яЁё]+)\s+([A-Za-zА-Яа-яЁё]+[-‑–]\d+[A-Za-zА-Яа-яЁё0-9-]*)', c.quote)
        interval = re.search(r'(?:интервал|периодичност)\w*.*контрол|контрол\w*\s+кажды', c.quote, re.I)
        if c.kind == 'numeric' and c.dim in ('time', 'calendar') and obj and interval:
            c.entity = obj.group(0)
            c.key_entity = [obj.group(2).lower()]
            c.key_ids = obj.group(2).lower()
            c.attribute = c.key_attr = 'периодичность'
            c.quals = []
            c.name = f'Интервал контроля {c.entity}'
            c.attr_known = True
            regime = re.search(r'в\s+([А-Яа-яЁё-]+)\s+режим\w*', c.quote, re.I)
            if regime:
                c.condition_key = sorted(set(c.condition_key) | {'режим:' + regime.group(1).lower()})
        # A clause may be stated in a heading, not on the sentence itself.


def apply_reference(res, claims, docs, reference):
    """Only comparable numeric requirements within the selected source clause are overridden."""
    if reference.get('confirmed') is not True:
        raise ValueError('Эталон должен быть явно подтверждён оператором')
    doc_id, clause = reference.get('doc_id'), reference.get('clause')
    if not doc_id and reference.get('filename'):
        doc_id = next((d.doc_id for d in docs.values() if d.filename == reference['filename']), None)
    refs = [c for c in claims if c.doc_id == doc_id and (not clause or c.clause == clause) and c.kind == 'numeric']
    if not refs or not docs[doc_id].in_force:
        raise ValueError('Не найден действующий числовой эталон в выбранном пункте')
    for ref in refs:
        if not ref.modification:
            raise ValueError('У эталона должна быть установлена модификация')
        ind = next(i for i in res['indicators'] if i['indicator_id'] == ref.indicator_id)
        members = [c for c in claims if c.indicator_id == ref.indicator_id and c is not ref]
        if any(c.doc_id == ref.doc_id and c.clause == ref.clause for c in members):
            raise ValueError('В выбранной области несколько значений эталона: уточните пункт')
        member_ids = {c.claim_id for c in members if c.in_force and c.kind == 'numeric'}
        same_condition = [c for c in members if c.claim_id in member_ids and c.condition_key == ref.condition_key]
        same_condition_ids = {c.claim_id for c in same_condition}
        scoped_ids = {c.claim_id for c in same_condition if c.modification in ('', ref.modification)}
        unknown_ids = {c.claim_id for c in same_condition if not c.modification}
        for key in ('conflicts', 'compatible', 'consistent'):
            retained = []
            for row in res[key]:
                pair = {row['claim_a'], row['claim_b']}
                replace = (
                    (ref.claim_id in pair and bool(pair & member_ids))
                    or pair <= scoped_ids
                    or (pair <= same_condition_ids and bool(pair & unknown_ids))
                )
                if row['indicator_id'] != ref.indicator_id or not replace:
                    retained.append(row)
            res[key] = retained
        for c in members:
            if c.claim_id not in member_ids:
                continue
            if c.modification and c.modification != ref.modification:
                res['compatible'].append(_mk_note(ref, c, ind, 'Другая модификация: эталон не применим.', 'specific_scope'))
                continue
            reason = f'Подтверждённый оператором эталон: {ref.doc_id}, {ref.location}. Цитата: «{ref.quote}».'
            if not c.modification:
                cf = _mk_conflict(ref, c, 'date_term', ind['group'], docs, 'expert_required', None,
                                  'Не указана модификация. Уточните применимость эталона. ' + reason,
                                  expert_question=f'К какой модификации относится требование {c.doc_id}, {c.location}?')
            elif c.condition_key != ref.condition_key:
                cf = _mk_conflict(ref, c, 'date_term', ind['group'], docs, 'expert_required', None,
                                  'Условия применения различаются; требуется уточнение. ' + reason,
                                  expert_question=f'Применяется ли эталон к условиям {c.doc_id}, {c.location}?')
            elif c.dim == ref.dim and compare_numeric(ref, c)[0] in ('equal', 'compatible'):
                res['consistent'].append(_mk_note(ref, c, ind, 'Соответствует подтверждённому эталону.'))
                continue
            elif c.dim != ref.dim:
                cf = _mk_conflict(ref, c, 'date_term', ind['group'], docs, 'expert_required', None,
                                  'Не установлено правило приведения единиц. ' + reason,
                                  expert_question='Какое правило приведения единиц применимо к этой паре требований?')
            elif docs[ref.doc_id].priority_level > docs[c.doc_id].priority_level:
                cf = _mk_conflict(ref, c, 'date_term', ind['group'], docs, 'expert_required', None,
                                  'Эталон расходится с документом более высокого уровня. '
                                  'Уточните, какое требование применяется. ' + reason,
                                  expert_question=f'Какое требование действует для {c.doc_id}, {c.location}, и на каком основании?')
            else:
                cf = _mk_conflict(ref, c, 'date_term', ind['group'], docs, 'operator_reference', ref, reason)
            res['conflicts'].append(cf)
    for i, cf in enumerate(res['conflicts'], 1):
        cf['conflict_id'] = f'CNF-{i:04d}'
    for key in ('compatible', 'consistent'):
        for i, note in enumerate(res[key], 1):
            note['note_id'] = f'{key}-{i:04d}'
    rank_indicators(res['indicators'], res['conflicts'])
