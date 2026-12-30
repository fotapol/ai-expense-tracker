"""Item Price History & Discount Savings Tracker (Price Watch) domain service."""

from __future__ import annotations

import datetime as dt
import hashlib
import re
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal

from fastapi import HTTPException, status
from sqlmodel import Session, select

from app.models.taxonomy.category import Category
from app.models.transactions.transaction import Transaction
from app.models.users.user import User
from app.schemas.price_watch import (
    DiscountMerchantSummaryRead,
    MerchantPriceComparisonRead,
    PriceWatchFilter,
    PriceWatchHistoryPointRead,
    PriceWatchItemDetailRead,
    PriceWatchItemSummaryRead,
    PriceWatchOverviewRead,
    PriceWatchSortBy,
    PriceWatchSummaryMetricsRead,
)
from app.schemas.shared import normalize_currency_code, quantize_amount, quantize_quantity
from app.schemas.transactions import TransactionListFilter
from app.services.fx_rates import convert_amount, resolve_conversion_date
from app.services.transactions.read_models import (
    _build_filtered_transaction_ids_query,
    _build_item_scope_query,
    _resolve_category_filter_sets,
    _resolve_subcategory_filter_ids,
    _resolve_target_currency,
)

_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
_UNKNOWN_MERCHANT = "Unknown"
_MAX_SPARKLINE_POINTS = 12


@dataclass(frozen=True, slots=True)
class _PriceObservation:
    item_key: str
    display_name: str
    brand_name: str | None
    unit: str | None
    category_id: uuid.UUID | None
    category_name: str | None
    category_code: str | None
    parent_category_code: str | None
    transaction_id: uuid.UUID
    item_id: uuid.UUID
    occurred_at: dt.datetime
    merchant_name: str
    description: str
    qty: Decimal | None
    paid_unit_price: Decimal
    regular_unit_price: Decimal | None
    line_amount: Decimal
    discount_amount: Decimal
    original_currency: str
    original_unit_price: Decimal
    has_discount: bool


def _clean_text(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = _WHITESPACE_RE.sub(" ", value).strip()
    return cleaned or None


def _normalize_slug(value: str) -> str:
    return _NON_WORD_RE.sub("-", value.casefold()).strip("-")


def resolve_item_display_name(
    *,
    normalized_display_name: str | None,
    expanded_name: str | None,
    translatable_name: str | None,
    description: str,
) -> str:
    """Choose the cleanest human-readable display name for a line item."""

    for candidate in (normalized_display_name, expanded_name, translatable_name, description):
        cleaned = _clean_text(candidate)
        if cleaned:
            return cleaned
    return description.strip() or "Item"


def build_price_watch_item_key(
    *,
    normalized_display_name: str | None,
    expanded_name: str | None,
    translatable_name: str | None,
    brand_name: str | None,
    description: str,
) -> str:
    """Build a deterministic, URL-safe canonical product key for grouping purchases."""

    base_name = resolve_item_display_name(
        normalized_display_name=normalized_display_name,
        expanded_name=expanded_name,
        translatable_name=translatable_name,
        description=description,
    )
    base_slug = _normalize_slug(base_name)

    cleaned_brand = _clean_text(brand_name)
    if cleaned_brand:
        brand_slug = _normalize_slug(cleaned_brand)
        if brand_slug and brand_slug not in base_slug.split("-"):
            combined = f"{brand_slug}-{base_slug}".strip("-")
            if combined:
                base_slug = combined

    if not base_slug:
        digest = hashlib.sha1(base_name.encode("utf-8")).hexdigest()[:12]
        return f"item-{digest}"
    return base_slug[:180]


def compute_item_pricing(
    *,
    amount: Decimal,
    qty: Decimal | None,
    unit_price: Decimal | None,
    amount_before_discount: Decimal | None,
    discount_amount: Decimal | None,
) -> tuple[Decimal, Decimal | None, Decimal]:
    """Return `(paid_unit_price, regular_unit_price, discount_saving)` in original currency."""

    paid_line = quantize_amount(amount)
    if discount_amount is not None and discount_amount > 0:
        saving = quantize_amount(discount_amount)
    elif amount_before_discount is not None and amount_before_discount > paid_line:
        saving = quantize_amount(amount_before_discount - paid_line)
    else:
        saving = Decimal("0.00")

    positive_qty = qty if qty is not None and qty > 0 else None
    if positive_qty is not None:
        paid_unit = quantize_amount(paid_line / positive_qty)
    elif unit_price is not None and unit_price > 0 and saving == 0:
        paid_unit = quantize_amount(unit_price)
    else:
        paid_unit = paid_line

    regular_unit: Decimal | None = None
    if saving > 0:
        regular_line = (
            quantize_amount(amount_before_discount)
            if amount_before_discount is not None and amount_before_discount > paid_line
            else quantize_amount(paid_line + saving)
        )
        if positive_qty is not None:
            computed_regular = quantize_amount(regular_line / positive_qty)
        elif unit_price is not None and unit_price > paid_unit:
            computed_regular = quantize_amount(unit_price)
        else:
            computed_regular = regular_line
        if computed_regular > paid_unit:
            regular_unit = computed_regular

    return paid_unit, regular_unit, saving


def _ensure_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.UTC)
    return value.astimezone(dt.UTC)


