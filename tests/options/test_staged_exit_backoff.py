from datetime import datetime, timedelta, timezone

from backend.options.protection.staged_exit import _resolved_within


def _at(seconds_ago):
    return {"resolved_at": (datetime.now(timezone.utc) - timedelta(seconds=seconds_ago)).isoformat()}


def test_a_rejected_stage_waits_only_inside_the_backoff_window():
    assert _resolved_within(_at(5), 30)
    assert not _resolved_within(_at(45), 30)
    # Owner exits pass no backoff and always retry at once.
    assert not _resolved_within(_at(5), 0)
    # A record without a readable time never blocks a retry.
    assert not _resolved_within({}, 30)
