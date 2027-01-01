"""Per-user hourly and daily quota enforcement for LLM-backed import previews.

Protects LLM provider quotas against authenticated abuse via rotating IPs
(where IP-based slowapi rate limiting alone is insufficient). Uses an atomic
Redis Lua script when Redis is available, with a thread-safe in-memory
fallback so single-pod protection remains active if Redis is unreachable.
"""

from __future__ import annotations

import logging
import math
import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass
from typing import Any

from app.core.config import app_settings
from app.core.redis import get_redis

logger = logging.getLogger(__name__)

_HOUR_SECONDS = 3600
_DAY_SECONDS = 86_400

# Atomic check-and-increment Lua script:
# KEYS[1] = hourly key, KEYS[2] = daily key
# ARGV[1] = hourly_limit, ARGV[2] = daily_limit, ARGV[3] = hour_ttl, ARGV[4] = day_ttl
# Returns: {allowed (1|0), exceeded_window ("hour"|"day"|""), retry_after_seconds, hour_count, day_count}
_CONSUME_QUOTA_LUA = """
local hour_key = KEYS[1]
local day_key = KEYS[2]
local hour_limit = tonumber(ARGV[1])
local day_limit = tonumber(ARGV[2])
local hour_ttl_cfg = tonumber(ARGV[3])
local day_ttl_cfg = tonumber(ARGV[4])

local hour_count = tonumber(redis.call('GET', hour_key) or '0')
local day_count = tonumber(redis.call('GET', day_key) or '0')

if hour_limit > 0 and hour_count >= hour_limit then
    local ttl = redis.call('TTL', hour_key)
    if ttl < 1 then ttl = hour_ttl_cfg end
    return {0, 'hour', ttl, hour_count, day_count}
end

if day_limit > 0 and day_count >= day_limit then
    local ttl = redis.call('TTL', day_key)
    if ttl < 1 then ttl = day_ttl_cfg end
    return {0, 'day', ttl, hour_count, day_count}
end

if hour_limit > 0 then
    hour_count = redis.call('INCR', hour_key)
    if hour_count == 1 then
        redis.call('EXPIRE', hour_key, hour_ttl_cfg)
    end
end

if day_limit > 0 then
    day_count = redis.call('INCR', day_key)
    if day_count == 1 then
        redis.call('EXPIRE', day_key, day_ttl_cfg)
    end
end

return {1, '', 0, hour_count, day_count}
"""


@dataclass(frozen=True, slots=True)
class AIImportQuotaDecision:
    """Outcome of a per-user AI import preview quota check."""

    allowed: bool
    window: str | None = None
    retry_after_seconds: int = 0
    hourly_used: int = 0
    daily_used: int = 0
    hourly_limit: int = 0
    daily_limit: int = 0


class AIImportQuotaExceededError(Exception):
    """Raised when a user exceeds their hourly or daily AI import preview quota."""

    def __init__(self, decision: AIImportQuotaDecision) -> None:
        self.decision = decision
        super().__init__(
            f"AI import preview {decision.window} quota exceeded; retry after "
            f"{decision.retry_after_seconds}s"
        )


_local_lock = threading.Lock()
_local_events: dict[uuid.UUID, deque[float]] = {}


def reset_local_ai_import_quota() -> None:
    """Clear in-memory fallback quota buckets (primarily for deterministic tests)."""

    with _local_lock:
        _local_events.clear()


def _consume_local_quota(
    user_id: uuid.UUID,
    *,
    hourly_limit: int,
    daily_limit: int,
    now_monotonic: float | None = None,
) -> AIImportQuotaDecision:
    now = now_monotonic if now_monotonic is not None else time.monotonic()
    day_cutoff = now - _DAY_SECONDS
    hour_cutoff = now - _HOUR_SECONDS

    with _local_lock:
        bucket = _local_events.setdefault(user_id, deque())
        while bucket and bucket[0] <= day_cutoff:
            bucket.popleft()

        daily_count = len(bucket)
        hourly_timestamps = [ts for ts in bucket if ts > hour_cutoff]
        hourly_count = len(hourly_timestamps)

        if hourly_limit > 0 and hourly_count >= hourly_limit:
            retry_after = max(1, math.ceil(hourly_timestamps[0] + _HOUR_SECONDS - now))
            return AIImportQuotaDecision(
                allowed=False,
                window="hour",
                retry_after_seconds=retry_after,
                hourly_used=hourly_count,
                daily_used=daily_count,
                hourly_limit=hourly_limit,
                daily_limit=daily_limit,
            )

        if daily_limit > 0 and daily_count >= daily_limit:
            retry_after = max(1, math.ceil(bucket[0] + _DAY_SECONDS - now))
            return AIImportQuotaDecision(
                allowed=False,
                window="day",
                retry_after_seconds=retry_after,
                hourly_used=hourly_count,
                daily_used=daily_count,
                hourly_limit=hourly_limit,
                daily_limit=daily_limit,
            )

        bucket.append(now)
        # Prevent unbounded dict growth across many transient accounts.
        if len(_local_events) > 10_000:
            stale_keys = [
                uid for uid, dq in _local_events.items() if not dq or dq[-1] <= day_cutoff
            ]
            for uid in stale_keys:
                _local_events.pop(uid, None)

        return AIImportQuotaDecision(
            allowed=True,
            hourly_used=hourly_count + 1,
            daily_used=daily_count + 1,
            hourly_limit=hourly_limit,
            daily_limit=daily_limit,
        )


async def consume_ai_import_quota(
    user_id: uuid.UUID,
    *,
    redis_client: Any | None = None,
) -> AIImportQuotaDecision:
    """Atomically check and consume one AI import preview slot for ``user_id``."""

    hourly_limit = app_settings.AI_IMPORT_PREVIEW_HOURLY_LIMIT
    daily_limit = app_settings.AI_IMPORT_PREVIEW_DAILY_LIMIT
    if hourly_limit <= 0 and daily_limit <= 0:
        return AIImportQuotaDecision(allowed=True, hourly_limit=0, daily_limit=0)

    hour_key = f"ai_import_quota:hour:{user_id}"
    day_key = f"ai_import_quota:day:{user_id}"

    try:
        client = redis_client if redis_client is not None else get_redis()
        result = await client.eval(
            _CONSUME_QUOTA_LUA,
            2,
            hour_key,
            day_key,
            hourly_limit,
            daily_limit,
            _HOUR_SECONDS,
            _DAY_SECONDS,
        )
        allowed = bool(int(result[0]))
        raw_window = result[1]
        if isinstance(raw_window, bytes):
            raw_window = raw_window.decode("utf-8")
        window = str(raw_window) or None
        retry_after = max(0, int(result[2]))
        hourly_used = int(result[3])
        daily_used = int(result[4])
        decision = AIImportQuotaDecision(
            allowed=allowed,
            window=window,
            retry_after_seconds=retry_after,
            hourly_used=hourly_used,
            daily_used=daily_used,
            hourly_limit=hourly_limit,
            daily_limit=daily_limit,
        )
    except Exception as exc:
        logger.warning(
            "Redis unavailable for AI import quota; falling back to local per-user limiter.",
            extra={
                "service": "api",
                "event": "ai_import_quota_redis_fallback",
                "user_id": str(user_id),
                "error_type": type(exc).__name__,
            },
        )
        decision = _consume_local_quota(
            user_id,
            hourly_limit=hourly_limit,
            daily_limit=daily_limit,
        )

    if not decision.allowed:
        raise AIImportQuotaExceededError(decision)
    return decision
