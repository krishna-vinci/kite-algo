"""Run a private copy of the release script with synthetic services only."""

import os
from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("fault", ["", "worker-gateway", "dump", "claims"])
def test_release_orders_services_and_stops_on_failure(tmp_path, fault):
    script = tmp_path / "scripts/release.sh"
    script.parent.mkdir()
    script.write_bytes((Path(__file__).parents[2] / "scripts/release.sh").read_bytes())
    # Never fall through to the host Docker binary, login helper or API.
    for name in ("git", "docker", "curl", "python3", "date", "sleep"):
        stub = tmp_path / name
        stub.write_text("""#!/bin/sh
echo "${0##*/} $*" >> "$HOME/commands"
case "${0##*/} $*" in
  'git branch '*) echo development ;;
  'date +%H%M') echo 1000 ;;
  'date +%u') echo 6 ;;
  *pg_restore*) [ "$FAULT" != dump ] ;;
  *pg_dump*) echo archive ;;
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
    if fault:
        assert result.returncode != 0
        assert "up -d --no-deps --no-build strategy-runner" not in calls
        if fault != "worker-gateway":
            assert " up -d " not in calls
        return
    assert result.returncode == 0, result.stderr
    services = ("market-runtime", "finance-app", "--force-recreate worker-gateway", "strategy-runner", "frontend-next")
    ordered = [calls.index("up -d --no-deps --no-build " + service) for service in services]
    assert ordered == sorted(ordered)
    assert calls.index("stop -t 35 strategy-runner") < ordered[0]
    assert calls.index("id-worker-gateway", ordered[2]) < ordered[3]
    assert "pg_restore -l" in calls and "platform/watchdog" in calls
    assert "git push" not in calls
