"""LLM access with a provider chain and a response cache.

Providers (tried in the configured order, each only when its key/host is present):
  anthropic  Claude via the official SDK (ANTHROPIC_API_KEY)
  azure      Azure OpenAI through the Responses API (AZURE_OPENAI_ENDPOINT + AZURE_OPENAI_API_KEY)
  groq       OpenAI-compatible hosted models (GROQ_API_KEY)
  ollama     a local model (OLLAMA_BASE_URL), also the "cheap" tier for small jobs

Every call carries a `role`: "translate" (code generation and repair) or "cheap" (test inputs, short answers).
Cheap calls go to the cheap provider first and fall through on any problem. Replies cut off by an output limit are
continued and joined. Identical requests are answered from the SQLite cache, which is
keyed by the provider and model that really answered, so a weak fallback answer is never replayed as a strong one.
"""

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field

import anthropic
import httpx
import truststore

from app import db
from app.config import settings

# Use the OS certificate store so networks that re-sign TLS traffic still work.
truststore.inject_into_ssl()

log = logging.getLogger(__name__)

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
CONTINUE = (
    "Your reply was cut off by the length limit. Continue EXACTLY where it stopped: do not repeat anything, "
    "do not restart the code block, and do not add commentary. Finish the code and close the fence."
)
CACHE_VERSION = "v4"


class LLMError(RuntimeError):
    pass


class BudgetError(LLMError):
    """The job used up MAX_LLM_CALLS_PER_JOB."""


@dataclass
class Usage:
    calls: int = 0
    cached: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    providers: set[str] = field(default_factory=set)

    def to_dict(self) -> dict:
        return {
            "calls": self.calls,
            "cached": self.cached,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "providers": sorted(self.providers),
        }


# ------------------------------------------------------------------ providers


def available_providers() -> list[str]:
    """Configured providers in priority order."""
    order = [p.strip() for p in settings.llm_providers.split(",") if p.strip()]
    have = {
        "anthropic": bool(settings.anthropic_api_key),
        "azure": bool(settings.azure_openai_api_key and settings.azure_openai_endpoint),
        "groq": bool(settings.groq_api_key),
        "ollama": bool(settings.ollama_base_url),
    }
    return [p for p in order if have.get(p)]


def _split_system(messages: list[dict]) -> tuple[str, list[dict]]:
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    rest = [m for m in messages if m["role"] != "system"]
    return system, rest


async def _anthropic(messages: list[dict], temperature: float, usage: Usage) -> tuple[str, str]:
    """Claude through the official SDK. Streams so long translations do not hit HTTP timeouts.
    Returns (text, finish) where finish == 'length' means the output limit was reached."""
    system, msgs = _split_system(messages)
    kwargs: dict = {
        "model": settings.anthropic_model,
        "max_tokens": settings.anthropic_max_tokens,
        "messages": msgs,
        "output_config": {"effort": settings.anthropic_effort},
    }
    if system:
        kwargs["system"] = system
    try:
        async with anthropic.AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=3) as client:
            # A safety classifier may decline a request; the server re-runs it on a fallback model inside the same call.
            async with client.beta.messages.stream(**kwargs, betas=["server-side-fallback-2026-07-01"], fallbacks="default") as stream:
                final = await stream.get_final_message()
    except anthropic.AuthenticationError as e:
        raise LLMError(f"anthropic: invalid API key ({e.message})") from e
    except anthropic.RateLimitError as e:
        raise LLMError(f"anthropic: rate limited ({e.message})") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"anthropic {e.status_code}: {e.message}") from e
    except anthropic.APIConnectionError as e:
        raise LLMError(f"anthropic: connection error ({e})") from e
    usage.prompt_tokens += final.usage.input_tokens
    usage.completion_tokens += final.usage.output_tokens
    if final.stop_reason == "refusal":
        raise LLMError("anthropic: the model declined this request")
    text = "".join(b.text for b in final.content if b.type == "text")
    return text, "length" if final.stop_reason == "max_tokens" else "stop"


async def _post_with_retry(name: str, url: str, headers: dict, body: dict, timeout: float, attempts: int = 7) -> dict:
    """POST JSON; network errors, 429 and 5xx are retried with a growing delay."""
    for attempt in range(attempts):
        last = attempt == attempts - 1
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                r = await client.post(url, headers=headers, json=body)
        except httpx.TransportError as e:  # DNS hiccups, resets, timeouts
            if last:
                raise LLMError(f"{name}: network error ({type(e).__name__})") from e
            log.info("%s network error (%s), retrying", name, type(e).__name__)
            await asyncio.sleep(min(30, 3 * (attempt + 1)))
            continue
        if r.status_code == 429 and not last:
            m = re.search(r"(?:try again in|retry after) ([\d.]+) ?s", r.text)
            header = r.headers.get("retry-after", "")
            wait = float(m.group(1)) + 1 if m else float(header) if header.isdigit() else 15
            log.info("%s rate limited, waiting %.0fs", name, min(wait, 60))
            await asyncio.sleep(min(wait, 60))
            continue
        if r.status_code >= 500 and not last:
            await asyncio.sleep(3 * (attempt + 1))
            continue
        if r.status_code != 200:
            raise LLMError(f"{name} {r.status_code}: {r.text[:300]}")
        try:
            return r.json()
        except ValueError as e:
            raise LLMError(f"{name}: reply is not JSON") from e
    raise LLMError(f"{name}: retries exhausted")


