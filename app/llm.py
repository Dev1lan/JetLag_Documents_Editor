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
import math
import os
import re
import shutil
import subprocess
import urllib.request
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit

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

PAIR_PROMPT_VERSION = "pair-v2"
PAIR_SYSTEM = """Ты — инженер по технической документации в авиации. Даны два места из технических документов.
Определи, противоречат ли они ПО СМЫСЛУ с учётом предметной области: частный случай может подпадать под общий
запрет или обязанность при разных словах (материал из запрещённого класса; операция, после которой что-то обязательно).
Противоречие есть, только если в одной ситуации нельзя выполнить оба требования. Нет — если объекты разные,
ситуации не пересекаются или одно лишь уточняет/ужесточает другое, но оба выполнимы.
Не решай, какое требование правильное, и не предлагай правку.
quote_a, quote_b — ДОСЛОВНЫЕ фрагменты из A и B (или их контекста). Не уверен — "unclear". Ответ — только JSON."""
PAIR_USER = """A — «{a_doc}», п. {a_clause} ({a_mod}):
«{a_text}»{a_ctx}
B — «{b_doc}», п. {b_clause} ({b_mod}):
«{b_text}»{b_ctx}
Верни JSON: {{"contradiction":"yes|no|unclear","kind":"modality|terminology|scope|other","reason":"1–2 предложения по-русски","quote_a":"","quote_b":""}}"""


class LLMError(RuntimeError):
    pass


class ResponseFormatError(LLMError):
    """The provider responded, but its result did not match the requested format."""


