#!/usr/bin/env bash
# Run every backend suite. PostgreSQL files each get their own database on the disposable test server.
# usage: scripts/test_all.sh [jobs]        results: $OUT/*.txt, a summary of failures is printed
set -u
cd "$(dirname "$0")/.."
export PY="${PY:-$([ -x .venv/bin/python ] && echo .venv/bin/python || echo /home/krishna/kite-algo/.venv/bin/python)}"
export SERVER="postgresql://postgres:testonly@127.0.0.1:15433" OUT="${OUT:-$(mktemp -d)}" RUN="ta$$"
export PYTHONPATH=sdk/python PYTHON_DOTENV_DISABLED=1 REDIS_URL=redis://127.0.0.1:1/0
JOBS="${1:-4}"
sql() { "$PY" -c 'import sys,psycopg2; c=psycopg2.connect(sys.argv[1]+"/postgres"); c.autocommit=True; c.cursor().execute(sys.argv[2])' "$SERVER" "$1"; }
export -f sql

unit() { "$PY" -m pytest "$1" -q -p no:cacheprovider --tb=short > "$OUT/unit-$(basename "$1").txt" 2>&1; }
postgres() {
  local name db url; name="$(basename "$1" .py)"; db="${RUN}_$(echo "$name" | md5sum | cut -c1-8)"; url="$SERVER/$db"
  sql "CREATE DATABASE $db TEMPLATE ${RUN}_template" || return
  env ADMISSION_PG_URL="$url" ALERTS_TEST_DATABASE_URL="$url" ATTRIBUTION_PG_URL="$url" CATALOG_TEST_DATABASE_URL="$url" \
    CNC_PG_URL="$url" CONTINUATION_PG_URL="$url" FUTURES_PG_URL="$url" HOSTED_EXECUTION_PG_URL="$url" \
    HOSTED_FOUNDATION_PG_URL="$url" MIS_PG_URL="$url" OPTIONS_PG_URL="$url" PAPER_EXEC_PG_URL="$url" \
    PROPOSALS_PG_URL="$url" SETTLEMENT_PG_URL="$url" TRUTH_PG_URL="$url" WORKER_OWNERSHIP_PG_URL="$url" TEST_DATABASE_URL="$url" \
    RECONCILIATION_PG_ADMIN="$SERVER/postgres" C11_RACE_PG_ADMIN="$SERVER/postgres" C12_LIMIT_RACE_PG_ADMIN="$SERVER/postgres" \
    A1_EXECUTOR_PG_TEST=1 A1_SCHEMA_PG_TEST=1 A1_ADMISSION_PG_TEST=1 \
    "$PY" -m pytest "$1" -q -p no:cacheprovider --tb=short > "$OUT/pg-$name.txt" 2>&1
  sql "DROP DATABASE IF EXISTS $db WITH (FORCE)"
}
export -f unit postgres

sql "CREATE DATABASE ${RUN}_template"
DATABASE_URL="$SERVER/${RUN}_template" "$PY" -m alembic -c backend/alembic.ini upgrade head > "$OUT/migrate.txt" 2>&1 || { tail -5 "$OUT/migrate.txt"; exit 1; }
find tests -mindepth 1 -maxdepth 1 -type d ! -name integration ! -name support ! -name fixtures ! -name '__pycache__' | sort |
  xargs -P "$JOBS" -I{} bash -c 'unit {}'
{ find tests/integration -maxdepth 1 -name 'test_*.py'; find tests -path tests/integration -prune -o -name 'test_*postgres*.py' -print; echo tests/journaling/test_v2_db_integration.py; } | sort -u |
  xargs -P "$JOBS" -I{} bash -c 'postgres {}'
sql "DROP DATABASE IF EXISTS ${RUN}_template WITH (FORCE)"
"$PY" - "$OUT" <<'P'
import pathlib, re, sys
totals, bad = {}, []
for path in sorted(pathlib.Path(sys.argv[1]).glob("*.txt")):
    if path.name == "migrate.txt": continue
    body = path.read_text(errors="ignore"); last = body.strip().splitlines()[-1] if body.strip() else "no output"
    found = {kind: int(n) for n, kind in re.findall(r"(\d+) (passed|failed|skipped|errors?)", last)}
    for kind, n in found.items(): totals[kind] = totals.get(kind, 0) + n
    if not found and "no tests ran" not in last: bad.append(f"{path.name}: {last[:160]}")
    bad += [line[:200] for line in body.splitlines() if re.match(r"(FAILED|ERROR) tests/", line)]
print(totals); print("\n".join(bad) or "no failures"); print(sys.argv[1]); sys.exit(bool(bad))
P
