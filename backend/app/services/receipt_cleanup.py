"""Cleanup service for orphaned unconfirmed CREATED receipt uploads.

When a client calls ``POST /v1/receipts`` and uploads a file directly via
presigned PUT without ever calling ``confirm-upload``, the S3/MinIO object and
``CREATED`` receipt row would otherwise remain indefinitely. This service
safely deletes stale unconfirmed objects from storage first, then removes the
corresponding database rows.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass

from botocore.exceptions import ClientError
from sqlmodel import Session, select

from app.core.minio import delete_object
from app.models.receipts.receipt import Receipt
from app.models.receipts.receipt_extraction import ReceiptExtraction
from app.models.shared.enums import ReceiptStatus
from app.models.transactions.transaction import Transaction

logger = logging.getLogger(__name__)

_NOT_FOUND_S3_CODES = frozenset({"NoSuchKey", "404", "NotFound"})


@dataclass(frozen=True, slots=True)
class OrphanReceiptCleanupStats:
    """Counts recorded by a single orphan receipt cleanup sweep."""

    scanned: int = 0
    deleted: int = 0
    skipped_referenced: int = 0
    storage_errors: int = 0


def _is_not_found_client_error(exc: ClientError) -> bool:
    error = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
    code = str(error.get("Code", "")).strip()
    return code in _NOT_FOUND_S3_CODES


def _is_older_than_cutoff(created_at: dt.datetime, cutoff_utc: dt.datetime) -> bool:
    if created_at.tzinfo is None:
        return created_at <= cutoff_utc.replace(tzinfo=None)
    return created_at.astimezone(dt.UTC) <= cutoff_utc


def cleanup_orphaned_created_receipts(
    session: Session,
    *,
    older_than_hours: int = 24,
    batch_limit: int = 100,
    now: dt.datetime | None = None,
) -> OrphanReceiptCleanupStats:
    """Delete stale unconfirmed ``CREATED`` receipts from object storage and DB.

    Deletes the object from S3/MinIO before deleting the DB row so transient
    storage failures never strand an untracked object in the bucket.
    """

    effective_now = (now or dt.datetime.now(dt.UTC)).astimezone(dt.UTC)
    cutoff_utc = effective_now - dt.timedelta(hours=max(1, older_than_hours))

    candidates = session.exec(
        select(Receipt)
        .where(
            Receipt.status == ReceiptStatus.CREATED,
            Receipt.uploaded_at.is_(None),
        )
        .order_by(Receipt.created_at.asc())
        .limit(max(1, batch_limit) * 2)
    ).all()

    stale_receipts = [
        receipt for receipt in candidates if _is_older_than_cutoff(receipt.created_at, cutoff_utc)
    ][: max(1, batch_limit)]

    if not stale_receipts:
        return OrphanReceiptCleanupStats()

    receipt_ids = [receipt.id for receipt in stale_receipts]
    referenced_by_tx = set(
        session.exec(
            select(Transaction.receipt_id).where(Transaction.receipt_id.in_(receipt_ids))
        ).all()
    )
    referenced_by_extraction = set(
        session.exec(
            select(ReceiptExtraction.receipt_id).where(
                ReceiptExtraction.receipt_id.in_(receipt_ids)
            )
        ).all()
    )
    referenced_ids = referenced_by_tx | referenced_by_extraction

    deleted = 0
    skipped_referenced = 0
    storage_errors = 0

    for receipt in stale_receipts:
        if receipt.id in referenced_ids:
            skipped_referenced += 1
            continue

        if receipt.storage_key:
            try:
                delete_object(receipt.storage_key, bucket=receipt.storage_bucket)
            except ClientError as exc:
                if not _is_not_found_client_error(exc):
                    storage_errors += 1
                    logger.warning(
                        "Skipping DB cleanup for orphaned receipt %s after S3 error.",
                        receipt.id,
                        extra={
                            "service": "worker",
                            "event": "orphan_receipt_storage_delete_failed",
                            "receipt_id": str(receipt.id),
                            "error_type": type(exc).__name__,
                        },
                    )
                    continue
            except Exception as exc:
                storage_errors += 1
                logger.warning(
                    "Skipping DB cleanup for orphaned receipt %s after storage error.",
                    receipt.id,
                    extra={
                        "service": "worker",
                        "event": "orphan_receipt_storage_delete_failed",
                        "receipt_id": str(receipt.id),
                        "error_type": type(exc).__name__,
                    },
                )
                continue

        session.delete(receipt)
        session.commit()
        deleted += 1

    stats = OrphanReceiptCleanupStats(
        scanned=len(stale_receipts),
        deleted=deleted,
        skipped_referenced=skipped_referenced,
        storage_errors=storage_errors,
    )
    if stats.deleted > 0 or stats.storage_errors > 0:
        logger.info(
            "Orphan receipt cleanup completed: scanned=%d deleted=%d skipped=%d storage_errors=%d",
            stats.scanned,
            stats.deleted,
            stats.skipped_referenced,
            stats.storage_errors,
            extra={
                "service": "worker",
                "event": "orphan_receipt_cleanup_completed",
                "scanned": stats.scanned,
                "deleted": stats.deleted,
                "skipped_referenced": stats.skipped_referenced,
                "storage_errors": stats.storage_errors,
            },
        )
    return stats
