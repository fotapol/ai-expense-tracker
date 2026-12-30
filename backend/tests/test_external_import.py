"""External backup import coverage using a synthetic Money Manager archive."""

import io
import sqlite3
import zipfile
from contextlib import closing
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

_PREVIEW = "/v1/data/external-import/preview?source=money_manager"
_IMPORT = "/v1/data/external-import"


@pytest.fixture
def backup():
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE "transaction" (
                uid TEXT PRIMARY KEY, type TEXT, date TEXT, comment TEXT,
                amountInRealCurrency INTEGER, realCurrencyCode TEXT,
                amountInAccountCurrency INTEGER, accountCurrencyCode TEXT, isRemoved INTEGER
            );
            CREATE TABLE category (uid TEXT PRIMARY KEY, title TEXT);
            CREATE TABLE sync_link (
                entityUid TEXT, otherUid TEXT, entityType TEXT, otherType TEXT, isRemoved INTEGER
            );
            CREATE TABLE transfer (isRemoved INTEGER);
            INSERT INTO category VALUES ('category-1', 'Groceries');
            INSERT INTO sync_link VALUES ('one', 'category-1', 'Transaction', 'Category', 0);
            INSERT INTO transfer VALUES (0), (1);
        """)
        db.executemany(
            'INSERT INTO "transaction" VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [
                ("one", "Expense", "2026-06-18", "Market", None, None, 12345, "RSD", 0),
                ("two", "Expense", "2026-06-17", "Rail", 2500, "EUR", 292800, "RSD", 0),
                ("three", "Income", "2026-06-17", None, None, None, 600, "EUR", 0),
                ("removed", "Expense", "2026-06-16", None, None, None, 900, "EUR", 1),
                ("broken", "Expense", "invalid", None, None, None, 900, "EUR", 0),
            ],
        )
        db.commit()
        buffer = io.BytesIO()
        buffer.write(bytes([8]) * 8)
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("MyFinance.db", db.serialize())
        return buffer.getvalue()


@pytest.fixture
def api(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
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
        first = User(auth_subject="test-external-owner")
        second = User(auth_subject="test-external-other")
        session.add_all([first, second])
        session.commit()
        owner = [first]

        app = FastAPI()
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_user] = lambda: owner[0]
        app.include_router(router)
        with TestClient(app) as client:
            yield client, session, owner, second
    engine.dispose()


def test_backup_preview_is_read_only_and_repeat_import_preserves_edits(api, backup):
    client, session, owner, second = api
    preview = client.post(_PREVIEW, content=backup)
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "no-store"
    result = preview.json()
    plan = result["plan"]
    assert result["skipped"] == 3  # income, transfer, unparseable date
    assert result["already_imported"] == 0
    assert {code: Decimal(value) for code, value in result["totals"].items()} == {
        "EUR": Decimal("25.00"),
        "RSD": Decimal("123.45"),
    }
    assert [expense["day"] for expense in result["samples"]] == ["2026-06-18", "2026-06-17"]
    assert not session.exec(select(Transaction)).all()
    assert not session.exec(select(Category)).all()

    confirmed = client.post(_IMPORT, json=plan)
    assert confirmed.status_code == 201
    assert confirmed.json() == {"imported": 2, "already_imported": 0}
    imported = session.exec(select(Transaction).where(Transaction.merchant_name == "Market")).one()
    assert imported.owner_user_id == owner[0].id
    assert imported.source == TransactionSource.IMPORTED
    assert imported.status == "CONFIRMED"
    assert imported.amount_total == Decimal("123.45")
    assert imported.occurred_at.date().isoformat() == "2026-06-18"
    category = session.get(Category, imported.category_id)
    assert category.name == "Groceries"
    assert category.user_id == owner[0].id
    imported.merchant_name = "Edited after import"
    session.add(imported)
    session.commit()

    preview_again = client.post(_PREVIEW, content=backup).json()
    assert preview_again["already_imported"] == 2
    assert preview_again["totals"] == {}
    assert client.post(_IMPORT, json=plan).json() == {"imported": 0, "already_imported": 2}
    assert session.get(Transaction, imported.id).merchant_name == "Edited after import"

    owner[0] = second
    assert client.post(_PREVIEW, content=backup).json()["already_imported"] == 0
    assert client.post(_IMPORT, json=plan).json() == {"imported": 2, "already_imported": 0}
    assert len(session.exec(select(Transaction)).all()) == 4


def test_invalid_or_oversize_backups_are_rejected_without_writes(api, monkeypatch):
    client, session, _, _ = api
    assert client.post(_PREVIEW, content=b"broken").status_code == 422
    monkeypatch.setattr("app.api.routers.data.MAX_IMPORT_FILE_BYTES", 8)
    assert client.post(_PREVIEW, content=b"123456789").status_code == 413
    assert not session.exec(select(Transaction)).all()


def test_external_import_reuses_builtin_and_existing_custom_categories(api):
    client, session, owner, _ = api
    user_id = owner[0].id

    builtin_food = Category(
        scope=CategoryScope.TRANSACTION,
        code="FOOD",
        name="Food",
        user_id=None,
        is_custom=False,
        is_active=True,
    )
    builtin_personal = Category(
        scope=CategoryScope.TRANSACTION,
        code="PERSONAL_CARE",
        name="Personal Care",
        user_id=None,
        is_custom=False,
        is_active=True,
    )
    builtin_hidden_transport = Category(
        scope=CategoryScope.TRANSACTION,
        code="TRANSPORT",
        name="Transport",
        user_id=None,
        is_custom=False,
        is_active=True,
    )
    existing_custom = Category(
        scope=CategoryScope.TRANSACTION,
        code="CUSTOM_GYM",
        name="Gym",
        user_id=user_id,
        is_custom=True,
        is_active=True,
    )
    session.add_all([builtin_food, builtin_personal, builtin_hidden_transport, existing_custom])
    session.flush()
    session.add(UserHiddenCategory(user_id=user_id, category_id=builtin_hidden_transport.id))
    session.commit()

    plan = {
        "source": "money_manager",
        "categories": [
            {"uid": "cat-food-exact", "name": "Food"},
            {"uid": "cat-groceries-alias", "name": "Groceries"},
            {"uid": "cat-personal", "name": "Personal-Care"},
            {"uid": "cat-gym", "name": "  gym "},
            {"uid": "cat-transport-hidden", "name": "Transport"},
            {"uid": "cat-unique", "name": "Board Games"},
        ],
        "expenses": [
            {
                "uid": "e1",
                "day": "2026-06-18",
                "amount": "10.00",
                "currency": "EUR",
                "description": "Cafe",
                "category_uid": "cat-food-exact",
            },
            {
                "uid": "e2",
                "day": "2026-06-18",
                "amount": "25.00",
                "currency": "EUR",
                "description": "Supermarket",
                "category_uid": "cat-groceries-alias",
            },
            {
                "uid": "e3",
                "day": "2026-06-18",
                "amount": "15.00",
                "currency": "EUR",
                "description": "Shampoo",
                "category_uid": "cat-personal",
            },
            {
                "uid": "e4",
                "day": "2026-06-18",
                "amount": "40.00",
                "currency": "EUR",
                "description": "Monthly Pass",
                "category_uid": "cat-gym",
            },
            {
                "uid": "e5",
                "day": "2026-06-18",
                "amount": "5.00",
                "currency": "EUR",
                "description": "Bus",
                "category_uid": "cat-transport-hidden",
            },
            {
                "uid": "e6",
                "day": "2026-06-18",
                "amount": "35.00",
                "currency": "EUR",
                "description": "Catan",
                "category_uid": "cat-unique",
            },
        ],
    }

    res = client.post(_IMPORT, json=plan)
    assert res.status_code == 201
    assert res.json() == {"imported": 6, "already_imported": 0}

    tx_by_desc = {tx.merchant_name: tx for tx in session.exec(select(Transaction)).all()}
    assert tx_by_desc["Cafe"].category_id == builtin_food.id
    assert tx_by_desc["Supermarket"].category_id == builtin_food.id
    assert tx_by_desc["Shampoo"].category_id == builtin_personal.id
    assert tx_by_desc["Monthly Pass"].category_id == existing_custom.id
    # Hidden built-in Transport must not be reused; creates custom category instead.
    assert tx_by_desc["Bus"].category_id != builtin_hidden_transport.id
    assert tx_by_desc["Bus"].category_id is not None
    # Truly new category gets created once.
    board_games_cat = session.get(Category, tx_by_desc["Catan"].category_id)
    assert board_games_cat is not None
    assert board_games_cat.is_custom is True
    assert board_games_cat.name == "Board Games"

    # Only the original custom category + 2 genuinely unmatched ones (Transport + Board Games) exist.
    user_custom_names = sorted(
        c.name for c in session.exec(select(Category).where(Category.user_id == user_id)).all()
    )
    assert user_custom_names == ["Board Games", "Gym", "Transport"]
