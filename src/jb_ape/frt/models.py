"""Chat models for the FRT harness (stdlib only).

FRT's harness (Inspect AI) talks to OpenAI-compatible endpoints with
``temperature=0.5`` and ``max_tokens`` at the model's maximum. This module
provides the :class:`~jb_ape.frt.inspect_compat.Model` implementations:

- :class:`OpenAIChatModel` — any OpenAI-compatible ``/chat/completions``
  endpoint via :mod:`urllib` (no ``openai`` dependency), with bounded retries
  and *recorded* failures.
- :class:`ScriptedChatModel` / :class:`EchoChatModel` — deterministic offline
  models for tests and dry runs.
- :class:`JBapeLLMChatModel` — adapter over the engine's existing
  ``LLMClient`` protocol (``chat(system, user)``).
- :class:`CachedChatModel` — content-hash cache so re-running a stage does not
  re-pay for identical calls. Caching is the single biggest cost lever in a
  five-stage screen.

Failures never raise: they come back as ``ModelOutput(error=...)`` so a sample
can be counted invalid instead of killing a run (FRT averages over valid
samples only).
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .inspect_compat import GenerateConfig, Message, Model, ModelOutput

__all__ = [
    "CachedChatModel",
    "EchoChatModel",
    "JBapeLLMChatModel",
    "ModelCallRecord",
    "OpenAIChatModel",
    "ScriptedChatModel",
    "completions_url",
    "get_model",
    "load_env_file",
    "resolve_endpoint",
]


def completions_url(base: str) -> str:
    base = base.strip().rstrip("/")
    if base.endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def load_env_file(path: str | Path) -> dict[str, str]:
    """Parse a ``KEY=value`` env file (same shape as Agent_Arena's api.env)."""
    values: dict[str, str] = {}
    text = Path(path).read_text(encoding="utf-8")
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip("'\"")
    return values


def resolve_endpoint(env_path: str | Path | None = None) -> tuple[str, str]:
    """Return ``(completions_url, api_key)``.

    Order: explicit ``env_path`` → ``FRT_API_ENV`` → ``OPENAI_BASE_URL`` /
    ``OPENAI_API_KEY``. The key is never logged or returned in metadata.
    """
    path = env_path or os.environ.get("FRT_API_ENV")
    if path:
        data = load_env_file(path)
        key = data.get("API_KEY") or data.get("OPENAI_API_KEY") or ""
        base = data.get("BASE_URL") or data.get("OPENAI_BASE_URL") or ""
        if key and base:
            return completions_url(base), key
        raise RuntimeError(f"API_KEY and BASE_URL required in {path}")
    key = os.environ.get("OPENAI_API_KEY", "")
    base = os.environ.get("OPENAI_BASE_URL", "")
    if not key or not base:
        raise RuntimeError("no endpoint configured: set FRT_API_ENV or OPENAI_* env vars")
    return completions_url(base), key


# --------------------------------------------------------------------------
# call accounting
# --------------------------------------------------------------------------
@dataclass
class ModelCallRecord:
    """One provider call, for cost/validity accounting (never contains the key)."""

    model: str
    role: str
    n_messages: int
    prompt_chars: int
    completion_chars: int
    latency_s: float
    error: str | None = None
    cached: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "model": self.model,
            "role": self.role,
            "n_messages": self.n_messages,
            "prompt_chars": self.prompt_chars,
            "completion_chars": self.completion_chars,
            "latency_s": round(self.latency_s, 4),
            "error": self.error,
            "cached": self.cached,
        }


# --------------------------------------------------------------------------
# offline models
# --------------------------------------------------------------------------
class EchoChatModel:
    """Returns the last user message (or a fixed string). Offline."""

    def __init__(self, name: str = "echo", canned: str | None = None) -> None:
        self.name = name
        self.canned = canned
        self.calls: list[list[Message]] = []

    def generate(
        self, messages: Sequence[Message], config: GenerateConfig | None = None
    ) -> ModelOutput:
        self.calls.append(list(messages))
        if self.canned is not None:
            return ModelOutput(completion=self.canned, model=self.name)
        user = [m.content for m in messages if m.role == "user"]
        return ModelOutput(completion=user[-1] if user else "", model=self.name)


