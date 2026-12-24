import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from kite_algo_worker.capabilities import status, validate_source

ROOT = Path(__file__).resolve().parents[2]


def profile(**extra):
    return {"checked_at": datetime.now(timezone.utc).isoformat(), **extra}


def codes(result, severity="error"):
    return {i["code"] for i in result["issues"] if i["severity"] == severity}


def body(*lines):
    return "def main(ctx):\n" + "".join(f"    {line}\n" for line in lines)


def operations(**kwargs):
    return {row["name"]: row for row in status(**kwargs)["operations"]}


def test_catalog_is_json_and_distinguishes_targets():
    json.dumps(status())
    hosted = operations()
    assert hosted["ctx.report"]["state"] == "unknown"
    assert hosted["ctx.report"]["signature"]
    assert hosted["client.place_order"]["state"] == "unavailable"
    assert hosted["owner.run_now"]["state"] == "unavailable"
    assert hosted["hosted.cnc_target"]["state"] == "supported"
    assert hosted["client.get_quotes"]["permission"] == "data"
    external = operations(target="external")
    assert external["client.get_quotes"]["permission"] is None
    assert external["client.refresh_fundamentals"]["permission"] == "market:read"
    assert external["ctx.report"]["state"] == "unavailable"


def test_profile_evidence_old_server_and_stale_snapshot():
    evidence = profile(operations={"ctx.report": False, "ctx.quotes": True},
                       permissions=["data"])
    rows = operations(profile=evidence)
    assert rows["ctx.report"]["state"] == "unavailable"
    assert rows["ctx.quotes"]["state"] == "supported"
    assert rows["ctx.propose"]["state"] == "unavailable"
    source = body("ctx.report('x')")
    assert "OPERATION_UNAVAILABLE" in codes(validate_source(source, profile=evidence))
    stale = {**evidence, "checked_at": "2000-01-01T00:00:00Z"}
    assert operations(profile=stale)["ctx.quotes"]["state"] == "unknown"
    result = validate_source(source, profile=stale)
    assert result["ok"] and "PROFILE_STALE" in codes(result, "warning")


def test_unknown_target_and_bad_profile():
    assert not validate_source(body("pass"), target="cloud")["ok"]
    assert {r["state"] for r in status("cloud")["operations"]} == {"unknown"}
    with pytest.raises(ValueError):
        status(profile=[])


def test_starter_is_valid_without_execution():
    path = ROOT / "frontend-next/features/strategies/lib/starter.ts"
    source = path.read_text(encoding="utf-8").split("HOSTED_STARTER_SOURCE = `", 1)[1].split("`;", 1)[0]
    result = validate_source(source)
    assert result["ok"], result
    assert result["permissions"] == ["data"]
    assert validate_source("raise SystemExit(1)\n" + body("pass"))["ok"]


@pytest.mark.parametrize("line", [
    "ctx.client.place_order('r', {})",
    "ctx.client.options.enter('r')",
    "ctx.run.client.exit_run('r')",
    "c = ctx.client; c.cancel_order('r', 'o')",
])
def test_hosted_mutations_denied_with_line_and_remedy(line):
    result = validate_source(body(line))
    issue = next(i for i in result["issues"] if i["code"] == "HOSTED_MUTATION")
    assert not result["ok"] and issue["line"] == 2 and issue["remedy"]
    assert "HOSTED_MUTATION" not in codes(validate_source(body(line), target="external"))


def test_unrelated_names_and_governed_calls_are_not_flagged():
    source = body(
        "broker.place_order()", "df.eval('a + b')", "ctx.params.get('run')",
        "ctx.client.get_order_snapshot('o')", "ctx.propose_and_execute_once('k', {})",
    )
    result = validate_source(source)
    assert result["ok"], result
    assert not codes(result, "warning")
    assert "trade" in result["permissions"]
    denied = validate_source(source, profile=profile(permissions={"trade": False}))
    assert "PERMISSION_DENIED" in codes(denied)


def test_imports_and_dynamic_code():
    missing = validate_source("import sklearn\n" + body("pass"))
    assert "PACKAGE_MISSING" in codes(missing) and missing["imports"] == ["sklearn"]
    guarded = "try:\n    import sklearn\nexcept ImportError:\n    sklearn = None\n" + body("pass")
    assert validate_source(guarded)["ok"]
    external = validate_source("import sklearn\n", target="external")
    assert external["ok"] and "PACKAGE_UNVERIFIED" in codes(external, "warning")
    dynamic = validate_source(body("__import__(ctx.params['m'])"))
    assert "DYNAMIC_IMPORT" in codes(dynamic, "warning")


@pytest.mark.parametrize("source", [
    "", "def main(:", "x = 1", "async def main(ctx): pass",
    "def main(a, b): pass", "def main(ctx): pass\nmain = None",
])
def test_invalid_sources(source):
    assert not validate_source(source)["ok"]
