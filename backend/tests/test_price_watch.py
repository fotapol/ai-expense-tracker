"""Comprehensive unit and API tests for Item Price History & Discount Savings Tracker."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

import app.models  # noqa: F401
from app.api.routers.price_watch import router as price_watch_router
from app.auth.deps import get_current_user
from app.core.db import get_session
from app.core.rate_limiter import limiter
from app.models.fx.exchange_rate import ExchangeRate
from app.models.labels.label import Label
from app.models.labels.transaction_label import TransactionLabel
from app.models.shared.enums import CategoryScope, TransactionSource
from app.models.taxonomy.category import Category
from app.models.taxonomy.category_hidden import UserHiddenCategory
from app.models.transactions.transaction import Transaction
from app.models.transactions.transaction_item import TransactionItem
from app.models.users.user import User
from app.services.price_watch import build_price_watch_item_key, compute_item_pricing


@compiles(JSONB, "sqlite")
def _compile_jsonb_sqlite(_type, _compiler, **_kwargs) -> str:
    return "JSON"


@pytest.fixture
def price_watch_api(monkeypatch):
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
            Label.__table__,
            Transaction.__table__,
            TransactionLabel.__table__,
            TransactionItem.__table__,
            ExchangeRate.__table__,
        ],
    )
    monkeypatch.setattr(limiter, "enabled", False)

    with Session(engine) as session:
        user_a = User(auth_subject="price-watch-user-a", default_currency="EUR")
        user_b = User(auth_subject="price-watch-user-b", default_currency="EUR")
        session.add_all([user_a, user_b])

        food_parent = Category(
            scope=CategoryScope.ITEM,
            code="FOOD",
            name="Food",
            is_custom=False,
            is_active=True,
        )
        session.add(food_parent)
        session.flush()

        dairy_cat = Category(
            scope=CategoryScope.ITEM,
            code="DAIRY_PRODUCTS",
            name="Dairy Products",
            parent_id=food_parent.id,
            is_custom=False,
            is_active=True,
        )
        coffee_cat = Category(
            scope=CategoryScope.ITEM,
            code="COFFEE_AND_TEA",
            name="Coffee and Tea",
            parent_id=food_parent.id,
            is_custom=False,
            is_active=True,
        )
        session.add_all([dairy_cat, coffee_cat])

        # Historical USD -> EUR FX rate for multi-currency conversion test.
        session.add(
            ExchangeRate(
                provider="frankfurter",
                base_currency="USD",
                quote_currency="EUR",
                rate_date=dt.date(2026, 5, 1),
                rate=Decimal("0.900000"),
                fetched_at=dt.datetime(2026, 5, 1, 0, 0, tzinfo=dt.UTC),
                is_fallback=False,
            )
        )
        session.commit()

        active_user = [user_a]
        app = FastAPI()
        app.dependency_overrides[get_session] = lambda: session
        app.dependency_overrides[get_current_user] = lambda: active_user[0]
        app.include_router(price_watch_router)

        with TestClient(app) as client:
            yield {
                "client": client,
                "session": session,
                "active_user": active_user,
                "user_a": user_a,
                "user_b": user_b,
                "food_parent": food_parent,
                "dairy_cat": dairy_cat,
                "coffee_cat": coffee_cat,
            }
    engine.dispose()


def _add_tx_with_items(
    session: Session,
    *,
    user: User,
    merchant: str,
    occurred_at: dt.datetime,
    currency: str = "EUR",
    items: list[dict],
) -> Transaction:
    total = sum((Decimal(str(item["amount"])) for item in items), Decimal("0.00"))
    tx = Transaction(
        user_id=user.id,
        created_by_user_id=user.id,
        owner_user_id=user.id,
        merchant_name=merchant,
        occurred_at=occurred_at,
        currency=currency,
        amount_total=total,
        source=TransactionSource.RECEIPT,
        status="CONFIRMED",
    )
    session.add(tx)
    session.flush()

    for line_no, item in enumerate(items, start=1):
        session.add(
            TransactionItem(
                transaction_id=tx.id,
                line_no=line_no,
                description=item["description"],
                normalized_display_name=item.get("normalized_display_name"),
                expanded_name=item.get("expanded_name"),
                translatable_name=item.get("translatable_name"),
                brand_name=item.get("brand_name"),
                qty=Decimal(str(item["qty"])) if item.get("qty") is not None else None,
                unit=item.get("unit"),
                unit_price=(
                    Decimal(str(item["unit_price"])) if item.get("unit_price") is not None else None
                ),
                amount=Decimal(str(item["amount"])),
                amount_before_discount=(
                    Decimal(str(item["amount_before_discount"]))
                    if item.get("amount_before_discount") is not None
                    else None
                ),
                discount_amount=(
                    Decimal(str(item["discount_amount"]))
                    if item.get("discount_amount") is not None
                    else None
                ),
                is_adjustment=bool(item.get("is_adjustment", False)),
                category_id=item["category_id"],
            )
        )
    session.commit()
    return tx


# ---------------------------------------------------------------------------
# Unit tests: canonical key & pricing calculations
# ---------------------------------------------------------------------------


def test_build_price_watch_item_key_groups_normalized_names_and_brands() -> None:
    key_a = build_price_watch_item_key(
        normalized_display_name="Whole Milk 1L",
        expanded_name="Whole Milk 1L",
        translatable_name="whole milk",
        brand_name=None,
        description="WHL MLK 1L",
    )
    key_b = build_price_watch_item_key(
        normalized_display_name="  whole   milk  1l ",
        expanded_name=None,
        translatable_name=None,
        brand_name=None,
        description="MILK",
    )
    assert key_a == key_b == "whole-milk-1l"

    branded = build_price_watch_item_key(
        normalized_display_name="Oat Milk 1L",
        expanded_name=None,
        translatable_name="oat milk",
        brand_name="Oatly",
        description="OATLY 1L",
    )
    already_branded = build_price_watch_item_key(
        normalized_display_name="Oatly Oat Milk 1L",
        expanded_name=None,
        translatable_name="oat milk",
        brand_name="Oatly",
        description="OATLY 1L",
    )
    assert branded == already_branded == "oatly-oat-milk-1l"

    cyrillic = build_price_watch_item_key(
        normalized_display_name=None,
        expanded_name=None,
        translatable_name=None,
        brand_name=None,
        description="Молоко 1л",
    )
    assert cyrillic == "молоко-1л"

    punctuation_only = build_price_watch_item_key(
        normalized_display_name=None,
        expanded_name=None,
        translatable_name=None,
        brand_name=None,
        description="***",
    )
    assert punctuation_only.startswith("item-")


def test_compute_item_pricing_handles_quantities_and_discounts() -> None:
    # 2 units paid 3.00 total with 1.00 discount -> paid 1.50/unit, regular 2.00/unit.
    paid, regular, saving = compute_item_pricing(
        amount=Decimal("3.00"),
        qty=Decimal("2"),
        unit_price=Decimal("2.00"),
        amount_before_discount=Decimal("4.00"),
        discount_amount=Decimal("1.00"),
    )
    assert paid == Decimal("1.50")
    assert regular == Decimal("2.00")
    assert saving == Decimal("1.00")

    # Inferred saving from amount_before_discount when discount_amount is omitted.
    paid2, regular2, saving2 = compute_item_pricing(
        amount=Decimal("8.00"),
        qty=None,
        unit_price=None,
        amount_before_discount=Decimal("10.00"),
        discount_amount=None,
    )
    assert paid2 == Decimal("8.00")
    assert regular2 == Decimal("10.00")
    assert saving2 == Decimal("2.00")

    # Zero qty never causes ZeroDivisionError.
    paid3, regular3, saving3 = compute_item_pricing(
        amount=Decimal("4.50"),
        qty=Decimal("0"),
        unit_price=Decimal("4.50"),
        amount_before_discount=None,
        discount_amount=None,
    )
    assert paid3 == Decimal("4.50")
    assert regular3 is None
    assert saving3 == Decimal("0.00")


# ---------------------------------------------------------------------------
# API tests: overview, detail, FX conversion, filtering, and user isolation
# ---------------------------------------------------------------------------


def test_price_watch_empty_overview(price_watch_api) -> None:
    client = price_watch_api["client"]
    resp = client.get("/v1/price-watch/overview")
    assert resp.status_code == 200
    body = resp.json()
    assert body["currency"] == "EUR"
    assert body["total_items"] == 0
    assert body["items"] == []
    assert Decimal(body["summary"]["total_savings"]) == Decimal("0.00")
    assert body["summary"]["tracked_items_count"] == 0
    assert body["summary"]["effective_savings_rate_pct"] is None


def test_price_watch_overview_and_detail_compute_inflation_savings_and_cheapest_merchant(
    price_watch_api,
) -> None:
    client = price_watch_api["client"]
    session = price_watch_api["session"]
    user_a = price_watch_api["user_a"]
    dairy = price_watch_api["dairy_cat"]
    coffee = price_watch_api["coffee_cat"]

    # Milk bought 3 times across 2 merchants (price increases from 1.00 -> 1.15 -> 1.30; Lidl cheapest).
    _add_tx_with_items(
        session,
        user=user_a,
        merchant="Lidl",
        occurred_at=dt.datetime(2026, 3, 1, 10, 0, tzinfo=dt.UTC),
        items=[
            {
                "description": "MILCH 1L",
                "normalized_display_name": "Whole Milk 1L",
                "qty": 2,
                "unit": "l",
                "unit_price": "1.20",
                "amount": "2.00",
                "amount_before_discount": "2.40",
                "discount_amount": "0.40",
                "category_id": dairy.id,
            },
            {
                # Adjustment line must be excluded from Price Watch.
                "description": "DEPOSIT ADJUSTMENT",
                "amount": "0.25",
                "is_adjustment": True,
                "category_id": dairy.id,
            },
        ],
    )
    _add_tx_with_items(
        session,
        user=user_a,
        merchant="REWE",
        occurred_at=dt.datetime(2026, 4, 1, 12, 0, tzinfo=dt.UTC),
        items=[
            {
                "description": "VOLLMILCH 1L",
                "normalized_display_name": "Whole Milk 1L",
                "qty": 1,
                "unit": "l",
                "unit_price": "1.15",
                "amount": "1.15",
                "category_id": dairy.id,
            },
            {
                "description": "ESPRESSO BEANS 500G",
                "normalized_display_name": "Espresso Beans 500g",
                "brand_name": "Lavazza",
                "qty": 1,
                "unit": "pc",
                "unit_price": "10.00",
                "amount": "10.00",
                "category_id": coffee.id,
            },
        ],
    )
    _add_tx_with_items(
        session,
        user=user_a,
        merchant="REWE",
        occurred_at=dt.datetime(2026, 5, 1, 14, 0, tzinfo=dt.UTC),
        items=[
            {
                "description": "VOLLMILCH 1L",
                "normalized_display_name": "Whole Milk 1L",
                "qty": 1,
                "unit": "l",
                "unit_price": "1.30",
                "amount": "1.30",
                "category_id": dairy.id,
            },
            {
                # Espresso dropped from 10.00 -> 8.00 thanks to a 2.00 loyalty discount.
                "description": "ESPRESSO BEANS 500G",
                "normalized_display_name": "Espresso Beans 500g",
                "brand_name": "Lavazza",
                "qty": 1,
                "unit": "pc",
                "unit_price": "10.00",
                "amount": "8.00",
                "amount_before_discount": "10.00",
                "discount_amount": "2.00",
                "category_id": coffee.id,
            },
        ],
    )

    resp = client.get("/v1/price-watch/overview?sort_by=purchases_desc")
    assert resp.status_code == 200
    body = resp.json()

    summary = body["summary"]
    assert summary["currency"] == "EUR"
    assert Decimal(summary["total_savings"]) == Decimal("2.40")
    assert summary["discounted_items_count"] == 2
    assert summary["receipts_with_discounts_count"] == 2
    assert summary["tracked_items_count"] == 2
    assert summary["total_unique_items_count"] == 2
    assert summary["price_increased_items_count"] == 1
    assert summary["price_decreased_items_count"] == 1
    # Milk +30.0%, Espresso -20.0% -> average +5.0%
    assert summary["average_price_change_pct"] == 5.0

    # Top savings merchants: REWE (2.00) then Lidl (0.40)
    assert [m["merchant_name"] for m in body["top_savings_merchants"]] == ["REWE", "Lidl"]
    assert Decimal(body["top_savings_merchants"][0]["total_savings"]) == Decimal("2.00")

    # Movers
    assert [i["item_key"] for i in body["biggest_increases"]] == ["whole-milk-1l"]
    assert body["biggest_increases"][0]["price_change_pct"] == 30.0
    assert [i["item_key"] for i in body["biggest_drops"]] == ["lavazza-espresso-beans-500g"]
    assert body["biggest_drops"][0]["price_change_pct"] == -20.0

    # Item detail for milk
    detail_resp = client.get("/v1/price-watch/items/whole-milk-1l")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    item = detail["item"]
    assert item["display_name"] == "Whole Milk 1L"
    assert item["purchase_count"] == 3
    assert item["merchant_count"] == 2
    assert Decimal(item["first_unit_price"]) == Decimal("1.00")
    assert Decimal(item["latest_unit_price"]) == Decimal("1.30")
    assert Decimal(item["min_unit_price"]) == Decimal("1.00")
    assert Decimal(item["max_unit_price"]) == Decimal("1.30")
    assert item["cheapest_merchant"] == "Lidl"
    assert item["sparkline_prices"] == [1.0, 1.15, 1.3]
    assert item["category_code"] == "DAIRY_PRODUCTS"
    assert item["parent_category_code"] == "FOOD"

    merchants = detail["merchants"]
    assert [m["merchant_name"] for m in merchants] == ["Lidl", "REWE"]
    assert merchants[0]["is_cheapest"] is True
    assert merchants[1]["is_cheapest"] is False
    assert Decimal(merchants[0]["average_unit_price"]) == Decimal("1.00")
    assert Decimal(merchants[1]["average_unit_price"]) == Decimal("1.23")

    history = detail["history"]
    assert len(history) == 3
    assert history[0]["has_discount"] is True
    assert Decimal(history[0]["paid_unit_price"]) == Decimal("1.00")
    assert Decimal(history[0]["regular_unit_price"]) == Decimal("1.20")
    assert Decimal(history[0]["discount_amount"]) == Decimal("0.40")


def test_price_watch_supports_fx_conversion_filters_search_sorting_and_pagination(
    price_watch_api,
) -> None:
    client = price_watch_api["client"]
    session = price_watch_api["session"]
    user_a = price_watch_api["user_a"]
    coffee = price_watch_api["coffee_cat"]
    dairy = price_watch_api["dairy_cat"]

    # Buy beans in USD (10 USD * 0.90 = 9.00 EUR, 2 USD discount = 1.80 EUR)
    _add_tx_with_items(
        session,
        user=user_a,
        merchant="Trader Joes",
        occurred_at=dt.datetime(2026, 5, 1, 9, 0, tzinfo=dt.UTC),
        currency="USD",
        items=[
            {
                "description": "HOUSE BLEND",
                "normalized_display_name": "House Blend Coffee",
                "qty": 1,
                "unit": "pc",
                "amount": "10.00",
                "discount_amount": "2.00",
                "category_id": coffee.id,
            }
        ],
    )
    _add_tx_with_items(
        session,
        user=user_a,
        merchant="Aldi",
        occurred_at=dt.datetime(2026, 5, 2, 9, 0, tzinfo=dt.UTC),
        currency="EUR",
        items=[
            {
                "description": "BUTTER",
                "normalized_display_name": "Salted Butter",
                "qty": 1,
                "unit": "pc",
                "amount": "2.50",
                "category_id": dairy.id,
            }
        ],
    )

    # Search + discounted_only filter
    resp = client.get(
        "/v1/price-watch/overview?search=trader&discounted_only=true&sort_by=savings_desc"
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["total_items"] == 1
    coffee_item = body["items"][0]
    assert coffee_item["item_key"] == "house-blend-coffee"
    assert Decimal(coffee_item["latest_unit_price"]) == Decimal("9.00")
    assert Decimal(coffee_item["total_savings"]) == Decimal("1.80")

    # Detail preserves original USD currency & price alongside converted EUR price
    detail = client.get("/v1/price-watch/items/house-blend-coffee").json()
    assert detail["history"][0]["original_currency"] == "USD"
    assert Decimal(detail["history"][0]["original_unit_price"]) == Decimal("10.00")
    assert Decimal(detail["history"][0]["paid_unit_price"]) == Decimal("9.00")

    # Pagination
    page_1 = client.get("/v1/price-watch/overview?sort_by=name_asc&limit=1&offset=0").json()
    assert page_1["total_items"] == 2
    assert len(page_1["items"]) == 1
    assert page_1["has_more"] is True
    assert page_1["items"][0]["item_key"] == "house-blend-coffee"

    page_2 = client.get("/v1/price-watch/overview?sort_by=name_asc&limit=1&offset=1").json()
    assert len(page_2["items"]) == 1
    assert page_2["has_more"] is False
    assert page_2["items"][0]["item_key"] == "salted-butter"

    # min_purchases=2 filters out single-purchase items
    repeated = client.get("/v1/price-watch/overview?min_purchases=2").json()
    assert repeated["total_items"] == 0


def test_price_watch_enforces_strict_user_isolation(price_watch_api) -> None:
    client = price_watch_api["client"]
    session = price_watch_api["session"]
    active_user = price_watch_api["active_user"]
    user_a = price_watch_api["user_a"]
    user_b = price_watch_api["user_b"]
    dairy = price_watch_api["dairy_cat"]

    _add_tx_with_items(
        session,
        user=user_a,
        merchant="Private Store",
        occurred_at=dt.datetime(2026, 5, 1, 10, 0, tzinfo=dt.UTC),
        items=[
            {
                "description": "SECRET CHEESE",
                "normalized_display_name": "Secret Cheese",
                "qty": 1,
                "amount": "6.50",
                "discount_amount": "1.00",
                "category_id": dairy.id,
            }
        ],
    )

    assert client.get("/v1/price-watch/items/secret-cheese").status_code == 200

    # Switch to User B: must see zero items and get 404 for User A's item_key.
    active_user[0] = user_b
    overview_b = client.get("/v1/price-watch/overview")
    assert overview_b.status_code == 200
    assert overview_b.json()["total_items"] == 0
    assert client.get("/v1/price-watch/items/secret-cheese").status_code == 404