def _convert_decimal(
    *,
    session: Session,
    amount: Decimal,
    base_currency: str,
    target_currency: str,
    target_date: dt.date,
) -> Decimal:
    converted = convert_amount(
        amount=amount,
        base_currency=base_currency,
        target_currency=target_currency,
        target_date=target_date,
        session=session,
        quantizer=quantize_amount,
    )
    return converted.value if converted.value is not None else quantize_amount(amount)


def _to_transaction_filter(filters: PriceWatchFilter) -> TransactionListFilter:
    return TransactionListFilter(
        from_occurred_at=filters.from_occurred_at,
        to_occurred_at=filters.to_occurred_at,
        category_ids=filters.category_ids,
        subcategory_ids=filters.subcategory_ids,
        label_ids=filters.label_ids,
        target_currency=filters.target_currency,
    )


def _load_observations(
    *,
    session: Session,
    current_user: User,
    filters: PriceWatchFilter,
    target_currency: str,
) -> list[_PriceObservation]:
    tx_filters = _to_transaction_filter(filters)
    category_descendant_item_ids, _ = _resolve_category_filter_sets(
        session=session,
        current_user=current_user,
        category_ids_csv=tx_filters.category_ids,
    )
    selected_subcategory_ids = _resolve_subcategory_filter_ids(
        session=session,
        current_user=current_user,
        subcategory_ids_csv=tx_filters.subcategory_ids,
    )
    transaction_ids_subquery = _build_filtered_transaction_ids_query(
        session=session,
        current_user=current_user,
        filters=tx_filters,
    ).subquery()
    item_scope_query, _ = _build_item_scope_query(
        transaction_ids_subquery=transaction_ids_subquery,
        category_descendant_item_ids=category_descendant_item_ids,
        selected_subcategory_ids=selected_subcategory_ids,
    )
    item_scope_subquery = item_scope_query.subquery()

    rows = session.exec(
        select(
            item_scope_subquery.c.id,
            item_scope_subquery.c.transaction_id,
            item_scope_subquery.c.description,
            item_scope_subquery.c.normalized_display_name,
            item_scope_subquery.c.expanded_name,
            item_scope_subquery.c.translatable_name,
            item_scope_subquery.c.brand_name,
            item_scope_subquery.c.qty,
            item_scope_subquery.c.unit,
            item_scope_subquery.c.unit_price,
            item_scope_subquery.c.amount,
            item_scope_subquery.c.amount_before_discount,
            item_scope_subquery.c.discount_amount,
            item_scope_subquery.c.is_adjustment,
            item_scope_subquery.c.category_id,
            Transaction.occurred_at,
            Transaction.created_at,
            Transaction.currency,
            Transaction.merchant_name,
        ).join(Transaction, Transaction.id == item_scope_subquery.c.transaction_id)
    ).all()

    if not rows:
        return []

    category_ids = {row[14] for row in rows if row[14] is not None}
    categories_by_id: dict[uuid.UUID, Category] = {}
    if category_ids:
        category_rows = session.exec(select(Category).where(Category.id.in_(category_ids))).all()
        categories_by_id = {cat.id: cat for cat in category_rows}
        parent_ids = {
            cat.parent_id
            for cat in category_rows
            if cat.parent_id is not None and cat.parent_id not in categories_by_id
        }
        if parent_ids:
            for parent in session.exec(select(Category).where(Category.id.in_(parent_ids))).all():
                categories_by_id[parent.id] = parent

    observations: list[_PriceObservation] = []
    for (
        item_id,
        transaction_id,
        description,
        normalized_display_name,
        expanded_name,
        translatable_name,
        brand_name,
        qty,
        unit,
        unit_price,
        amount,
        amount_before_discount,
        discount_amount,
        is_adjustment,
        category_id,
        occurred_at,
        created_at,
        tx_currency,
        merchant_name,
    ) in rows:
        if is_adjustment or amount is None or amount <= 0:
            continue

        original_currency = normalize_currency_code(tx_currency)
        conversion_date = resolve_conversion_date(occurred_at, created_at)
        paid_unit_orig, regular_unit_orig, saving_orig = compute_item_pricing(
            amount=amount,
            qty=qty,
            unit_price=unit_price,
            amount_before_discount=amount_before_discount,
            discount_amount=discount_amount,
        )

        paid_unit_converted = _convert_decimal(
            session=session,
            amount=paid_unit_orig,
            base_currency=original_currency,
            target_currency=target_currency,
            target_date=conversion_date,
        )
        regular_unit_converted = (
            _convert_decimal(
                session=session,
                amount=regular_unit_orig,
                base_currency=original_currency,
                target_currency=target_currency,
                target_date=conversion_date,
            )
            if regular_unit_orig is not None
            else None
        )
        line_amount_converted = _convert_decimal(
            session=session,
            amount=amount,
            base_currency=original_currency,
            target_currency=target_currency,
            target_date=conversion_date,
        )
        saving_converted = (
            _convert_decimal(
                session=session,
                amount=saving_orig,
                base_currency=original_currency,
                target_currency=target_currency,
                target_date=conversion_date,
            )
            if saving_orig > 0
            else Decimal("0.00")
        )

        display_name = resolve_item_display_name(
            normalized_display_name=normalized_display_name,
            expanded_name=expanded_name,
            translatable_name=translatable_name,
            description=description,
        )
        item_key = build_price_watch_item_key(
            normalized_display_name=normalized_display_name,
            expanded_name=expanded_name,
            translatable_name=translatable_name,
            brand_name=brand_name,
            description=description,
        )
        category = categories_by_id.get(category_id) if category_id is not None else None
        parent_category = (
            categories_by_id.get(category.parent_id)
            if category is not None and category.parent_id is not None
            else None
        )
        resolved_occurred = _ensure_utc(occurred_at or created_at)
        resolved_merchant = _clean_text(merchant_name) or _UNKNOWN_MERCHANT

        observations.append(
            _PriceObservation(
                item_key=item_key,
                display_name=display_name,
                brand_name=_clean_text(brand_name),
                unit=_clean_text(unit),
                category_id=category_id,
                category_name=category.name if category is not None else None,
                category_code=category.code if category is not None else None,
                parent_category_code=parent_category.code if parent_category is not None else None,
                transaction_id=transaction_id,
                item_id=item_id,
                occurred_at=resolved_occurred,
                merchant_name=resolved_merchant,
                description=description.strip(),
                qty=quantize_quantity(qty) if qty is not None else None,
                paid_unit_price=paid_unit_converted,
                regular_unit_price=regular_unit_converted,
                line_amount=line_amount_converted,
                discount_amount=saving_converted,
                original_currency=original_currency,
                original_unit_price=paid_unit_orig,
                has_discount=saving_converted > 0,
            )
        )

    observations.sort(key=lambda obs: (obs.occurred_at, str(obs.transaction_id), str(obs.item_id)))
    return observations


