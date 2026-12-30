"""Read OFX 1.x (SGML), OFX 2.x (XML), and QFX bank statements.

Zero external XML/SGML parsing dependencies: parses standard bank and credit
card statement blocks deterministically with strict entity/DTD rejection and
FITID-based deduplication across overlapping statement downloads.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from app.schemas.external_import import MAX_IMPORT_EXPENSES, ImportCategory, ImportExpense
from app.services.data_import.money_manager import BackupLimitError, BackupReadError

_MAX_AMOUNT = Decimal("9999999999.99")
_WHITESPACE_RE = re.compile(r"\s+")
_STATEMENT_BLOCK_RE = re.compile(
    r"<(?:STMTRS|CCSTMTRS)\b[^>]*>(.*?)</(?:STMTRS|CCSTMTRS)>",
    re.DOTALL | re.IGNORECASE,
)
_STMTTRN_CLOSED_RE = re.compile(
    r"<STMTTRN\b[^>]*>(.*?)</STMTTRN>",
    re.DOTALL | re.IGNORECASE,
)
_STMTTRN_SPLIT_RE = re.compile(r"<STMTTRN\b[^>]*>", re.IGNORECASE)
_XML_ENCODING_RE = re.compile(r'encoding=["\']([^"\']+)["\']', re.IGNORECASE)
_OFX_CHARSET_RE = re.compile(r"^CHARSET\s*:\s*([^\r\n]+)", re.IGNORECASE | re.MULTILINE)
_OFX_ENCODING_RE = re.compile(r"^ENCODING\s*:\s*([^\r\n]+)", re.IGNORECASE | re.MULTILINE)
_CURRENCY_CODE_RE = re.compile(r"^[A-Z]{3}$")

_NON_EXPENSE_TRNTYPES = {
    "CREDIT",
    "DEP",
    "DIRECTDEP",
    "INT",
    "DIV",
    "XFER",
}


@dataclass(frozen=True, slots=True)
class OfxReadResult:
    """Parsed OFX/QFX expenses, skipped count, and detected format (`ofx` or `qfx`)."""

    categories: list[ImportCategory]
    expenses: list[ImportExpense]
    skipped: int
    detected_format: str


def _decode_ofx_bytes(file_bytes: bytes) -> str:
    if not file_bytes or b"\x00" in file_bytes[:4096]:
        raise BackupReadError("Binary or empty OFX payload")

    header_probe = file_bytes[:2048].decode("latin-1", errors="ignore")
    upper_probe = header_probe.upper()
    if "<!DOCTYPE" in upper_probe or "<!ENTITY" in upper_probe:
        raise BackupReadError("Unsafe XML DTD/entity declaration in OFX")

    candidates: list[str] = []
    xml_enc = _XML_ENCODING_RE.search(header_probe)
    if xml_enc:
        candidates.append(xml_enc.group(1).strip())

    ofx_enc = _OFX_ENCODING_RE.search(header_probe)
    ofx_charset = _OFX_CHARSET_RE.search(header_probe)
    if ofx_enc and ofx_enc.group(1).strip().upper() == "UTF-8":
        candidates.append("utf-8")
    if ofx_charset:
        cs = ofx_charset.group(1).strip().upper()
        if cs in {"1252", "WINDOWS-1252"}:
            candidates.append("cp1252")
        elif cs in {"ISO-8859-1", "8859-1"}:
            candidates.append("latin-1")
        elif cs in {"UTF-8", "UTF8"}:
            candidates.append("utf-8")

    candidates.extend(("utf-8-sig", "utf-8", "cp1252", "latin-1"))

    seen: set[str] = set()
    for encoding in candidates:
        key = encoding.lower()
        if key in seen:
            continue
        seen.add(key)
        try:
            text = file_bytes.decode(encoding)
            if "<OFX" not in text.upper() and "<STMTTRN" not in text.upper():
                raise BackupReadError("Not an OFX/QFX document")
            return text
        except (UnicodeDecodeError, LookupError):
            continue
    raise BackupReadError("Could not decode OFX/QFX file")


def _extract_tag(block: str, tag: str) -> str | None:
    """Extract the text value of an SGML or XML leaf tag."""

    # Match XML closed tag first: <TAG>value</TAG>
    xml_pattern = re.compile(
        rf"<{tag}\b[^>]*>([^<]*)</{tag}>",
        re.IGNORECASE | re.DOTALL,
    )
    match = xml_pattern.search(block)
    if match:
        value = html.unescape(match.group(1)).strip()
        return value or None

    # Fallback to OFX 1.x SGML unclosed leaf tag: <TAG>value\n<NEXTTAG>
    sgml_pattern = re.compile(
        rf"<{tag}\b[^>]*>([^\r\n<]+)",
        re.IGNORECASE,
    )
    match = sgml_pattern.search(block)
    if match:
        value = html.unescape(match.group(1)).strip()
        return value or None

    return None


def _parse_ofx_date(raw: str | None) -> dt.date | None:
    if not raw:
        return None
    digits = re.match(r"^(\d{8})", raw.strip())
    if not digits:
        return None
    yyyymmdd = digits.group(1)
    try:
        parsed = dt.date(int(yyyymmdd[0:4]), int(yyyymmdd[4:6]), int(yyyymmdd[6:8]))
    except ValueError:
        return None
    if 1900 <= parsed.year <= 9998:
        return parsed
    return None


def _parse_ofx_amount(raw: str | None) -> Decimal | None:
    if not raw:
        return None
    cleaned = raw.strip().replace("\u00a0", "").replace(" ", "").replace("\u2212", "-")
    if "," in cleaned and "." not in cleaned:
        cleaned = cleaned.replace(",", ".")
    elif "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        return None


def _parse_currency(raw: str | None) -> str | None:
    if not raw:
        return None
    cleaned = raw.strip().upper()
    if _CURRENCY_CODE_RE.fullmatch(cleaned):
        return cleaned
    return None


def _build_ofx_description(name: str | None, memo: str | None) -> str | None:
    clean_name = _WHITESPACE_RE.sub(" ", (name or "").strip())
    clean_memo = _WHITESPACE_RE.sub(" ", (memo or "").strip())
    if clean_name and clean_memo:
        if clean_memo.casefold() in clean_name.casefold():
            return clean_name[:255]
        if clean_name.casefold() in clean_memo.casefold():
            return clean_memo[:255]
        return f"{clean_name} — {clean_memo}"[:255]
    combined = clean_name or clean_memo
    return combined[:255] if combined else None


def _extract_stmttrn_blocks(statement_body: str) -> list[str]:
    closed = _STMTTRN_CLOSED_RE.findall(statement_body)
    if closed:
        return closed

    # Handle rare OFX 1.x files that omit </STMTTRN>.
    parts = _STMTTRN_SPLIT_RE.split(statement_body)
    if len(parts) <= 1:
        return []
    blocks: list[str] = []
    for part in parts[1:]:
        end_idx = re.search(r"</(?:BANKTRANLIST|STMTRS|CCSTMTRS|OFX)>", part, re.IGNORECASE)
        blocks.append(part[: end_idx.start()] if end_idx else part)
    return blocks


def read_ofx_expenses(
    file_bytes: bytes,
    *,
    default_currency: str = "EUR",
) -> OfxReadResult:
    """Parse an OFX or QFX bank statement into normalized expenses."""

    text = _decode_ofx_bytes(file_bytes)
    upper_text = text.upper()
    if "<!DOCTYPE" in upper_text or "<!ENTITY" in upper_text:
        raise BackupReadError("Unsafe XML DTD/entity declaration in OFX")

    fallback_currency = _parse_currency(default_currency) or "EUR"
    detected_format = "qfx" if ("<INTU.BID>" in upper_text or "<INTU.USERID>" in upper_text) else "ofx"

    statement_blocks = _STATEMENT_BLOCK_RE.findall(text)
    if not statement_blocks:
        statement_blocks = [text]

    expenses: list[ImportExpense] = []
    seen_uids: set[str] = set()
    occurrence_counter: dict[tuple[str, str, str, str], int] = defaultdict(int)
    skipped = 0
    total_seen = 0

    for stmt_block in statement_blocks:
        stmt_currency = _parse_currency(_extract_tag(stmt_block, "CURDEF")) or fallback_currency
        acct_id = _extract_tag(stmt_block, "ACCTID") or ""
        acct_hash = (
            hashlib.sha256(acct_id.strip().encode("utf-8")).hexdigest()[:12] if acct_id.strip() else "default"
        )

        trn_blocks = _extract_stmttrn_blocks(stmt_block)
        for trn in trn_blocks:
            total_seen += 1
            if total_seen > MAX_IMPORT_EXPENSES:
                raise BackupLimitError("OFX statement exceeds maximum transaction limit")

            trn_type = (_extract_tag(trn, "TRNTYPE") or "").strip().upper()
            if trn_type in _NON_EXPENSE_TRNTYPES:
                skipped += 1
                continue

            signed_amount = _parse_ofx_amount(_extract_tag(trn, "TRNAMT"))
            if signed_amount is None or signed_amount >= 0:
                skipped += 1
                continue

            quantized = abs(signed_amount).quantize(Decimal("0.01"))
            if quantized <= 0 or quantized > _MAX_AMOUNT:
                skipped += 1
                continue

            day = _parse_ofx_date(
                _extract_tag(trn, "DTPOSTED") or _extract_tag(trn, "DTUSER")
            )
            if day is None:
                skipped += 1
                continue

            currency = (
                _parse_currency(_extract_tag(trn, "CURSYM"))
                or stmt_currency
            )
            name = _extract_tag(trn, "NAME")
            memo = _extract_tag(trn, "MEMO")
            description = _build_ofx_description(name, memo)

            fitid = _extract_tag(trn, "FITID")
            if fitid:
                digest = hashlib.sha256(
                    f"fitid|{acct_hash}|{fitid.strip()}".encode()
                ).hexdigest()[:24]
                uid = f"ofx-{digest}"
                if uid in seen_uids:
                    skipped += 1
                    continue
            else:
                norm_desc = _WHITESPACE_RE.sub(" ", (description or "").strip().casefold())
                fp_key = (day.isoformat(), f"{quantized:.2f}", currency, norm_desc)
                occurrence = occurrence_counter[fp_key]
                occurrence_counter[fp_key] += 1
                digest = hashlib.sha256(
                    f"{acct_hash}|{day.isoformat()}|{quantized:.2f}|{currency}|{norm_desc}|{occurrence}".encode()
                ).hexdigest()[:24]
                uid = f"ofx-{digest}"

            seen_uids.add(uid)
            expenses.append(
                ImportExpense(
                    uid=uid,
                    day=day,
                    amount=quantized,
                    currency=currency,
                    description=description,
                    category_uid=None,
                )
            )

    if not expenses and skipped == 0:
        raise BackupReadError("OFX/QFX statement contained no transactions")

    expenses.sort(key=lambda item: (item.day, item.uid), reverse=True)
    return OfxReadResult(
        categories=[],
        expenses=expenses,
        skipped=skipped,
        detected_format=detected_format,
    )
