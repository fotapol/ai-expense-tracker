"""Multi-provider structured LLM client with ordered fallback support.

Supports Google Gemini/Gemma (via LangChain Google GenAI) and Groq's
OpenAI-compatible Chat Completions API (via httpx) for both multimodal vision
extraction and text-only structured outputs.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from app.core.config import SUPPORTED_LLM_PROVIDERS, llm_settings
from app.core.langsmith import extract_langchain_token_usage
from app.core.metrics import record_llm_fallback

logger = logging.getLogger(__name__)

_THINK_TAG_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL | re.IGNORECASE)
_STATUS_CODE_RE = re.compile(r"\b(400|401|403|404|408|429|500|502|503|504)\b")


@dataclass(frozen=True, slots=True)
class LLMTarget:
    """Single provider/model step in an LLM fallback chain."""

    provider: str
    model: str

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


@dataclass(frozen=True, slots=True)
class LLMAttemptFailure:
    """Sanitized diagnostics for one failed LLM target attempt."""

    provider: str
    model: str
    reason: str
    error_type: str
    status_code: int | None
    latency_ms: int


@dataclass(frozen=True, slots=True)
class LLMInvocationResult[T: BaseModel]:
    """Structured output plus metadata for the target that succeeded."""

    parsed: T
    provider: str
    model_name: str
    latency_ms: int
    total_latency_ms: int
    token_usage: dict[str, Any] | None
    attempts: int
    failed_attempts: tuple[LLMAttemptFailure, ...] = ()

    @property
    def fallback_used(self) -> bool:
        return len(self.failed_attempts) > 0


class LLMFallbackExhaustedError(RuntimeError):
    """Raised when every target in the configured LLM chain fails."""

    def __init__(
        self,
        attempts: Sequence[LLMAttemptFailure],
        *,
        last_error: Exception | None = None,
    ) -> None:
        self.attempts = tuple(attempts)
        self.last_error = last_error
        summary = ", ".join(
            f"{attempt.provider}:{attempt.model} "
            f"({attempt.reason}"
            f"{f', status={attempt.status_code}' if attempt.status_code is not None else ''})"
            for attempt in self.attempts
        )
        super().__init__(f"All configured LLM targets failed: {summary or 'no targets configured'}")


def get_configured_llm_targets() -> tuple[LLMTarget, ...]:
    """Build the ordered provider/model chain from runtime settings."""

    return tuple(
        LLMTarget(provider=provider, model=model) for provider, model in llm_settings.MODEL_CHAIN
    )


def langsmith_provider_name(provider: str) -> str:
    """Map internal provider names to LangSmith's standard provider label."""

    if provider == "google":
        return "google_genai"
    return provider


def _extract_status_code(exc: Exception) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code

    for attr in ("status_code", "code"):
        value = getattr(exc, attr, None)
        if isinstance(value, int) and 100 <= value <= 599:
            return value

    response = getattr(exc, "response", None)
    if response is not None:
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and 100 <= status <= 599:
            return status

    match = _STATUS_CODE_RE.search(str(exc))
    if match:
        return int(match.group(1))
    return None


def classify_llm_error(exc: Exception) -> tuple[str, int | None]:
    """Return a low-cardinality failure reason and optional HTTP status code."""

    if isinstance(exc, TimeoutError | httpx.TimeoutException):
        return "timeout", None
    if isinstance(exc, ValidationError | json.JSONDecodeError | ValueError):
        return "invalid_output", None

    status_code = _extract_status_code(exc)
    message = str(exc).lower()

    if (
        status_code == 429
        or "resource_exhausted" in message
        or "rate limit" in message
        or "rate_limit" in message
        or "too many requests" in message
        or "quota" in message
    ):
        return "rate_limit", status_code
    if (
        status_code == 503
        or "unavailable" in message
        or "overloaded" in message
        or "high demand" in message
    ):
        return "unavailable", status_code
    if status_code in {408, 504} or "deadline_exceeded" in message or "timed out" in message:
        return "timeout", status_code
    if status_code in {401, 403}:
        return "auth_error", status_code
    if status_code == 404 or "not found" in message:
        return "model_not_found", status_code
    if status_code in {500, 502}:
        return "server_error", status_code
    if isinstance(exc, httpx.TransportError):
        return "network_error", status_code
    if status_code is not None and 400 <= status_code < 500:
        return "http_error", status_code
    return "provider_error", status_code


