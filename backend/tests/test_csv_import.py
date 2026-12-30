"""Comprehensive backend tests for CSV / bank statement import and AI categorization."""

from __future__ import annotations

from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.models  # noqa: F401
from app.api.routers.data import router
from app.auth.deps import get_current_user
from app.core.db import get_session
from app.core.rate_limiter import limiter
from app.models.shared.enums import CategoryScope, TransactionSource
from app.models.taxonomy.category import Category
from app.models.taxonomy.category_hidden import UserHiddenCategory
from app.models.transactions.transaction import Transaction
from app.models.users.user import User
from app.services.data_import import ai_categorizer
from app.services.data_import.csv_importer import read_csv_expenses
from app.services.llm_client import LLMInvocationResult

_PREVIEW_CSV = "/v1/data/external-import/preview?source=csv"
_IMPORT = "/v1/data/external-import"


@pytest.fixture
def csv_api(monkeypatch):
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

    with Session(engine) as session:
        user_a = User(auth_subject="csv-user-a", default_currency="EUR")
        user_b = User(auth_subject="csv-user-b", default_currency="EUR")
        food = Category(
            scope=CategoryScope.TRANSACTION,
            code="FOOD",
            name="Food",
            user_id=None,
            is_custom=False,
            is_active=True,
        )
        transport = Category(
            scope=CategoryScope.TRANSACTION,
            code="TRANSPORT",
            name="Transport",
            user_id=None,
            is_custom=False,
            is_active=True,
        )
        session.add_all([user_a, user_b, food, transport])
        session.commit()

        active_user = [user_a]
        app = FastAPI()
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_user] = lambda: active_user[0]
        app.include_router(router)

        with TestClient(app) as client:
            yield {
                "client": client,
                "session": session,
                "active_user": active_user,
                "user_a": user_a,
                "user_b": user_b,
                "food": food,
                "transport": transport,
            }
    engine.dispose()


def test_revolut_csv_preset_filters_pending_reverted_and_topups() -> None:
    raw = (
        b"Type,Product,Started Date,Completed Date,Description,Amount,Fee,Currency,State,Balance\n"
        b"CARD_PAYMENT,Current,2026-06-18 10:15:00,2026-06-18 10:16:00,Lidl Berlin,-24.50,0.00,EUR,COMPLETED,500.00\n"
        b"CARD_PAYMENT,Current,2026-06-17 08:30:00,,Uber Trip,-11.20,0.00,EUR,PENDING,524.50\n"
        b"TOPUP,Current,2026-06-16 09:00:00,2026-06-16 09:00:00,Apple Pay Top-Up,200.00,0.00,EUR,COMPLETED,535.70\n"
        b"CARD_PAYMENT,Current,2026-06-15 19:00:00,2026-06-15 19:01:00,Cinema,-15.00,0.00,EUR,REVERTED,335.70\n"
        b"CARD_PAYMENT,Current,2026-06-14 14:20:00,2026-06-14 14:21:00,Starbucks,-5.40,0.00,USD,COMPLETED,350.70\n"
    )

    result = read_csv_expenses(raw, default_currency="EUR")

    assert result.detected_format == "revolut"
    assert result.skipped == 3  # pending, topup, reverted
    assert len(result.expenses) == 2
    assert result.expenses[0].description == "Lidl Berlin"
    assert result.expenses[0].amount == Decimal("24.50")
    assert result.expenses[0].currency == "EUR"
    assert result.expenses[1].description == "Starbucks"
    assert result.expenses[1].currency == "USD"


def test_n26_semicolon_csv_with_european_decimals_and_header_currency() -> None:
    raw = (
        "\ufeffBooking Date;Partner Name;Transaction Type;Amount (EUR)\n"
        "18.06.2026;REWE Markt;Outgoing;-1.234,56\n"
        "17.06.2026;Employer GmbH;Income;3.500,00\n"
        "16.06.2026;DB Bahn;Payment;-19,90\n"
    ).encode("utf-8")

    result = read_csv_expenses(raw, default_currency="USD")

    assert result.detected_format == "n26"
    assert result.skipped == 1
    assert len(result.expenses) == 2
    assert result.expenses[0].day.isoformat() == "2026-06-18"
    assert result.expenses[0].amount == Decimal("1234.56")
    assert result.expenses[0].currency == "EUR"
    assert result.expenses[1].amount == Decimal("19.90")


