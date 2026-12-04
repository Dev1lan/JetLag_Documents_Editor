# Held-out test corpus (set8, set9, set10)

Written blind by an independent author. The author read only the case spec
(`task/Т1_Сборщик правок_участники.docx`, sections 3, 5, 6, 7) and did not open
`app/`, `data/synthetic`, `data/blind` or `tests/`.

**Run these sets once, with no tuning.** Run the prototype on each set as it is,
record precision/recall against `answer_key.json`, and do not change prompts,
rules, thresholds or extractors because of what these sets show. Any change made
after looking at these results makes the sets no longer held out. Record the commit
that was scored.

## Sets

| Set | Topic | Docs | Conflicts (incl. 1 scope exception) | Traps |
|---|---|---|---|---|
| set8 | шасси, колёса, тормоза | H8-01…H8-05 | 10 | 7 |
| set9 | топливная система, заправка | H9-01…H9-05 | 10 | 7 |
| set10 | ВСУ, противообледенительная система | H10-01…H10-05 | 10 | 7 |

Each set holds 5 TXT documents of different types (норматив = priority 1,
стандарт = 2, регламент = 3, инструкция / технический документ = 4,
научный отчёт = 5). Every file carries the header `doc_id … created_for_testing: true`, then `---`.
set9 has two editions of the same regulation (H9-02 = ред. 2, 2021; H9-04 = ред. 3, 2025):
this tests the change of edition (`newer_version`).

## answer_key.json

- `conflicts[]`: `type` ∈ numeric | unit | date | terminology | revision | modality | internal;
  `expected_rule` ∈ hierarchy | newer_version | specific_scope | expert;
  `expected_winner_doc` is `null` when the rules cannot decide (internal → expert).
  Entries with `"scope_exception": true` are scope exceptions. The expected verdict is
  that the specific requirement applies within its own scope (`specific_scope`). A system
  that lets the higher-level document override it is wrong.
- `traps[]`: pairs that look conflicting but are compatible (equal after unit
  conversion, nested ranges, different objects, different conditions). A finding
  on a trap counts as a false positive.
- `quote_a` / `quote_b` are literal substrings of the named documents (checked by script).

## Suggested scoring

- A conflict counts as detected if the system reports the pair of documents, and both
  quotes overlap the key quotes (or the clause numbers match).
- Report separately: detection recall, trap false-positive rate, correct
  `expected_rule`/winner, and correct handling of the scope exceptions.
- Other findings that are not in the key are not automatically wrong. Review them by
  hand before counting them as false positives.
