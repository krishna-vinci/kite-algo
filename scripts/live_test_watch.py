#!/usr/bin/env python3
"""Read-only evidence recorder for owner real-money tests.

    python3 scripts/live_test_watch.py snapshot [label]   # one snapshot, printed and appended
    python3 scripts/live_test_watch.py watch [seconds]    # snapshot every 10 s until Ctrl-C or the limit
    python3 scripts/live_test_watch.py precheck           # PASS/WARN/FAIL checks before a test day

Each snapshot holds: open or recent option runs, recent Kite write claims and order states, active jobs,
Kite net positions and recent alerts. Everything is a SELECT (read-only transaction) or a Kite read call
inside the app container. Nothing is written except the local evidence file. No token is ever printed.
"""

import json
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DAY = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d")
OUT = ROOT / "documents" / "research" / f"live-test-evidence-{DAY}.jsonl"

QUERIES = {
    "option_runs": """
        select strategy_run_id, status, metadata->>'strategy_id' strategy_id,
               metadata->>'execution_environment' env, pending_legs, failed_legs,
               jsonb_array_length(coalesce(orders,'[]'::jsonb)) order_records,
               jsonb_array_length(coalesce(trades,'[]'::jsonb)) trades, updated_at
        from option_run_states
        where status not in ('exited','settled') or updated_at > now() - interval '2 hours'
        order by updated_at desc limit 20""",
    "claims": """
        select created_at, tradingsymbol, side, quantity, product, purpose, source, state,
               broker_order_id, filled_quantity, broker_status, reconcile_reason
        from kite_write_claims where created_at > now() - interval '12 hours'
        order by created_at desc limit 40""",
    "orders": """
        select order_id, tradingsymbol, transaction_type, latest_status, terminal,
               last_seen_filled_quantity, updated_at
        from order_state_projection where updated_at > now() - interval '12 hours'
        order by updated_at desc limit 40""",
    "active_jobs": """
        select id, strategy_id, status, lease_until, stop_requested_at
        from strategy_jobs where status not in ('stopped','failed','recovery_required','completed','cancelled')
        order by created_at desc limit 20""",
}

POSITIONS = r"""
import json
from backend.app.database import SessionLocal
from backend.options.execution.basket_margin import system_kite_client
kite = system_kite_client(SessionLocal)
rows = [] if kite is None else kite.positions().get("net", [])
print(json.dumps([{k: r.get(k) for k in ("tradingsymbol", "exchange", "product", "quantity",
                   "average_price", "last_price", "pnl")} for r in rows if r.get("quantity")]))
"""


def select(sql):
    wrapped = f"select coalesce(json_agg(t), '[]'::json) from ({sql}) t"
    out = subprocess.run(
        ["docker", "exec", "-e", "PGOPTIONS=-c default_transaction_read_only=on", "kite-postgres",
         "psql", "-U", "postgres", "-d", "postgres", "-Atc", wrapped],
        capture_output=True, text=True, timeout=30,
    )
    if out.returncode:
        return {"error": out.stderr.strip()[:300]}
    return json.loads(out.stdout or "[]")


def positions():
    out = subprocess.run(["docker", "exec", "-i", "kite-app", "python", "-"], input=POSITIONS,
                         capture_output=True, text=True, timeout=60)
    if out.returncode:
        return {"error": out.stderr.strip().splitlines()[-1][:300] if out.stderr.strip() else "failed"}
    return json.loads(out.stdout.strip().splitlines()[-1])


def alerts():
    out = subprocess.run(["docker", "logs", "kite-app", "--since", "2m"], capture_output=True, text=True)
    lines = (out.stdout + out.stderr).splitlines()
    keep = ("owner alert", "alert_owner", "Kill switch", "protection", "ERROR")
    return [line[:300] for line in lines if any(k in line for k in keep)][-20:]


def snapshot(label=""):
    snap = {"at": datetime.now(timezone.utc).isoformat(), "label": label,
            **{name: select(sql) for name, sql in QUERIES.items()},
            "kite_positions": positions(), "log_lines": alerts()}
    OUT.parent.mkdir(parents=True, exist_ok=True)
    with OUT.open("a") as fh:
        fh.write(json.dumps(snap, default=str) + "\n")
    return snap