def _summarize_item_group(
    item_key: str,
    group: list[_PriceObservation],
) -> tuple[PriceWatchItemSummaryRead, list[MerchantPriceComparisonRead]]:
    # Group is already sorted chronologically.
    first = group[0]
    latest = group[-1]
    previous = group[-2] if len(group) >= 2 else None

    prices = [obs.paid_unit_price for obs in group]
    min_price = min(prices)
    max_price = max(prices)
    avg_price = quantize_amount(sum(prices, Decimal("0.00")) / Decimal(len(prices)))
    total_spent = quantize_amount(sum((obs.line_amount for obs in group), Decimal("0.00")))
    total_savings = quantize_amount(sum((obs.discount_amount for obs in group), Decimal("0.00")))
    discounted_count = sum(1 for obs in group if obs.has_discount)

    price_change_amount: Decimal | None = None
    price_change_pct: float | None = None
    if len(group) >= 2:
        delta = quantize_amount(latest.paid_unit_price - first.paid_unit_price)
        price_change_amount = delta
        if first.paid_unit_price > 0:
            pct = (delta / first.paid_unit_price) * Decimal("100")
            price_change_pct = round(float(pct), 1)

    by_merchant: dict[str, list[_PriceObservation]] = defaultdict(list)
    for obs in group:
        by_merchant[obs.merchant_name].append(obs)

    merchant_comparisons_raw: list[tuple[Decimal, Decimal, MerchantPriceComparisonRead]] = []
    for merchant_name, m_obs in by_merchant.items():
        m_prices = [obs.paid_unit_price for obs in m_obs]
        m_avg = quantize_amount(sum(m_prices, Decimal("0.00")) / Decimal(len(m_prices)))
        m_min = min(m_prices)
        m_max = max(m_prices)
        m_savings = quantize_amount(sum((obs.discount_amount for obs in m_obs), Decimal("0.00")))
        comparison = MerchantPriceComparisonRead(
            merchant_name=merchant_name,
            purchase_count=len(m_obs),
            latest_unit_price=m_obs[-1].paid_unit_price,
            average_unit_price=m_avg,
            min_unit_price=m_min,
            max_unit_price=m_max,
            total_savings=m_savings,
            last_purchased_at=m_obs[-1].occurred_at,
            is_cheapest=False,
        )
        merchant_comparisons_raw.append((m_avg, m_min, comparison))

    merchant_comparisons_raw.sort(
        key=lambda row: (row[0], row[1], -row[2].purchase_count, row[2].merchant_name.casefold())
    )
    cheapest_avg = merchant_comparisons_raw[0][0] if merchant_comparisons_raw else None
    merchant_comparisons = [
        item.model_copy(update={"is_cheapest": cheapest_avg is not None and avg == cheapest_avg})
        for avg, _min_val, item in merchant_comparisons_raw
    ]
    cheapest_entry = merchant_comparisons[0] if merchant_comparisons else None

    unit_counts = Counter(obs.unit for obs in group if obs.unit)
    dominant_unit = unit_counts.most_common(1)[0][0] if unit_counts else None
    brand_name = next((obs.brand_name for obs in reversed(group) if obs.brand_name), None)

    sparkline = [float(obs.paid_unit_price) for obs in group[-_MAX_SPARKLINE_POINTS:]]

    summary = PriceWatchItemSummaryRead(
        item_key=item_key,
        display_name=latest.display_name,
        brand_name=brand_name,
        unit=dominant_unit,
        category_id=latest.category_id,
        category_name=latest.category_name,
        category_code=latest.category_code,
        parent_category_code=latest.parent_category_code,
        purchase_count=len(group),
        merchant_count=len(merchant_comparisons),
        latest_unit_price=latest.paid_unit_price,
        previous_unit_price=previous.paid_unit_price if previous is not None else None,
        first_unit_price=first.paid_unit_price,
        min_unit_price=min_price,
        max_unit_price=max_price,
        average_unit_price=avg_price,
        price_change_amount=price_change_amount,
        price_change_pct=price_change_pct,
        total_spent=total_spent,
        total_savings=total_savings,
        discounted_purchase_count=discounted_count,
        cheapest_merchant=cheapest_entry.merchant_name if cheapest_entry else None,
        cheapest_unit_price=cheapest_entry.average_unit_price if cheapest_entry else None,
        latest_merchant=latest.merchant_name,
        first_purchased_at=first.occurred_at,
        last_purchased_at=latest.occurred_at,
        sparkline_prices=sparkline,
    )
    return summary, merchant_comparisons