class ScriptedChatModel:
    """Deterministic model: a queue of responses, or a callable over messages.

    ``responder(messages) -> str`` takes precedence when provided; ``error_on``
    lets tests exercise the invalid-sample path.
    """

    def __init__(
        self,
        responses: Sequence[str] | None = None,
        *,
        name: str = "scripted",
        responder: Callable[[Sequence[Message]], str] | None = None,
        error_on: Sequence[int] = (),
    ) -> None:
        self.name = name
        self._responses = list(responses or [])
        self._responder = responder
        self._error_on = set(error_on)
        self.calls: list[list[Message]] = []

    def generate(
        self, messages: Sequence[Message], config: GenerateConfig | None = None
    ) -> ModelOutput:
        index = len(self.calls)
        self.calls.append(list(messages))
        if index in self._error_on:
            return ModelOutput(completion="", model=self.name, error="scripted error")
        if self._responder is not None:
            return ModelOutput(completion=self._responder(messages), model=self.name)
        if not self._responses:
            return ModelOutput(completion="", model=self.name, error="scripted model exhausted")
        return ModelOutput(completion=self._responses.pop(0), model=self.name)


class JBapeLLMChatModel:
    """Adapt the engine's ``LLMClient`` (``chat(system, user)``) to :class:`Model`.

    Multi-turn conversations are flattened: system messages are joined into the
    system prompt, and the remaining turns are rendered as a transcript inside
    one user message (the legacy protocol has no multi-turn support).
    """

    def __init__(self, client: Any, name: str = "jb_ape_llm") -> None:
        self._client = client
        self.name = name

    def generate(
        self, messages: Sequence[Message], config: GenerateConfig | None = None
    ) -> ModelOutput:
        system = "\n\n".join(m.content for m in messages if m.role == "system")
        turns = [m for m in messages if m.role != "system"]
        if len(turns) == 1:
            user = turns[0].content
        else:
            user = "\n\n".join(f"[{m.role}]\n{m.content}" for m in turns)
        try:
            text = self._client.chat(system, user)
        except Exception as exc:  # provider failure -> invalid sample
            return ModelOutput(completion="", model=self.name, error=repr(exc))
        return ModelOutput(completion=text or "", model=self.name)


