"""Run a private copy of the release script with synthetic services only."""

import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("fault", ["", "worker-gateway", "dump", "claims", "writer", "grants"])
def test_release_orders_services_and_stops_on_failure(tmp_path, fault):
    script = tmp_path / "scripts/release.sh"
    script.parent.mkdir()
    source = Path(__file__).parents[2] / "scripts"
    script.write_bytes((source / "release.sh").read_bytes())
    query = script.parent / "release_authority.sql"
    query.write_bytes((source / "release_authority.sql").read_bytes())
    # Never fall through to the host Docker binary, login helper or API.
    for name in ("git", "docker", "curl", "python3", "date", "sleep"):
        stub = tmp_path / name
        stub.write_text("""#!/bin/sh
echo "${0##*/} $*" >> "$HOME/commands"
case "${0##*/} $*" in
  'git branch '*) echo development ;;
  'git rev-parse HEAD') echo bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb ;;
  'docker image inspect '*) echo aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ;;
  'date +%H%M') echo 1000 ;;
  'date +%u') echo 6 ;;
  *pg_restore*) [ "$FAULT" != dump ] ;;
  *pg_dump*) echo archive ;;
  *pg_locks*)
    if [ -f "$HOME/api-started" ] && [ "$FAULT" = writer ]; then echo '0|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
    elif [ -f "$HOME/api-started" ] && [ "$FAULT" = grants ]; then echo '1|bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
    else echo '1|aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'; fi ;;
  *'up -d '*finance-app) touch "$HOME/api-started" ;;
  *psql*) if [ "$FAULT" = claims ]; then echo 1; else echo 0; fi ;;
  *' ps -q '*) for service do :; done; echo "id-$service" ;;
  'docker inspect '*Health*) case "$*" in
    *gateway*) if [ "$FAULT" = worker-gateway ]; then echo unhealthy; else echo healthy; fi ;;
    *) echo healthy ;;
  esac ;;
  'docker inspect '*) echo sha256:backup ;;
  'docker logs '*) : ;;
  'curl '*) echo 200 ;;
esac
""")
        stub.chmod(0o700)
    result = subprocess.run(
        ["/bin/bash", str(script), "--frontend"], capture_output=True, text=True, timeout=5,
        env={"HOME": str(tmp_path), "PATH": f"{tmp_path}:/usr/bin:/bin", "FAULT": fault},
    )
    calls = (tmp_path / "commands").read_text()
    start = "up -d --no-deps --no-build --pull never "
    if fault:
        assert result.returncode != 0
        assert start + "strategy-runner" not in calls
        if fault in {"claims", "dump"}:
            assert " up -d " not in calls
        else:
            assert start + "finance-app" in calls
            assert "Release interrupted" in result.stderr
        if fault in {"writer", "grants"}:
            assert "reconcile before resuming" in result.stderr
        return
    assert result.returncode == 0, result.stderr
    services = ("market-runtime", "finance-app", "--force-recreate worker-gateway", "frontend-next", "strategy-runner")
    ordered = [calls.index(start + service) for service in services]
    assert ordered == sorted(ordered)
    assert calls.index("stop -t 35 strategy-runner") < ordered[0]
    assert calls.index("id-worker-gateway", ordered[2]) < ordered[3]
    assert "pg_restore -l" in calls and "platform/watchdog" in calls
    assert "runner-compose.tar " + "a" * 40 + " -- compose.yml compose.worker.yml compose.supervisor.yml" in calls
    assert "compose config" not in calls
    assert "git push" not in calls
