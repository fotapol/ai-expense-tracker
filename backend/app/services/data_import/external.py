"""Preview and append expense records from supported import adapters."""

import datetime as dt
import re
import uuid
from collections import defaultdict
from decimal import Decimal

from sqlmodel import Session, select

from app.models.shared.enums import CategoryScope, TransactionSource
from app.models.taxonomy.category import Category
from app.models.transactions.transaction import Transaction
from app.models.users.user import User
from app.schemas.external_import import (
    MAX_IMPORT_FILE_BYTES,
    ExternalImportPlan,
    ExternalImportPreview,
    ExternalImportResult,
    ImportCategory,
    ImportExpense,
    ImportSource,
)
from app.services.data_import.csv_importer import read_csv_expenses
from app.services.data_import.money_manager import BackupLimitError, read_money_manager_backup
from app.services.data_import.ofx_importer import read_ofx_expenses
from app.services.data_import.pdf_importer import read_pdf_statement_expenses
from app.services.data_import.xlsx_importer import read_xlsx_expenses
from app.services.taxonomy import get_user_disabled_category_ids


def _read_money_manager_adapter(
    content: bytes,
    *,
    default_currency: str,
) -> tuple[list[ImportCategory], list[ImportExpense], int, str]:
    del default_currency
    categories, expenses, skipped = read_money_manager_backup(content)
    return categories, expenses, skipped, "money_manager"


def _read_csv_adapter(
    content: bytes,
    *,
    default_currency: str,
) -> tuple[list[ImportCategory], list[ImportExpense], int, str]:
    result = read_csv_expenses(content, default_currency=default_currency)
    return result.categories, result.expenses, result.skipped, result.detected_format


def _read_xlsx_adapter(
    content: bytes,
    *,
    default_currency: str,
) -> tuple[list[ImportCategory], list[ImportExpense], int, str]:
    result = read_xlsx_expenses(content, default_currency=default_currency)
    return result.categories, result.expenses, result.skipped, result.detected_format


def _read_ofx_adapter(
    content: bytes,
    *,
    default_currency: str,
) -> tuple[list[ImportCategory], list[ImportExpense], int, str]:
    result = read_ofx_expenses(content, default_currency=default_currency)
    return result.categories, result.expenses, result.skipped, result.detected_format


def _read_pdf_adapter(
    content: bytes,
    *,
    default_currency: str,
) -> tuple[list[ImportCategory], list[ImportExpense], int, str]:
    result = read_pdf_statement_expenses(content, default_currency=default_currency)
    return result.categories, result.expenses, result.skipped, result.detected_format


_READERS = {
    ImportSource.MONEY_MANAGER: _read_money_manager_adapter,
    ImportSource.CSV: _read_csv_adapter,
    ImportSource.XLSX: _read_xlsx_adapter,
    ImportSource.OFX: _read_ofx_adapter,
    ImportSource.PDF: _read_pdf_adapter,
}
_NON_WORD_RE = re.compile(r"[^\w]+", re.UNICODE)

# Curated aliases mapping common external-app category labels to built-in
# top-level TRANSACTION category codes. Exact built-in matches and the user's
# own custom categories are checked before these aliases.
_BUILTIN_CATEGORY_ALIASES: dict[str, str] = {
    alias: code
    for code, aliases in {
        "FOOD": (
            "food",
            "groceries",
            "grocery",
            "food_and_drink",
            "food_and_drinks",
            "food_and_dining",
            "dining",
            "eating_out",
            "restaurants",
            "restaurant",
            "supermarket",
        ),
        "CLOTHING": ("clothing", "clothes", "apparel", "fashion", "shoes"),
        "TRANSPORT": (
            "transport",
            "transportation",
            "public_transport",
            "transit",
            "taxi",
            "fuel",
            "gas",
            "car",
            "auto",
        ),
        "UTILITIES": (
            "utilities",
            "bills",
            "bills_and_utilities",
            "utility_bills",
            "internet",
            "electricity",
            "water",
        ),
        "HEALTH": (
            "health",
            "healthcare",
            "health_care",
            "medical",
            "medicine",
            "pharmacy",
            "doctor",
        ),
        "ENTERTAINMENT": ("entertainment", "leisure", "fun", "movies", "games"),
        "HOME": ("home", "household", "housing", "rent", "home_and_garden", "furniture"),
        "ELECTRONICS": ("electronics", "tech", "technology", "gadgets", "devices"),
        "EDUCATION": ("education", "learning", "books", "tuition", "courses", "school"),
        "PERSONAL_CARE": (
            "personal_care",
            "beauty",
            "cosmetics",
            "hygiene",
            "self_care",
            "grooming",
            "salon",
        ),
        "OTHER": ("other", "others", "misc", "miscellaneous", "uncategorized", "general"),
    }.items()
    for alias in aliases
}


