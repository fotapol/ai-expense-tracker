"""Read generic CSV and bank statement exports as normalized expense history."""

from __future__ import annotations

import csv
import datetime as dt
import hashlib
import io
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.schemas.external_import import (
    MAX_IMPORT_EXPENSES,
    ImportCategory,
    ImportExpense,
)
from app.services.data_import.money_manager import BackupLimitError, BackupReadError

_MAX_AMOUNT = Decimal("9999999999.99")
_HEADER_SCAN_LIMIT = 10
_CURRENCY_RE = re.compile(r"\b([A-Z]{3})\b")
_HEADER_CURRENCY_RE = re.compile(r"\(([A-Z]{3})\)")
_NON_ALNUM_RE = re.compile(r"[^\w]+", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")

_SYMBOL_TO_CURRENCY: dict[str, str] = {
    "€": "EUR",
    "$": "USD",
    "£": "GBP",
    "¥": "JPY",
    "₽": "RUB",
    "₴": "UAH",
    "₺": "TRY",
    "₹": "INR",
    "₩": "KRW",
    "zł": "PLN",
    "kr": "SEK",
}

_DATE_HEADERS = {
    "date",
    "day",
    "booking_date",
    "started_date",
    "completed_date",
    "transaction_date",
    "value_date",
    "posted_date",
    "payment_date",
    "created_at",
    "timestamp",
    "time",
    "datum",
    "buchungstag",
    "valutadatum",
    "дата",
    "fecha",
    "data",
    "tarih",
    "날짜",
    "日付",
    "日期",
}

_DESCRIPTION_HEADERS = {
    "description",
    "merchant",
    "merchant_name",
    "partner_name",
    "payee",
    "counterparty",
    "target_name",
    "name",
    "title",
    "memo",
    "note",
    "notes",
    "comment",
    "details",
    "reference",
    "payment_reference",
    "verwendungszweck",
    "empfanger",
    "empfänger",
    "libelle",
    "libellé",
    "opis",
    "описание",
    "получатель",
    "название",
    "concepto",
    "descrizione",
}

_AMOUNT_HEADERS = {
    "amount",
    "value",
    "sum",
    "total",
    "price",
    "money",
    "betrag",
    "montant",
    "importe",
    "importo",
    "kwota",
    "iznos",
    "сумма",
    "сума",
    "tutar",
}

_DEBIT_HEADERS = {
    "debit",
    "withdrawal",
    "withdrawals",
    "outflow",
    "paid_out",
    "expense",
    "expenses",
    "spent",
    "charge",
    "money_out",
    "ausgabe",
    "расход",
    "витрата",
}

_CREDIT_HEADERS = {
    "credit",
    "deposit",
    "deposits",
    "inflow",
    "paid_in",
    "income",
    "received",
    "money_in",
    "einnahme",
    "доход",
    "дохід",
}

_CURRENCY_HEADERS = {
    "currency",
    "currency_code",
    "curr",
    "ccy",
    "source_currency",
    "target_currency",
    "valuta",
    "валюта",
    "wahrung",
    "währung",
    "devise",
    "moneda",
    "waluta",
    "para_birimi",
}

_CATEGORY_HEADERS = {
    "category",
    "categories",
    "main_category",
    "kategorie",
    "категория",
    "категорія",
    "kategorija",
    "categorie",
    "catégorie",
    "categoria",
    "categoría",
    "kategoria",
    "kategori",
}

_TYPE_HEADERS = {
    "type",
    "transaction_type",
    "direction",
    "kind",
    "flow",
    "in_out",
    "debit_credit",
}

_STATE_HEADERS = {"state", "status"}

_SKIP_STATE_VALUES = {
    "failed",
    "reverted",
    "declined",
    "canceled",
    "cancelled",
    "pending",
    "rejected",
    "reversed",
}

_INCOME_OR_TRANSFER_TYPES = {
    "income",
    "credit",
    "in",
    "deposit",
    "topup",
    "top_up",
    "top-up",
    "salary",
    "refund",
    "transfer",
    "exchange",
    "savings",
    "atm_deposit",
    "interest",
    "dividend",
    "cashback",
}

_EXPENSE_TYPES = {
    "expense",
    "debit",
    "out",
    "payment",
    "card_payment",
    "card payment",
    "purchase",
    "withdrawal",
    "fee",
    "direct_debit",
    "direct debit",
    "outgoing_transfer",
    "pos",
}


@dataclass(frozen=True, slots=True)
class CsvReadResult:
    """Parsed CSV expenses, categories, skipped row count, and detected preset."""

    categories: list[ImportCategory]
    expenses: list[ImportExpense]
    skipped: int
    detected_format: str


@dataclass(frozen=True, slots=True)
class _ColumnMap:
    date_idx: int
    description_indices: tuple[int, ...]
    amount_idx: int | None
    debit_idx: int | None
    credit_idx: int | None
    currency_idx: int | None
    category_idx: int | None
    type_idx: int | None
    state_idx: int | None
    header_currency: str | None
    detected_format: str


def _normalize_header(raw: str) -> str:
    cleaned = raw.strip().lstrip("\ufeff").casefold()
    # Remove trailing currency suffix like "(eur)" before normalizing token.
    without_currency = re.sub(r"\s*\([a-z]{3}\)\s*$", "", cleaned)
    return _NON_ALNUM_RE.sub("_", without_currency).strip("_")


def _decode_csv_bytes(file_bytes: bytes) -> str:
    if not file_bytes or b"\x00" in file_bytes[:4096]:
        raise BackupReadError("Binary or empty CSV payload")
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return file_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise BackupReadError("Could not decode CSV file")


def _detect_delimiter(sample_lines: list[str]) -> str:
    candidates = (",", ";", "\t", "|")
    best_delimiter = ","
    best_score = -1

    for delimiter in candidates:
        counts = []
        for line in sample_lines[:15]:
            if not line.strip():
                continue
            try:
                parsed = next(csv.reader([line], delimiter=delimiter))
            except csv.Error:
                continue
            counts.append(len(parsed))
        if not counts or max(counts) < 2:
            continue
        consistent_rows = sum(1 for c in counts if c == counts[0])
        score = consistent_rows * 100 + max(counts)
        if score > best_score:
            best_score = score
            best_delimiter = delimiter

    return best_delimiter


def _detect_preset(normalized_headers: list[str], raw_headers: list[str]) -> str:
    header_set = set(normalized_headers)
    if {"started_date", "description", "amount", "currency", "state"} <= header_set:
        return "revolut"
    if {"booking_date", "partner_name"} <= header_set or any(
        "amount (" in h.lower() and "partner name" in " ".join(raw_headers).lower()
        for h in raw_headers
    ):
        return "n26"
    if {"direction", "source_currency"} <= header_set or (
        {"date", "amount", "currency", "merchant"} <= header_set and "transferwise_id" in header_set
    ):
        return "wise"
    if {"date", "name", "type", "category", "amount", "currency"} <= header_set and (
        "transaction_id" in header_set or "local_amount" in header_set
    ):
        return "monzo"
    return "generic_csv"


def _match_columns(raw_headers: list[str]) -> _ColumnMap | None:
    normalized = [_normalize_header(h) for h in raw_headers]
    date_idx: int | None = None
    description_indices: list[int] = []
    amount_idx: int | None = None
    debit_idx: int | None = None
    credit_idx: int | None = None
    currency_idx: int | None = None
    category_idx: int | None = None
    type_idx: int | None = None
    state_idx: int | None = None
    header_currency: str | None = None

    # Prefer Completed Date over Started Date if both exist; otherwise first match.
    for idx, norm in enumerate(normalized):
        if norm in _DATE_HEADERS and (
            date_idx is None or norm in {"booking_date", "date", "transaction_date"}
        ):
            date_idx = idx
        if norm in _DESCRIPTION_HEADERS:
            description_indices.append(idx)
        if norm in _AMOUNT_HEADERS and amount_idx is None:
            amount_idx = idx
            cur_match = _HEADER_CURRENCY_RE.search(raw_headers[idx].upper())
            if cur_match:
                header_currency = cur_match.group(1)
        elif norm in _DEBIT_HEADERS and debit_idx is None:
            debit_idx = idx
            cur_match = _HEADER_CURRENCY_RE.search(raw_headers[idx].upper())
            if cur_match and header_currency is None:
                header_currency = cur_match.group(1)
        elif norm in _CREDIT_HEADERS and credit_idx is None:
            credit_idx = idx
        elif norm in _CURRENCY_HEADERS and currency_idx is None:
            currency_idx = idx
        elif norm in _CATEGORY_HEADERS and category_idx is None:
            category_idx = idx
        elif norm in _TYPE_HEADERS and type_idx is None:
            type_idx = idx
        elif norm in _STATE_HEADERS and state_idx is None:
            state_idx = idx

    if date_idx is None or (amount_idx is None and debit_idx is None):
        return None

    # Order description columns so merchant/partner/description come before note/reference.
    priority = {
        "merchant": 0,
        "merchant_name": 0,
        "partner_name": 0,
        "description": 1,
        "payee": 1,
        "counterparty": 1,
        "name": 2,
        "title": 2,
        "target_name": 2,
    }
    description_indices.sort(key=lambda i: (priority.get(normalized[i], 5), i))

    return _ColumnMap(
        date_idx=date_idx,
        description_indices=tuple(description_indices),
        amount_idx=amount_idx,
        debit_idx=debit_idx,
        credit_idx=credit_idx,
        currency_idx=currency_idx,
        category_idx=category_idx,
        type_idx=type_idx,
        state_idx=state_idx,
        header_currency=header_currency,
        detected_format=_detect_preset(normalized, raw_headers),
    )


def _infer_slash_date_order(rows: list[list[str]], date_idx: int) -> bool:
    """Return True if DD/MM/YYYY should be preferred over MM/DD/YYYY."""

    dmy_evidence = 0
    mdy_evidence = 0
    slash_re = re.compile(r"^(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\b")
    for row in rows[:500]:
        if date_idx >= len(row):
            continue
        match = slash_re.match(row[date_idx].strip())
        if not match:
            continue
        first, second = int(match.group(1)), int(match.group(2))
        if first > 12 and second <= 12:
            dmy_evidence += 1
        elif second > 12 and first <= 12:
            mdy_evidence += 1
    return dmy_evidence >= mdy_evidence


def _parse_date(raw: str, *, prefer_dmy: bool) -> dt.date | None:
    cleaned = raw.strip()
    if not cleaned:
        return None

    # Handle ISO 8601 date or datetime directly (e.g. 2026-06-18 or 2026-06-18T14:22:00Z).
    iso_head = cleaned[:10]
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", iso_head):
        try:
            parsed = dt.date.fromisoformat(iso_head)
            if 1900 <= parsed.year <= 9998:
                return parsed
        except ValueError:
            pass

    # Strip trailing time portion for common date-time strings.
    date_part = re.split(r"[T\s]+", cleaned, maxsplit=1)[0]

    formats = (
        ("%Y/%m/%d", "%Y.%m.%d", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y", "%m/%d/%Y", "%m-%d-%Y")
        if prefer_dmy
        else ("%Y/%m/%d", "%Y.%m.%d", "%m/%d/%Y", "%m-%d-%Y", "%d.%m.%Y", "%d/%m/%Y", "%d-%m-%Y")
    )
    for fmt in formats:
        try:
            parsed = dt.datetime.strptime(date_part, fmt).date()
            if 1900 <= parsed.year <= 9998:
                return parsed
        except ValueError:
            continue

    for text_fmt in ("%d %b %Y", "%b %d, %Y", "%d %B %Y", "%B %d, %Y"):
        try:
            parsed = dt.datetime.strptime(cleaned, text_fmt).date()
            if 1900 <= parsed.year <= 9998:
                return parsed
        except ValueError:
            continue

    return None


def _parse_amount_and_currency(raw: str) -> tuple[Decimal | None, str | None]:
    text = raw.strip()
    if not text:
        return None, None

    detected_currency: str | None = None
    for symbol, code in _SYMBOL_TO_CURRENCY.items():
        if symbol in text:
            detected_currency = code
            text = text.replace(symbol, "")
            break

    if detected_currency is None:
        code_match = _CURRENCY_RE.search(text.upper())
        if code_match:
            detected_currency = code_match.group(1)
            text = re.sub(r"\b[A-Za-z]{3}\b", "", text)

    text = text.replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    text = text.replace("\u2212", "-")

    negative = False
    if text.startswith("(") and text.endswith(")"):
        negative = True
        text = text[1:-1]
    if text.startswith("-"):
        negative = True
        text = text[1:]
    elif text.startswith("+"):
        text = text[1:]

    if not text:
        return None, detected_currency

    # Normalize decimal vs thousands separators.
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            # European format: 1.234,56
            text = text.replace(".", "").replace(",", ".")
        else:
            # US/UK format: 1,234.56
            text = text.replace(",", "")
    elif "," in text:
        comma_parts = text.split(",")
        if len(comma_parts) == 2 and len(comma_parts[1]) in {1, 2}:
            text = f"{comma_parts[0]}.{comma_parts[1]}"
        else:
            text = text.replace(",", "")

    try:
        value = Decimal(text)
    except InvalidOperation:
        return None, detected_currency

    if negative:
        value = -value
    return value, detected_currency


def _cell(row: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def _parse_currency_code(raw: str) -> str | None:
    cleaned = raw.strip().upper()
    if re.fullmatch(r"[A-Z]{3}", cleaned):
        return cleaned
    for symbol, code in _SYMBOL_TO_CURRENCY.items():
        if cleaned == symbol.upper():
            return code
    return None


def _build_description(row: list[str], indices: tuple[int, ...]) -> str | None:
    for idx in indices:
        value = _WHITESPACE_RE.sub(" ", _cell(row, idx)).strip()
        if value:
            return value[:255]
    return None


def _expense_uid(
    *,
    day: dt.date,
    amount: Decimal,
    currency: str,
    description: str | None,
    occurrence: int,
    uid_prefix: str = "csv",
) -> str:
    normalized_desc = _WHITESPACE_RE.sub(" ", (description or "").strip().casefold())
    raw = f"{day.isoformat()}|{amount:.2f}|{currency}|{normalized_desc}|{occurrence}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]
    return f"{uid_prefix}-{digest}"


def parse_tabular_expenses(
    all_rows: list[list[str]],
    *,
    default_currency: str = "EUR",
    uid_prefix: str = "csv",
    generic_format_name: str = "generic_csv",
) -> CsvReadResult:
    """Parse pre-extracted tabular rows (CSV or Excel) into normalized expenses."""

    fallback_currency = _parse_currency_code(default_currency) or "EUR"
    non_empty_rows = [row for row in all_rows if any(cell.strip() for cell in row)]
    if len(non_empty_rows) < 2:
        raise BackupReadError("Tabular file must contain a header and at least one data row")

    columns: _ColumnMap | None = None
    header_row_idx = -1
    for idx, row in enumerate(non_empty_rows[:_HEADER_SCAN_LIMIT]):
        matched = _match_columns(row)
        if matched is not None:
            columns = matched
            header_row_idx = idx
            break

    if columns is None:
        raise BackupReadError("Could not detect required Date and Amount columns")

    data_rows = non_empty_rows[header_row_idx + 1 :]
    if len(data_rows) > MAX_IMPORT_EXPENSES:
        raise BackupLimitError("Import exceeds maximum row limit")

    prefer_dmy = _infer_slash_date_order(data_rows, columns.date_idx)

    # First pass: inspect signed amounts when using a single Amount column to determine
    # whether this file uses bank-style negatives (-12.50 = expense) or positive-only expenses.
    parsed_signed_amounts: list[tuple[Decimal | None, str | None]] = []
    has_negative = False
    has_positive = False
    if columns.amount_idx is not None:
        for row in data_rows:
            amt, sym_curr = _parse_amount_and_currency(_cell(row, columns.amount_idx))
            parsed_signed_amounts.append((amt, sym_curr))
            if amt is not None:
                if amt < 0:
                    has_negative = True
                elif amt > 0:
                    has_positive = True

    bank_signed_mode = has_negative and has_positive

    expenses: list[ImportExpense] = []
    categories_by_uid: dict[str, ImportCategory] = {}
    occurrence_counter: dict[tuple[str, str, str, str], int] = defaultdict(int)
    skipped = 0

    for row_idx, row in enumerate(data_rows):
        # 1. Skip non-completed states (Revolut/bank pending, failed, reverted).
        if columns.state_idx is not None:
            state_val = _cell(row, columns.state_idx).casefold()
            if state_val in _SKIP_STATE_VALUES:
                skipped += 1
                continue

        # 2. Check explicit transaction type / direction.
        explicit_expense_type = False
        if columns.type_idx is not None:
            type_val = _cell(row, columns.type_idx).casefold().replace(" ", "_")
            if type_val in _INCOME_OR_TRANSFER_TYPES:
                skipped += 1
                continue
            if type_val in _EXPENSE_TYPES:
                explicit_expense_type = True

        # 3. Parse date.
        day = _parse_date(_cell(row, columns.date_idx), prefer_dmy=prefer_dmy)
        if day is None:
            skipped += 1
            continue

        # 4. Parse expense amount & optional inline currency symbol.
        inline_currency: str | None = None
        expense_amount: Decimal | None = None

        if columns.debit_idx is not None and columns.amount_idx is None:
            debit_val, inline_currency = _parse_amount_and_currency(_cell(row, columns.debit_idx))
            if debit_val is None or debit_val == 0:
                skipped += 1
                continue
            expense_amount = abs(debit_val)
        else:
            signed_val, inline_currency = parsed_signed_amounts[row_idx]
            if signed_val is None or signed_val == 0:
                skipped += 1
                continue
            if bank_signed_mode:
                # Bank statement convention: negative = outflow/expense, positive = inflow.
                if signed_val > 0:
                    skipped += 1
                    continue
                expense_amount = abs(signed_val)
            elif signed_val < 0:
                expense_amount = abs(signed_val)
            elif explicit_expense_type or not has_negative:
                expense_amount = signed_val
            else:
                skipped += 1
                continue

        quantized = expense_amount.quantize(Decimal("0.01"))
        if quantized <= 0 or quantized > _MAX_AMOUNT:
            skipped += 1
            continue

        # 5. Resolve currency: cell -> inline symbol -> header currency -> user default.
        currency = (
            _parse_currency_code(_cell(row, columns.currency_idx))
            or inline_currency
            or columns.header_currency
            or fallback_currency
        )

        # 6. Description & optional category.
        description = _build_description(row, columns.description_indices)
        category_uid: str | None = None
        if columns.category_idx is not None:
            raw_cat = _WHITESPACE_RE.sub(" ", _cell(row, columns.category_idx)).strip()[:120]
            if raw_cat:
                cat_key = _NON_ALNUM_RE.sub("_", raw_cat.casefold()).strip("_") or "cat"
                cat_hash = hashlib.sha1(raw_cat.casefold().encode("utf-8")).hexdigest()[:10]
                category_uid = f"{uid_prefix}-cat-{cat_key[:40]}-{cat_hash}"
                categories_by_uid.setdefault(
                    category_uid,
                    ImportCategory(uid=category_uid, name=raw_cat),
                )

        norm_desc = _WHITESPACE_RE.sub(" ", (description or "").strip().casefold())
        fp_key = (day.isoformat(), f"{quantized:.2f}", currency, norm_desc)
        occurrence = occurrence_counter[fp_key]
        occurrence_counter[fp_key] += 1

        uid = _expense_uid(
            day=day,
            amount=quantized,
            currency=currency,
            description=description,
            occurrence=occurrence,
            uid_prefix=uid_prefix,
        )
        expenses.append(
            ImportExpense(
                uid=uid,
                day=day,
                amount=quantized,
                currency=currency,
                description=description,
                category_uid=category_uid,
            )
        )

    if not expenses and skipped == 0:
        raise BackupReadError("Tabular import contained no valid rows")

    detected_format = (
        generic_format_name
        if columns.detected_format == "generic_csv"
        else columns.detected_format
    )

    # Present most recent expenses first for a clean preview.
    expenses.sort(key=lambda item: (item.day, item.uid), reverse=True)
    return CsvReadResult(
        categories=list(categories_by_uid.values()),
        expenses=expenses,
        skipped=skipped,
        detected_format=detected_format,
    )


def read_csv_expenses(
    file_bytes: bytes,
    *,
    default_currency: str = "EUR",
) -> CsvReadResult:
    """Parse a generic CSV or bank statement export into normalized expenses."""

    text = _decode_csv_bytes(file_bytes)
    lines = text.splitlines()
    non_empty_lines = [line for line in lines if line.strip()]
    if len(non_empty_lines) < 2:
        raise BackupReadError("CSV must contain a header and at least one data row")

    delimiter = _detect_delimiter(non_empty_lines)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    all_rows = [row for row in reader if any(cell.strip() for cell in row)]
    return parse_tabular_expenses(
        all_rows,
        default_currency=default_currency,
        uid_prefix="csv",
        generic_format_name="generic_csv",
    )
