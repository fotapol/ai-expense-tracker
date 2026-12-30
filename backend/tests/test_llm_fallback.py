"""Tests for multi-provider LLM configuration, fallback execution, and Groq adapter."""

from __future__ import annotations

import importlib.util
import json
import uuid
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel, Field

from app.core.config import llm_settings
from app.core.metrics import LLM_FALLBACK_TOTAL
from app.core.startup_checks import validate_production_config
from app.schemas.extraction import ExtractedReceiptData, ExtractedTransactionItem
from app.schemas.item_normalization import (
    NormalizedReceiptItem,
    NormalizedReceiptItemsResponse,
)
from app.services import llm_client


class _SampleOutput(BaseModel):
    merchant: str = Field(min_length=1)
    total: Decimal


def _make_http_status_error(status_code: int, body: str = "error") -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://api.example.test/v1/chat/completions")
    response = httpx.Response(status_code=status_code, text=body, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status_code}: {body}",
        request=request,
        response=response,
    )


def _sample_receipt_payload(merchant: str = "Corner Market") -> dict:
    return {
        "merchant_name": merchant,
        "merchant_country": "DE",
        "receipt_language": "de",
        "currency": "EUR",
        "amount_total": "14.50",
        "primary_category_code": "GROCERIES",
        "items": [
            {
                "line_no": 1,
                "description": "MILCH 1L",
                "qty": "1",
                "unit": "pc",
                "unit_price": "14.50",
                "amount": "14.50",
                "category_code": "DAIRY",
            }
        ],
        "warnings": [],
        "confidence": 0.94,
    }


def _load_render_k8s_env_module():
    script_path = Path(__file__).resolve().parents[2] / "infra/k8s/scripts/render_k8s_env.py"
    spec = importlib.util.spec_from_file_location("render_k8s_env", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Configuration & chain parsing
# ---------------------------------------------------------------------------


def test_default_llm_model_chain_matches_three_tier_fallback(monkeypatch) -> None:
    for key in ("LLM_PROVIDER", "LLM_MODEL_NAME", "LLM_FALLBACK_MODELS"):
        monkeypatch.delenv(key, raising=False)

    assert llm_settings.PROVIDER == "google"
    assert llm_settings.MODEL_NAME == "gemini-helium"
    assert llm_settings.MODEL_CHAIN == (
        ("google", "gemini-helium"),
        ("google", "gemma-4-31b-it"),
        ("groq", "qwen/qwen3.8-27b"),
    )


def test_llm_fallback_models_deduplicates_and_inherits_primary_provider(monkeypatch) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "google")
    monkeypatch.setenv("LLM_MODEL_NAME", "gemini-helium")
    monkeypatch.setenv(
        "LLM_FALLBACK_MODELS",
        "gemini-helium, gemma-4-31b-it, groq:qwen/qwen3.8-27b, google:gemma-4-31b-it",
    )

    assert llm_settings.MODEL_CHAIN == (
        ("google", "gemini-helium"),
        ("google", "gemma-4-31b-it"),
        ("groq", "qwen/qwen3.8-27b"),
    )


@pytest.mark.parametrize("disabled_value", ["", "none", "NONE"])
def test_llm_fallback_models_can_be_disabled(monkeypatch, disabled_value: str) -> None:
    monkeypatch.setenv("LLM_PROVIDER", "google")
    monkeypatch.setenv("LLM_MODEL_NAME", "gemini-helium")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", disabled_value)

    assert llm_settings.FALLBACK_MODELS == ()
    assert llm_settings.MODEL_CHAIN == (("google", "gemini-helium"),)


# ---------------------------------------------------------------------------
# Error classification
# ---------------------------------------------------------------------------


def test_classify_llm_error_handles_limits_outages_timeouts_and_validation() -> None:
    assert llm_client.classify_llm_error(
        RuntimeError("429 RESOURCE_EXHAUSTED: Quota exceeded for quota metric")
    ) == ("rate_limit", 429)
    assert llm_client.classify_llm_error(
        RuntimeError("503 UNAVAILABLE: This model is currently experiencing high demand.")
    ) == ("unavailable", 503)
    assert llm_client.classify_llm_error(TimeoutError("request timed out")) == ("timeout", None)
    assert llm_client.classify_llm_error(_make_http_status_error(401, "invalid key")) == (
        "auth_error",
        401,
    )
    assert llm_client.classify_llm_error(ValueError("empty content")) == ("invalid_output", None)


