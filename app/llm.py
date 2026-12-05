"""Подключаемые LLM-бэкенды. LLM используется только на границах конвейера (как разрешает ТЗ):
  • извлечение утверждений из текста в JSON (этап 1);
  • вспомогательная проверка пары определений терминов (сигнал, не вердикт);
  • вспомогательная проверка пары требований на смысловое противоречие (app/pairs.py; сигнал, не вердикт).

Бэкенды (env LLM_BACKEND = auto | anthropic | claude_cli | openai_compat | rules):
  (a) anthropic      — Anthropic SDK, нужен ANTHROPIC_API_KEY (модель LLM_ANTHROPIC_MODEL, по умолчанию claude-sonnet-5-5);
  (b) claude_cli     — локальный `claude -p --output-format json` (подписка Claude Code на этой машине);
  (d) openai_compat  — любой OpenAI-совместимый endpoint: LLM_BASE_URL + LLM_MODEL (+ LLM_API_KEY) —
                       локальная Ollama/vLLM на домашнем сервере или российская облачная модель;
  (c) rules          — без LLM: детерминированный экстрактор (всегда работает).
auto: anthropic → openai_compat → rules (claude_cli выбирается только явно: он медленный и расходует подписку).
Все ответы кэшируются по хэшу (версия промпта + текст), поэтому повторный прогон воспроизводим и бесплатен.
Ни одна цитата из ответа LLM не принимается, если она не является буквальной подстрокой исходного текста.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import urllib.request
from pathlib import Path
from . import privacy

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = Path(os.environ.get("LLM_CACHE_DIR", ROOT / "cache" / "llm"))
PROMPT_VERSION = "extract-v3"
ANTHROPIC_MODEL = os.environ.get("LLM_ANTHROPIC_MODEL", "claude-sonnet-5-5")
CLI_MODEL = os.environ.get("LLM_CLI_MODEL", "sonnet")

EXTRACT_SYSTEM = """Ты — инженер по технической документации в авиации. Твоя задача — извлечь из документа
все утверждения о показателях (параметрах), у которых есть числовое или перечислимое значение, а также
определения терминов и ссылки на редакции других документов. Ты НЕ решаешь, есть ли противоречия.
Правила:
- quote — ТОЧНАЯ дословная цитата из документа (одно предложение, символ в символ, без изменений);
- value_text — дословный фрагмент цитаты со значением и единицей (например «не более 0,5 мм», «12 мес.»);
- condition — дословный фрагмент цитаты с условием применения («при эксплуатации в условиях …»), иначе "";
- не придумывай ничего, чего нет в тексте; если не уверен — пропусти.
Ответ — только JSON без пояснений."""

EXTRACT_USER = """Документ (строки пронумерованы, номер строки не входит в текст):
<document>
{numbered}
</document>

Верни JSON строго такого вида:
{{"claims": [
  {{"kind": "numeric", "line": 12, "clause": "4.2", "quote": "...", "attribute": "периодичность",
    "entity": "контроль фильтроэлемента гидросистемы", "condition": "", "value_text": "12 мес.", "unit": "мес."}},
  {{"kind": "modality", "line": 15, "clause": "2.1", "quote": "...", "attribute": "требование",
    "entity": "проверка герметичности гидросистемы", "condition": "после замены насоса",
    "modality": "must|may|prohibited|may_not"}},
  {{"kind": "term", "line": 9, "clause": "2.1", "quote": "...", "term": "Наработка", "definition": "..."}},
  {{"kind": "reference", "line": 7, "clause": "1.1", "quote": "...", "ref_code": "РТО-17", "ref_rev": "1",
    "value_text": "РТО-17 ред. 1"}}
]}}"""

TERM_SYSTEM = "Ты сравниваешь два определения одного технического термина. Ответ — только JSON."
TERM_USER = """Определение A: «{a}»
Определение B: «{b}»
Противоречат ли определения друг другу по смыслу (описывают разные понятия/разные способы измерения)?
Верни JSON: {{"conflict": true|false, "reason": "коротко, по-русски"}}"""


PAIR_PROMPT_VERSION = "pair-v1"
PAIR_SYSTEM = """Ты — инженер по технической документации в авиации. Тебе дают два места из разных (или одного)
технических документов. Определи, противоречат ли они друг другу ПО СМЫСЛУ, с учётом знаний предметной
области: частный случай может подпадать под общий запрет или обязанность, даже если слова разные
(например, конкретный материал относится к запрещённому классу материалов, конкретная операция — к
операциям, после которых что-то обязательно).
Противоречие есть, только если в одной и той же ситуации нельзя выполнить оба требования одновременно.
Противоречия нет, если речь о разных объектах, ситуации не пересекаются, одно требование лишь уточняет
другое или строже, но оба выполнимы.
Ты НЕ решаешь, какое требование правильное, и не предлагаешь правку.
quote_a и quote_b — ДОСЛОВНЫЕ фрагменты (символ в символ) из текста A и текста B (или их контекста), на
которых основан вывод. Если не уверен — "unclear". Ответ — только JSON без пояснений."""
PAIR_USER = """A — документ «{a_doc}», пункт {a_clause} ({a_mod}):
текст A: «{a_text}»
контекст A: «{a_ctx}»

