"""Shared live execution state vocabulary."""

from __future__ import annotations

#: Live claim states with no outcome yet, so the step is still somebody's work.
LIVE_UNRESOLVED_STATES = frozenset(
    {
        "pending",
        "withheld",
        "releasing",
        "partial",
        "finalizing",
        "rejecting",
        "repair_required",
        "uncertain",
    }
)

__all__ = ["LIVE_UNRESOLVED_STATES"]