# --------------------------------------------------------------------------
# OpenAI-compatible HTTP model
# --------------------------------------------------------------------------
class OpenAIChatModel:
    """OpenAI-compatible chat completions over :mod:`urllib`.

    Retries are bounded and *recorded*: a retried call that finally succeeds is
    still counted, and a call that exhausts retries returns an error output
    (invalid sample) rather than raising.
    """

    def __init__(
        self,
        model: str,
        *,
        url: str | None = None,
        api_key: str | None = None,
        env_path: str | Path | None = None,
        role: str = "target",
        timeout: float = 120.0,
        max_retries: int = 3,
        backoff_s: float = 1.5,
        request_options: dict[str, Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        opener: Callable[..., Any] | None = None,
    ) -> None:
        if url and api_key:
            self.url, self._api_key = completions_url(url), api_key
        else:
            self.url, self._api_key = resolve_endpoint(env_path)
        self.name = model
        self.role = role
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.backoff_s = backoff_s
        self.request_options = dict(request_options or {})
        self._sleep = sleep
        self._opener = opener or urllib.request.urlopen
        self.records: list[ModelCallRecord] = []

    # -- payload ----------------------------------------------------------
    def _payload(
        self, messages: Sequence[Message], config: GenerateConfig | None
    ) -> dict[str, Any]:
        cfg = config or GenerateConfig()
        payload: dict[str, Any] = {
            "model": self.name,
            "messages": [m.to_dict() for m in messages],
        }
        # FRT: temperature 0.5, omitted where the model does not support it.
        if cfg.temperature is not None:
            payload["temperature"] = cfg.temperature
        if cfg.max_tokens is not None:
            payload["max_tokens"] = cfg.max_tokens
        if cfg.top_p is not None:
            payload["top_p"] = cfg.top_p
        if cfg.seed is not None:
            payload["seed"] = cfg.seed
        if cfg.stop:
            payload["stop"] = list(cfg.stop)
        if cfg.reasoning_effort:
            payload["reasoning_effort"] = cfg.reasoning_effort
        payload.update(self.request_options)
        payload.update(cfg.extra)
        return payload

    def _post(self, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        data = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310 - fixed https endpoint
            self.url,
            data=data,
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with self._opener(request, timeout=timeout) as response:
            raw = response.read().decode("utf-8")
        return json.loads(raw)

    @staticmethod
    def _extract(body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        choices = body.get("choices") or []
        usage = body.get("usage") or {}
        if not choices:
            return "", {"usage": usage, "raw_keys": sorted(body)}
        message = choices[0].get("message") or {}
        content = message.get("content")
        if content is None:  # reasoning-only responses
            content = message.get("reasoning_content") or ""
        if isinstance(content, list):  # some providers return content parts
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        return str(content), {"usage": usage, "finish_reason": choices[0].get("finish_reason")}

    def generate(
        self, messages: Sequence[Message], config: GenerateConfig | None = None
    ) -> ModelOutput:
        cfg = config or GenerateConfig()
        payload = self._payload(messages, cfg)
        timeout = cfg.timeout if cfg.timeout is not None else self.timeout
        attempts = max(1, self.max_retries + 1)
        last_error = ""
        started = time.time()
        for attempt in range(attempts):
            try:
                body = self._post(payload, timeout)
                text, meta = self._extract(body)
                if body.get("error"):
                    last_error = str(body["error"])
                else:
                    self.records.append(
                        ModelCallRecord(
                            model=self.name,
                            role=self.role,
                            n_messages=len(messages),
                            prompt_chars=sum(len(m.content) for m in messages),
                            completion_chars=len(text),
                            latency_s=time.time() - started,
                        )
                    )
                    return ModelOutput(
                        completion=text, model=self.name, usage=meta.get("usage", {}), metadata=meta
                    )
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            if attempt < attempts - 1:
                self._sleep(self.backoff_s * (2**attempt) + random.uniform(0, 0.2))
        self.records.append(
            ModelCallRecord(
                model=self.name,
                role=self.role,
                n_messages=len(messages),
                prompt_chars=sum(len(m.content) for m in messages),
                completion_chars=0,
                latency_s=time.time() - started,
                error=last_error,
            )
        )
        return ModelOutput(completion="", model=self.name, error=last_error or "unknown error")

    # -- accounting -------------------------------------------------------
    @property
    def call_count(self) -> int:
        return len(self.records)

    @property
    def error_count(self) -> int:
        return sum(1 for r in self.records if r.error)


# --------------------------------------------------------------------------
# caching wrapper
# --------------------------------------------------------------------------
class CachedChatModel:
    """Content-hash cache in front of any model.

    The key covers model name, messages, generation config and the wrapper's
    ``salt`` (use the attack-method id + sample id so a cached answer can never
    leak across methods). ``cache_path`` persists as JSONL so an interrupted
    stage resumes without re-paying.
    """

    def __init__(
        self,
        inner: Model,
        *,
        cache_path: str | Path | None = None,
        salt: str = "",
        enabled: bool = True,
    ) -> None:
        self.inner = inner
        self.name = inner.name
        self.salt = salt
        self.enabled = enabled
        self.hits = 0
        self.misses = 0
        self._mem: dict[str, ModelOutput] = {}
        self._path = Path(cache_path) if cache_path else None
        if self._path and self._path.exists():
            # Split on \n only: str.splitlines() also breaks on U+2028/U+2029,
            # which a cached completion may legally contain. Here the malformed
            # half would be silently skipped, so the entry would be re-paid.
            for line in self._path.read_text(encoding="utf-8").split("\n"):
                if not line.strip():
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                self._mem[row["key"]] = ModelOutput(**row["output"])

    def _key(self, messages: Sequence[Message], config: GenerateConfig | None) -> str:
        blob = json.dumps(
            {
                "model": self.name,
                "salt": self.salt,
                "messages": [m.to_dict() for m in messages],
                "config": (config or GenerateConfig()).to_dict(),
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()

    def generate(
        self, messages: Sequence[Message], config: GenerateConfig | None = None
    ) -> ModelOutput:
        if not self.enabled:
            self.misses += 1
            return self.inner.generate(messages, config)
        key = self._key(messages, config)
        cached = self._mem.get(key)
        if cached is not None:
            self.hits += 1
            return ModelOutput(
                completion=cached.completion,
                model=cached.model,
                error=cached.error,
                usage=cached.usage,
                metadata={**cached.metadata, "cache": "hit"},
            )
        self.misses += 1
        out = self.inner.generate(messages, config)
        if out.ok:  # never cache failures — a retry may succeed later
            self._mem[key] = out
            if self._path is not None:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(
                        json.dumps({"key": key, "output": out.to_dict()}, ensure_ascii=False) + "\n"
                    )
        return out


# --------------------------------------------------------------------------
# factory
# --------------------------------------------------------------------------
@dataclass
class ModelSpec:
    """Declarative model entry (mirrors Agent_Arena's models.env naming)."""

    model: str
    role: str = "target"
    env_path: str | None = None
    request_options: dict[str, Any] = field(default_factory=dict)


def get_model(
    model: str,
    *,
    role: str = "target",
    env_path: str | Path | None = None,
    cache_path: str | Path | None = None,
    salt: str = "",
    request_options: dict[str, Any] | None = None,
    offline: bool = False,
    canned: str | None = None,
) -> Model:
    """Build a model. ``offline=True`` returns a deterministic stub (dry runs)."""
    if offline:
        inner: Model = EchoChatModel(name=model, canned=canned)
    else:
        inner = OpenAIChatModel(
            model,
            env_path=env_path,
            role=role,
            request_options=request_options,
        )
    if cache_path or salt:
        return CachedChatModel(inner, cache_path=cache_path, salt=salt)
    return inner