def test_generic_csv_supports_preamble_debit_credit_us_dates_and_symbols() -> None:
    raw = (
        b"My Bank Statement Export\n"
        b"Generated 2026-06-20\n"
        b"Date,Merchant,Debit,Credit,Category\n"
        b"06/25/2026,Whole Foods,$42.15,,Groceries\n"
        b"06/24/2026,Payroll,,$2500.00,Salary\n"
        b"06/23/2026,Metro Card,($9.50),,Transport\n"
    )

    result = read_csv_expenses(raw, default_currency="EUR")

    assert result.detected_format == "generic_csv"
    assert result.skipped == 1
    assert len(result.expenses) == 2
    assert result.expenses[0].day.isoformat() == "2026-06-25"
    assert result.expenses[0].currency == "USD"
    assert result.expenses[0].amount == Decimal("42.15")
    assert result.expenses[1].amount == Decimal("9.50")
    assert {c.name for c in result.categories} == {"Groceries", "Transport"}


def test_multilingual_headers_positive_only_expenses_and_same_day_duplicates(csv_api) -> None:
    client = csv_api["client"]
    session = csv_api["session"]
    food = csv_api["food"]

    csv_month_1 = (
        b"Datum;Opis;Iznos;Valuta;Kategorija\n"
        b"18.06.2026;Cafe Central;3,50;EUR;Groceries\n"
        b"18.06.2026;Cafe Central;3,50;EUR;Groceries\n"
    )

    preview = client.post(_PREVIEW_CSV, content=csv_month_1)
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "no-store"
    body = preview.json()
    assert body["detected_format"] == "generic_csv"
    assert body["already_imported"] == 0
    assert body["uncategorized_count"] == 0
    assert len(body["plan"]["expenses"]) == 2
    # Two identical coffees on the same day must receive distinct UIDs.
    assert body["plan"]["expenses"][0]["uid"] != body["plan"]["expenses"][1]["uid"]

    saved = client.post(_IMPORT, json=body["plan"])
    assert saved.status_code == 201
    assert saved.json() == {"imported": 2, "already_imported": 0}

    txs = session.exec(select(Transaction)).all()
    assert len(txs) == 2
    assert all(tx.source == TransactionSource.IMPORTED for tx in txs)
    # "Groceries" matched built-in FOOD via existing category resolver.
    assert all(tx.category_id == food.id for tx in txs)

    # Overlapping export adds 1 new row and skips the 2 previously imported rows.
    csv_month_2 = (
        b"Datum;Opis;Iznos;Valuta;Kategorija\n"
        b"18.06.2026;Cafe Central;3,50;EUR;Groceries\n"
        b"18.06.2026;Cafe Central;3,50;EUR;Groceries\n"
        b"19.06.2026;Bakery;4,20;EUR;Groceries\n"
    )
    preview_2 = client.post(_PREVIEW_CSV, content=csv_month_2).json()
    assert preview_2["already_imported"] == 2
    assert Decimal(preview_2["totals"]["EUR"]) == Decimal("4.20")

    saved_2 = client.post(_IMPORT, json=preview_2["plan"]).json()
    assert saved_2 == {"imported": 1, "already_imported": 2}


