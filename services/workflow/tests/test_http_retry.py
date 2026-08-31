from __future__ import annotations

from datetime import UTC, datetime

from greenlight_workflow.http_retry import retry_after_seconds


def test_retry_after_accepts_seconds_and_caps_untrusted_values() -> None:
    assert retry_after_seconds({"retry-after": "2.2"}) == 3
    assert retry_after_seconds({"retry-after": "99999"}) == 3_600


def test_retry_after_accepts_http_dates() -> None:
    now = datetime(2026, 8, 31, 12, tzinfo=UTC)

    assert (
        retry_after_seconds(
            {"retry-after": "Mon, 31 Aug 2026 12:00:08 GMT"},
            now=now,
        )
        == 8
    )
    assert retry_after_seconds({"retry-after": "invalid"}, now=now) is None