def _sort_items(
    items: list[PriceWatchItemSummaryRead],
    sort_by: PriceWatchSortBy,
) -> list[PriceWatchItemSummaryRead]:
    if sort_by == "savings_desc":
        return sorted(
            items,
            key=lambda item: (
                -item.total_savings,
                -item.discounted_purchase_count,
                -item.purchase_count,
                item.display_name.casefold(),
            ),
        )
    if sort_by == "price_change_desc":
        return sorted(
            items,
            key=lambda item: (
                item.price_change_pct is None,
                -(item.price_change_pct or 0.0),
                -item.purchase_count,
                item.display_name.casefold(),
            ),
        )
    if sort_by == "price_change_asc":
        return sorted(
            items,
            key=lambda item: (
                item.price_change_pct is None,
                item.price_change_pct or 0.0,
                -item.purchase_count,
                item.display_name.casefold(),
            ),
        )
    if sort_by == "latest_price_desc":
        return sorted(
            items,
            key=lambda item: (
                -item.latest_unit_price,
                -item.purchase_count,
                item.display_name.casefold(),
            ),
        )
    if sort_by == "name_asc":
        return sorted(
            items,
            key=lambda item: (item.display_name.casefold(), -item.purchase_count),
        )
    # Default: purchases_desc
    return sorted(
        items,
        key=lambda item: (
            -item.purchase_count,
            -item.total_spent,
            -item.last_purchased_at.timestamp(),
            item.display_name.casefold(),
        ),
    )