def summary(snap):
    runs = snap["option_runs"] if isinstance(snap["option_runs"], list) else []
    open_runs = [f"{r['strategy_run_id'][-6:]}:{r['status']}({r['env']})" for r in runs
                 if r["status"] not in ("exited", "settled")]
    claims = snap["claims"] if isinstance(snap["claims"], list) else []
    working = [c for c in claims if c["state"] not in ("terminal", "rejected")]
    pos = snap["kite_positions"]
    pos_text = pos if isinstance(pos, dict) else [f"{p['tradingsymbol']} {p['quantity']}" for p in pos]
    return (f"{snap['at'][11:19]}Z open_runs={open_runs or '-'} working_claims={len(working)} "
            f"kite={pos_text or 'flat'} jobs={len(snap['active_jobs']) if isinstance(snap['active_jobs'], list) else snap['active_jobs']}")


def api(path):
    base, origin = "http://127.0.0.1:18777/api", "Origin: http://127.0.0.1:13000"
    jar = str(Path.home() / ".kite-paper.cookies")
    subprocess.run(["curl", "-s", "-b", jar, "-c", jar, "-H", origin, "-X", "POST", "-o", "/dev/null",
                    f"{base}/auth/refresh"], timeout=30)
    out = subprocess.run(["curl", "-s", "-b", jar, "-H", origin, f"{base}/{path}"],
                         capture_output=True, text=True, timeout=30)
    try:
        return json.loads(out.stdout)
    except ValueError:
        return {"error": out.stdout[:200]}


def precheck():
    snap = snapshot("precheck")
    status, settings = api("platform/status"), api("platform/live-settings")
    pending = api("strategies/approvals/pending")
    runs = snap["option_runs"] if isinstance(snap["option_runs"], list) else None
    claims = snap["claims"] if isinstance(snap["claims"], list) else None
    pos = snap["kite_positions"]
    checks = [
        ("Kite session connected", (status.get("broker") or {}).get("state") == "connected", "FAIL"),
        ("Kite positions readable", isinstance(pos, list), "FAIL"),
        ("Kite positions flat (F&O / intraday)",
         isinstance(pos, list) and not [p for p in pos if p.get("product") != "CNC"], "WARN"),
        ("No open live option run", runs is not None and not [
            r for r in runs if r["env"] == "live" and r["status"] not in ("exited", "settled")], "FAIL"),
        ("No Kite order in flight", claims is not None and not [
            c for c in claims if c["state"] not in ("terminal", "rejected")], "FAIL"),
        ("Live trading enabled", settings.get("live_enabled") is True, "FAIL"),
        ("Options lane open", (settings.get("lanes") or {}).get("options") is True, "WARN"),
        ("No approval waiting", pending.get("count") == 0, "WARN"),
        ("Market data ticking", (status.get("market_data") or {}).get("state") == "ok", "WARN"),
    ]
    for name, ok, level in checks:
        print(f"{'PASS' if ok else level:4}  {name}")
    print(summary(snap))
    if isinstance(pos, list) and pos:
        print("Kite positions:", [f"{p['tradingsymbol']} {p['product']} {p['quantity']}" for p in pos])
    return all(ok or level != "FAIL" for _, ok, level in checks)


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "snapshot"
    if cmd == "snapshot":
        print(summary(snapshot(" ".join(sys.argv[2:]))))
    elif cmd == "precheck":
        if not precheck():
            print("precheck FAILED")
            sys.exit(1)
    elif cmd == "watch":
        limit = float(sys.argv[2]) if len(sys.argv) > 2 else 3600
        end = time.monotonic() + limit
        while time.monotonic() < end:
            print(summary(snapshot("watch")), flush=True)
            time.sleep(10)
    else:
        sys.exit(__doc__)
    print(f"evidence: {OUT}")


if __name__ == "__main__":
    main()
