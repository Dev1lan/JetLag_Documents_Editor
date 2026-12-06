import io
import json
import re
from urllib.error import HTTPError

import pytest

from app import indicator_flow, llm
from app.pipeline import load_corpus, run_pipeline


@pytest.fixture(autouse=True)
def isolate_provider_cooldowns(monkeypatch):
    monkeypatch.setattr(llm, "_cooldowns", {})


def test_retry_after_applies_to_new_runs_until_deadline(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    clock = [100.0]
    monkeypatch.setattr(llm, "monotonic", lambda: clock[0])
    attempts = []

    def request(req, timeout):
        attempts.append(req)
        if len(attempts) == 1:
            raise HTTPError(req.full_url, 429, "Rate limit", {"Retry-After": "60"}, None)
        return io.BytesIO(b'{"choices":[{"message":{"content":"{}"}}]}')

    monkeypatch.setattr(llm.urllib.request, "urlopen", request)
    with llm.request_metrics(), pytest.raises(llm.ProviderUnavailable, match="HTTP 429"):
        llm.cached_json("openai_compat", "catalog-discover", "System", "Initial", "initial")
    clock[0] += 15
    with llm.request_metrics() as stats, pytest.raises(llm.ProviderUnavailable, match="45 с"):
        llm.cached_json("openai_compat", "catalog-discover", "System", "Next", "next")
    assert len(attempts) == 1 and not stats["requests"]
    clock[0] += 45
    with llm.request_metrics():
        assert llm.cached_json("openai_compat", "catalog-discover", "System", "Next", "next") == ({}, False)
    assert len(attempts) == 2


def test_gateway_timeout_retries_a_long_discovery_fragment_in_two_parts(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_BASE_URL", "https://provider.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    monkeypatch.setattr(llm, "CACHE_DIR", tmp_path / "cache")
    lengths = []

    def request(req, timeout):
        user = json.loads(req.data)["messages"][-1]["content"]
        lengths.append(len(user.split("Документ:\n", 1)[1]))
        if len(lengths) == 1:
            raise HTTPError(req.full_url, 504, "Gateway timeout", {}, None)
        return io.BytesIO(json.dumps({"choices": [{"message": {"content": '{"indicators":[]}'}}]}).encode())

    monkeypatch.setattr(llm.urllib.request, "urlopen", request)
    path = tmp_path / "long.txt"
    path.write_text("1.1 Требование к изделию.\n" + "Описание изделия.\n" * 550, encoding="utf-8")
    _, _, workflow = indicator_flow.run(load_corpus([path]), "openai_compat")
    assert len(lengths) == 3 and max(lengths[1:]) < lengths[0]
    assert workflow["discovery_split_retries"] == 1
    assert workflow["complete"] and not workflow["provider_stopped"]
    assert [r["status"] for r in workflow["transport"]["requests"]] == [504, 200, 200]


@pytest.mark.parametrize(("status", "headers", "delay"), [
    (504, {}, None),
    (429, {"Retry-After": "30"}, 30),
])
def test_provider_failure_stops_catalog_but_keeps_rules(tmp_path, monkeypatch, status, headers, delay):
    monkeypatch.setenv("LLM_ANALYSIS_STRATEGY", "full")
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


def test_eight_indicators_per_batch_reduce_calls_without_changing_validated_mentions(tmp_path, monkeypatch):
    source = tmp_path / "source.txt"
    source.write_text("\n".join(f"{i + 1}.1 Параметр Н{i}: {i + 20} кг." for i in range(16)), encoding="utf-8")
    docs = load_corpus([source])
    indicators = [{"name": f"Параметр Н{i}", "entity": "изделие X", "attribute": f"Н{i}"} for i in range(16)]

    def call(backend, kind, system, user, cache_key, version=None):
        if kind == "catalog-discover":
            return {"indicators": indicators}, False
        if kind == "catalog-normalize":
            return {"groups": [[key] for key in json.loads(user.split("\n", 1)[1])]}, False
        prompt, text = user.rsplit("\nТекст:\n", 1)
        batch = json.loads(prompt.splitlines()[-1])
        rows = []
        for key, spec in batch.items():
            index = int(spec["attribute"][1:])
            quote = f"Параметр Н{index}: {index + 20} кг."
            rows.append({"indicator_id": key, "quote": quote, "offset": text.index(quote),
                         "value_text": f"{index + 20} кг", "condition_known": True})
        return {"claims": rows}, False

    monkeypatch.setattr(llm, "cached_json", call)
    monkeypatch.delenv("LLM_COLLECTION_NUMERIC_WINDOW", raising=False)
    results = []
    for size in (4, 8):
        monkeypatch.setenv("LLM_COLLECTION_BATCH_SIZE", str(size))
        claims, _, workflow = indicator_flow.run(docs, "openai_compat")
        assert workflow["complete"] and len(claims) == 16
        assert workflow["collection_calls"] == 16 // size
        results.append([(c.catalog_key, c.quote_start, c.quote_end, c.value_raw) for c in claims])
    assert results[0] == results[1]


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