# ---------------------------------------------------------------------------
# Ordered fallback orchestration
# ---------------------------------------------------------------------------


def test_invoke_structured_llm_uses_primary_without_fallback_when_healthy(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    called: list[str] = []

    def _fake_invoke_target(*, target, **_kwargs):
        called.append(target.label)
        return _SampleOutput(merchant="Alpha", total=Decimal("10.00")), {"total_tokens": 42}

    monkeypatch.setattr(llm_client, "_invoke_target", _fake_invoke_target)

    result = llm_client.invoke_structured_llm(
        task="receipt_extraction",
        prompt="extract",
        schema=_SampleOutput,
    )

    assert called == ["google:gemini-helium"]
    assert result.provider == "google"
    assert result.model_name == "gemini-helium"
    assert result.fallback_used is False
    assert result.attempts == 1
    assert result.failed_attempts == ()
    assert result.token_usage == {"total_tokens": 42}


def test_invoke_structured_llm_falls_back_from_helium_to_gemma_on_rate_limit(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    metric = LLM_FALLBACK_TOTAL.labels(
        task="receipt_extraction",
        from_provider="google",
        from_model="gemini-helium",
        to_provider="google",
        to_model="gemma-4-31b-it",
        reason="rate_limit",
    )
    before = metric._value.get()

    called: list[str] = []

    def _fake_invoke_target(*, target, **_kwargs):
        called.append(target.label)
        if target.model == "gemini-helium":
            raise RuntimeError("429 RESOURCE_EXHAUSTED: rate limit exceeded")
        return _SampleOutput(merchant="FallbackGemma", total=Decimal("9.99")), {"total_tokens": 55}

    monkeypatch.setattr(llm_client, "_invoke_target", _fake_invoke_target)

    result = llm_client.invoke_structured_llm(
        task="receipt_extraction",
        prompt="extract",
        schema=_SampleOutput,
    )

    assert called == ["google:gemini-helium", "google:gemma-4-31b-it"]
    assert result.provider == "google"
    assert result.model_name == "gemma-4-31b-it"
    assert result.fallback_used is True
    assert result.attempts == 2
    assert len(result.failed_attempts) == 1
    assert result.failed_attempts[0].reason == "rate_limit"
    assert result.failed_attempts[0].status_code == 429
    assert metric._value.get() == before + 1


def test_invoke_structured_llm_falls_back_all_the_way_to_groq_qwen(monkeypatch) -> None:
    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    called: list[str] = []

    def _fake_invoke_target(*, target, **_kwargs):
        called.append(target.label)
        if target.model == "gemini-helium":
            raise RuntimeError("429 RESOURCE_EXHAUSTED: quota reached")
        if target.model == "gemma-4-31b-it":
            raise RuntimeError("503 UNAVAILABLE: high demand")
        return _SampleOutput(merchant="GroqShop", total=Decimal("25.40")), {
            "input_tokens": 120,
            "output_tokens": 30,
            "total_tokens": 150,
        }

    monkeypatch.setattr(llm_client, "_invoke_target", _fake_invoke_target)

    result = llm_client.invoke_structured_llm(
        task="receipt_extraction",
        prompt="extract",
        schema=_SampleOutput,
    )

    assert called == [
        "google:gemini-helium",
        "google:gemma-4-31b-it",
        "groq:qwen/qwen3.8-27b",
    ]
    assert result.provider == "groq"
    assert result.model_name == "qwen/qwen3.8-27b"
    assert result.fallback_used is True
    assert result.attempts == 3
    assert [f.reason for f in result.failed_attempts] == ["rate_limit", "unavailable"]


def test_invoke_structured_llm_skips_unconfigured_google_and_uses_groq(monkeypatch) -> None:
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    called: list[str] = []

    def _fake_invoke_target(*, target, **_kwargs):
        called.append(target.label)
        return _SampleOutput(merchant="OnlyGroq", total=Decimal("5.00")), None

    monkeypatch.setattr(llm_client, "_invoke_target", _fake_invoke_target)

    result = llm_client.invoke_structured_llm(
        task="receipt_extraction",
        prompt="extract",
        schema=_SampleOutput,
    )

    assert called == ["groq:qwen/qwen3.8-27b"]
    assert result.provider == "groq"
    assert [f.reason for f in result.failed_attempts] == ["missing_api_key", "missing_api_key"]


def test_invoke_structured_llm_raises_exhausted_error_without_leaking_keys(monkeypatch) -> None:
    secret_google = "AIza-super-secret-google-key"
    secret_groq = "gsk_super_secret_groq_key"
    monkeypatch.setenv("GOOGLE_API_KEY", secret_google)
    monkeypatch.setenv("GROQ_API_KEY", secret_groq)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    def _always_fail(*, target, **_kwargs):
        if target.provider == "google":
            raise RuntimeError(f"429 RESOURCE_EXHAUSTED for key {secret_google}")
        raise _make_http_status_error(503, f"overloaded {secret_groq}")

    monkeypatch.setattr(llm_client, "_invoke_target", _always_fail)

    with pytest.raises(llm_client.LLMFallbackExhaustedError) as exc_info:
        llm_client.invoke_structured_llm(
            task="receipt_extraction",
            prompt="extract",
            schema=_SampleOutput,
        )

    err = exc_info.value
    assert len(err.attempts) == 3
    assert [a.provider for a in err.attempts] == ["google", "google", "groq"]
    assert secret_google not in str(err)
    assert secret_groq not in str(err)


def test_langchain_structured_response_parser_raises_on_parsing_error() -> None:
    with pytest.raises(ValueError, match="bad json"):
        llm_client._parse_langchain_structured_response(
            {"parsed": None, "raw": SimpleNamespace(), "parsing_error": ValueError("bad json")},
            _SampleOutput,
        )


# ---------------------------------------------------------------------------
# Groq adapter tests
# ---------------------------------------------------------------------------


def test_groq_adapter_sends_multimodal_json_schema_and_parses_wrapped_json(monkeypatch) -> None:
    monkeypatch.setenv("GROQ_API_BASE_URL", "https://api.groq.test/openai/v1/")
    captured: list[dict] = []

    def _fake_post(*, url, headers, payload, timeout_seconds):
        captured.append(
            {
                "url": url,
                "headers": headers,
                "payload": payload,
                "timeout_seconds": timeout_seconds,
            }
        )
        content = (
            "<think>checking receipt total</think>\n"
            f"```json\n{json.dumps(_sample_receipt_payload('Groq Vision Mart'))}\n```"
        )
        return httpx.Response(
            status_code=200,
            json={
                "choices": [{"message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 210, "completion_tokens": 65, "total_tokens": 275},
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(llm_client, "_post_groq_chat_completion", _fake_post)

    parsed, usage = llm_client._invoke_groq_structured(
        model_name="qwen/qwen3.8-27b",
        api_key="test-groq-key",
        prompt="Parse this receipt.",
        schema=ExtractedReceiptData,
        image_bytes=b"\x89PNG\r\n\x1a\nfake",
        mime_type="image/png",
        temperature=0.0,
        timeout_seconds=30.0,
    )

    assert len(captured) == 1
    req = captured[0]
    assert req["url"] == "https://api.groq.test/openai/v1/chat/completions"
    assert req["headers"]["Authorization"] == "Bearer test-groq-key"
    assert req["payload"]["model"] == "qwen/qwen3.8-27b"
    assert req["payload"]["response_format"]["type"] == "json_schema"
    assert req["payload"]["response_format"]["json_schema"]["strict"] is False
    assert "JSON Schema:" in req["payload"]["messages"][0]["content"]
    user_content = req["payload"]["messages"][1]["content"]
    assert isinstance(user_content, list)
    assert user_content[1]["type"] == "image_url"
    assert user_content[1]["image_url"]["url"].startswith("data:image/png;base64,")

    assert parsed.merchant_name == "Groq Vision Mart"
    assert parsed.amount_total == Decimal("14.50")
    assert len(parsed.items) == 1
    assert usage == {"input_tokens": 210, "output_tokens": 65, "total_tokens": 275}


def test_groq_adapter_retries_with_json_object_when_json_schema_rejected(monkeypatch) -> None:
    calls: list[dict] = []

    def _fake_post(*, url, headers, payload, timeout_seconds):
        del headers, timeout_seconds
        calls.append(payload)
        if len(calls) == 1:
            return httpx.Response(
                status_code=400,
                text='{"error":{"message":"response_format json_schema unsupported keyword"}}',
                request=httpx.Request("POST", url),
            )
        return httpx.Response(
            status_code=200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": json.dumps(_sample_receipt_payload("JsonObject Shop")),
                        }
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(llm_client, "_post_groq_chat_completion", _fake_post)

    parsed, usage = llm_client._invoke_groq_structured(
        model_name="qwen/qwen3.8-27b",
        api_key="test-groq-key",
        prompt="Parse this receipt.",
        schema=ExtractedReceiptData,
        image_bytes=None,
        mime_type=None,
        temperature=0.0,
        timeout_seconds=15.0,
    )

    assert len(calls) == 2
    assert calls[0]["response_format"]["type"] == "json_schema"
    assert calls[1]["response_format"] == {"type": "json_object"}
    assert "JSON Schema:" in calls[1]["messages"][0]["content"]
    assert parsed.merchant_name == "JsonObject Shop"
    assert usage == {"input_tokens": 100, "output_tokens": 40, "total_tokens": 140}


# ---------------------------------------------------------------------------
# Worker & item normalization integration
# ---------------------------------------------------------------------------


def test_worker_call_vision_llm_reports_actual_groq_fallback_metadata(monkeypatch) -> None:
    from app.worker import receipt_processor as worker

    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    extracted = ExtractedReceiptData.model_validate(_sample_receipt_payload("Groq Fallback Store"))

    def _fake_invoke_target(*, target, **_kwargs):
        if target.provider == "google":
            raise RuntimeError("429 RESOURCE_EXHAUSTED")
        return extracted, {"input_tokens": 90, "output_tokens": 30, "total_tokens": 120}

    monkeypatch.setattr(llm_client, "_invoke_target", _fake_invoke_target)

    result = worker._call_vision_llm(
        receipt_id=str(uuid.uuid4()),
        attempt=1,
        image_bytes=b"img-bytes",
        mime_type="image/jpeg",
        transaction_category_list=["GROCERIES", "OTHER"],
        item_subcategory_list=["DAIRY", "UNKNOWN_ITEM"],
    )

    assert result["provider"] == "groq"
    assert result["model_name"] == "qwen/qwen3.8-27b"
    assert result["fallback_used"] is True
    assert result["attempts"] == 3
    assert len(result["failed_attempts"]) == 2
    assert result["raw_json"]["merchant_name"] == "Groq Fallback Store"


def test_item_normalization_falls_back_to_groq_and_records_source(monkeypatch) -> None:
    from app.services import item_normalization as service

    monkeypatch.setenv("GOOGLE_API_KEY", "test-google-key")
    monkeypatch.setenv("GROQ_API_KEY", "test-groq-key")
    monkeypatch.setenv("ITEM_NORMALIZATION_ENABLED", "true")
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_MODEL_NAME", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    normalized_response = NormalizedReceiptItemsResponse(
        normalization_base_language="en",
        items=[
            NormalizedReceiptItem(
                raw_name="MILCH 1L",
                translatable_name="milk 1l",
                expanded_name="milk 1 liter",
                normalized_display_name="milk 1 liter",
                confidence=0.91,
            )
        ],
    )

    def _fake_invoke_target(*, target, **_kwargs):
        if target.provider == "google":
            raise RuntimeError("503 UNAVAILABLE")
        return normalized_response, {"total_tokens": 60}

    monkeypatch.setattr(llm_client, "_invoke_target", _fake_invoke_target)

    extracted = ExtractedReceiptData(
        merchant_name="Test Market",
        currency="EUR",
        amount_total=Decimal("1.99"),
        items=[
            ExtractedTransactionItem(
                description="MILCH 1L",
                qty=Decimal("1"),
                unit="pc",
                unit_price=Decimal("1.99"),
                amount=Decimal("1.99"),
                category_code="DAIRY",
            )
        ],
    )

    result = service.normalize_receipt_items(
        receipt_id=str(uuid.uuid4()),
        attempt=1,
        extracted=extracted,
    )

    assert result.succeeded is True
    assert result.source == service.NORMALIZATION_SOURCE_GROQ
    assert result.items[0].translatable_name == "milk 1l"
    assert result.token_usage == {"total_tokens": 60}


# ---------------------------------------------------------------------------
# Startup validation & K8s env rendering
# ---------------------------------------------------------------------------


def _base_prod_env() -> dict[str, str]:
    return {
        "APP_ENV": "production",
        "PUBLIC_API_BASE_URL": "https://api.example.com",
        "DATABASE_URL": "postgresql+psycopg://user:pass@postgres:5432/db",
        "S3_ACCESS_KEY": "access",
        "S3_SECRET_KEY": "secret",
        "S3_EXTERNAL_ENDPOINT": "https://storage.example.com",
        "RABBITMQ_URL": "amqp://expense_tracker:pass@rabbitmq:5672/",
        "FIREBASE_SERVICE_ACCOUNT_PATH": "/run/secrets/firebase_sa.json",
        "FIREBASE_SERVICE_ACCOUNT_JSON_B64": "firebase-json",
        "LANGSMITH_TRACING": "false",
        "UVICORN_FORWARDED_ALLOW_IPS": "10.42.0.1",
    }


def test_startup_checks_allow_google_only_with_warning_for_missing_groq_key(monkeypatch) -> None:
    for key, value in _base_prod_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    # Should not raise SystemExit when Google key is present even if Groq fallback key is unset.
    validate_production_config()


def test_startup_checks_block_when_no_llm_keys_are_configured(monkeypatch) -> None:
    for key, value in _base_prod_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("LLM_FALLBACK_MODELS", raising=False)

    with pytest.raises(SystemExit) as exc_info:
        validate_production_config()

    assert "Production startup blocked" in str(exc_info.value)


def test_startup_checks_block_unsupported_fallback_provider(monkeypatch) -> None:
    for key, value in _base_prod_env().items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GOOGLE_API_KEY", "google-key")
    monkeypatch.setenv("LLM_FALLBACK_MODELS", "unknown_provider:some-model")

    with pytest.raises(SystemExit) as exc_info:
        validate_production_config()

    assert "Production startup blocked" in str(exc_info.value)


def test_render_k8s_env_exports_llm_fallback_config_and_groq_secret(tmp_path: Path) -> None:
    renderer = _load_render_k8s_env_module()
    env_file = tmp_path / ".env.production"
    out_dir = tmp_path / "generated"

    env_file.write_text(
        "\n".join(
            [
                "APP_ENV=production",
                "PUBLIC_API_BASE_URL=https://api.example.com",
                "PUBLIC_APP_BASE_URL=https://example.com",
                "POSTGRES_USER=expense_tracker",
                "POSTGRES_PASSWORD=pg-pass",
                "POSTGRES_DB=expense_tracker",
                "POSTGRES_HOST=postgres",
                "POSTGRES_PORT=5432",
                "REDIS_HOST=redis",
                "RABBITMQ_HOST=rabbitmq",
                "RABBITMQ_USER=expense_tracker",
                "RABBITMQ_PASSWORD=rmq-pass",
                "RABBITMQ_ERLANG_COOKIE=cookie-123",
                "MINIO_ROOT_USER=minio-user",
                "MINIO_ROOT_PASSWORD=minio-pass",
                "S3_ENDPOINT=http://minio:9000",
                "S3_EXTERNAL_ENDPOINT=https://storage.example.com",
                "S3_BUCKET_RECEIPTS=receipts",
                "S3_BUCKET_BACKUPS=postgres-backups",
                "FIREBASE_SERVICE_ACCOUNT_PATH=/run/secrets/firebase_sa.json",
                "FIREBASE_SERVICE_ACCOUNT_JSON_B64=e30=",
                "GOOGLE_API_KEY=google-key-placeholder",
                "GROQ_API_KEY=groq-key-placeholder",
                "LLM_MODEL_NAME=gemini-helium",
                "LLM_FALLBACK_MODELS=google:gemma-4-31b-it,groq:qwen/qwen3.8-27b",
                "GRAFANA_ADMIN_USER=admin",
                "GRAFANA_ADMIN_PASSWORD=grafana-pass",
                "POSTGRES_BACKUP_SCHEDULE=0 3 * * *",
                "UVICORN_FORWARDED_ALLOW_IPS=10.42.0.1",
                "BACKEND_IMAGE=ghcr.io/my-org/backend:v1.0.0",
                "SITE_IMAGE=ghcr.io/my-org/site:v1.0.0",
                "POSTGRES_BACKUP_IMAGE=ghcr.io/my-org/backup:v1.0.0",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    import sys

    old_argv = sys.argv
    try:
        sys.argv = [
            "render_k8s_env.py",
            "--env-file",
            str(env_file),
            "--output-dir",
            str(out_dir),
        ]
        renderer.main()
    finally:
        sys.argv = old_argv

    config_text = (out_dir / "config.env").read_text(encoding="utf-8")
    secret_text = (out_dir / "secret.env").read_text(encoding="utf-8")

    assert "LLM_MODEL_NAME=gemini-helium" in config_text
    assert "LLM_FALLBACK_MODELS=google:gemma-4-31b-it,groq:qwen/qwen3.8-27b" in config_text
    assert "GROQ_API_BASE_URL=https://api.groq.com/openai/v1" in config_text
    assert "GROQ_API_KEY=groq-key-placeholder" in secret_text
    assert "GROQ_API_KEY" not in config_text