def get_price_watch_overview(
    *,
    session: Session,
    current_user: User,
    filters: PriceWatchFilter,
    search: str | None = None,
    min_purchases: int = 1,
    discounted_only: bool = False,
    sort_by: PriceWatchSortBy = "purchases_desc",
    limit: int = 50,
    offset: int = 0,
) -> PriceWatchOverviewRead:
    """Aggregate item price history, inflation movers, and discount savings."""

    target_currency = _resolve_target_currency(_to_transaction_filter(filters), current_user)
    observations = _load_observations(
        session=session,
        current_user=current_user,
        filters=filters,
        target_currency=target_currency,
    )

    grouped: dict[str, list[_PriceObservation]] = defaultdict(list)
    for obs in observations:
        grouped[obs.item_key].append(obs)

    all_summaries: list[PriceWatchItemSummaryRead] = []
    for item_key, group in grouped.items():
        summary, _ = _summarize_item_group(item_key, group)
        all_summaries.append(summary)

    # Top-level discount & inflation KPIs across the filtered date/category scope.
    discounted_observations = [obs for obs in observations if obs.has_discount]
    total_savings = quantize_amount(
        sum((obs.discount_amount for obs in discounted_observations), Decimal("0.00"))
    )
    total_spent_discounted = quantize_amount(
        sum((obs.line_amount for obs in discounted_observations), Decimal("0.00"))
    )
    total_before_discount = quantize_amount(total_spent_discounted + total_savings)
    effective_savings_rate_pct = (
        round(float((total_savings / total_before_discount) * Decimal("100")), 1)
        if total_before_discount > 0 and total_savings > 0
        else None
    )
    receipts_with_discounts = {obs.transaction_id for obs in discounted_observations}

    multi_purchase_items = [item for item in all_summaries if item.purchase_count >= 2]
    increased_items = [
        item
        for item in multi_purchase_items
        if item.price_change_pct is not None and item.price_change_pct > 0
    ]
    decreased_items = [
        item
        for item in multi_purchase_items
        if item.price_change_pct is not None and item.price_change_pct < 0
    ]
    pct_values = [
        item.price_change_pct for item in multi_purchase_items if item.price_change_pct is not None
    ]
    avg_change_pct = round(sum(pct_values) / len(pct_values), 1) if pct_values else None

    # Top savings merchants leaderboard.
    savings_by_merchant: dict[str, list[_PriceObservation]] = defaultdict(list)
    for obs in discounted_observations:
        savings_by_merchant[obs.merchant_name].append(obs)

    merchant_savings_rows: list[DiscountMerchantSummaryRead] = []
    for merchant_name, m_obs in savings_by_merchant.items():
        m_savings = quantize_amount(sum((obs.discount_amount for obs in m_obs), Decimal("0.00")))
        m_paid = quantize_amount(sum((obs.line_amount for obs in m_obs), Decimal("0.00")))
        m_before = quantize_amount(m_paid + m_savings)
        avg_disc_pct = (
            round(float((m_savings / m_before) * Decimal("100")), 1)
            if m_before > 0 and m_savings > 0
            else None
        )
        merchant_savings_rows.append(
            DiscountMerchantSummaryRead(
                merchant_name=merchant_name,
                total_savings=m_savings,
                discounted_items_count=len(m_obs),
                receipts_with_discounts_count=len({obs.transaction_id for obs in m_obs}),
                average_discount_pct=avg_disc_pct,
            )
        )
    merchant_savings_rows.sort(
        key=lambda row: (
            -row.total_savings,
            -row.discounted_items_count,
            row.merchant_name.casefold(),
        )
    )

    biggest_increases = sorted(
        increased_items,
        key=lambda item: (
            -(item.price_change_pct or 0.0),
            -(item.price_change_amount or Decimal("0.00")),
            item.display_name.casefold(),
        ),
    )[:5]
    biggest_drops = sorted(
        decreased_items,
        key=lambda item: (
            item.price_change_pct or 0.0,
            item.price_change_amount or Decimal("0.00"),
            item.display_name.casefold(),
        ),
    )[:5]

    # Apply list-level search/filter controls.
    cleaned_search = (search or "").strip().casefold()
    filtered_items: list[PriceWatchItemSummaryRead] = []
    for item in all_summaries:
        if item.purchase_count < min_purchases:
            continue
        if discounted_only and item.total_savings <= 0:
            continue
        if cleaned_search:
            group = grouped[item.item_key]
            haystack_parts = [
                item.display_name,
                item.brand_name or "",
                item.category_name or "",
                *(obs.description for obs in group),
                *(obs.merchant_name for obs in group),
            ]
            if not any(cleaned_search in part.casefold() for part in haystack_parts):
                continue
        filtered_items.append(item)

    sorted_items = _sort_items(filtered_items, sort_by)
    total_items = len(sorted_items)
    page_items = sorted_items[offset : offset + limit]
    has_more = (offset + len(page_items)) < total_items

    return PriceWatchOverviewRead(
        currency=target_currency,
        summary=PriceWatchSummaryMetricsRead(
            currency=target_currency,
            total_savings=total_savings,
            total_spent_on_discounted_items=total_spent_discounted,
            total_before_discount=total_before_discount,
            effective_savings_rate_pct=effective_savings_rate_pct,
            discounted_items_count=len(discounted_observations),
            receipts_with_discounts_count=len(receipts_with_discounts),
            tracked_items_count=len(multi_purchase_items),
            total_unique_items_count=len(all_summaries),
            price_increased_items_count=len(increased_items),
            price_decreased_items_count=len(decreased_items),
            average_price_change_pct=avg_change_pct,
        ),
        top_savings_merchants=merchant_savings_rows[:5],
        biggest_increases=biggest_increases,
        biggest_drops=biggest_drops,
        items=page_items,
        total_items=total_items,
        has_more=has_more,
    )


