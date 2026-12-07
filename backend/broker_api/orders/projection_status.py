"""Locally derived projection statuses that are not broker outcome evidence."""

COMPLETE_FROM_FILLS = "COMPLETE_FROM_FILLS"
EXPIRED_EOD_DERIVED = "EXPIRED_EOD_DERIVED"
DERIVED_ORDER_STATUSES = frozenset({COMPLETE_FROM_FILLS, EXPIRED_EOD_DERIVED})