def _normalize_category_key(value: str) -> str:
    cleaned = value.strip().casefold().replace("&", " and ")
    return _NON_WORD_RE.sub("_", cleaned).strip("_")


def read_external_import(
    source: ImportSource,
    content: bytes,
    *,
    default_currency: str = "EUR",
) -> tuple[ExternalImportPlan, int, str]:
    categories, expenses, skipped, detected_format = _READERS[source](
        content,
        default_currency=default_currency,
    )
    plan = ExternalImportPlan(source=source, categories=categories, expenses=expenses)
    # Leave room for the local UTC offsets the client adds before confirmation.
    if len(plan.model_dump_json().encode("utf-8")) + 4 * len(expenses) > MAX_IMPORT_FILE_BYTES:
        raise BackupLimitError
    return plan, skipped, detected_format


def _record_id(user_id: uuid.UUID, source: ImportSource, kind: str, uid: str) -> uuid.UUID:
    return uuid.uuid5(user_id, f"expense-import/{source}/{kind}/{uid}")


def _expense_ids(user_id: uuid.UUID, plan: ExternalImportPlan) -> list[uuid.UUID]:
    return [_record_id(user_id, plan.source, "expense", expense.uid) for expense in plan.expenses]


def _known_expenses(session: Session, owner: uuid.UUID, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not ids:
        return set()
    return set(
        session.exec(
            select(Transaction.id).where(Transaction.user_id == owner, Transaction.id.in_(ids))
        ).all()
    )


def _resolve_import_categories(
    session: Session,
    *,
    user_id: uuid.UUID,
    source: ImportSource,
    categories: list[ImportCategory],
    used_uids: set[str],
) -> dict[str, uuid.UUID]:
    if not used_uids:
        return {}

    disabled_ids = get_user_disabled_category_ids(session, user_id)

    builtin_rows = session.exec(
        select(Category).where(
            Category.scope == CategoryScope.TRANSACTION,
            Category.user_id.is_(None),
            Category.parent_id.is_(None),
            Category.is_active,
        )
    ).all()
    builtin_by_code: dict[str, uuid.UUID] = {}
    builtin_by_key: dict[str, uuid.UUID] = {}
    for category in builtin_rows:
        if category.id in disabled_ids:
            continue
        code_upper = category.code.strip().upper()
        builtin_by_code[code_upper] = category.id
        for token in (category.name, category.code):
            key = _normalize_category_key(token)
            if key:
                builtin_by_key.setdefault(key, category.id)

    user_rows = session.exec(
        select(Category).where(
            Category.scope == CategoryScope.TRANSACTION,
            Category.user_id == user_id,
            Category.parent_id.is_(None),
            Category.is_active,
        )
    ).all()
    user_by_id: dict[uuid.UUID, uuid.UUID] = {}
    user_by_key: dict[str, uuid.UUID] = {}
    for category in user_rows:
        user_by_id[category.id] = category.id
        key = _normalize_category_key(category.name)
        if key:
            user_by_key.setdefault(key, category.id)

    resolved: dict[str, uuid.UUID] = {}
    created_any = False

    for category in categories:
        if category.uid not in used_uids:
            continue

        deterministic_id = _record_id(user_id, source, "category", category.uid)
        key = _normalize_category_key(category.name)

        # 1. Reuse an exact deterministic ID from an earlier import of this source.
        if deterministic_id in user_by_id:
            resolved[category.uid] = deterministic_id
            continue

        # 2. Match active built-in categories by exact normalized name or code.
        if key and key in builtin_by_key:
            resolved[category.uid] = builtin_by_key[key]
            continue

        # 3. Match the user's existing active custom categories by normalized name.
        if key and key in user_by_key:
            resolved[category.uid] = user_by_key[key]
            continue

        # 4. Match common external-app aliases to active built-in categories.
        alias_code = _BUILTIN_CATEGORY_ALIASES.get(key) if key else None
        if alias_code and alias_code in builtin_by_code:
            resolved[category.uid] = builtin_by_code[alias_code]
            continue

        # 5. Otherwise create a single custom category and cache it for this batch.
        session.add(
            Category(
                id=deterministic_id,
                user_id=user_id,
                scope=CategoryScope.TRANSACTION,
                code=f"IMPORT_{deterministic_id.hex.upper()}",
                name=category.name,
                is_custom=True,
            )
        )
        created_any = True
        resolved[category.uid] = deterministic_id
        user_by_id[deterministic_id] = deterministic_id
        if key:
            user_by_key.setdefault(key, deterministic_id)

    if created_any:
        session.flush()
    return resolved


def preview_external_import(
    session: Session,
    user_id: uuid.UUID,
    plan: ExternalImportPlan,
    skipped: int,
    *,
    detected_format: str | None = None,
    ai_categorized_count: int = 0,
) -> ExternalImportPreview:
    ids = _expense_ids(user_id, plan)
    existing = _known_expenses(session, user_id, ids)
    new_expenses = [
        expense
        for expense, expense_id in zip(plan.expenses, ids, strict=True)
        if expense_id not in existing
    ]
    totals = defaultdict(Decimal)
    for expense in new_expenses:
        totals[expense.currency] += expense.amount
    uncategorized_count = sum(1 for expense in new_expenses if expense.category_uid is None)

    return ExternalImportPreview(
        plan=plan,
        already_imported=len(existing),
        skipped=skipped,
        totals=dict(sorted(totals.items())),
        samples=new_expenses[:5],
        detected_format=detected_format,
        ai_categorized_count=ai_categorized_count,
        uncategorized_count=uncategorized_count,
    )


def save_external_import(
    session: Session, user_id: uuid.UUID, plan: ExternalImportPlan
) -> ExternalImportResult:
    # Serialize imports per account so a simultaneous retry observes committed rows.
    session.exec(select(User.id).where(User.id == user_id).with_for_update()).one()
    ids = _expense_ids(user_id, plan)
    existing = _known_expenses(session, user_id, ids)
    new_expenses = [
        (expense, expense_id)
        for expense, expense_id in zip(plan.expenses, ids, strict=True)
        if expense_id not in existing
    ]
    used_categories = {expense.category_uid for expense, _ in new_expenses if expense.category_uid}
    category_ids = _resolve_import_categories(
        session,
        user_id=user_id,
        source=plan.source,
        categories=plan.categories,
        used_uids=used_categories,
    )

    for expense, expense_id in new_expenses:
        time_zone = dt.timezone(dt.timedelta(minutes=expense.utc_offset_minutes))
        occurred_at = dt.datetime.combine(expense.day, dt.time(12), tzinfo=time_zone)
        session.add(
            Transaction(
                id=expense_id,
                user_id=user_id,
                created_by_user_id=user_id,
                owner_user_id=user_id,
                source=TransactionSource.IMPORTED,
                status="CONFIRMED",
                occurred_at=occurred_at.astimezone(dt.UTC),
                amount_total=expense.amount,
                currency=expense.currency,
                merchant_name=expense.description,
                category_id=category_ids.get(expense.category_uid)
                if expense.category_uid
                else None,
            )
        )
    session.commit()
    return ExternalImportResult(imported=len(new_expenses), already_imported=len(existing))
