import json
import re
from urllib.error import HTTPError

import pytest

from app import indicator_flow, llm
from app.pipeline import load_corpus, run_pipeline


@pytest.mark.parametrize(("status", "headers", "delay"), [
    (504, {}, None),
    (429, {"Retry-After": "30"}, 30),
])
def test_provider_failure_stops_catalog_but_keeps_rules(tmp_path, monkeypatch, status, headers, delay):
    probes = []

    def request(req, timeout):
        probes.append(timeout)
        raise HTTPError(req.full_url, status, "Provider error", headers, None)

    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(llm.urllib.request, "urlopen", request)
    paths = [tmp_path / f"{number}.txt" for number in range(2)]
    for path in paths:
        path.write_text("1.1 Масса изделия X: 12 кг.", encoding="utf-8")
    result = run_pipeline(paths, backend="openai_compat")
    workflow = result["run"]["workflow"]
    assert probes == [65]
    assert workflow["provider_stopped"] and not workflow["complete"]
    assert workflow["transport"]["requests"][0]["status"] == status
    assert workflow["transport"]["requests"][0]["stage"] == "catalog-discover"
    assert workflow["transport"]["requests"][0]["retry_after_s"] == delay
    assert result["claims"]


@pytest.mark.parametrize(("base_url", "model", "expected_options"), [
    ("https://provider.invalid/v1", "test-model", None),
    ("https://provider.invalid/v1", "qwen3.8-27b", None),
    ("https://ai.itmai.ru/v1", "qwen3.8-27b", {"enable_thinking": False}),
])
def test_rate_limit_with_short_retry_reports_usage(tmp_path, monkeypatch, base_url, model, expected_options):
    class Response:
        status = 200
        headers = {"x-request-id": "demo-1"}

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def read(self):
            return json.dumps({
                "choices": [{"message": {"content": '{"indicators":[]}'}}],
                "usage": {"prompt_tokens": 30, "completion_tokens": 7},
            }).encode()

    attempts = iter([429, 200])
    waits = []
    bodies = []

    def request(req, timeout):
        bodies.append(req.data)
        status = next(attempts)
        if status == 429:
            raise HTTPError(req.full_url, status, "Rate limit", {"Retry-After": "1"}, None)
        return Response()

    monkeypatch.setenv("LLM_BASE_URL", base_url)
    monkeypatch.setenv("LLM_MODEL", model)
    monkeypatch.delenv("LLM_COLLECTION_BATCH_SIZE", raising=False)
    _, _, workflow = indicator_flow.run([], "openai_compat")
    assert workflow["collection_batch_size"] == (4 if expected_options else 1)
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(llm.urllib.request, "urlopen", request)
    monkeypatch.setattr(llm, "sleep", waits.append)
    with llm.request_metrics() as stats:
        llm.cached_json("openai_compat", "catalog-discover", "system", "Contact: control@example.org.", "key")
    assert waits == [1]
    assert len(bodies) == 2 and bodies[0] == bodies[1]
    assert json.loads(bodies[0]).get("chat_template_kwargs") == expected_options
    assert b"control@example.org" not in bodies[0] and b"[PII_EMAIL_" in bodies[0]
    assert [entry["status"] for entry in stats["requests"]] == [429, 200]
    assert [entry["retry_after_s"] for entry in stats["requests"]] == [1, None]
    assert (stats["input_tokens"], stats["output_tokens"], stats["responses_with_usage"]) == (30, 7, 1)


def test_batched_collection_matches_single_indicator_requests(tmp_path, monkeypatch):
    spec_rows = [
        {"name": name, "entity": "изделие X", "attribute": name, "units": ["кг"]}
        for name in ("масса", "нагрузка")
    ]

    def cached(_backend, kind, _system, user, _key, version=None):
        if kind == "catalog-discover":
            return {"indicators": spec_rows}, False
        if kind == "catalog-normalize":
            return {"groups": [[key] for key in json.loads(user.partition("\n")[2])]}, False
        prompt, text = user.split("\nТекст:\n", 1)
        if version == indicator_flow.COLLECT_BATCH_VERSION:
            specs = json.loads(prompt.rsplit("Показатели:\n", 1)[1])
        else:
            specs = {"single": json.loads(prompt.rsplit("Показатель:\n", 1)[1])}
        rows = []
        for key, spec in specs.items():
            quote = re.search(rf"{spec['attribute']} изделия X: (\d+ кг)\.", text)
            rows.append({"indicator_id": key, "quote": quote.group(), "offset": quote.start(),
                         "value_text": quote.group(1), "condition_known": True})
        return {"claims": rows}, False

    monkeypatch.setattr(llm, "cached_json", cached)
    paths = [tmp_path / f"{n}.txt" for n in range(2)]
    for n, path in enumerate(paths):
        path.write_text(f"1.1 масса изделия X: {12 + n} кг.\n1.2 нагрузка изделия X: 15 кг.", encoding="utf-8")
    docs = load_corpus(paths)
    baseline, old_catalog, old = indicator_flow.run(docs, "openai_compat", collection_batch_size=1)
    monkeypatch.setenv("LLM_COLLECTION_BATCH_SIZE", "4")
    batched, new_catalog, new = indicator_flow.run(docs, "openai_compat")
    fields = lambda claims: sorted((c.doc_id, c.catalog_key, c.quote, c.value_start, c.value_end) for c in claims)
    assert old_catalog == new_catalog
    assert fields(baseline) == fields(batched)
    assert len(batched) == 4 and old["complete"] and new["complete"]
    assert old["collection_calls"] == new["collection_calls_unbatched"] == 4
    assert new["collection_batch_size"] == 4
    assert new["collection_calls"] == 2
