"""Tests for Phase 3 security hardening: per-user AI import quota & orphan receipt cleanup."""

from __future__ import annotations

import asyncio
import datetime as dt
import io
import uuid

import pytest
from botocore.exceptions import ClientError
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
from app.api.routers.data import router
from app.auth.deps import get_current_user
from app.core.db import get_session
from app.core.rate_limiter import limiter
from app.models.receipts.receipt import Receipt
from app.models.receipts.receipt_extraction import ReceiptExtraction
from app.models.shared.enums import CategoryScope, ReceiptStatus
from app.models.taxonomy.category import Category
from app.models.taxonomy.category_hidden import UserHiddenCategory
from app.models.transactions.transaction import Transaction
from app.models.transactions.transaction_item import TransactionItem
from app.models.users.user import User
from app.schemas.data import MAX_JSON_IMPORT_ITEMS_PER_TRANSACTION, DataImportPayload
from app.services import receipt_cleanup
from app.services.data_import import ai_categorizer, import_quota, pdf_importer
from app.services.llm_client import LLMInvocationResult

_PREVIEW = "/v1/data/external-import/preview"


class _FakeAsyncRedisQuota:
    """In-memory async fake implementing the Lua eval contract of import_quota."""

    def __init__(self) -> None:
        self.counts: dict[str, int] = {}

    async def eval(
        self,
        _script: str,
        _numkeys: int,
        hour_key: str,
        day_key: str,
        hour_limit: int,
        day_limit: int,
        hour_ttl: int,
        day_ttl: int,
    ):
        h_count = self.counts.get(hour_key, 0)
        d_count = self.counts.get(day_key, 0)
        if hour_limit > 0 and h_count >= hour_limit:
            return [0, "hour", hour_ttl, h_count, d_count]
        if day_limit > 0 and d_count >= day_limit:
            return [0, "day", day_ttl, h_count, d_count]
        if hour_limit > 0:
            h_count += 1
            self.counts[hour_key] = h_count
        if day_limit > 0:
            d_count += 1
            self.counts[day_key] = d_count
        return [1, "", 0, h_count, d_count]


class _BrokenAsyncRedis:
    async def eval(self, *_args, **_kwargs):
        raise ConnectionError("redis unreachable")


def _blank_pdf() -> bytes:
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.fixture
def quota_api(monkeypatch):
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Category.__table__,
            UserHiddenCategory.__table__,
            Transaction.__table__,
        ],
    )
    monkeypatch.setattr(limiter, "enabled", False)
    import_quota.reset_local_ai_import_quota()

    with Session(engine) as session:
        user_a = User(auth_subject="quota-user-a", default_currency="EUR")
        user_b = User(auth_subject="quota-user-b", default_currency="EUR")
        food = Category(
            scope=CategoryScope.TRANSACTION,
            code="FOOD",
            name="Food",
            user_id=None,
            is_custom=False,
            is_active=True,
        )
        session.add_all([user_a, user_b, food])
        session.commit()

        active_user = [user_a]
        app = FastAPI()
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_user] = lambda: active_user[0]
        app.include_router(router)

        with TestClient(app) as client:
            yield {
                "client": client,
                "active_user": active_user,
                "user_a": user_a,
                "user_b": user_b,
            }
    import_quota.reset_local_ai_import_quota()
    engine.dispose()


# ---------------------------------------------------------------------------
# Per-user AI import quota unit & API tests
# ---------------------------------------------------------------------------


