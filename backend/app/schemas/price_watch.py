"""Schemas for Item Price History & Discount Savings Tracker (Price Watch)."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from pydantic import Field, field_validator

from app.schemas.shared import (
    Amount2DP,
    CurrencyCode,
    Quantity3DP,
    SchemaBase,
    normalize_currency_code,
)

PriceWatchSortBy = Literal[
    "purchases_desc",
    "savings_desc",
    "price_change_desc",
    "price_change_asc",
    "latest_price_desc",
    "name_asc",
]


class PriceWatchFilter(SchemaBase):
    """Scoped filter parameters shared by Price Watch overview and detail routes."""

    from_occurred_at: dt.datetime | None = None
    to_occurred_at: dt.datetime | None = None
    category_ids: str | None = None
    subcategory_ids: str | None = None
    label_ids: str | None = None
    target_currency: CurrencyCode | None = None

    @field_validator("target_currency")
    @classmethod
    def normalize_target_currency(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return normalize_currency_code(value)


class MerchantPriceComparisonRead(SchemaBase):
    """Aggregated unit-price stats for one tracked item at a specific merchant."""

    merchant_name: str
    purchase_count: int = Field(ge=1)
    latest_unit_price: Amount2DP
    average_unit_price: Amount2DP
    min_unit_price: Amount2DP
    max_unit_price: Amount2DP
    total_savings: Amount2DP
    last_purchased_at: dt.datetime
    is_cheapest: bool = False


class PriceWatchHistoryPointRead(SchemaBase):
    """Single chronological price observation from a receipt line item."""

    transaction_id: uuid.UUID
    item_id: uuid.UUID
    occurred_at: dt.datetime
    merchant_name: str
    description: str
    qty: Quantity3DP | None = None
    unit: str | None = None
    paid_unit_price: Amount2DP
    regular_unit_price: Amount2DP | None = None
    line_amount: Amount2DP
    discount_amount: Amount2DP
    original_currency: CurrencyCode
    original_unit_price: Amount2DP
    has_discount: bool = False


class PriceWatchItemSummaryRead(SchemaBase):
    """Aggregated price trajectory and discount savings summary for one product."""

    item_key: str
    display_name: str
    brand_name: str | None = None
    unit: str | None = None
    category_id: uuid.UUID | None = None
    category_name: str | None = None
    category_code: str | None = None
    parent_category_code: str | None = None
    purchase_count: int = Field(ge=1)
    merchant_count: int = Field(ge=1)
    latest_unit_price: Amount2DP
    previous_unit_price: Amount2DP | None = None
    first_unit_price: Amount2DP
    min_unit_price: Amount2DP
    max_unit_price: Amount2DP
    average_unit_price: Amount2DP
    price_change_amount: Amount2DP | None = None
    price_change_pct: float | None = None
    total_spent: Amount2DP
    total_savings: Amount2DP
    discounted_purchase_count: int = Field(ge=0)
    cheapest_merchant: str | None = None
    cheapest_unit_price: Amount2DP | None = None
    latest_merchant: str | None = None
    first_purchased_at: dt.datetime
    last_purchased_at: dt.datetime
    sparkline_prices: list[float] = Field(default_factory=list)


class DiscountMerchantSummaryRead(SchemaBase):
    """Discount savings leaderboard entry grouped by merchant."""

    merchant_name: str
    total_savings: Amount2DP
    discounted_items_count: int = Field(ge=1)
    receipts_with_discounts_count: int = Field(ge=1)
    average_discount_pct: float | None = None


class PriceWatchSummaryMetricsRead(SchemaBase):
    """Top-level savings and inflation KPIs for the selected filter window."""

    currency: CurrencyCode
    total_savings: Amount2DP
    total_spent_on_discounted_items: Amount2DP
    total_before_discount: Amount2DP
    effective_savings_rate_pct: float | None = None
    discounted_items_count: int = Field(ge=0)
    receipts_with_discounts_count: int = Field(ge=0)
    tracked_items_count: int = Field(ge=0)
    total_unique_items_count: int = Field(ge=0)
    price_increased_items_count: int = Field(ge=0)
    price_decreased_items_count: int = Field(ge=0)
    average_price_change_pct: float | None = None


class PriceWatchOverviewRead(SchemaBase):
    """Full Price Watch overview payload consumed by the mobile app."""

    currency: CurrencyCode
    summary: PriceWatchSummaryMetricsRead
    top_savings_merchants: list[DiscountMerchantSummaryRead] = Field(default_factory=list)
    biggest_increases: list[PriceWatchItemSummaryRead] = Field(default_factory=list)
    biggest_drops: list[PriceWatchItemSummaryRead] = Field(default_factory=list)
    items: list[PriceWatchItemSummaryRead] = Field(default_factory=list)
    total_items: int = Field(ge=0)
    has_more: bool = False


class PriceWatchItemDetailRead(SchemaBase):
    """Detailed price history and merchant comparison for one tracked product."""

    currency: CurrencyCode
    item: PriceWatchItemSummaryRead
    merchants: list[MerchantPriceComparisonRead] = Field(default_factory=list)
    history: list[PriceWatchHistoryPointRead] = Field(default_factory=list)
