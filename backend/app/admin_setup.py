"""Print a one-time admin setup code: ``python -m backend.app.admin_setup``.

Running it requires shell access to the server, which is the proof of ownership.
The code goes to stdout only and is never logged.
"""

from __future__ import annotations

import sys

from dotenv import load_dotenv

from backend.app import admin_credentials
from backend.app.auth import legacy_credential_configured


def main() -> int:
    load_dotenv()
    if legacy_credential_configured():
        print(
            "An admin password is already configured on the server. Log in with it, "
            "then change it in Settings > Password.",
            file=sys.stderr,
        )
        return 1
    try:
        code = admin_credentials.issue_setup_code()
    except admin_credentials.CredentialUnavailable:
        print(
            "The database is unavailable or not migrated. Run the migrations, then try again.",
            file=sys.stderr,
        )
        return 1
    if code is None:
        print("The admin password is already set. No setup code was created.", file=sys.stderr)
        return 1
    print(f"Setup code (works once, expires in {admin_credentials.SETUP_CODE_MINUTES} minutes):\n\n{code}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