def test_ai_import_quota_redis_enforces_hourly_and_daily_per_user(monkeypatch) -> None:
    fake_redis = _FakeAsyncRedisQuota()
    monkeypatch.setenv("AI_IMPORT_PREVIEW_HOURLY_LIMIT", "2")
    monkeypatch.setenv("AI_IMPORT_PREVIEW_DAILY_LIMIT", "3")

    user_a = uuid.uuid4()
    user_b = uuid.uuid4()

    d1 = asyncio.run(import_quota.consume_ai_import_quota(user_a, redis_client=fake_redis))
    d2 = asyncio.run(import_quota.consume_ai_import_quota(user_a, redis_client=fake_redis))
    assert (d1.hourly_used, d2.hourly_used) == (1, 2)

    with pytest.raises(import_quota.AIImportQuotaExceededError) as exc_info:
        asyncio.run(import_quota.consume_ai_import_quota(user_a, redis_client=fake_redis))
    assert exc_info.value.decision.window == "hour"
    assert exc_info.value.decision.retry_after_seconds == 3600

    # User B has an independent quota bucket.
    db1 = asyncio.run(import_quota.consume_ai_import_quota(user_b, redis_client=fake_redis))
    assert db1.allowed is True
    assert db1.hourly_used == 1

    # Simulate next hour on user_a so daily limit (3) triggers.
    fake_redis.counts[f"ai_import_quota:hour:{user_a}"] = 0
    d3 = asyncio.run(import_quota.consume_ai_import_quota(user_a, redis_client=fake_redis))
    assert d3.daily_used == 3

    with pytest.raises(import_quota.AIImportQuotaExceededError) as day_exc:
        asyncio.run(import_quota.consume_ai_import_quota(user_a, redis_client=fake_redis))
    assert day_exc.value.decision.window == "day"
    assert day_exc.value.decision.retry_after_seconds == 86_400


def test_ai_import_quota_falls_back_to_local_limiter_when_redis_down(monkeypatch) -> None:
    import_quota.reset_local_ai_import_quota()
    monkeypatch.setenv("AI_IMPORT_PREVIEW_HOURLY_LIMIT", "1")
    monkeypatch.setenv("AI_IMPORT_PREVIEW_DAILY_LIMIT", "5")
    user_id = uuid.uuid4()

    first = asyncio.run(
        import_quota.consume_ai_import_quota(user_id, redis_client=_BrokenAsyncRedis())
    )
    assert first.allowed is True

    with pytest.raises(import_quota.AIImportQuotaExceededError) as exc_info:
        asyncio.run(
            import_quota.consume_ai_import_quota(user_id, redis_client=_BrokenAsyncRedis())
        )
    assert exc_info.value.decision.window == "hour"
    assert exc_info.value.decision.retry_after_seconds >= 1
    import_quota.reset_local_ai_import_quota()