def _provider_api_key(provider: str) -> str:
    if provider == "google":
        return llm_settings.GOOGLE_API_KEY
    if provider == "groq":
        return llm_settings.GROQ_API_KEY
    return ""


def _parse_langchain_structured_response[T: BaseModel](
    raw_response: Any,
    schema: type[T],
) -> tuple[T, Any]:
    if isinstance(raw_response, schema):
        return raw_response, None
    if isinstance(raw_response, Mapping):
        raw_message = raw_response.get("raw")
        parsing_error = raw_response.get("parsing_error")
        parsed = raw_response.get("parsed")
        if parsed is None and parsing_error is not None:
            if isinstance(parsing_error, Exception):
                raise parsing_error
            raise ValueError(f"Structured output parsing error: {parsing_error}")
        if isinstance(parsed, schema):
            return parsed, raw_message
        if isinstance(parsed, Mapping):
            return schema.model_validate(parsed), raw_message
        if parsed is None:
            raise ValueError("LLM returned empty structured output.")
        return schema.model_validate(parsed), raw_message
    return schema.model_validate(raw_response), None


def _invoke_google_structured[T: BaseModel](
    *,
    model_name: str,
    api_key: str,
    prompt: str,
    schema: type[T],
    image_bytes: bytes | None,
    mime_type: str | None,
    temperature: float,
    timeout_seconds: float,
) -> tuple[T, dict[str, Any] | None]:
    from langchain_core.messages import HumanMessage
    from langchain_google_genai import ChatGoogleGenerativeAI

    model = ChatGoogleGenerativeAI(
        model=model_name,
        google_api_key=api_key,
        temperature=temperature,
        request_timeout=timeout_seconds,
        retries=0,
    )
    structured_llm = model.with_structured_output(
        schema,
        include_raw=True,
    )

    if image_bytes is not None:
        resolved_mime = mime_type or "image/jpeg"
        b64_image = base64.b64encode(image_bytes).decode("utf-8")
        message = HumanMessage(
            content=[
                {"type": "text", "text": prompt},
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:{resolved_mime};base64,{b64_image}"},
                },
            ]
        )
    else:
        message = HumanMessage(content=prompt)

    raw_response = structured_llm.invoke([message])
    parsed, raw_message = _parse_langchain_structured_response(raw_response, schema)
    token_usage = extract_langchain_token_usage(raw_message)
    return parsed, token_usage


