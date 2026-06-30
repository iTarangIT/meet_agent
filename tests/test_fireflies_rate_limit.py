from datetime import datetime, timezone

import pytest

from meetingops_agent.fireflies import FirefliesRateLimitError, _raise_graphql_errors, _retry_after_from_metadata, transcript_from_fireflies


def test_fireflies_date_millisecond_epoch_is_formatted_readably():
    transcript = transcript_from_fireflies(
        {
            "id": "m1",
            "title": "Morning Meet",
            "date": 1781930100000,
            "transcript_url": "https://example.com/t/m1",
            "sentences": [{"speaker_name": "Aditya", "text": "Aditya will build the API."}],
        }
    )
    assert transcript.date == "2026-06-20 04:35 UTC"


def test_fireflies_retry_after_metadata_parses_millisecond_epoch():
    retry_after = _retry_after_from_metadata({"retryAfter": 1782000000810})
    assert retry_after == datetime(2026, 6, 21, 0, 0, 0, 810000, tzinfo=timezone.utc)


def test_fireflies_too_many_requests_raises_typed_error():
    errors = [
        {
            "message": "Too many requests. Please retry after Sun, 21 Jun 2026 00:00:00 GMT (UTC)",
            "code": "too_many_requests",
            "extensions": {
                "code": "too_many_requests",
                "status": 429,
                "metadata": {"retryAfter": 1782000000810},
            },
        }
    ]
    with pytest.raises(FirefliesRateLimitError) as raised:
        _raise_graphql_errors(errors)
    assert raised.value.retry_after == datetime(2026, 6, 21, 0, 0, 0, 810000, tzinfo=timezone.utc)
    assert "Retry after" in str(raised.value)
