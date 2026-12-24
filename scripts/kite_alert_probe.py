#!/usr/bin/env python3
"""Probe Kite's Alerts API with SIMPLE alerts only (an alert that notifies; it never places an order).

Run only with the owner's OK. It creates, lists, reads history of, and deletes alerts on the live Kite
account through the app's system session inside the kite-app container. No token is printed.

    python3 scripts/kite_alert_probe.py create <level>   # NIFTY 50 last price >= <level>
    python3 scripts/kite_alert_probe.py list
    python3 scripts/kite_alert_probe.py history <uuid>
    python3 scripts/kite_alert_probe.py delete <uuid>

Questions it answers before the ATO backup-stop design: does a triggered alert fire once or keep firing,
does it survive overnight, and how fast does it trigger after the price crosses.
"""

import json
import subprocess
import sys

CODE = r"""
import json, sys
from backend.app.database import SessionLocal
from backend.options.execution.basket_margin import system_kite_client
kite = system_kite_client(SessionLocal)
kite._routes.update({"probe.alerts": "/alerts", "probe.alert.history": "/alerts/{uuid}/history"})
cmd, arg = sys.argv[1], (sys.argv[2] if len(sys.argv) > 2 else None)
if cmd == "create":
    out = kite._request("probe.alerts", "POST", params={
        "name": "kite-algo probe (simple, no order)", "type": "simple",
        "lhs_exchange": "INDICES", "lhs_tradingsymbol": "NIFTY 50", "lhs_attribute": "LastTradedPrice",
        "operator": ">=", "rhs_type": "constant", "rhs_constant": float(arg)})
elif cmd == "list":
    out = kite._request("probe.alerts", "GET")
elif cmd == "history":
    out = kite._request("probe.alert.history", "GET", url_args={"uuid": arg})
elif cmd == "delete":
    out = kite._request("probe.alerts", "DELETE", query_params={"uuid": arg})
print(json.dumps(out, default=str, indent=1))
"""


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in {"create", "list", "history", "delete"}:
        sys.exit(__doc__)
    if sys.argv[1] in {"create", "history", "delete"} and len(sys.argv) < 3:
        sys.exit(__doc__)
    out = subprocess.run(["docker", "exec", "-i", "kite-app", "python", "-", *sys.argv[1:]], input=CODE,
                         capture_output=True, text=True, timeout=60)
    print(out.stdout or out.stderr.strip().splitlines()[-1])


if __name__ == "__main__":
    main()