async def _groq(messages: list[dict], temperature: float, usage: Usage) -> tuple[str, str]:
    data = await _post_with_retry(
        "groq",
        GROQ_URL,
        {"Authorization": f"Bearer {settings.groq_api_key}"},
        {"model": settings.groq_model, "messages": messages, "temperature": temperature},
        180,
    )
    u = data.get("usage") or {}
    usage.prompt_tokens += u.get("prompt_tokens", 0)
    usage.completion_tokens += u.get("completion_tokens", 0)
    if not data.get("choices"):
        raise LLMError("groq: reply without choices")
    choice = data["choices"][0]
    return choice["message"].get("content") or "", choice.get("finish_reason") or "stop"


async def _azure(messages: list[dict], temperature: float, usage: Usage) -> tuple[str, str]:
    """Azure OpenAI, Responses API. Reasoning models take an effort instead of a temperature."""
    system, rest = _split_system(messages)
    body: dict = {
        "model": settings.azure_openai_model,
        "input": rest,
        "max_output_tokens": settings.azure_openai_max_tokens,
        "store": False,  # the source code is not kept on the server
    }
    if system:
        body["instructions"] = system
    if re.match(r"gpt-5|o\d", settings.azure_openai_model):
        body["reasoning"] = {"effort": settings.azure_openai_effort}
    else:
        body["temperature"] = temperature
    url = f"{settings.azure_openai_endpoint.rstrip('/')}/openai/responses?api-version={settings.azure_openai_api_version}"
    data = await _post_with_retry("azure", url, {"api-key": settings.azure_openai_api_key}, body, 600)
    u = data.get("usage") or {}
    usage.prompt_tokens += u.get("input_tokens", 0)
    usage.completion_tokens += u.get("output_tokens", 0)
    parts = [c for item in data.get("output", []) if item.get("type") == "message" for c in item.get("content", [])]
    text = "".join(c.get("text", "") for c in parts if c.get("type") == "output_text")
    if not text and any(c.get("type") == "refusal" for c in parts):
        raise LLMError("azure: the model declined this request")
    reason = (data.get("incomplete_details") or {}).get("reason")
    if reason == "content_filter":
        raise LLMError("azure: the reply was stopped by the content filter")
    if not text and reason:
        raise LLMError("azure: the output limit was used up before any text was written (raise AZURE_OPENAI_MAX_TOKENS)")
    return text, "length" if reason == "max_output_tokens" else "stop"


_ollama_model: str | None = None


async def ollama_model() -> str:
    """The configured model if installed, otherwise the first installed chat model (embedding models skipped)."""
    global _ollama_model
    if _ollama_model:
        return _ollama_model
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            r = await client.get(f"{settings.ollama_base_url}/api/tags")
    except httpx.HTTPError as e:
        raise LLMError(f"ollama: not reachable at {settings.ollama_base_url}") from e
    names = [m["name"] for m in r.json().get("models", []) if "embed" not in m["name"]] if r.status_code == 200 else []
    if not names:
        raise LLMError("ollama: no chat model installed")
    want = settings.ollama_chat_model
    pick = next((n for n in names if n == want or n.split(":")[0] == want.split(":")[0]), names[0])
    if pick != want:
        log.warning("ollama model %s not installed, using %s", want, pick)
    _ollama_model = pick
    return pick


async def _ollama(
    messages: list[dict], temperature: float, usage: Usage, *, timeout: float = 600, num_ctx: int = 16384, max_tokens: int = 4096
) -> tuple[str, str]:
    # Ollama silently drops the start of a prompt that does not fit, which would "translate" half a program.
    if sum(len(m["content"]) for m in messages) / 3 + max_tokens > num_ctx:
        raise LLMError("ollama: the prompt is too large for the local model's context window")
    model = await ollama_model()
    try:
        async with httpx.AsyncClient(timeout=timeout) as client:
            r = await client.post(
                f"{settings.ollama_base_url}/api/chat",
                # think=False: reasoning models (qwen3, deepseek-r1) otherwise spend minutes on hidden reasoning
                json={
                    "model": model,
                    "messages": messages,
                    "stream": False,
                    "think": False,
                    "options": {"temperature": temperature, "num_ctx": num_ctx, "num_predict": max_tokens},
                },
            )
    except httpx.HTTPError as e:
        raise LLMError(f"ollama: {type(e).__name__} ({e or 'timed out or unreachable'})") from e
    if r.status_code != 200:
        raise LLMError(f"ollama {r.status_code}: {r.text[:300]}")
    data = r.json()
    usage.prompt_tokens += data.get("prompt_eval_count", 0)
    usage.completion_tokens += data.get("eval_count", 0)
    text = re.sub(r"<think>.*?</think>\s*", "", data["message"]["content"], flags=re.S)
    return text, "length" if data.get("done_reason") == "length" else "stop"


