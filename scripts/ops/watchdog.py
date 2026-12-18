"""Minute timer outside the app. No broker access. Only successful ntfy posts count."""
import fcntl
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone
from urllib.request import Request, urlopen

CONTAINERS = ("kite-app", "kite-strategy-runner", "kite-market-runtime",
              "kite-postgres", "kite-redis", "kite-frontend-next")
EXCHANGES = ("NSE", "NFO", "BSE", "BFO", "MCX")
HOME = Path.home()


def command(*args):
    try:
        return subprocess.run(args, check=True, timeout=10, capture_output=True, text=True).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def read_health(name):
    raw = command("curl", "-sS", "-m", "8", "-w", "\n%{http_code}", "-b", str(HOME / ".kite-paper.cookies"),
                  "http://127.0.0.1:13000/api/platform/" + name)
    body, _, code = (raw or "").rpartition("\n")
    status = int(code) if code.isascii() and len(code) == 3 and code.isdigit() else None
    if status != 200:
        return status, {}
    try:
        return status, json.loads(body)
    except ValueError:
        return status, {}


def fresh(value, now, seconds):
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return 0 <= (now - stamp).total_seconds() <= seconds
    except (AttributeError, TypeError, ValueError):
        return False


def checks(health, readiness, now):
    """An omitted check has no new evidence and cannot resolve a prior incident."""
    if not isinstance(health, dict) or not fresh(health.get("checked_at"), now, 45):
        return {"watchdog": "Health unavailable or stale. Check app login and host."}
    sessions = health.get("sessions")
    exposure = health.get("exposure")
    if (not isinstance(sessions, dict)
            or any(sessions.get(e) not in ("open", "closed", "unverified") for e in EXCHANGES)
            or exposure not in ("outstanding", "none_recorded", "unknown")):
        return {"watchdog": "Invalid health response. Check app version."}
    result = {"watchdog": None}
    opened = [e for e in EXCHANGES if sessions[e] == "open"]
    missing = [e for e in EXCHANGES if sessions[e] == "unverified"]
    result["calendar"] = f"Verify session calendar for {', '.join(missing)}." if missing else None
    result["exposure"] = "Check account reconciliation in Kite." if exposure == "unknown" else None
    work_pending = health.get("work_pending")
    if work_pending is True and not opened:
        result["execution"] = "Unreconciled trading work outside verified market hours. Check working orders, fills and positions in Kite."
    elif work_pending is False:
        result["execution"] = None
    active = bool(opened) or exposure != "none_recorded"
    scope = ", ".join(opened) or "outside verified hours"
    protection = health.get("protection")
    if isinstance(protection, dict) and protection.get("state") == "ok":
        result["protection"] = None
    elif active:
        result["protection"] = f"Protection impaired ({scope}). Check positions and orders in Kite."
    feeds = health.get("held_feeds")
    for exchange in opened:
        state = feeds.get(exchange) if isinstance(feeds, dict) else None
        if state == "no_held_sample":
            continue
        key = "feed-" + exchange
        if state == "ok":
            result[key] = None
        elif state == "stale":
            result[key] = f"{exchange} held market input stale. Check feed."
        else:
            result[key] = f"{exchange} held quotes unavailable. Check subscriptions."
    if isinstance(readiness, dict) and fresh(readiness.get("checked_at"), now, 45):
        # The platform tick gate is NSE-only. Evaluate held contracts above
        # even when the NSE market is closed or its last cached result is red.
        tick_only = readiness.get("failing") == ["ticks"] and sessions["NSE"] == "closed"
        if readiness.get("entry_open") is True or tick_only:
            result["readiness"] = None
        elif active:
            result["readiness"] = f"Check trading readiness ({scope}) before taking new risk."
    elif active:
        result["readiness"] = f"Trading readiness unavailable or stale ({scope}). Check app."
    return result


def boot_id():
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return None