def test_external_import_preview_enforces_per_user_ai_quota_only_for_ai_paths(
    quota_api,
    monkeypatch,
) -> None:
    client = quota_api["client"]
    active_user = quota_api["active_user"]
    user_b = quota_api["user_b"]

    fake_redis = _FakeAsyncRedisQuota()
    monkeypatch.setattr(import_quota, "get_redis", lambda: fake_redis)
    monkeypatch.setenv("AI_IMPORT_PREVIEW_HOURLY_LIMIT", "1")
    monkeypatch.setenv("AI_IMPORT_PREVIEW_DAILY_LIMIT", "5")

    cat_calls = 0

    def _fake_cat_llm(*, schema, **_kwargs):
        nonlocal cat_calls
        cat_calls += 1
        parsed = schema.model_validate(
            {
                "assignments": [
                    {"merchant": "Lidl", "category_code": "FOOD", "confidence": 0.95},
                ]
            }
        )
        return LLMInvocationResult(
            parsed=parsed,
            provider="google",
            model_name="gemini-helium",
            latency_ms=50,
            total_latency_ms=50,
            token_usage={"total_tokens": 20},
            attempts=1,
        )

    pdf_calls = 0

    def _fake_pdf_llm(*, schema, **_kwargs):
        nonlocal pdf_calls
        pdf_calls += 1
        parsed = schema.model_validate(
            {
                "statement_currency": "EUR",
                "transactions": [
                    {
                        "day": "2026-12-20",
                        "amount": "12.50",
                        "currency": "EUR",
                        "description": "Lidl",
                        "is_expense": True,
                    }
                ],
            }
        )
        return LLMInvocationResult(
            parsed=parsed,
            provider="google",
            model_name="gemini-helium",
            latency_ms=100,
            total_latency_ms=100,
            token_usage={"total_tokens": 40},
            attempts=1,
        )

    monkeypatch.setattr(ai_categorizer, "invoke_structured_llm", _fake_cat_llm)
    monkeypatch.setattr(pdf_importer, "invoke_structured_llm", _fake_pdf_llm)

    raw_csv = b"Date,Description,Amount,Currency\n2026-12-20,Lidl,-12.50,EUR\n"

    # 1. Non-AI CSV previews never consume AI quota (can run repeatedly).
    assert client.post(f"{_PREVIEW}?source=csv", content=raw_csv).status_code == 200
    assert client.post(f"{_PREVIEW}?source=csv", content=raw_csv).status_code == 200
    assert cat_calls == 0

    # 2. First AI-categorized CSV preview consumes user A's 1 hourly slot.
    ok_ai = client.post(f"{_PREVIEW}?source=csv&auto_categorize=true", content=raw_csv)
    assert ok_ai.status_code == 200
    assert cat_calls == 1

    # 3. Second AI request for user A is rejected with 429 before hitting LLM.
    blocked_ai = client.post(f"{_PREVIEW}?source=csv&auto_categorize=true", content=raw_csv)
    assert blocked_ai.status_code == 429
    assert blocked_ai.headers["retry-after"] == "3600"
    assert blocked_ai.json()["detail"]["code"] == "ai_import_quota_exceeded"
    assert cat_calls == 1

    # 4. User B gets a PDF + AI categorization preview in a SINGLE quota slot.
    active_user[0] = user_b
    ok_pdf = client.post(f"{_PREVIEW}?source=pdf&auto_categorize=true", content=_blank_pdf())
    assert ok_pdf.status_code == 200
    assert pdf_calls == 1
    assert cat_calls == 2

    # 5. User B's second PDF preview is blocked before touching the PDF LLM.
    blocked_pdf = client.post(f"{_PREVIEW}?source=pdf", content=_blank_pdf())
    assert blocked_pdf.status_code == 429
    assert pdf_calls == 1


# ---------------------------------------------------------------------------
# Orphaned CREATED receipt cleanup tests
# ---------------------------------------------------------------------------


