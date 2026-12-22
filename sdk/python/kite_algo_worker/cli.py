"""``kite-algo``: status, init, validate, backtest and upload. Needs no credentials or network.

Each command is also a plain function. Only ``backtest`` runs strategy code.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from importlib import import_module
from pathlib import Path
from typing import Any, Dict, List, Optional

from .capabilities import TARGETS, status, validate_source

PACKAGE = Path(__file__).resolve().parent
TEMPLATES = {
    "etf": {"budget_inr": 10000},
    "portfolio": {"budget_inr": 100000, "universe": "momentum-five"},
    "spread": {"enter_above": 25000},
}
_RESEARCH_HELP = 'Install the optional extra: pip install "kite-algo-worker[research]"'


def list_skills() -> List[Dict[str, Any]]:
    """Packaged skills with the catalog schema version each one declares."""
    skills = []
    for path in sorted(PACKAGE.glob("skills/*/SKILL.md")):
        found = re.search(r"schema_version\W+(\d+)", path.read_text(encoding="utf-8"))
        version = int(found.group(1)) if found else None
        skills.append({"name": path.parent.name, "path": str(path),
                       "schema_version": version, "compatible": version == 1})
    return skills


def init_project(template: str, directory: str = ".", *, skills: bool = False) -> Dict[str, Any]:
    """Create strategy.py and params.json. Existing files are never replaced."""
    if template not in TEMPLATES:
        raise ValueError(f"unknown template {template!r}")
    root = Path(directory)
    files = {
        root / "strategy.py": (PACKAGE / "templates" / f"{template}.py").read_bytes(),
        root / "params.json": (json.dumps(TEMPLATES[template], indent=2) + "\n").encode(),
    }
    properties = {
        key: {"type": "string", "minLength": 1} if isinstance(value, str)
        else {"type": "number", "exclusiveMinimum": 0}
        for key, value in TEMPLATES[template].items()
    }
    schema = {"type": "object", "properties": properties, "required": list(properties)}
    files[root / "schema.json"] = (json.dumps(schema, indent=2) + "\n").encode()
    if template == "spread":
        risk = {"allowed_structure_families": ["vertical_spread"], "naked_permitted": False}
        files[root / "risk.json"] = (json.dumps(risk, indent=2) + "\n").encode()
    if skills:
        for skill in list_skills():
            target = root / ".agents" / "skills" / skill["name"] / "SKILL.md"
            files[target] = Path(skill["path"]).read_bytes()
    existing = [str(path) for path in files if path.exists() or path.is_symlink()]
    if existing:
        raise ValueError("refusing to overwrite: " + ", ".join(existing))
    for path, content in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as handle:
            handle.write(content)
    return {"template": template, "files": [str(path) for path in files],
            "permissions": ["data", "trade"]}


def validate_file(path: str, target: str = "hosted", *, profile: Optional[dict] = None,
                  data: Optional[str] = None, mapping: Optional[dict] = None,
                  start: Optional[str] = None, end: Optional[str] = None) -> Dict[str, Any]:
    """Static check, plus dataset coverage when ``data`` is given and the source passes."""
    source = Path(path).read_bytes().decode("utf-8")
    report = validate_source(source, target, profile)
    if report["ok"]:
        tree = ast.parse(source)
        symbols = next((node.value for node in tree.body if isinstance(node, ast.Assign)
                        and any(isinstance(n, ast.Name) and n.id == "SYMBOLS" for n in node.targets)), None)
        reads = any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
                    and n.func.id == "read_inputs" for n in ast.walk(tree))
        report["history_reads_min"] = len(symbols.elts) if reads and isinstance(symbols, (ast.Tuple, ast.List)) else None
        report["report_titles"] = [n.args[0].value for n in ast.walk(tree)
                                   if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                                   and n.func.attr == "report" and n.args and isinstance(n.args[0], ast.Constant)
                                   and isinstance(n.args[0].value, str)]
        if reads:
            report["report_titles"].append("Paper decision")
    if data is not None and report["ok"]:
        study = import_module(".study", __package__)
        coverage = study.inspect_data(source, data, mapping=mapping, start=start, end=end)
        report["data"] = coverage
        if coverage["missing_symbols"] or coverage["price_jumps"] or coverage["symbol_changes"]:
            report["ok"] = False
            report["issues"].append(dict(severity="error", code="DATA_INCOMPLETE",
                                         message="Missing symbols, price jumps or changed identities.",
                                         remedy="Review the coverage and provide a consistent series."))
    return report


def backtest_file(path: str, data: str, **options: Any) -> Dict[str, Any]:
    """Run a study. This executes ``path`` in this process, so pass trusted code only."""
    return import_module(".study", __package__).run_study(path, data, **options)


def package_upload(path: str, output: str = "strategy.kite.json", *, schema: Optional[dict] = None,
                   trade: bool = False, notify: bool = False,
                   risk_policy: Optional[dict] = None) -> Dict[str, Any]:
    """Write an inert draft for owner review. Nothing is sent, saved on a server or started."""
    source = Path(path).read_bytes().decode("utf-8")
    report = validate_source(source)
    if not report["ok"]:
        return {"ok": False, "issues": report["issues"]}
    capabilities = {"data": True, **({"trade": True} if trade else {}),
                    **({"notify": True} if notify else {})}
    required = report["permissions"]
    warnings = []
    if "option_structure" in source and risk_policy is None:
        warnings.append("Option proposals need an options risk policy (--risk-policy).")
    handoff = import_module(".handoff", __package__)
    draft = handoff.make_draft(source, parameters_schema=schema, capabilities=capabilities,
                               risk_policy=risk_policy)
    content = json.dumps(draft, ensure_ascii=False, indent=2) + "\n"
    target = Path(output)
    if target.is_symlink() or not (target.is_file() and target.read_text(encoding="utf-8") == content):
        if target.exists() or target.is_symlink():
            raise ValueError(f"refusing to overwrite {output}; move it or choose --output")
        with target.open("x", encoding="utf-8") as handle:
            handle.write(content)
    return {"ok": True, "file": str(target), "sha256": draft["sha256"],
            "requested_permissions": sorted(capabilities), "required_permissions": required,
            "warnings": warnings,
            "next_steps": [
                "Sign in to Kite Algo and import this file from your computer.",
                "Check the target, source difference, permissions and digest before saving.",
                "Saving a version does not start it.",
            ]}


def _json_file(path: Optional[str]) -> Optional[dict]:
    if path is None:
        return None
    value = json.loads(Path(path).read_bytes().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="machine-readable output")
    dataset = argparse.ArgumentParser(add_help=False)
    dataset.add_argument("--mapping", metavar="JSON_FILE", help="column mapping for the dataset")
    dataset.add_argument("--start")
    dataset.add_argument("--end")

    parser = argparse.ArgumentParser(prog="kite-algo", description="Write and check Kite Algo strategies.")
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name, text, *parents):
        return commands.add_parser(name, help=text, description=text, parents=[common, *parents])

    sub = command("status", "Show installed operations and target support.")
    sub.add_argument("--target", default="hosted", help=" or ".join(TARGETS))
    sub.add_argument("--profile", metavar="JSON_FILE")

    sub = command("init", "Create strategy.py and params.json from a template.")
    sub.add_argument("template", choices=sorted(TEMPLATES))
    sub.add_argument("--dir", default=".")
    sub.add_argument("--skills", action="store_true", help="also copy skills into .agents/skills/")

    sub = command("validate", "Check source without running it.", dataset)
    sub.add_argument("strategy")
    sub.add_argument("--target", default="hosted", choices=TARGETS)
    sub.add_argument("--profile", metavar="JSON_FILE")
    sub.add_argument("--data", metavar="PATH")

    sub = command("backtest", "RUNS the strategy locally. Use trusted code only.", dataset)
    sub.add_argument("strategy")
    sub.add_argument("--data", required=True, metavar="PATH")
    sub.add_argument("--params", metavar="JSON_FILE")
    sub.add_argument("--capital", type=float, default=100000)
    sub.add_argument("--fees", metavar="JSON_FILE")
    sub.add_argument("--slippage-bps", type=float, default=0)
    sub.add_argument("--output", metavar="JSON_FILE", help="save the full result (new file)")

    sub = command("upload", "Write an inert draft file for owner review in the app.")
    sub.add_argument("strategy")
    sub.add_argument("--schema", metavar="JSON_FILE", help="parameter schema")
    sub.add_argument("--trade", action="store_true", help="request trade permission")
    sub.add_argument("--notify", action="store_true", help="request notify permission")
    sub.add_argument("--risk-policy", metavar="JSON_FILE")
    sub.add_argument("--output", default="strategy.kite.json")
    return parser


def _run(args: argparse.Namespace) -> Dict[str, Any]:
    if args.command == "status":
        result = status(args.target, _json_file(args.profile))
        result["skills"] = list_skills()
        for skill in result["skills"]:
            copy = Path(".agents/skills") / skill["name"] / "SKILL.md"
            if copy.is_file():
                skill["copy_matches"] = copy.read_bytes() == Path(skill["path"]).read_bytes()
                if not skill["copy_matches"]:
                    result["issues"].append(dict(severity="warning", code="SKILL_COPY_DIFFERS",
                                                 message=str(copy), remedy="Review against the installed copy."))
        return result
    if args.command == "init":
        return init_project(args.template, args.dir, skills=args.skills)
    if args.command == "validate":
        return validate_file(args.strategy, args.target, profile=_json_file(args.profile),
                             data=args.data, mapping=_json_file(args.mapping),
                             start=args.start, end=args.end)
    if args.command == "upload":
        return package_upload(args.strategy, args.output, schema=_json_file(args.schema),
                              trade=args.trade, notify=args.notify,
                              risk_policy=_json_file(args.risk_policy))
    if args.output and Path(args.output).exists():
        raise ValueError(f"refusing to overwrite {args.output}")
    print(f"Running {args.strategy} as trusted local code.", file=sys.stderr)
    result = backtest_file(
        args.strategy, args.data, params=_json_file(args.params), capital=args.capital,
        mapping=_json_file(args.mapping), start=args.start, end=args.end,
        fees=_json_file(args.fees), slippage_bps=args.slippage_bps)
    if args.output:
        with Path(args.output).open("x", encoding="utf-8") as handle:
            json.dump(result, handle, indent=2)
    return result


def _issue_lines(issues: List[Dict[str, Any]]) -> List[str]:
    lines = []
    for issue in issues:
        where = f" line {issue['line']}" if issue.get("line") else ""
        lines.append(f"{issue['severity'].upper()} {issue['code']}{where}: {issue['message']}")
        lines.append(f"  Fix: {issue['remedy']}")
    return lines


def _text(command: str, result: Dict[str, Any]) -> str:
    def value(item):
        return item if isinstance(item, str) else json.dumps(item)

    if command == "status":
        lines = [f"SDK {result['sdk_version']}, target {result['target']}",
                 f"Profile checked: {result['profile_checked_at'] or 'never (offline)'}",
                 f"Data coverage: {value(result['data_coverage'])}",
                 "Packages: " + ", ".join(result["packages"])]
        lines += [f"{row['state']:<11} {row['name']}"
                  + (f" [{row['permission']}]" if row["permission"] else "") + f": {row['reason']}"
                  for row in result["operations"]]
        lines += [f"Skill {s['name']}: {s['path']}"
                  + ("" if s["compatible"] else " (incompatible catalog version)") for s in result["skills"]]
        lines += _issue_lines(result["issues"])
    elif command == "init":
        lines = ["Created " + path for path in result["files"]]
        lines += ["This template needs data and trade permissions.",
                  "Edit params.json, then run: kite-algo validate strategy.py"]
    elif command == "validate":
        lines = ["Static checks passed." if result["ok"] else "Validation failed."]
        lines += _issue_lines(result["issues"])
        lines.append("Imports: " + (", ".join(result["imports"]) or "none"))
        lines.append("Permissions: " + (", ".join(result["permissions"]) or "none detected"))
        if result.get("history_reads_min") is not None:
            lines.append(f"History requests per check: at least {result['history_reads_min']}")
        if result.get("report_titles"):
            lines.append("Report titles: " + ", ".join(result["report_titles"]))
        if "data" in result:
            lines.append("Data coverage: " + json.dumps(result["data"], indent=2))
    elif command == "upload":
        if not result["ok"]:
            lines = ["No draft written.", *_issue_lines(result["issues"])]
        else:
            lines = [f"Draft written: {result['file']}", f"SHA-256: {result['sha256']}",
                     "Requested permissions: " + ", ".join(result["requested_permissions"])]
            lines += ["WARNING: " + text for text in result["warnings"]]
            lines += result["next_steps"]
    else:
        lines = [f"{key}: {json.dumps(result[key], indent=2)}"
                 for key in ("trial_count", "metrics", "limitations")]
        lines.append("Use --output result.json for the daily timeline and reproducibility details.")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        result = _run(args)
        output = json.dumps(result, indent=2) if args.json else _text(args.command, result)
    except Exception as exc:  # one readable line instead of a traceback
        message = f"{type(exc).__name__}: {exc}"
        hint = _RESEARCH_HELP if isinstance(exc, ImportError) and args.command in (
            "backtest", "validate") else None
        if args.json:
            print(json.dumps({"ok": False, "error": message, "remedy": hint}))
        else:
            print("error: " + message + (f"\n{hint}" if hint else ""), file=sys.stderr)
        return 1
    print(output)
    if args.command == "status":
        return 1 if any(i["severity"] == "error" for i in result["issues"]) else 0
    return 0 if result.get("ok", True) else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
