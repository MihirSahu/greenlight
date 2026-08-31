from __future__ import annotations

import math
from collections.abc import Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime


def retry_after_seconds(
    headers: Mapping[str, str],
    *,
    now: datetime | None = None,
    maximum: int = 3_600,
) -> int | None:
    """Parse Retry-After without allowing an upstream to stall work indefinitely."""

    raw = headers.get("retry-after")
    if raw is None:
        return None
    value = raw.strip()
    try:
        seconds = math.ceil(float(value))
    except ValueError:
        try:
            target = parsedate_to_datetime(value)
            if target.tzinfo is None:
                target = target.replace(tzinfo=UTC)
            current = now or datetime.now(UTC)
            seconds = math.ceil((target - current).total_seconds())
        except (TypeError, ValueError, OverflowError):
            return None
    return min(max(1, seconds), maximum)