async def _call(provider: str, messages: list[dict], temperature: float, usage: Usage, cheap: bool) -> str:
    """One provider, with continuation when the output limit cuts the reply."""
    if provider == "anthropic":
        fn = _anthropic
    elif provider == "azure":
        fn = _azure
    elif provider == "groq":
        fn = _groq
    elif provider == "ollama":

        async def fn(m, t, u):
            if cheap:
                return await _ollama(m, t, u, timeout=settings.cheap_timeout_s, num_ctx=8192, max_tokens=1500)
            return await _ollama(m, t, u, timeout=settings.ollama_timeout_s, num_ctx=settings.ollama_num_ctx)
    else:
        raise LLMError(f"unknown provider {provider}")
    text, finish = await fn(messages, temperature, usage)
    for _ in range(4):
        if finish != "length":
            break
        more, finish = await fn([*messages, {"role": "assistant", "content": text}, {"role": "user", "content": CONTINUE}], temperature, usage)
        text += more
    return text


def _model_of(provider: str) -> str:
    return {
        "anthropic": f"{settings.anthropic_model}/{settings.anthropic_effort}",
        "azure": f"{settings.azure_openai_model}/{settings.azure_openai_effort}",
        "groq": settings.groq_model,
        "ollama": settings.ollama_chat_model,
    }.get(provider, "")


def _key(provider: str, messages: list[dict], temperature: float, variant: int) -> str:
    salt = [settings.cache_salt] if settings.cache_salt else []
    raw = json.dumps([CACHE_VERSION, provider, _model_of(provider), round(temperature, 3), variant, messages, *salt], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


async def chat(messages: list[dict], usage: Usage | None = None, temperature: float = 0.2, variant: int = 0, cheap: bool = False) -> str:
    """Ask the provider chain. `variant` distinguishes deliberate retries of the same prompt; `cheap` marks small
    jobs that may go to the local model first."""
    usage = usage or Usage()
    temp = min(1.0, temperature + 0.1 * variant)
    chain = available_providers()
    if cheap and settings.cheap_llm in chain:
        chain = [settings.cheap_llm, *(p for p in chain if p != settings.cheap_llm)]
    if not chain:
        raise LLMError("no LLM configured: set ANTHROPIC_API_KEY, AZURE_OPENAI_API_KEY or GROQ_API_KEY, or run Ollama")
    errors = []
    counted = False
    for provider in chain:
        key = _key(provider, messages, temp, variant)
        if settings.llm_cache:
            hit = await asyncio.to_thread(db.cache_get, key)
            if hit is not None:
                usage.cached += 1
                usage.providers.add("cache")
                return hit
        if not counted:
            if settings.max_llm_calls_per_job and usage.calls >= settings.max_llm_calls_per_job:
                raise BudgetError(f"this migration reached its limit of {settings.max_llm_calls_per_job} LLM calls (MAX_LLM_CALLS_PER_JOB)")
            usage.calls += 1
            counted = True
        try:
            text = await _call(provider, messages, temp, usage, cheap)
        except LLMError as e:
            errors.append(str(e))
            log.warning("%s failed (%s); trying next provider", provider, e)
            continue
        if not text.strip():
            errors.append(f"{provider}: empty reply")
            continue
        usage.providers.add(provider)
        if settings.llm_cache:
            await asyncio.to_thread(db.cache_put, key, text)
        return text
    raise LLMError("no LLM available: " + "; ".join(errors))


async def probe(provider: str) -> dict:
    """One tiny request to check a provider works; used by the Settings page."""
    usage = Usage()
    msgs = [{"role": "user", "content": "Reply with the single word OK."}]
    try:
        if provider == "anthropic":
            text, _ = await _anthropic(msgs, 0.0, usage)
        elif provider == "azure":
            text, _ = await _azure(msgs, 0.0, usage)
        elif provider == "groq":
            text, _ = await _groq(msgs, 0.0, usage)
        elif provider == "ollama":
            text, _ = await _ollama(msgs, 0.0, usage, timeout=120, num_ctx=2048, max_tokens=20)
        else:
            return {"ok": False, "error": "unknown provider"}
    except LLMError as e:
        return {"ok": False, "error": str(e)[:300]}
    return {"ok": bool(text.strip()), "reply": text.strip()[:60]}