def get_price_watch_item_detail(
    *,
    session: Session,
    current_user: User,
    item_key: str,
    filters: PriceWatchFilter,
) -> PriceWatchItemDetailRead:
    """Return chronological price history and merchant comparison for one product."""

    normalized_key = item_key.strip().casefold()
    if not normalized_key:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tracked item not found.",
        )

    target_currency = _resolve_target_currency(_to_transaction_filter(filters), current_user)
    observations = _load_observations(
        session=session,
        current_user=current_user,
        filters=filters,
        target_currency=target_currency,
    )
    matching = [obs for obs in observations if obs.item_key == normalized_key]
    if not matching:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Tracked item not found.",
        )

    summary, merchants = _summarize_item_group(normalized_key, matching)
    history = [
        PriceWatchHistoryPointRead(
            transaction_id=obs.transaction_id,
            item_id=obs.item_id,
            occurred_at=obs.occurred_at,
            merchant_name=obs.merchant_name,
            description=obs.description,
            qty=obs.qty,
            unit=obs.unit,
            paid_unit_price=obs.paid_unit_price,
            regular_unit_price=obs.regular_unit_price,
            line_amount=obs.line_amount,
            discount_amount=obs.discount_amount,
            original_currency=obs.original_currency,
            original_unit_price=obs.original_unit_price,
            has_discount=obs.has_discount,
        )
        for obs in matching
    ]

    return PriceWatchItemDetailRead(
        currency=target_currency,
        item=summary,
        merchants=merchants,
        history=history,
    )
