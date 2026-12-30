"""API endpoints for Item Price History & Discount Savings Tracker (Price Watch)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request
from sqlmodel import Session

from app.auth.deps import get_current_user
from app.core.db import get_session
from app.core.rate_limiter import limiter
from app.models.users.user import User
from app.schemas.price_watch import (
    PriceWatchFilter,
    PriceWatchItemDetailRead,
    PriceWatchOverviewRead,
    PriceWatchSortBy,
)
from app.services.price_watch import (
    get_price_watch_item_detail,
    get_price_watch_overview,
)

router = APIRouter(prefix="/v1/price-watch", tags=["price-watch"])


@router.get("/overview", response_model=PriceWatchOverviewRead)
@limiter.limit("30/minute")
async def price_watch_overview(
    request: Request,
    filters: Annotated[PriceWatchFilter, Depends()],
    search: Annotated[str | None, Query(max_length=120)] = None,
    min_purchases: Annotated[int, Query(ge=1, le=50)] = 1,
    discounted_only: Annotated[bool, Query()] = False,
    sort_by: Annotated[PriceWatchSortBy, Query()] = "purchases_desc",
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    session: Session = Depends(get_session),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> PriceWatchOverviewRead:
    """Return item price history overview, inflation movers, and discount savings."""

    return get_price_watch_overview(
        session=session,
        current_user=current_user,
        filters=filters,
        search=search,
        min_purchases=min_purchases,
        discounted_only=discounted_only,
        sort_by=sort_by,
        limit=limit,
        offset=offset,
    )


@router.get("/items/{item_key}", response_model=PriceWatchItemDetailRead)
@limiter.limit("30/minute")
async def price_watch_item_detail(
    item_key: str,
    request: Request,
    filters: Annotated[PriceWatchFilter, Depends()],
    session: Session = Depends(get_session),  # noqa: B008
    current_user: User = Depends(get_current_user),  # noqa: B008
) -> PriceWatchItemDetailRead:
    """Return chronological price history and merchant comparison for one item."""

    return get_price_watch_item_detail(
        session=session,
        current_user=current_user,
        item_key=item_key,
        filters=filters,
    )
