import pytest

from backend.platform.reason_text import reason_text


@pytest.mark.parametrize(("evidence", "sentence"), [
    ({"rejection_reason": "HOSTED_ATTEMPT_STOPPED"}, "The strategy run stopped before it could finish."),
    ("OPTION_EXPIRY_CUTOFF_PASSED", "The order came too late for this option expiry."),
    ("ORDER_REJECTED", "The broker rejected the order."),
    ("LIVE_LIMIT_PRICE_BOUND_EXCEEDED", "The price moved outside the allowed limit, so the order was refused."),
    ("BROKER_POSITION_ABSENT", "The broker has no position for this order to close."),
    ("stage_fills_pending", "The app is still checking which exit orders filled."),
    ("Run opt_run_test is entered. All legs are filled.", "The option trade entered. All legs are filled."),
    ("instrument NIFTY not found", "The app could not find the instrument for this order."),
    ("misfire_beyond_grace", "The scheduled run was missed while the app was down."),
])
def test_plain_reason(evidence, sentence):
    assert reason_text(evidence) == sentence
