"""Ordinary tradable index sizes, excluding corporate-action dummy rows."""

EXPECTED_MEMBERS = {"Nifty50": 50, "Nifty500": 500, "NiftyBank": 14}

# Legacy normalized weights provide an estimated basis only, never a new confirmation.
REVIEWED_SOURCES = ("nse_monthly", "manual_confirmed", "manual_user_seed", "manual_normalized_seed")
ROSTER_MAX_AGE_DAYS = 3