B — документ «{b_doc}», пункт {b_clause} ({b_mod}):
текст B: «{b_text}»
контекст B: «{b_ctx}»

Верни JSON строго такого вида:
{{"contradiction": "yes|no|unclear", "kind": "modality|terminology|scope|other",
  "reason": "одно-два предложения по-русски: в чём именно противоречие или почему его нет",
  "quote_a": "дословный фрагмент из A", "quote_b": "дословный фрагмент из B"}}"""


class LLMError(RuntimeError):
    pass


def available_backends() -> dict:
    return {
        "anthropic": bool(os.environ.get("ANTHROPIC_API_KEY")),
        "claude_cli": shutil.which("claude") is not None,
        "openai_compat": bool(os.environ.get("LLM_BASE_URL") and os.environ.get("LLM_MODEL")),
        "rules": True,
    }


def resolve_backend(requested: str | None = None) -> str:
    req = (requested or os.environ.get("LLM_BACKEND") or "rules").strip().lower()
    av = available_backends()
    if req == "auto":
        for b in ("anthropic", "openai_compat"):
            if av[b]:
                return b
        return "rules"
    if req not in av:
        raise LLMError(f"Неизвестный бэкенд: {req}")
    if not av[req]:
        raise LLMError(f"Бэкенд {req} недоступен (проверьте переменные окружения)")
    return req


def _cache_path(backend: str, kind: str, payload: str, version: str | None = None) -> Path:
    h = hashlib.sha256(f"{version or PROMPT_VERSION}|{kind}|{payload}".encode()).hexdigest()[:24]
    return CACHE_DIR / f"{kind}-{backend}-{h}.json"


def _parse_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            return json.loads(m.group(0))
        raise


def _complete(backend: str, system: str, user: str, timeout: int = 600) -> str:
    if backend == "anthropic":
        import anthropic
        client = anthropic.Anthropic()
        try:
            resp = client.beta.messages.create(
                model=ANTHROPIC_MODEL, max_tokens=16000, system=system,
                messages=[{"role": "user", "content": user}],
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            )
        except anthropic.RateLimitError as e:
            raise LLMError(f"Anthropic: превышен лимит запросов: {e}") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"Anthropic: ошибка API {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise LLMError(f"Anthropic: нет соединения: {e}") from e
        if resp.stop_reason == "refusal":
            raise LLMError("Anthropic: модель отказалась отвечать")
        return "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
    if backend == "claude_cli":
        cmd = ["claude", "-p", "--output-format", "json", "--model", CLI_MODEL, "--tools", "",
               "--no-session-persistence", "--strict-mcp-config", "--system-prompt", system]
        try:
            p = subprocess.run(cmd, input=user, capture_output=True, text=True, timeout=timeout,
                               cwd=str(CACHE_DIR), env={**os.environ, "CLAUDE_ORCH": "0"})
        except subprocess.TimeoutExpired as e:
            raise LLMError("claude CLI: таймаут") from e
        if p.returncode != 0:
            raise LLMError(f"claude CLI: код {p.returncode}: {p.stderr[-400:] or p.stdout[-400:]}")
        out = json.loads(p.stdout)
        if out.get("is_error"):
            raise LLMError(f"claude CLI: {out.get('result')}")
        return out.get("result", "")
    if backend == "openai_compat":
        base = os.environ["LLM_BASE_URL"].rstrip("/")
        url = base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")
        body = json.dumps({"model": os.environ["LLM_MODEL"], "temperature": 0,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]}).encode()
        headers = {"Content-Type": "application/json"}
        if os.environ.get("LLM_API_KEY"):
            headers["Authorization"] = f"Bearer {os.environ['LLM_API_KEY']}"
        req = urllib.request.Request(url, data=body, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.loads(r.read().decode())
        except Exception as e:  # noqa: BLE001 — сеть/HTTP/JSON
            raise LLMError(f"OpenAI-совместимый endpoint: {e}") from e
        return data["choices"][0]["message"]["content"]
    raise LLMError(f"Бэкенд {backend} не поддерживает запросы")


def complete(backend: str, system: str, user: str, timeout: int = 600) -> str:
    g = privacy.guard()
    safe_system, safe_user = g.redact(system), g.redact(user)
    try:
        return g.redact(_complete(backend, safe_system, safe_user, timeout))
    except privacy.PrivacyError:
        raise
    except Exception as exc:
        # Provider errors can echo request bodies or contacts. Never persist their raw text.
        cause = exc.__cause__
        code = getattr(exc, "status_code", None) or getattr(cause, "status_code", None) or getattr(cause, "code", None)
        status = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
        raise LLMError(f"Ошибка провайдера ({status}); содержимое скрыто") from None


def cached_json(backend: str, kind: str, system: str, user: str, cache_key: str,
                version: str | None = None) -> tuple[dict, bool]:
    g = privacy.guard()
    safe_system, safe_user = g.redact(system), g.redact(user)
    safe_key = g.redact(cache_key)
    model = ANTHROPIC_MODEL if backend == "anthropic" else CLI_MODEL if backend == "claude_cli" else os.environ.get("LLM_MODEL", "")
    identity = json.dumps([safe_key, safe_system, safe_user, model, os.environ.get("LLM_BASE_URL", ""),
                           hashlib.sha256(g.key).hexdigest()], ensure_ascii=False)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _cache_path(backend, kind, identity, 'privacy-v1:' + (version or PROMPT_VERSION))
    hit = path.exists()
    if hit:
        data = g.public(json.loads(path.read_text("utf-8"))["response"])
    else:
        text = complete(backend, safe_system, safe_user)
        data = g.public(_parse_json(text))
        path.write_text(json.dumps({"backend":backend, "kind":kind, "prompt_version":version or PROMPT_VERSION,
                                    "pseudonymized":True, "response":data}, ensure_ascii=False, indent=1), "utf-8")
    return g.restore_response(data, user), hit


def extract_with_llm(backend: str, doc) -> tuple[list[dict], dict]:
    """Вызвать LLM для документа. Возвращает (сырые утверждения, служебная информация)."""
    lines = doc.text.split("\n")
    numbered = "\n".join(f"{i + 1:>4}| {ln}" for i, ln in enumerate(lines))
    data, hit = cached_json(backend, "extract", EXTRACT_SYSTEM, EXTRACT_USER.format(numbered=numbered), doc.sha256)
    claims = data.get("claims", []) if isinstance(data, dict) else []
    return claims, {"cache_hit": hit, "n_raw": len(claims)}


def make_term_checker(backend: str):
    if backend == "rules":
        return None

    def check(a: str, b: str):
        try:
            key = "\n".join(sorted([a, b]))
            data, _ = cached_json(backend, "term", TERM_SYSTEM, TERM_USER.format(a=a, b=b), key)
            return bool(data.get("conflict")), str(data.get("reason", ""))[:300]
        except Exception:  # noqa: BLE001 — вспомогательный сигнал не должен ломать анализ
            return None
    return check


def make_pair_checker(backend: str):
    """Проверка пары мест на смысловое противоречие (app/pairs.py). Для бэкенда rules этап выключен.
    Кэш — по хэшу текста запроса (обе стороны пары + версия промпта)."""
    if backend == "rules":
        return None

    def check(p: dict) -> dict:
        a, b = p["a"], p["b"]
        user = PAIR_USER.format(a_doc=a["doc"], a_clause=a["clause"], a_mod=a["modality"], a_text=a["text"],
                                a_ctx=a["context"] or "—", b_doc=b["doc"], b_clause=b["clause"], b_mod=b["modality"],
                                b_text=b["text"], b_ctx=b["context"] or "—")
        data, hit = cached_json(backend, "pair", PAIR_SYSTEM, user, user, version=PAIR_PROMPT_VERSION)
        return {**data, "cache_hit": hit} if isinstance(data, dict) else {"error": "ответ не JSON-объект"}
    return check
