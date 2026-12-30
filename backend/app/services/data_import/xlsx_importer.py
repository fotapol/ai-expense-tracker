"""Read Excel (.xlsx) bank statements and spreadsheets as normalized expenses.

Defends against ZIP bombs, XXE/DTD payloads, and sparse sheet DoS before
streaming rows through the shared tabular expense parser.
"""

from __future__ import annotations

import datetime as dt
import io
import math
import zipfile
import zlib
from decimal import Decimal
from typing import Any

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from app.schemas.external_import import MAX_IMPORT_EXPENSES
from app.services.data_import.csv_importer import CsvReadResult, parse_tabular_expenses
from app.services.data_import.money_manager import BackupLimitError, BackupReadError

_MAX_XLSX_UNCOMPRESSED_BYTES = 64 * 1024 * 1024
_MAX_XLSX_MEMBERS = 500
_MAX_XLSX_SHEETS = 10
_MAX_XLSX_COLS = 64
_MAX_XLSX_SCAN_ROWS = MAX_IMPORT_EXPENSES + 50


def _validate_xlsx_archive(file_bytes: bytes) -> None:
    if not file_bytes or not file_bytes.startswith(b"PK\x03\x04"):
        raise BackupReadError("Not a valid XLSX ZIP container")

    try:
        with zipfile.ZipFile(io.BytesIO(file_bytes)) as archive:
            infos = archive.infolist()
            if not infos or len(infos) > _MAX_XLSX_MEMBERS:
                raise BackupLimitError("XLSX archive exceeds member limit")

            names = {info.filename for info in infos}
            if "[Content_Types].xml" not in names:
                raise BackupReadError("Missing OOXML content types manifest")

            total_uncompressed = 0
            for info in infos:
                if info.file_size > _MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise BackupLimitError("XLSX entry exceeds uncompressed size limit")
                total_uncompressed += info.file_size
                if total_uncompressed > _MAX_XLSX_UNCOMPRESSED_BYTES:
                    raise BackupLimitError("XLSX total uncompressed size exceeds limit")

                lower_name = info.filename.lower()
                if lower_name.endswith(".xml") or lower_name.endswith(".rels"):
                    with archive.open(info) as member:
                        raw = member.read(_MAX_XLSX_UNCOMPRESSED_BYTES + 1)
                    if len(raw) > _MAX_XLSX_UNCOMPRESSED_BYTES:
                        raise BackupLimitError("XLSX member expanded beyond size limit")
                    upper_prefix = raw[:8192].upper()
                    if b"<!DOCTYPE" in upper_prefix or b"<!ENTITY" in upper_prefix:
                        raise BackupReadError("Unsafe XML DTD/entity declaration in XLSX")
    except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError) as exc:
        raise BackupReadError("Malformed XLSX archive") from exc


def _stringify_cell(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    if isinstance(value, Decimal):
        if not value.is_finite():
            return ""
        return format(value, "f")
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return format(Decimal(str(value)), "f")
    return str(value).strip()


def read_xlsx_expenses(
    file_bytes: bytes,
    *,
    default_currency: str = "EUR",
) -> CsvReadResult:
    """Parse an Excel (.xlsx) workbook into normalized expenses."""

    _validate_xlsx_archive(file_bytes)

    try:
        workbook = load_workbook(
            io.BytesIO(file_bytes),
            read_only=True,
            data_only=True,
        )
    except (InvalidFileException, zipfile.BadZipFile, KeyError, ValueError, OSError) as exc:
        raise BackupReadError("Could not read XLSX workbook") from exc

    last_error: BackupReadError | None = None
    try:
        sheet_names = workbook.sheetnames[:_MAX_XLSX_SHEETS]
        if not sheet_names:
            raise BackupReadError("XLSX workbook contains no sheets")

        for sheet_name in sheet_names:
            sheet = workbook[sheet_name]
            rows: list[list[str]] = []
            non_empty_count = 0

            for raw_row in sheet.iter_rows(
                min_col=1,
                max_col=_MAX_XLSX_COLS,
                max_row=_MAX_XLSX_SCAN_ROWS + 1,
                values_only=True,
            ):
                cells = [_stringify_cell(cell) for cell in raw_row]
                if not any(cells):
                    continue
                non_empty_count += 1
                if non_empty_count > _MAX_XLSX_SCAN_ROWS:
                    raise BackupLimitError("XLSX sheet exceeds maximum row limit")
                rows.append(cells)

            if len(rows) < 2:
                continue

            try:
                return parse_tabular_expenses(
                    rows,
                    default_currency=default_currency,
                    uid_prefix="xlsx",
                    generic_format_name="excel_xlsx",
                )
            except BackupLimitError:
                raise
            except BackupReadError as exc:
                last_error = exc
                continue
    finally:
        workbook.close()

    raise last_error or BackupReadError("Could not detect required Date and Amount columns in XLSX")
