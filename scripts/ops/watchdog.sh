#!/usr/bin/env bash
# kite-algo watchdog: runs every minute (systemd user timer), outside the app, and pushes to ntfy when
# a container is down/unhealthy or trading readiness is red during NSE hours. One alert per problem,
# one "recovered" message when it clears. Reads NTFY_PRIMARY_URL from the repo .env (never printed).
set -uo pipefail
REPO="${KITE_ALGO_REPO:-$HOME/kite-algo}"
STATE="${XDG_STATE_HOME:-$HOME/.local/state}/kite-algo-watchdog"
mkdir -p "$STATE"
NTFY_URL="$(sed -n 's/^NTFY_PRIMARY_URL=//p' "$REPO/.env" | head -n1 | tr -d "\"' ")"
[ -n "$NTFY_URL" ] || { echo "NTFY_PRIMARY_URL missing" >&2; exit 1; }

if [ "${KITE_AUTONOMY_WATCHDOG:-}" = "1" ]; then
  printf '%s' "$NTFY_URL" | python3 "$REPO/scripts/ops/watchdog.py"
  exit $?
fi

send() { # $1 title, $2 message, $3 priority
  curl -s -m 10 -H "Title: $1" -H "Priority: ${3:-high}" -H "Tags: kite-algo" -d "$2" "$NTFY_URL" >/dev/null || true
}
# flag KEY STATUS(ok|bad) MESSAGE: alert on ok->bad after N consecutive bad checks, recover on bad->ok
flag() {
  local key="$1" status="$2" msg="$3" need="${4:-2}" f="$STATE/$1"
  local prev count; prev="$(cut -d' ' -f1 "$f" 2>/dev/null || echo ok)"; count="$(cut -d' ' -f2 "$f" 2>/dev/null || echo 0)"
  if [ "$status" = bad ]; then
    count=$((count + 1))
    if [ "$prev" != alerted ] && [ "$count" -ge "$need" ]; then send "kite-algo: $key" "$msg" urgent; echo "alerted $count" > "$f"
    elif [ "$prev" = alerted ]; then echo "alerted $count" > "$f"; else echo "bad $count" > "$f"; fi
  else
    [ "$prev" = alerted ] && send "kite-algo: $key recovered" "$key is OK again." default
    echo "ok 0" > "$f"
  fi
}

for c in kite-app kite-strategy-runner kite-market-runtime kite-postgres kite-redis kite-frontend-next; do
  st="$(docker inspect -f '{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$c" 2>/dev/null || echo "missing missing")"
  if [[ "$st" == running\ healthy || "$st" == running\ none ]]; then flag "$c" ok ""; else flag "$c" bad "$c is $st" 2; fi
done

# Readiness only matters while NSE is open (Mon-Fri 09:15-15:30 IST).
now="$(TZ=Asia/Kolkata date +%u%H%M)"; dow="${now:0:1}"; hm="${now:1}"
if [ "$dow" -le 5 ] && [ "$hm" -ge 0915 ] && [ "$hm" -le 1530 ]; then
  if python3 "$HOME/.kite-login.py" >/dev/null 2>&1; then
    r="$(curl -s -m 10 -b "$HOME/.kite-paper.cookies" http://127.0.0.1:13000/api/platform/readiness)"
    open="$(printf '%s' "$r" | python3 -c 'import sys,json; d=json.load(sys.stdin); print("yes" if d.get("entry_open") else "no:"+",".join(d.get("failing") or []))' 2>/dev/null || echo "no:unreadable")"
    if [ "$open" = yes ]; then flag readiness ok ""; else flag readiness bad "Trading readiness is red (${open#no:}). New entries are blocked." 3; fi
  else
    flag readiness bad "App login failed: cannot read readiness." 3
  fi
else
  flag readiness ok ""
fi
