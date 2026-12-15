#!/usr/bin/env bash
# Release kite-algo from the main checkout. Run only after the owner says yes.
#
#   scripts/release.sh [--branch codex/<id>] [--frontend] [--push] [--force]
#
# Steps: market clock and live-order checks, rollback copy (git HEAD, database dump, image tags),
# fast-forward merge, build, ordered start with health waits, Kite login, smoke checks, optional push.
# --force skips the market-hours and open-order checks (owner-approved emergencies only).
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
COMPOSE=(docker compose -f compose.yml -f compose.worker.yml -f compose.supervisor.yml -f compose.backup.yml)
API=http://127.0.0.1:18777/api
ORIGIN='Origin: http://127.0.0.1:13000'
COOKIES="$HOME/.kite-paper.cookies"

BRANCH="" FRONTEND=0 PUSH=0 FORCE=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --branch) BRANCH="$2"; shift 2 ;;
    --frontend) FRONTEND=1; shift ;;
    --push) PUSH=1; shift ;;
    --force) FORCE=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

say() { printf '\n== %s\n' "$*"; }
psql_ro() {
  docker exec -e PGOPTIONS='-c default_transaction_read_only=on' kite-postgres \
    psql -U postgres -d postgres -Atc "$1"
}

say "Checks"
[[ "$(git branch --show-current)" == development ]] || { echo "not on development" >&2; exit 1; }
hhmm=$(TZ=Asia/Kolkata date +%H%M); dow=$(TZ=Asia/Kolkata date +%u)
if (( FORCE == 0 && dow <= 5 && 10#$hhmm >= 915 && 10#$hhmm <= 1530 )); then
  echo "market hours (IST $hhmm): refusing; use --force only with the owner's OK" >&2; exit 1
fi
open_claims=$(psql_ro "select count(*) from kite_write_claims where state not in ('terminal','rejected')")
echo "open Kite write claims: $open_claims"
if (( FORCE == 0 && open_claims > 0 )); then echo "orders in flight: refusing" >&2; exit 1; fi

if [[ -n "$BRANCH" ]]; then
  git merge-base --is-ancestor HEAD "$BRANCH" || { echo "$BRANCH is not a fast-forward of development" >&2; exit 1; }
  if git diff --name-only HEAD "$BRANCH" | grep -q '^frontend-next/'; then FRONTEND=1; fi
fi

STAMP=$(date +%Y%m%d-%H%M%S)
BACKUP="$HOME/.local/state/codex-orchestrate/kite-algo/rollback-$STAMP"
say "Rollback copy in $BACKUP"
mkdir -p "$BACKUP"
git rev-parse HEAD > "$BACKUP/development-head.txt"
docker exec kite-postgres pg_dump -U postgres -d postgres -Fc > "$BACKUP/prod.dump"
SERVICES=(finance-app strategy-runner)
(( FRONTEND )) && SERVICES+=(frontend-next)
for svc in "${SERVICES[@]}"; do
  docker tag "kite-algo-${svc}:latest" "kite-algo-${svc}:rollback-$STAMP" 2>/dev/null || true
done
ls -la "$BACKUP"

if [[ -n "$BRANCH" ]]; then
  say "Merge $BRANCH"
  git merge --ff-only "$BRANCH"
fi
git log --oneline -1

say "Build ${SERVICES[*]}"
"${COMPOSE[@]}" build "${SERVICES[@]}"

wait_healthy() {
  local name=$1 state=""
  for _ in $(seq 1 60); do
    state=$(docker inspect -f '{{.State.Health.Status}}' "$name" 2>/dev/null || echo missing)
    [[ "$state" == healthy ]] && { echo "$name healthy"; return 0; }
    sleep 5
  done
  echo "$name not healthy ($state)" >&2; return 1
}

say "Start finance-app (runs migrations)"
"${COMPOSE[@]}" up -d --no-deps finance-app
sleep 10
wait_healthy kite-app
others=("${SERVICES[@]:1}")
say "Start ${others[*]}"
"${COMPOSE[@]}" up -d --no-deps "${others[@]}"
wait_healthy kite-strategy-runner
(( FRONTEND )) && wait_healthy kite-frontend-next

say "Kite login"
python3 "$HOME/.kite-login.py"

say "Smoke checks"
curl -s -b "$COOKIES" -c "$COOKIES" -H "$ORIGIN" -X POST -o /dev/null "$API/auth/refresh"
failed=0
for path in platform/status strategies platform/live-settings strategies/approvals/pending; do
  code=$(curl -s -b "$COOKIES" -H "$ORIGIN" -o /dev/null -w '%{http_code}' "$API/$path")
  echo "$path $code"
  [[ "$code" == 200 ]] || failed=1
done
errors=$(docker logs kite-app --since 3m 2>&1 | grep -E 'ERROR|Traceback' | grep -v 'prime session' || true)
if [[ -n "$errors" ]]; then echo "new errors in kite-app:"; echo "$errors" | tail -10; failed=1; fi
(( failed == 0 )) || { echo "smoke checks failed: see above; rollback copy in $BACKUP" >&2; exit 1; }

if (( PUSH )); then say "Push"; git push origin development; fi

say "Released $(git log --oneline -1)"
cat <<EOF
Rollback:
  git reset --hard \$(cat $BACKUP/development-head.txt)   # only with the owner's OK
  for s in ${SERVICES[*]}; do docker tag kite-algo-\$s:rollback-$STAMP kite-algo-\$s:latest; done
  ${COMPOSE[*]} up -d --no-deps ${SERVICES[*]} && python3 ~/.kite-login.py
  Database: pg_restore from $BACKUP/prod.dump (owner decides)
EOF
