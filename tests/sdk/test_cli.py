import json

import pytest

from kite_algo_worker.cli import TEMPLATES, main


@pytest.fixture(autouse=True)
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


def output(capsys, *argv, code=0):
    assert main([*argv, "--json"]) == code
    return json.loads(capsys.readouterr().out)


def test_status_and_usage(capsys):
    result = output(capsys, "status")
    assert result["target"] == "hosted" and isinstance(result["skills"], list)
    assert output(capsys, "status", "--target", "cloud", code=1)["issues"]
    assert main(["nonsense"]) == 2


@pytest.mark.parametrize("template", sorted(TEMPLATES))
def test_init_then_validate_without_overwrite(project, capsys, template):
    output(capsys, "init", template)
    assert json.loads((project / "params.json").read_text()) == TEMPLATES[template]
    assert not (project / ".agents").exists()
    result = output(capsys, "validate", "strategy.py")
    assert result["ok"] and result["permissions"] == ["data", "trade"]
    (project / "strategy.py").write_text("mine")
    assert not output(capsys, "init", template, code=1)["ok"]
    assert (project / "strategy.py").read_text() == "mine"


def test_validate_failure_has_clear_text(project, capsys):
    (project / "bad.py").write_text("x = 1\n")
    assert main(["validate", "bad.py"]) == 1
    text = capsys.readouterr().out
    assert "ENTRYPOINT_MISSING" in text and "Fix:" in text
    assert main(["validate", "absent.py"]) == 1


def test_upload_writes_inert_draft(project, capsys):
    import hashlib
    source = "raise SystemExit(9)\r\ndef main(ctx):\r\n    ctx.propose({})\r\n"
    (project / "strategy.py").write_bytes(source.encode())
    assert "--trade" in output(capsys, "upload", "strategy.py", code=1)["error"]
    args = ["upload", "strategy.py", "--trade"]
    receipt = output(capsys, *args)
    draft = json.loads((project / "strategy.kite.json").read_text())
    assert receipt["sha256"] == hashlib.sha256(draft["payload"].encode()).hexdigest()
    assert json.loads(draft["payload"])["source"] == source
    assert receipt == output(capsys, *args)
    (project / "strategy.py").write_text("def main(ctx):\n    pass\n")
    assert not output(capsys, "upload", "strategy.py", code=1)["ok"]


def test_refuses_credential_and_flags_modified_skill_copy(project, capsys):
    output(capsys, "init", "etf", "--skills")
    skill = project / ".agents/skills/kite-release/SKILL.md"
    assert skill.is_file()
    skill.write_text("old copy")
    assert output(capsys, "status")["issues"][0]["code"] == "SKILL_COPY_DIFFERS"
    (project / "strategy.py").write_text('api_key = "example"\ndef main(ctx): pass')
    assert "credential" in output(capsys, "upload", "strategy.py", code=1)["error"]
    assert not (project / "strategy.kite.json").exists()


@pytest.mark.parametrize("template", sorted(TEMPLATES))
def test_starters_export_for_review(project, capsys, template):
    output(capsys, "init", template)
    args = ["upload", "strategy.py", "--trade", "--schema", "schema.json"]
    if template == "spread":
        args.extend(["--risk-policy", "risk.json"])
    assert output(capsys, *args)["warnings"] == []
    document = json.loads((project / "strategy.kite.json").read_text())
    version = json.loads(document["payload"])
    assert set(version["parameters_schema"]["required"]) == set(TEMPLATES[template])
    assert version["capabilities"] == {"data": True, "trade": True, "notify": False}
