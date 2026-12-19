#!/usr/bin/env bash
# Release kite-algo from the main checkout. Run only after the owner says yes.
#
#   scripts/release.sh [--branch codex/<id>] [--frontend] [--push] [--force]
#
# Steps: market clock and live-order checks, rollback copy (git HEAD, database dump, image tags),
# fast-forward merge, build, ordered start with health waits, Kite login, smoke checks, optional push.
# --force skips the market-hours and unsettled-work checks (owner-approved emergencies only).
set -euo pipefail
umask 077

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
  docker exec -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=10000' kite-postgres \
    psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres -Atc "$1"
}

say "Checks"
[[ "$(git branch --show-current)" == development ]] || { echo "not on development" >&2; exit 1; }
hhmm=$(TZ=Asia/Kolkata date +%H%M); dow=$(TZ=Asia/Kolkata date +%u)
if (( FORCE == 0 && dow <= 5 && 10#$hhmm >= 915 && 10#$hhmm <= 1545 )); then
  echo "market hours (IST $hhmm): refusing; use --force only with the owner's OK" >&2; exit 1
fi
check_idle() {
  local active
  active=$(psql_ro "select
    (select count(*) from kite_write_claims where state not in ('terminal','rejected','not_sent')
       or (state='terminal' and fills_accounted_quantity < filled_quantity))
    + (select count(*) from strategy_jobs where lease_until>clock_timestamp()
       or status not in ('stopped','recovery_required'))
    + (select count(*) from hosted_execution_requests where status not in ('refused','executed','rejected')
       or hold_status in ('active','renewed','action_required')
       or (live_state is not null and live_state <> 'settled'))
    + (select count(*) from reduction_operations where accounting_complete is not true or state in ('open','working','partial'))
    + (select count(*) from account_close_operations where state <> 'complete')
    + (select count(*) from strategy_flatten_operations where execution_environment='live' and status='in_progress')
    + (select count(*) from option_protection_owners where execution_environment='live' and state='active')")
  if [[ "$active" != 0 && "$FORCE" != 1 ]]; then
    echo "Unsettled work or active workers. Release refused." >&2
    exit 1
  fi
}
check_idle
authority_sql=$(<scripts/release_authority.sql)
authority=$(psql_ro "$authority_sql")
[[ "$authority" =~ ^1\|[0-9a-f]{32}$ ]] || {
  echo "Cannot verify one Kite writer and the grant snapshot. Release refused." >&2
  exit 1
}
verify_authority() {
  local current
  current=$(psql_ro "$authority_sql")
  [[ "$current" == "$authority" ]] || {
    echo "Writer ownership unavailable or grants changed. Check exits and reconcile before resuming." >&2
    return 1
  }
}

if [[ -n "$BRANCH" ]]; then
  git merge-base --is-ancestor HEAD "$BRANCH" || { echo "$BRANCH is not a fast-forward of development" >&2; exit 1; }
  if ! git diff --quiet HEAD "$BRANCH" -- frontend-next/; then FRONTEND=1; fi
fi

STAMP=$(date +%Y%m%d-%H%M%S)-$$
BACKUP="$HOME/.local/state/codex-orchestrate/kite-algo/rollback-$STAMP"
say "Rollback copy in $BACKUP"
mkdir -p "$BACKUP"
git rev-parse HEAD > "$BACKUP/development-head.txt"
trap 'if (( $? )); then echo "Release interrupted. Verify services and open work before resuming. Inventory: $BACKUP" >&2; fi' EXIT
docker exec kite-postgres pg_dump -U postgres -d postgres -Fc > "$BACKUP/prod.dump"
docker exec -i kite-postgres pg_restore -l < "$BACKUP/prod.dump" > "$BACKUP/restore_index"
SERVICES=(market-runtime finance-app worker-gateway)
(( FRONTEND )) && SERVICES+=(frontend-next)
SERVICES+=(strategy-runner)
for svc in "${SERVICES[@]}"; do
  id=$("${COMPOSE[@]}" ps -q "$svc")
  if [[ -z "$id" ]]; then
    [[ "$svc" == worker-gateway ]] && continue
    echo "Cannot capture running image for $svc" >&2
    exit 1
  fi
  image=$(docker inspect -f '{{.Image}}' "$id")
  docker tag "$image" "kite-algo-${svc}:rollback-$STAMP"
  echo "$svc $image" >> "$BACKUP/images.txt"
  if [[ "$svc" == strategy-runner ]]; then
    # HEAD can already be newer than the running image. Restore its own
    # health command with the runner, without exporting interpolated secrets.
    revision=$(docker image inspect -f '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image")
    if [[ "$revision" =~ ^[0-9a-f]{40}$ ]] && git cat-file -e "$revision^{commit}"; then
      git archive --format=tar -o "$BACKUP/runner-compose.tar" "$revision" -- \
        compose.yml compose.worker.yml compose.supervisor.yml compose.backup.yml \
        documents/operations/worker-gateway.nginx.conf
      echo "$revision" > "$BACKUP/runner-revision.txt"
    else
      echo "Runner revision unavailable. Verify matching Compose files before rollback." >&2
    fi
  fi
done
ls -la "$BACKUP"

if [[ -n "$BRANCH" ]]; then
  say "Merge $BRANCH"
  git merge --ff-only "$BRANCH"
fi
git log --oneline -1

say "Build ${SERVICES[*]}"
export KITE_RUNNER_REVISION=unknown
if git diff --quiet HEAD -- backend/ sdk/python/ Dockerfile.supervisor supervisor_entrypoint.py compose*.yml; then
  KITE_RUNNER_REVISION=$(git rev-parse HEAD)
fi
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

# Recheck after the build. Keep the runner stopped until the API migrations
# and its gateway (which shares the API network namespace) are healthy.
check_idle
verify_authority
"${COMPOSE[@]}" stop -t 35 strategy-runner
check_idle
for svc in "${SERVICES[@]}"; do
  if [[ "$svc" == strategy-runner ]]; then
    verify_authority
    check_idle
  fi
  say "Start $svc"
  recreate=()
  # A surviving gateway may still be attached to the previous API namespace.
  [[ "$svc" == worker-gateway ]] && recreate+=(--force-recreate)
  "${COMPOSE[@]}" up -d --no-deps --no-build --pull never "${recreate[@]}" "$svc"
  id=$("${COMPOSE[@]}" ps -q "$svc")
  [[ -n "$id" ]]
  wait_healthy "$id"
done

say "Kite login"
python3 "$HOME/.kite-login.py"

say "Smoke checks"
curl -s -b "$COOKIES" -c "$COOKIES" -H "$ORIGIN" -X POST -o /dev/null "$API/auth/refresh"
failed=0
for path in platform/status platform/readiness platform/watchdog platform/telemetry strategies platform/live-settings strategies/approvals/pending; do
  code=$(curl -s -b "$COOKIES" -H "$ORIGIN" -o /dev/null -w '%{http_code}' "$API/$path")
  echo "$path $code"
  [[ "$code" == 200 ]] || failed=1
done
errors=$(docker logs kite-app --since 3m 2>&1 | grep -E 'ERROR|Traceback' | grep -v 'prime session' || true)
if [[ -n "$errors" ]]; then echo "new errors in kite-app:"; echo "$errors" | tail -10; failed=1; fi
(( failed == 0 )) || { echo "smoke checks failed: see above; rollback copy in $BACKUP" >&2; exit 1; }
verify_authority

if (( PUSH )); then say "Push"; git push origin development; fi

say "Released $(git log --oneline -1)"
cat <<EOF
Rollback inventory: $BACKUP/images.txt (tag rollback-$STAMP)
Rollback needs owner approval. Verify schema compatibility and open work first.
Restore the runner with its matching Compose health check. Check runner-compose.tar when available.
Keep one writer and protect open positions. Never overwrite newer trading records.
EOF