class ProviderUnavailable(LLMError):
    """A provider failure that can interrupt the current analysis."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


_request_stats = ContextVar("llm_request_stats", default=None)
_cooldown_lock = Lock()
_cooldowns = {}


@contextmanager
def request_metrics(stats=None):
    if stats is None:
        stats = {"requests": [], "cache_hits": 0, "input_tokens": 0, "output_tokens": 0,
                 "responses_with_usage": 0, "stopped": False}
    token = _request_stats.set(stats)
    try:
        yield stats
    finally:
        _request_stats.reset(token)


def _retry_delay(value):
    if not value:
        return 1.0
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, (parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds())
        except (ValueError, TypeError, OverflowError):
            return 1.0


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


def is_mai_qwen() -> bool:
    return (os.environ.get("LLM_MODEL") == "qwen3.8-27b"
            and urlsplit(os.environ.get("LLM_BASE_URL", "")).hostname == "ai.itmai.ru")


def _openai_options() -> dict:
    if is_mai_qwen():
        return {"chat_template_kwargs": {"enable_thinking": False}}
    return {}


def _cache_path(backend: str, kind: str, payload: str, version: str | None = None) -> Path:
    provider = {
        "openai_compat": (os.environ.get("LLM_BASE_URL"), os.environ.get("LLM_MODEL")),
        "anthropic": (ANTHROPIC_MODEL,),
        "claude_cli": (CLI_MODEL,),
    }.get(backend)
    if backend == "openai_compat":
        options = _openai_options()
        if options:
            provider = (*provider, options)
    h = hashlib.sha256(json.dumps([version or PROMPT_VERSION, kind, provider, payload]).encode()).hexdigest()[:24]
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
        model = os.environ["LLM_MODEL"]
        url = base + ("/chat/completions" if base.endswith("/v1") else "/v1/chat/completions")
        body = json.dumps({"model": model, "temperature": 0,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                           **_openai_options()}).encode()
        headers = {"Content-Type": "application/json"}
        if os.environ.get("LLM_API_KEY"):
            headers["Authorization"] = f"Bearer {os.environ['LLM_API_KEY']}"
        req = urllib.request.Request(url, data=body, headers=headers)
        stats = _request_stats.get()
        credential = hashlib.sha256(os.environ.get("LLM_API_KEY", "").encode()).digest()
        cooldown_key = (base, credential)
        for attempt in range(2):
            with _cooldown_lock:
                remaining = _cooldowns.get(cooldown_key, 0) - monotonic()
                if remaining <= 0:
                    _cooldowns.pop(cooldown_key, None)
            if remaining > 0:
                seconds = math.ceil(remaining)
                raise ProviderUnavailable(f"После HTTP 429 осталось подождать {seconds} с до запроса к ИИ", status=429)
            started = monotonic()
            status, retry_after, req_id = None, None, None
            elapsed = None
            try:
                with urllib.request.urlopen(req, timeout=min(timeout, 65)) as r:
                    status = getattr(r, "status", 200)
                    req_id = getattr(r, "headers", {}).get("x-request-id")
                    data = json.loads(r.read().decode())
            except HTTPError as exc:
                elapsed = monotonic() - started
                status = exc.code
                retry_after = (exc.headers or {}).get("Retry-After")
                req_id = (exc.headers or {}).get("x-request-id")
                delay = _retry_delay(retry_after)
                exc.close()
                if attempt == 0 and status == 429 and delay <= 2:
                    sleep(delay)
                    continue
                if status == 429:
                    with _cooldown_lock:
                        _cooldowns[cooldown_key] = max(_cooldowns.get(cooldown_key, 0), monotonic() + delay)
                raise ProviderUnavailable(f"Провайдер ИИ вернул HTTP {status}", status=status) from exc
            except (TimeoutError, URLError, OSError) as exc:
                raise ProviderUnavailable("Провайдер ИИ недоступен или превысил время ожидания") from exc
            finally:
                if stats is not None:
                    stats["requests"].append({
                        "status": status, "duration_s": round(elapsed if elapsed is not None else monotonic() - started, 3),
                        "retry_after_s": _retry_delay(retry_after) if retry_after else None,
                        "request_id": req_id if req_id and re.fullmatch(r"[a-zA-Z0-9_-]{1,120}", req_id) else None,
                    })
            break
        if stats is not None and isinstance(data.get("usage"), dict):
            usage = data["usage"]
            if isinstance(usage.get("prompt_tokens"), int) and isinstance(usage.get("completion_tokens"), int):
                stats["input_tokens"] += usage["prompt_tokens"]
                stats["output_tokens"] += usage["completion_tokens"]
                stats["responses_with_usage"] += 1
        return data["choices"][0]["message"]["content"]
    raise LLMError(f"Бэкенд {backend} не поддерживает запросы")


def complete(backend: str, system: str, user: str, timeout: int = 600) -> str:
    g = privacy.guard()
    safe_system, safe_user = g.redact(system), g.redact(user)
    try:
        return g.redact(_complete(backend, safe_system, safe_user, timeout))
    except privacy.PrivacyError:
        raise
    except ProviderUnavailable as exc:
        raise ProviderUnavailable(str(exc), status=exc.status) from None
    except Exception as exc:
        # Provider errors can echo request bodies or contacts. Never persist their raw text.
        cause = exc.__cause__
        code = getattr(exc, "status_code", None) or getattr(cause, "status_code", None) or getattr(cause, "code", None)
        status = f"HTTP {code}" if isinstance(code, int) else type(exc).__name__
        raise LLMError(f"Ошибка провайдера ({status}); содержимое скрыто") from None


def cached_json(backend: str, kind: str, system: str, user: str, cache_key: str,
                version: str | None = None, *, expected_list: str | None = None) -> tuple[dict, bool]:
    stats = _request_stats.get()
    if stats is not None and stats["stopped"]:
        raise ProviderUnavailable("Запросы к ИИ остановлены после ошибки провайдера")
    try:
        g = privacy.guard()
        safe_system, safe_user = g.redact(system), g.redact(user)
        safe_key = g.redact(cache_key)
    except privacy.PrivacyError:
        if stats is not None:
            stats["stopped"] = True
        raise
    model = ANTHROPIC_MODEL if backend == "anthropic" else CLI_MODEL if backend == "claude_cli" else os.environ.get("LLM_MODEL", "")
    identity = json.dumps([safe_key, safe_system, safe_user, model, os.environ.get("LLM_BASE_URL", ""),
                           hashlib.sha256(g.key).hexdigest()], ensure_ascii=False)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _cache_path(backend, kind, identity, 'privacy-v3:' + (version or PROMPT_VERSION))
    def valid(data):
        return expected_list is None or isinstance(data, dict) and isinstance(data.get(expected_list), list)

    def checked_response(text):
        try:
            data = g.public(_parse_json(text))
        except (ValueError, AttributeError) as exc:
            if expected_list is None:
                raise
            raise ResponseFormatError("ИИ не вернул корректный JSON") from exc
        if not valid(data):
            raise ResponseFormatError(f"В ответе ИИ отсутствует список {expected_list}")
        return data

    try:
        cached = json.loads(path.read_text("utf-8"))["response"]
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        cached = None
    hit = cached is not None and valid(cached)
    if hit:
        if stats is not None:
            stats["cache_hits"] += 1
        data = g.public(cached)
    else:
        previous_requests = len(stats["requests"]) if stats is not None else 0
        try:
            try:
                data = checked_response(complete(backend, safe_system, safe_user))
            except ResponseFormatError:
                empty = json.dumps({expected_list: []})
                reminder = f"Верни JSON-объект с массивом {expected_list}. Пустой результат: {empty}.\n"
                data = checked_response(complete(backend, safe_system, reminder + safe_user))
        except (ProviderUnavailable, privacy.PrivacyError) as exc:
            allow_smaller_fragment = kind == "catalog-discover" and getattr(exc, "status", None) == 504
            if stats is not None and not allow_smaller_fragment:
                stats["stopped"] = True
            raise
        finally:
            if stats is not None:
                for entry in stats["requests"][previous_requests:]:
                    entry["stage"] = kind
        path.write_text(json.dumps({"backend":backend, "kind":kind, "prompt_version":version or PROMPT_VERSION,
                                    "pseudonymized":True, "response":data}, ensure_ascii=False, separators=(",", ":")), "utf-8")
    return g.restore_response(data, user), hit


def extract_with_llm(backend: str, doc) -> tuple[list[dict], dict]:
    """Вызвать LLM для документа. Возвращает (сырые утверждения, служебная информация)."""
    lines = doc.text.split("\n")
    numbered = "\n".join(f"{i + 1:>4}| {ln}" for i, ln in enumerate(lines))
    data, hit = cached_json(backend, "extract", EXTRACT_SYSTEM, EXTRACT_USER.format(numbered=numbered), doc.sha256)
    claims = data.get("claims", []) if isinstance(data, dict) else []
    return claims, {"cache_hit": hit, "n_raw": len(claims)}


def make_pair_checker(backend: str):
    """Проверка пары мест на смысловое противоречие (app/pairs.py). Для бэкенда rules этап выключен.
    Кэш — по хэшу текста запроса (обе стороны пары + версия промпта)."""
    if backend == "rules":
        return None

    def check(p: dict) -> dict:
        a, b = p["a"], p["b"]
        ctx = lambda side: f"\nконтекст: «{side['context']}»" if side["context"] and side["context"] != side["text"] else ""
        user = PAIR_USER.format(a_doc=a["doc"], a_clause=a["clause"], a_mod=a["modality"], a_text=a["text"],
                                a_ctx=ctx(a), b_doc=b["doc"], b_clause=b["clause"], b_mod=b["modality"],
                                b_text=b["text"], b_ctx=ctx(b))
        data, hit = cached_json(backend, "pair", PAIR_SYSTEM, user, user, version=PAIR_PROMPT_VERSION)
        return {**data, "cache_hit": hit} if isinstance(data, dict) else {"error": "ответ не JSON-объект"}
    return check