def test_orphan_receipt_cleanup_removes_stale_created_objects_and_handles_edge_cases(
    monkeypatch,
) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Receipt.__table__,
            ReceiptExtraction.__table__,
            Transaction.__table__,
        ],
    )

    now = dt.datetime(2027, 1, 2, 12, 0, tzinfo=dt.UTC)
    old_time = now - dt.timedelta(hours=30)
    recent_time = now - dt.timedelta(hours=2)

    with Session(engine) as session:
        user = User(auth_subject="cleanup-user", default_currency="EUR")
        session.add(user)
        session.commit()

        stale_ok = Receipt(
            user_id=user.id,
            status=ReceiptStatus.CREATED,
            storage_bucket="receipts",
            storage_key="receipts/stale-ok.jpg",
            mime_type="image/jpeg",
            original_filename="stale-ok.jpg",
            sha256="",
            size_bytes=0,
            created_at=old_time,
            updated_at=old_time,
        )
        stale_missing_s3 = Receipt(
            user_id=user.id,
            status=ReceiptStatus.CREATED,
            storage_bucket="receipts",
            storage_key="receipts/stale-404.jpg",
            mime_type="image/jpeg",
            original_filename="stale-404.jpg",
            sha256="",
            size_bytes=0,
            created_at=old_time,
            updated_at=old_time,
        )
        stale_s3_error = Receipt(
            user_id=user.id,
            status=ReceiptStatus.CREATED,
            storage_bucket="receipts",
            storage_key="receipts/stale-503.jpg",
            mime_type="image/jpeg",
            original_filename="stale-503.jpg",
            sha256="",
            size_bytes=0,
            created_at=old_time,
            updated_at=old_time,
        )
        stale_referenced = Receipt(
            user_id=user.id,
            status=ReceiptStatus.CREATED,
            storage_bucket="receipts",
            storage_key="receipts/stale-ref.jpg",
            mime_type="image/jpeg",
            original_filename="stale-ref.jpg",
            sha256="",
            size_bytes=0,
            created_at=old_time,
            updated_at=old_time,
        )
        recent_created = Receipt(
            user_id=user.id,
            status=ReceiptStatus.CREATED,
            storage_bucket="receipts",
            storage_key="receipts/recent.jpg",
            mime_type="image/jpeg",
            original_filename="recent.jpg",
            sha256="",
            size_bytes=0,
            created_at=recent_time,
            updated_at=recent_time,
        )
        old_completed = Receipt(
            user_id=user.id,
            status=ReceiptStatus.COMPLETED,
            storage_bucket="receipts",
            storage_key="receipts/completed.jpg",
            mime_type="image/jpeg",
            original_filename="completed.jpg",
            sha256="",
            size_bytes=100,
            uploaded_at=old_time,
            created_at=old_time,
            updated_at=old_time,
        )
        session.add_all(
            [
                stale_ok,
                stale_missing_s3,
                stale_s3_error,
                stale_referenced,
                recent_created,
                old_completed,
            ]
        )
        session.flush()

        session.add(
            Transaction(
                user_id=user.id,
                receipt_id=stale_referenced.id,
                occurred_at=old_time,
                amount_total=10,
                currency="EUR",
            )
        )
        session.commit()

        deleted_keys: list[tuple[str, str | None]] = []

        def _fake_delete_object(key: str, bucket: str | None = None) -> None:
            if key == "receipts/stale-404.jpg":
                raise ClientError(
                    {"Error": {"Code": "NoSuchKey", "Message": "Not Found"}},
                    "DeleteObject",
                )
            if key == "receipts/stale-503.jpg":
                raise RuntimeError("MinIO temporary outage")
            deleted_keys.append((key, bucket))

        monkeypatch.setattr(receipt_cleanup, "delete_object", _fake_delete_object)

        stats = receipt_cleanup.cleanup_orphaned_created_receipts(
            session,
            older_than_hours=24,
            batch_limit=50,
            now=now,
        )

        assert stats.scanned == 4
        assert stats.deleted == 2  # stale_ok + stale_missing_s3
        assert stats.skipped_referenced == 1  # stale_referenced
        assert stats.storage_errors == 1  # stale_s3_error kept for retry
        assert deleted_keys == [("receipts/stale-ok.jpg", "receipts")]

        remaining_keys = {r.storage_key for r in session.exec(select(Receipt)).all()}
        assert remaining_keys == {
            "receipts/stale-503.jpg",
            "receipts/stale-ref.jpg",
            "receipts/recent.jpg",
            "receipts/completed.jpg",
        }
    engine.dispose()


# ---------------------------------------------------------------------------
# Cross-tenant JSON import IDOR & export cache-control tests
# ---------------------------------------------------------------------------


