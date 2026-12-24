#!/usr/bin/env bash
# Restore a production archive into today's disposable database and verify it.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"
export PYTHONDONTWRITEBYTECODE=1
PYTHON="${RESTORE_DRILL_PYTHON:-python3}"
[[ -n "${RESTORE_DRILL_PYTHON:-}" || ! -x .venv/bin/python ]] || PYTHON=.venv/bin/python

usage() {
    echo "Usage: $0 [--dump PATH] (restore target is fixed at 127.0.0.1:15433)"
}

dump=""
if [[ $# -eq 1 && $1 == --help ]]; then
    usage
    exit 0
elif [[ $# -eq 2 && $1 == --dump ]]; then
    dump="$2"
elif [[ $# -ne 0 ]]; then
    usage >&2
    exit 2
else
    for candidate in "$HOME"/.local/state/codex-orchestrate/kite-algo/rollback-*/prod.dump; do
        if [[ -f "$candidate" && ( -z "$dump" || "$candidate" -nt "$dump" ) ]]; then
            dump="$candidate"
        fi
    done
fi
[[ -f "$dump" && -r "$dump" ]] || { echo "No readable dump found" >&2; exit 1; }
dump="$(realpath -- "$dump")"

# Client containers inherit neither host libpq settings nor a remote Docker context.
unset DOCKER_CONTEXT
docker_local=(docker --host unix:///var/run/docker.sock)
client=("${docker_local[@]}" run --rm --pull=never)
image=postgres:16-alpine
endpoint=(-h 127.0.0.1 -p 15433 -U postgres -w)
scratch="restore_drill_$(TZ=Asia/Kolkata date +%Y%m%d)"

scratch_psql() {
    "${client[@]}" --network host -e PGPASSWORD=testonly "$image" \
        psql -X -v ON_ERROR_STOP=1 "${endpoint[@]}" -d "$1" -Atc "$2"
}

started=$(date +%s%3N)
elapsed() {
    local now ms
    now=$(date +%s%3N)
    ms=$((now - started))
    printf '%s: %d.%03d s\n' "$1" "$((ms / 1000))" "$((ms % 1000))"
    started=$now
}

printf 'Archive: %s\nScratch: %s on 127.0.0.1:15433\n' "$dump" "$scratch"
archive_mount=(--mount "type=bind,src=$dump,dst=/input.dump,readonly")
listing=$("${client[@]}" --network none -e TZ=UTC "${archive_mount[@]}" "$image" \
    pg_restore --list /input.dump)
dump_time=$(sed -n 's/^; Archive created at \(.* UTC\)$/\1/p' <<< "$listing")
[[ "$dump_time" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}\ [0-9]{2}:[0-9]{2}:[0-9]{2}\ UTC$ ]] ||
    { echo "Unable to read the archive timestamp" >&2; exit 1; }
printf 'Archive created: %s\n' "$dump_time"
elapsed "Read archive metadata"

created=0
cleanup() {
    local status=$?
    if (( created )); then
        started=$(date +%s%3N)
        if scratch_psql postgres "DROP DATABASE $scratch" >/dev/null; then
            elapsed "Drop $scratch"
        else
            echo "Failed to drop $scratch on 127.0.0.1:15433" >&2
            status=1
        fi
    fi
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

scratch_psql postgres "CREATE DATABASE $scratch TEMPLATE template0" >/dev/null
created=1
elapsed "Create $scratch"

"${client[@]}" --network host -e PGPASSWORD=testonly "${archive_mount[@]}" "$image" \
    pg_restore "${endpoint[@]}" --dbname="$scratch" --single-transaction --exit-on-error \
    --no-owner --no-privileges /input.dump
elapsed "Restore archive"

repo_heads=$("$PYTHON" -m alembic -c backend/alembic.ini heads | awk '{print $1}' | sort)
restored_heads=$(scratch_psql "$scratch" 'SELECT version_num FROM public.alembic_version ORDER BY version_num')
if [[ -z "$repo_heads" || "$restored_heads" != "$repo_heads" ]]; then
    printf 'Alembic mismatch. Repo: %s. Restored: %s\n' "$repo_heads" "$restored_heads" >&2
    exit 1
fi
printf 'Alembic head: %s\n' "$restored_heads"
elapsed "Verify Alembic"

count_sql=""
for table_and_timestamp in \
    'strategy_jobs|created_at' 'option_run_states|created_at' 'kite_write_claims|created_at' \
    'order_trade_fills|greatest(fill_timestamp, applied_at)' 'strategy_position_projection|updated_at'; do
    IFS='|' read -r table timestamp <<< "$table_and_timestamp"
    count_sql+="${count_sql:+ UNION ALL }SELECT '$table', count(*),
        count(*) FILTER (WHERE $timestamp >= TIMESTAMPTZ '$dump_time'),
        statement_timestamp() FROM public.$table"
done
scratch_counts=$(scratch_psql "$scratch" "$count_sql")
elapsed "Count scratch rows"
prod_counts=$("${docker_local[@]}" exec -e PGOPTIONS='-c default_transaction_read_only=on' kite-postgres \
    psql -U postgres -d postgres -Atc "$count_sql")
elapsed "Count production rows (read-only)"
awk -F '|' '
    FNR == NR { restored[$1] = $2; next }
    FNR == 1 {
        print "Production snapshot: " $4
        print "Table | Restored | Production | Production rows timestamped since the archive"
    }
    {
        printf "%s | %s | %s | %s\n", $1, restored[$1], $2, $3
        delta = $2 - restored[$1]
        if (!($1 in restored) || delta < 0 || delta > $3) {
            print "Unexplained count difference for " $1 > "/dev/stderr"
            failed = 1
        }
        compared++
    }
    END { exit (failed || compared != 5) }
' <(printf '%s\n' "$scratch_counts") <(printf '%s\n' "$prod_counts")
elapsed "Compare row counts"

watch_sql=$("$PYTHON" - <<'PY'
from runpy import run_path

for name, query in run_path("scripts/live_test_watch.py")["QUERIES"].items():
    print(f"SELECT '{name}', json_array_length(coalesce(json_agg(t), '[]'::json)) FROM ({query}) t;")
PY
)
printf 'Watch query | Rows returned\n'
scratch_psql "$scratch" "$watch_sql"
elapsed "Run monitoring queries"
