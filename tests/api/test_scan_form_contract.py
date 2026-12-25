"""The scan form's tests run on the rule list this server really offers."""

import json
from pathlib import Path

from backend.api.routers.worker_workflows import capabilities_payload

FIXTURE = Path(__file__).parents[2] / "frontend-next/features/alerts/lib/scan-capabilities.fixture.json"


def form_capabilities() -> dict:
    payload = capabilities_payload()
    payload = payload.get("capabilities", payload)
    keys = ("features", "fields", "fundamentals_fields", "universe_ref_kinds", "universe_index_source_lists", "limits", "operators",
            "option_fields", "event_fields", "scan_timeframes")
    return json.loads(json.dumps({key: payload[key] for key in keys}))


def test_the_form_is_tested_against_the_current_rules():
    assert json.loads(FIXTURE.read_text()) == form_capabilities(), "write form_capabilities() to the fixture"
