"""Small, display-only decision reports. Shared by the hosted SDK and API."""
from __future__ import annotations

import json
import math


def _text(value, limit, *, blank=False):
    return (isinstance(value, str) and len(value) <= limit and (blank or bool(value.strip()))
            and not any(ord(c) < 32 for c in value))


def _number(value):
    return ((type(value) is int and abs(value) <= 2**53 - 1)
            or (type(value) is float and math.isfinite(value)))


def _label(name):
    return _text(name, 60) and name not in {"__proto__", "constructor", "prototype"}


def _fields(values, limit):
    return isinstance(values, dict) and len(values) <= limit and all(
        _label(k)
        and (v is None or isinstance(v, bool) or _number(v) or _text(v, 160, blank=True))
        for k, v in values.items()
    )


def validate_report(report):
    """Validate before transport, before persistence and before owner display."""
    if not isinstance(report, dict) or set(report) != {
        "title", "summary", "decision_id", "metrics", "rows", "series"
    }:
        raise ValueError("Invalid report fields")
    rows, series = report["rows"], report["series"]
    if not (
        _text(report["title"], 100) and _text(report["summary"], 500, blank=True)
        and (report["decision_id"] is None or _text(report["decision_id"], 255))
        and _fields(report["metrics"], 12)
        and isinstance(rows, list) and len(rows) <= 25
        and all(row and _fields(row, 8) and row.keys() == rows[0].keys() for row in rows)
        and isinstance(series, dict) and len(series) <= 3
        and all(_label(label) and isinstance(points, list) and 1 <= len(points) <= 60
                and all(_number(point) for point in points) for label, points in series.items())
        and (report["summary"].strip() or report["metrics"] or rows or series)
    ):
        raise ValueError("Invalid report contents")
    if len(json.dumps(report, ensure_ascii=False, separators=(",", ":")).encode()) > 16384:
        raise ValueError("Report exceeds 16 KiB")