def test_json_import_blocks_cross_tenant_category_and_parent_idor(monkeypatch) -> None:
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    SQLModel.metadata.create_all(
        engine,
        tables=[
            User.__table__,
            Category.__table__,
            Transaction.__table__,
            TransactionItem.__table__,
        ],
    )
    monkeypatch.setattr(limiter, "enabled", False)

    with Session(engine) as session:
        victim = User(auth_subject="idor-victim", default_currency="EUR")
        attacker = User(auth_subject="idor-attacker", default_currency="EUR")
        global_food = Category(
            scope=CategoryScope.TRANSACTION,
            code="FOOD",
            name="Food",
            user_id=None,
            is_custom=False,
            is_active=True,
        )
        global_other_item = Category(
            scope=CategoryScope.ITEM,
            code="OTHER",
            name="Other",
            user_id=None,
            is_custom=False,
            is_active=True,
        )
        session.add_all([victim, attacker, global_food, global_other_item])
        session.flush()

        victim_private_tx_cat = Category(
            scope=CategoryScope.TRANSACTION,
            code="VICTIM_SECRET_TX",
            name="Victim Secret Therapy",
            user_id=victim.id,
            is_custom=True,
            is_active=True,
        )
        victim_private_item_cat = Category(
            scope=CategoryScope.ITEM,
            code="VICTIM_SECRET_ITEM",
            name="Victim Private Meds",
            user_id=victim.id,
            is_custom=True,
            is_active=True,
        )
        session.add_all([victim_private_tx_cat, victim_private_item_cat])
        session.commit()

        app = FastAPI()
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_user] = lambda: attacker
        app.include_router(router)

        attacker_child_cat_id = uuid.uuid4()
        tx_idor_id = uuid.uuid4()
        tx_valid_global_id = uuid.uuid4()
        item_idor_id = uuid.uuid4()

        payload = {
            "version": 1,
            "exported_at": "2026-12-30T12:00:00Z",
            "categories": [
                {
                    "id": str(attacker_child_cat_id),
                    # Attempt to parent attacker's category under victim's private category!
                    "parent_id": str(victim_private_tx_cat.id),
                    "name": "Attacker Child",
                    "code": "ATTACKER_CHILD",
                    "is_active": True,
                    "scope": "TRANSACTION",
                }
            ],
            "transactions": [
                {
                    "id": str(tx_idor_id),
                    "merchant_name": "Probe",
                    "occurred_at": "2026-12-28T12:00:00Z",
                    "amount_total": 10.0,
                    "currency": "EUR",
                    # Attempt to link transaction directly to victim's private category!
                    "category_id": str(victim_private_tx_cat.id),
                    "items": [
                        {
                            "id": str(item_idor_id),
                            "line_no": 1,
                            "description": "Probe item",
                            "amount": 10.0,
                            # Attempt to link item directly to victim's private item category!
                            "category_id": str(victim_private_item_cat.id),
                        }
                    ],
                },
                {
                    "id": str(tx_valid_global_id),
                    "merchant_name": "Legit Store",
                    "occurred_at": "2026-12-29T12:00:00Z",
                    "amount_total": 15.0,
                    "currency": "EUR",
                    # Global built-in category must still link normally!
                    "category_id": str(global_food.id),
                    "items": [],
                },
            ],
        }

        with TestClient(app) as client:
            resp = client.post("/v1/data/import", json=payload)
            assert resp.status_code == 201

            # Verify export sets Cache-Control: no-store
            monkeypatch.setattr(
                "app.api.routers.data.user_has_feature",
                lambda *_args, **_kwargs: True,
            )
            export_resp = client.get("/v1/data/export")
            assert export_resp.status_code == 200
            assert export_resp.headers["cache-control"] == "no-store"

        attacker_cat = session.get(Category, attacker_child_cat_id)
        assert attacker_cat is not None
        assert attacker_cat.parent_id is None  # Victim parent link rejected

        idor_tx = session.get(Transaction, tx_idor_id)
        assert idor_tx is not None
        assert idor_tx.category_id is None  # Victim tx category link rejected

        idor_item = session.get(TransactionItem, item_idor_id)
        assert idor_item is not None
        assert idor_item.category_id == global_other_item.id  # Fell back safely, NOT victim cat

        valid_tx = session.get(Transaction, tx_valid_global_id)
        assert valid_tx is not None
        assert valid_tx.category_id == global_food.id  # Built-in global category preserved
    engine.dispose()


def test_json_import_payload_enforces_item_collection_bounds() -> None:
    oversized_items = [
        {
            "id": str(uuid.uuid4()),
            "line_no": i,
            "description": f"Item {i}",
            "amount": 1.0,
        }
        for i in range(1, MAX_JSON_IMPORT_ITEMS_PER_TRANSACTION + 2)
    ]
    with pytest.raises(ValueError):
        DataImportPayload.model_validate(
            {
                "version": 1,
                "transactions": [
                    {
                        "id": str(uuid.uuid4()),
                        "occurred_at": "2026-12-30T12:00:00Z",
                        "amount_total": 100.0,
                        "currency": "EUR",
                        "items": oversized_items,
                    }
                ],
            }
        )