def sample():
    results = {}
    exposure = "unknown"
    for name in CONTAINERS:
        state = command("docker", "inspect", "-f", "{{.State.Status}} "
                        "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}", name)
        ok = state and state.strip() in ("running healthy", "running none")
        results[name] = None if ok else f"Check {name} health and logs."
    status, health = read_health("watchdog")
    if status == 401:
        # Refresh the existing owner session only when the API rejected it.
        if command(sys.executable, str(HOME / ".kite-login.py")) is None:
            results["watchdog"] = "App login failed. Check owner session."
            return results, exposure
        status, health = read_health("watchdog")
    if status == 404:
        results["watchdog"] = "Watchdog route missing (HTTP 404). Check app and watchdog versions."
        return results, exposure
    if status in (401, 403):
        results["watchdog"] = "Owner session rejected. Check app login."
        return results, exposure
    if status != 200 or not isinstance(health, dict) or not health:
        results["watchdog"] = "Health unavailable or invalid. Check app and host."
        return results, exposure
    _, readiness = read_health("readiness")
    results.update(checks(health, readiness, datetime.now(timezone.utc)))
    if results["watchdog"] is None:
        exposure = health["exposure"]
    return results, exposure


def advance(state, results, now, send, *, boot=None, exposure="unknown"):
    """Persist a single pending event per incident through delivery failures."""
    previous = state.get("last_seen", now)
    state["last_seen"] = now
    rebooted = boot and state.get("boot", boot) != boot
    if boot:
        state["boot"] = boot
    if rebooted or now - previous > 180:
        reason = "Host rebooted" if rebooted else "Host monitoring resumed"
        state["outage"] = (
            f"{reason} after {max(0, now - previous)}s between checks. "
            f"Exposure {exposure.replace('_', ' ')}. Verify positions and orders in Kite."
        )
    if "outage" in state and send("monitor resumed", state["outage"], "urgent"):
        del state["outage"]
    incidents = state.setdefault("incidents", {})
    for key, message in results.items():
        incident = incidents.get(key)
        if message:
            if incident is None:
                incident = incidents[key] = {"since": now, "count": 0}
            incident["count"] += 1
            incident["message"] = message
            if incident["count"] < (3 if key == "readiness" else 2):
                continue
            if not incident.get("sent"):
                incident["sent"] = send(key, message, "urgent")
            elif now - incident["since"] >= 600 and not incident.get("escalated"):
                incident["escalated"] = send(key + " persists", message, "urgent")
        elif incident:
            if incident.get("sent"):
                delivered = send(key + " recovered", f"{key} check passed.", "default")
            elif "sent" in incident:
                delivered = send(key + " recovered", "Earlier alert undelivered. " +
                                 incident["message"] + " Check now passed.", "high")
            else:
                delivered = True
            if delivered:
                del incidents[key]


def load_state(path):
    """A damaged checkpoint must never stop current health checks."""
    try:
        state = json.loads(path.read_text())
        if (not isinstance(state, dict) or type(state.get("last_seen")) is not int
                or not isinstance(state.get("incidents", {}), dict)
                or not isinstance(state.get("boot", ""), str)
                or not isinstance(state.get("outage", ""), str)
                or not isinstance(state.get("state_reset", False), bool)):
            raise ValueError("Invalid watchdog checkpoint")
        for item in state.get("incidents", {}).values():
            if (not isinstance(item, dict) or type(item.get("since")) is not int
                    or type(item.get("count")) is not int or item["count"] < 1
                    or not isinstance(item.get("message"), str)
                    or not isinstance(item.get("sent", False), bool)
                    or not isinstance(item.get("escalated", False), bool)):
                raise ValueError("Invalid watchdog incident")
        return state
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError):
        print("Invalid watchdog incident state. Rebuilding from current checks.", file=sys.stderr)
        return {"state_reset": True}


def main():
    endpoint = sys.stdin.read().strip()
    directory = Path(os.getenv("XDG_STATE_HOME") or HOME / ".local/state") / "kite-algo-watchdog"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "incidents.json"

    def send(title, message, priority):
        try:
            request = Request(endpoint, data=message.encode(), headers={
                "Title": "kite-algo: " + title, "Priority": priority, "Tags": "kite-algo",
            })
            with urlopen(request, timeout=5) as response:
                if 200 <= response.status < 300:
                    return True
        except (OSError, ValueError):
            pass
        print(f"ntfy delivery failed for {title}", file=sys.stderr)
        return False

    with (directory / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        state = load_state(path)
        results, exposure = sample()
        if state.get("state_reset") and send(
            "monitor state reset",
            "Incident history unavailable. Check current alerts and positions in Kite.",
            "urgent",
        ):
            del state["state_reset"]
        advance(state, results, int(datetime.now(timezone.utc).timestamp()), send,
                boot=boot_id(), exposure=exposure)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(state))
        temporary.replace(path)


if __name__ == "__main__":
    main()