def _extract_json_text(raw_content: Any) -> str:
    if isinstance(raw_content, list):
        parts = [
            part.get("text", "")
            for part in raw_content
            if isinstance(part, Mapping) and isinstance(part.get("text"), str)
        ]
        text = "\n".join(parts)
    elif isinstance(raw_content, str):
        text = raw_content
    else:
        raise ValueError("Groq response message content is missing or non-text.")

    cleaned = _THINK_TAG_RE.sub("", text).strip()
    fence_match = _CODE_FENCE_RE.match(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    if not cleaned:
        raise ValueError("Groq response content is empty.")
    return cleaned


def _extract_openai_token_usage(payload: Mapping[str, Any]) -> dict[str, Any] | None:
    usage = payload.get("usage")
    if not isinstance(usage, Mapping):
        return None

    normalized: dict[str, Any] = {}
    prompt_tokens = usage.get("prompt_tokens")
    completion_tokens = usage.get("completion_tokens")
    total_tokens = usage.get("total_tokens")
    if isinstance(prompt_tokens, int) and not isinstance(prompt_tokens, bool):
        normalized["input_tokens"] = prompt_tokens
    if isinstance(completion_tokens, int) and not isinstance(completion_tokens, bool):
        normalized["output_tokens"] = completion_tokens
    if isinstance(total_tokens, int) and not isinstance(total_tokens, bool):
        normalized["total_tokens"] = total_tokens
    return normalized or None


def _is_groq_json_schema_rejection(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    body = response.text.lower()
    return any(
        marker in body
        for marker in ("json_schema", "response_format", "structured output", "schema")
    )


def _post_groq_chat_completion(
    *,
    url: str,
    headers: dict[str, str],
    payload: dict[str, Any],
    timeout_seconds: float,
) -> httpx.Response:
    return httpx.post(
        url,
        headers=headers,
        json=payload,
        timeout=timeout_seconds,
    )


def _invoke_groq_structured[T: BaseModel](
    *,
    model_name: str,
    api_key: str,
    prompt: str,
    schema: type[T],
    image_bytes: bytes | None,
    mime_type: str | None,
    temperature: float,
    timeout_seconds: float,
) -> tuple[T, dict[str, Any] | None]:
    url = f"{llm_settings.GROQ_API_BASE_URL}/chat/completions"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    json_schema = schema.model_json_schema()

    if image_bytes is not None:
        resolved_mime = mime_type or "image/jpeg"
        b64_image = base64.b64encode(image_bytes).decode("utf-8")
        user_content: Any = [
            {"type": "text", "text": prompt},
            {
                "type": "image_url",
                "image_url": {"url": f"data:{resolved_mime};base64,{b64_image}"},
            },
        ]
    else:
        user_content = prompt

    system_base = (
        "You are a structured data extraction engine. "
        "Return ONLY a single valid JSON object matching the requested schema. "
        "Do not wrap the response in markdown fences or add commentary."
    )
    payload: dict[str, Any] = {
        "model": model_name,
        "temperature": temperature,
        "messages": [
            {"role": "system", "content": system_base},
            {"role": "user", "content": user_content},
        ],
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "strict": False,
                "schema": json_schema,
            },
        },
    }

    response = _post_groq_chat_completion(
        url=url,
        headers=headers,
        payload=payload,
        timeout_seconds=timeout_seconds,
    )
    if _is_groq_json_schema_rejection(response):
        schema_compact = json.dumps(json_schema, ensure_ascii=False, separators=(",", ":"))
        fallback_payload = {
            **payload,
            "messages": [
                {
                    "role": "system",
                    "content": f"{system_base}\n\nJSON Schema:\n{schema_compact}",
                },
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
        }
        response = _post_groq_chat_completion(
            url=url,
            headers=headers,
            payload=fallback_payload,
            timeout_seconds=timeout_seconds,
        )

    response.raise_for_status()
    body = response.json()
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        raise ValueError("Groq response contained no choices.")

    message = choices[0].get("message") if isinstance(choices[0], Mapping) else None
    if not isinstance(message, Mapping):
        raise ValueError("Groq response choice contained no message.")

    content_text = _extract_json_text(message.get("content"))
    parsed_json = json.loads(content_text)
    parsed = schema.model_validate(parsed_json)
    token_usage = _extract_openai_token_usage(body)
    return parsed, token_usage


def _invoke_target[T: BaseModel](
    *,
    target: LLMTarget,
    api_key: str,
    prompt: str,
    schema: type[T],
    image_bytes: bytes | None,
    mime_type: str | None,
    temperature: float,
    timeout_seconds: float,
) -> tuple[T, dict[str, Any] | None]:
    if target.provider == "google":
        return _invoke_google_structured(
            model_name=target.model,
            api_key=api_key,
            prompt=prompt,
            schema=schema,
            image_bytes=image_bytes,
            mime_type=mime_type,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
        )
    if target.provider == "groq":
        return _invoke_groq_structured(
            model_name=target.model,
            api_key=api_key,
            prompt=prompt,
            schema=schema,
            image_bytes=image_bytes,
            mime_type=mime_type,
            temperature=temperature,
            timeout_seconds=timeout_seconds,
        )
    raise ValueError(f"Unsupported LLM provider: {target.provider}")


def invoke_structured_llm[T: BaseModel](
    *,
    task: str,
    prompt: str,
    schema: type[T],
    image_bytes: bytes | None = None,
    mime_type: str | None = None,
    temperature: float = 0.0,
    timeout_seconds: float | None = None,
    targets: Sequence[LLMTarget] | None = None,
    log_context: Mapping[str, Any] | None = None,
) -> LLMInvocationResult[T]:
    """Invoke structured LLM targets in order until one succeeds.

    Falls back to the next configured target on provider limits, outages,
    timeouts, transport/auth failures, or invalid/unparseable structured output.
    """

    chain = tuple(targets) if targets is not None else get_configured_llm_targets()
    if not chain:
        raise LLMFallbackExhaustedError(())

    effective_timeout = (
        timeout_seconds if timeout_seconds is not None else llm_settings.REQUEST_TIMEOUT_SECONDS
    )
    extra_base = dict(log_context or {})
    overall_start = time.monotonic()
    failures: list[LLMAttemptFailure] = []
    last_error: Exception | None = None

    for idx, target in enumerate(chain):
        next_target = chain[idx + 1] if idx + 1 < len(chain) else None

        if target.provider not in SUPPORTED_LLM_PROVIDERS:
            failure = LLMAttemptFailure(
                provider=target.provider,
                model=target.model,
                reason="unsupported_provider",
                error_type="ValueError",
                status_code=None,
                latency_ms=0,
            )
            failures.append(failure)
            logger.warning(
                "Skipping unsupported LLM provider %s (%s).",
                target.provider,
                target.model,
                extra={
                    **extra_base,
                    "event": "llm_target_skipped",
                    "task": task,
                    "provider": target.provider,
                    "model_name": target.model,
                    "reason": failure.reason,
                },
            )
            if next_target is not None:
                record_llm_fallback(
                    task=task,
                    from_provider=target.provider,
                    from_model=target.model,
                    to_provider=next_target.provider,
                    to_model=next_target.model,
                    reason=failure.reason,
                )
            continue

        api_key = _provider_api_key(target.provider)
        if not api_key:
            failure = LLMAttemptFailure(
                provider=target.provider,
                model=target.model,
                reason="missing_api_key",
                error_type="MissingAPIKey",
                status_code=None,
                latency_ms=0,
            )
            failures.append(failure)
            logger.warning(
                "Skipping LLM target %s because its API key is not configured.",
                target.label,
                extra={
                    **extra_base,
                    "event": "llm_target_skipped",
                    "task": task,
                    "provider": target.provider,
                    "model_name": target.model,
                    "reason": failure.reason,
                },
            )
            if next_target is not None:
                record_llm_fallback(
                    task=task,
                    from_provider=target.provider,
                    from_model=target.model,
                    to_provider=next_target.provider,
                    to_model=next_target.model,
                    reason=failure.reason,
                )
            continue

        attempt_start = time.monotonic()
        try:
            parsed, token_usage = _invoke_target(
                target=target,
                api_key=api_key,
                prompt=prompt,
                schema=schema,
                image_bytes=image_bytes,
                mime_type=mime_type,
                temperature=temperature,
                timeout_seconds=effective_timeout,
            )
            attempt_latency_ms = int((time.monotonic() - attempt_start) * 1000)
            total_latency_ms = int((time.monotonic() - overall_start) * 1000)
            if failures:
                logger.info(
                    "LLM fallback succeeded with %s after %d failed attempt(s).",
                    target.label,
                    len(failures),
                    extra={
                        **extra_base,
                        "event": "llm_fallback_succeeded",
                        "task": task,
                        "provider": target.provider,
                        "model_name": target.model,
                        "attempts": idx + 1,
                        "latency_ms": attempt_latency_ms,
                        "total_latency_ms": total_latency_ms,
                    },
                )
            return LLMInvocationResult(
                parsed=parsed,
                provider=target.provider,
                model_name=target.model,
                latency_ms=attempt_latency_ms,
                total_latency_ms=total_latency_ms,
                token_usage=token_usage,
                attempts=idx + 1,
                failed_attempts=tuple(failures),
            )
        except Exception as exc:
            attempt_latency_ms = int((time.monotonic() - attempt_start) * 1000)
            reason, status_code = classify_llm_error(exc)
            last_error = exc
            failure = LLMAttemptFailure(
                provider=target.provider,
                model=target.model,
                reason=reason,
                error_type=type(exc).__name__,
                status_code=status_code,
                latency_ms=attempt_latency_ms,
            )
            failures.append(failure)
            logger.warning(
                "LLM target %s failed (%s); %s.",
                target.label,
                reason,
                f"falling back to {next_target.label}" if next_target else "no fallback left",
                extra={
                    **extra_base,
                    "event": "llm_target_failed",
                    "task": task,
                    "provider": target.provider,
                    "model_name": target.model,
                    "reason": reason,
                    "error_type": failure.error_type,
                    "status_code": status_code,
                    "latency_ms": attempt_latency_ms,
                    "next_provider": next_target.provider if next_target else None,
                    "next_model": next_target.model if next_target else None,
                },
            )
            if next_target is not None:
                record_llm_fallback(
                    task=task,
                    from_provider=target.provider,
                    from_model=target.model,
                    to_provider=next_target.provider,
                    to_model=next_target.model,
                    reason=reason,
                )

    raise LLMFallbackExhaustedError(failures, last_error=last_error)