def test_csv_preview_optional_ai_categorization_deduplicates_and_maps_to_builtins(
    csv_api,
    monkeypatch,
) -> None:
    client = csv_api["client"]
    session = csv_api["session"]
    food = csv_api["food"]
    transport = csv_api["transport"]

    captured_prompts: list[str] = []

    def _fake_invoke_structured_llm(*, prompt, schema, **_kwargs):
        captured_prompts.append(prompt)
        parsed = schema.model_validate(
            {
                "assignments": [
                    {"merchant": "LIDL BERLIN 42", "category_code": "FOOD", "confidence": 0.96},
                    {"merchant": "UBER *TRIP", "category_code": "TRANSPORT", "confidence": 0.91},
                    {
                        "merchant": "MYSTERY SHOP",
                        "category_code": "FOOD",
                        "confidence": 0.30,  # Below confidence threshold -> ignored
                    },
                    {
                        "merchant": "HALLUCINATED",
                        "category_code": "NON_EXISTENT_CODE",
                        "confidence": 0.99,  # Invalid code -> ignored
                    },
                ]
            }
        )
        return LLMInvocationResult(
            parsed=parsed,
            provider="google",
            model_name="gemini-helium",
            latency_ms=120,
            total_latency_ms=120,
            token_usage={"total_tokens": 80},
            attempts=1,
        )

    monkeypatch.setattr(ai_categorizer, "invoke_structured_llm", _fake_invoke_structured_llm)

    raw_csv = (
        b"Date,Description,Amount,Currency\n"
        b"2026-06-18,LIDL BERLIN 42,-24.50,EUR\n"
        b"2026-06-17,LIDL BERLIN 42,-18.00,EUR\n"
        b"2026-06-16,UBER *TRIP,-11.20,EUR\n"
        b"2026-06-15,MYSTERY SHOP,-7.00,EUR\n"
    )

    # Without auto_categorize=true, LLM must NOT be called.
    plain_preview = client.post(_PREVIEW_CSV, content=raw_csv)
    assert plain_preview.status_code == 200
    assert captured_prompts == []
    assert plain_preview.json()["ai_categorized_count"] == 0
    assert plain_preview.json()["uncategorized_count"] == 4

    # With auto_categorize=true, LLM runs once on deduplicated merchants.
    ai_preview = client.post(f"{_PREVIEW_CSV}&auto_categorize=true", content=raw_csv)
    assert ai_preview.status_code == 200
    assert len(captured_prompts) == 1
    # Privacy check: amounts & dates must never be sent to the LLM prompt.
    assert "24.50" not in captured_prompts[0]
    assert "2026-06-18" not in captured_prompts[0]

    body = ai_preview.json()
    assert body["ai_categorized_count"] == 3  # 2x Lidl + 1x Uber
    assert body["uncategorized_count"] == 1  # Mystery Shop below threshold

    saved = client.post(_IMPORT, json=body["plan"])
    assert saved.status_code == 201
    assert saved.json() == {"imported": 4, "already_imported": 0}

    txs = session.exec(select(Transaction)).all()
    by_desc = {}
    for tx in txs:
        by_desc.setdefault(tx.merchant_name, []).append(tx.category_id)
    assert by_desc["LIDL BERLIN 42"] == [food.id, food.id]
    assert by_desc["UBER *TRIP"] == [transport.id]
    assert by_desc["MYSTERY SHOP"] == [None]
    # Zero duplicate custom categories were created!
    assert session.exec(select(Category).where(Category.user_id.is_not(None))).all() == []


def test_csv_ai_categorization_fails_open_when_llm_errors(csv_api, monkeypatch) -> None:
    client = csv_api["client"]

    def _boom(**_kwargs):
        raise RuntimeError("all LLM providers unavailable")

    monkeypatch.setattr(ai_categorizer, "invoke_structured_llm", _boom)

    raw_csv = b"Date,Description,Amount,Currency\n2026-06-18,Coffee,-4.50,EUR\n"
    resp = client.post(f"{_PREVIEW_CSV}&auto_categorize=true", content=raw_csv)
    assert resp.status_code == 200
    body = resp.json()
    assert body["ai_categorized_count"] == 0
    assert body["uncategorized_count"] == 1
    assert len(body["plan"]["expenses"]) == 1


def test_invalid_or_binary_csv_is_rejected_with_422(csv_api) -> None:
    client = csv_api["client"]
    assert client.post(_PREVIEW_CSV, content=b"\x00\x01\x02binary").status_code == 422
    assert client.post(_PREVIEW_CSV, content=b"foo,bar\n1,2\n").status_code == 422
    assert client.post(_PREVIEW_CSV, content=b"Date,Amount\n").status_code == 422
