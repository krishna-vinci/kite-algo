"""Offline discovery catalog and static source checks. Never imports or runs a strategy.

``profile`` is an optional dict of evidence about one target. Every key is optional::

    {"target": "hosted", "target_id": "my-server", "source": "owner export",
     "checked_at": "2026-12-22T10:00:00+05:30",   # missing or >24h old = stale
     "operations": {"ctx.report": False},         # advertised support by catalog name
     "permissions": {"data": True},               # or a list of ALL granted names
     "packages": ["pandas"],                      # complete third-party list; also
                                                  # accepts [{"import_name": "pandas"}]
     "data_coverage": {...}}                      # passed through unchanged

A profile informs authoring only. The server checks again before saving.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import inspect
import json
import sys
import sysconfig
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from . import decisions, hosted
from .endpoint_manifest import PLATFORM_OPERATIONS, WORKER_HTTP_ENDPOINTS

__all__ = ["status", "validate_source"]

TARGETS = ("hosted", "external")
MAX_SOURCE_BYTES = 256 * 1024
_BASE_PACKAGES = {"requests", "httpx", "websockets"}
# Mirrors the runner profile in backend/strategies/readiness.py.
_HOSTED_PACKAGES = _BASE_PACKAGES | {"pandas", "numpy", "numba", "dateutil"}

_CTX_PERMISSIONS = {
    "quotes": "data", "candles": "data", "option_chain": "data", "cadence": "data",
    "entry_deadline": "data", "owned_cnc_quote": "data",
    "propose": "trade", "propose_and_execute": "trade", "propose_and_execute_once": "trade",
    "request_execution": "trade", "request_decision_execution": "trade",
    **{name: None for name in (
        "progress", "owned_work", "ready_book", "execution_requests", "wait_for_execution",
        "report_execution", "report", "log_decision", "positive_int", "positive_number")},
}
_LOCAL = {"ctx.positive_int", "ctx.positive_number", "hosted.cnc_target"}
# Client writes a hosted child may make; the platform governs each one.
_GOVERNED = {
    "submit_proposal", "request_execution", "submit_and_request_execution", "begin_decision",
    "commit_decision", "log_decision_event", "run_progress", "progress", "notify_run",
    "heartbeat", "run_heartbeat", "resolve_universe",
}
_TRADE = {"submit_proposal", "request_execution", "submit_and_request_execution",
          "begin_decision", "commit_decision", "decision_checkpoint"}
_ENDPOINTS = {e.public_method: e for e in (*WORKER_HTTP_ENDPOINTS, *PLATFORM_OPERATIONS)}
_DENIED = {name for name, e in _ENDPOINTS.items() if e.mutates and name not in _GOVERNED} | {
    "place_basket", "attach_run", "run", "preview_then_place_order"}
_OWNER = ("save_version", "run_now", "approve_execution", "issue_grant", "activate_schedule")

_REMEDIES = {
    "UNKNOWN_TARGET": "Use target 'hosted' or 'external'.",
    "PROFILE_STALE": "Refresh the target profile before relying on it; the server rechecks on save.",
    "PROFILE_TARGET_MISMATCH": "Supply a profile captured for the requested target.",
    "SOURCE_INVALID": "Supply non-empty Python source of at most 256 KiB.",
    "SYNTAX_ERROR": "Fix the reported syntax error and validate again.",
    "ENTRYPOINT_MISSING": "Add a module-level 'def main(ctx):'.",
    "ENTRYPOINT_INVALID": "Define one synchronous 'def main(ctx):' and do not rebind 'main'.",
    "PACKAGE_MISSING": "Remove the import, read through the platform API, or use your own external worker.",
    "PACKAGE_UNVERIFIED": "Confirm the package is installed in the worker environment.",
    "DYNAMIC_IMPORT": "Use static imports; dynamic code cannot be verified offline.",
    "HOSTED_MUTATION": "Use ctx.propose_and_execute_once or a session decision; the platform executes.",
    "OPERATION_UNAVAILABLE": "Upgrade the target or remove this call.",
    "UNKNOWN_HELPER": "Check the name against status() for the installed SDK.",
    "PERMISSION_DENIED": "Ask the owner to review the version's permissions, or remove the call.",
    "PERMISSION_REQUIRED": "Request this permission when saving; validation grants nothing.",
    "CLOCK_REQUIRED": "Run with a verified market session or pass an explicit trading day.",
}


def _issue(severity: str, code: str, message: str, line: Optional[int] = None) -> Dict[str, Any]:
    return {"severity": severity, "code": code, "message": message, "line": line,
            "remedy": _REMEDIES[code]}


def _evidence(target: str, profile: Optional[dict]) -> Dict[str, Any]:
    """Normalize the profile and report why any of it cannot be trusted."""
    if profile is not None and not isinstance(profile, dict):
        raise ValueError("profile must be a dict")
    raw, issues = dict(profile or {}), []
    if target not in TARGETS:
        issues.append(_issue("error", "UNKNOWN_TARGET", f"unknown target {target!r}"))
        raw = {}
    elif raw.get("target") not in (None, target):
        issues.append(_issue("warning", "PROFILE_TARGET_MISMATCH",
                             f"profile describes {raw['target']!r}; evidence ignored"))
        raw = {}
    operations = raw.get("operations", {})
    permissions = raw.get("permissions")
    packages = raw.get("packages")
    if not isinstance(operations, dict):
        raise ValueError("profile operations must be a dict of name to boolean")
    if isinstance(permissions, (list, tuple)):
        granted, complete = {str(p): True for p in permissions}, True
    elif permissions is None or isinstance(permissions, dict):
        granted, complete = dict(permissions or {}), False
    else:
        raise ValueError("profile permissions must be a dict or list")
    if packages is not None:
        if not isinstance(packages, (list, tuple)):
            raise ValueError("profile packages must be a list")
        packages = {str(p.get("import_name")) if isinstance(p, dict) else str(p) for p in packages}
    stale = False
    if raw:
        try:
            checked = datetime.fromisoformat(str(raw["checked_at"]).replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - checked
            stale = not timedelta(minutes=-5) <= age <= timedelta(hours=24)
        except (KeyError, ValueError, TypeError):
            stale = True
        if stale:
            issues.append(_issue("warning", "PROFILE_STALE", "profile is old or has no valid checked_at"))

    def permission(name: str) -> Optional[bool]:
        if name in granted:
            return granted[name] is True
        return False if complete else None

    return {"raw": raw, "issues": issues, "stale": stale, "operations": operations,
            "permission": permission, "packages": packages}


def _signature(owner: Any, dotted: str) -> Optional[str]:
    try:
        for part in dotted.split("."):
            owner = getattr(owner, part)
        if isinstance(owner, property):
            return None
        return str(inspect.signature(owner))
    except (AttributeError, TypeError, ValueError):
        return None


def _catalog() -> List[Dict[str, Any]]:
    from .client import KiteAlgoWorkerClient
    from .options.client import OptionWorkerClient

    rows: List[Dict[str, Any]] = []

    def add(name, surface, signature, targets, mutates=False, permission=None):
        rows.append({"name": name, "surface": surface, "signature": signature,
                     "targets": list(targets), "mutates": mutates, "permission": permission})

    for name, permission in _CTX_PERMISSIONS.items():
        add(f"ctx.{name}", "hosted", _signature(hosted.ChildContext, name), ["hosted"],
            permission == "trade" or name in ("progress", "log_decision", "report"), permission)
    add("hosted.cnc_target", "hosted", _signature(hosted, "cnc_target"), TARGETS)
    for name in ("checkpoint", "decide"):
        add(f"decisions.{name}", "hosted", _signature(decisions, name), ["hosted"], name == "decide", "trade")
    for name, endpoint in _ENDPOINTS.items():
        if name.startswith("options."):
            signature = _signature(OptionWorkerClient, name[len("options."):])
        else:
            signature = _signature(KiteAlgoWorkerClient, name)
        add(f"client.{name}", "client", signature,
            ["external"] if name in _DENIED else TARGETS, endpoint.mutates)
    for name in _OWNER:
        add(f"owner.{name}", "owner", None, [], True)
    return rows


def _hosted_permission(method: str) -> Optional[str]:
    """Hosted version permission implied by a client method, where known."""
    if method == "resolve_universe":
        return "data"
    if method == "notify":
        return "notify"
    if method in _TRADE:
        return "trade"
    endpoint = _ENDPOINTS.get(method) or _ENDPOINTS.get(method.replace("_snapshot", ""))
    path = endpoint.path if endpoint else ""
    if path.startswith(("/worker/market", "/worker/options/", "/worker/indicators", "/worker/universes",
                        "/worker/fundamentals")) and not endpoint.mutates:
        return "data"
    return None


def status(target: str = "hosted", profile: Optional[dict] = None) -> Dict[str, Any]:
    """Describe installed operations and what is known about them on ``target``."""
    from . import __version__
    from .reports import validate_report  # noqa: F401 - proves the helper is installed

    evidence = _evidence(target, profile)
    now = datetime.now(timezone.utc).isoformat()
    operations = _catalog()
    digest = hashlib.sha256(json.dumps(
        [[row["name"], row["signature"]] for row in operations]).encode()).hexdigest()
    for row in operations:
        permission = row["permission"]
        if row["surface"] == "client":
            method = row["name"][len("client."):]
            permission = (_hosted_permission(method) if target == "hosted"
                          else "market:read" if method == "refresh_fundamentals" else None)
        elif target != "hosted":
            permission = None
        advertised = evidence["operations"].get(row["name"])
        granted = evidence["permission"](permission) if permission else True
        source = "profile"
        if target not in TARGETS:
            state, reason, source = "unknown", "unknown target", "none"
        elif target not in row["targets"]:
            state, source = "unavailable", "sdk_policy"
            reason = ("owner-only action" if row["surface"] == "owner"
                      else f"not permitted for {target} strategies")
        elif row["name"] in _LOCAL:
            state, reason, source = "supported", "local helper", "installed_sdk"
        elif evidence["stale"]:
            state, reason = "unknown", "profile is stale"
        elif advertised is False:
            state, reason = "unavailable", "target does not advertise this operation"
        elif granted is False:
            state, reason = "unavailable", f"permission {permission!r} not granted"
        elif advertised is True and granted is True:
            state, reason = "supported", "advertised by target"
        else:
            state, reason, source = "unknown", "no target or permission evidence", "installed_sdk"
        row.update(permission=permission, state=state, reason=reason, source=source)
    raw = evidence["raw"]
    return {
        "schema_version": 1, "sdk_version": __version__, "catalog_digest": digest,
        "target": target, "target_id": raw.get("target_id") or raw.get("id"),
        "checked_at": now, "profile_checked_at": raw.get("checked_at"),
        "profile_source": raw.get("source"),
        "packages": sorted(evidence["packages"] if evidence["packages"] is not None
                           else _HOSTED_PACKAGES if target == "hosted" else _BASE_PACKAGES),
        "optional_local_packages": {pkg: importlib.util.find_spec(pkg) is not None
                                    for pkg in ("pyarrow", "pandas", "numpy", "numba")},
        "data_coverage": raw.get("data_coverage", "unknown"),
        "limits": {"source_bytes": MAX_SOURCE_BYTES, "report_bytes": 16384, "report_metrics": 12,
                   "report_rows": 25, "report_columns": 8, "report_series": 3, "report_points": 60},
        "operations": operations, "issues": evidence["issues"],
    }


def _is_stdlib(name: str) -> bool:
    names = getattr(sys, "stdlib_module_names", None)
    if names is not None:
        return name in names
    if name in sys.builtin_module_names:  # Python 3.9
        return True
    try:
        origin = str(getattr(importlib.util.find_spec(name), "origin", ""))
    except (ImportError, ValueError):
        return False
    return origin in ("built-in", "frozen") or (
        origin.startswith(sysconfig.get_paths()["stdlib"]) and "-packages" not in origin)


def _check_entrypoint(tree: ast.Module) -> Optional[Dict[str, Any]]:
    functions, rebound = [], None
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.name == "main":
                functions.append(node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)):
            targets = node.targets if isinstance(node, (ast.Assign, ast.Delete)) else [node.target]
            if any(isinstance(n, ast.Name) and n.id == "main" and not isinstance(n.ctx, ast.Load)
                   for t in targets for n in ast.walk(t)):
                rebound = node.lineno
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            if any((a.asname or a.name.split(".")[0]) == "main" for a in node.names):
                rebound = node.lineno
    if rebound or len(functions) > 1:
        return _issue("error", "ENTRYPOINT_INVALID", "'main' is bound more than once or reassigned",
                      rebound or functions[-1].lineno)
    if not functions:
        return _issue("error", "ENTRYPOINT_MISSING", "no module-level main(ctx)")
    function, args = functions[0], functions[0].args
    positional = [*args.posonlyargs, *args.args]
    if (isinstance(function, ast.AsyncFunctionDef) or not (positional or args.vararg)
            or len(positional) - len(args.defaults) > 1
            or any(default is None for default in args.kw_defaults)):
        return _issue("error", "ENTRYPOINT_INVALID", "main cannot be called synchronously as main(ctx)",
                      function.lineno)
    return None


def _imports(tree: ast.Module):
    """Return ``(name, line, guarded)`` imports and lines that use dynamic code."""
    found, dynamic = [], []

    def visit(node, guarded):
        if isinstance(node, ast.Import):
            found.extend((a.name.split(".")[0], node.lineno, guarded) for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                dynamic.append(node.lineno)
            elif node.module:
                found.append((node.module.split(".")[0], node.lineno, guarded))
        elif isinstance(node, ast.Call):
            func = node.func
            if (isinstance(func, ast.Name) and func.id in ("exec", "eval", "__import__", "import_module")
                    or isinstance(func, ast.Attribute) and func.attr == "import_module"):
                dynamic.append(node.lineno)
        if isinstance(node, ast.Try):
            catches = any(h.type is not None and any(
                getattr(n, "id", None) in ("ImportError", "ModuleNotFoundError")
                for n in ast.walk(h.type)) for h in node.handlers)
            for child in node.body:
                visit(child, guarded or catches)
            for child in [*node.handlers, *node.orelse, *node.finalbody]:
                visit(child, guarded)
            return
        for child in ast.iter_child_nodes(node):
            visit(child, guarded)

    visit(tree, False)
    return found, dynamic


def _references(tree: ast.Module):
    """Yield ``(operation, line)`` for uses traceable to ``ctx`` or an SDK import.

    Deliberately narrow: an ambiguous local name is ignored rather than guessed.
    """
    nodes = list(ast.walk(tree))
    roots = {"ctx"}
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == "main":
            positional = [*node.args.posonlyargs, *node.args.args]
            if positional:
                roots.add(positional[0].arg)
    aliases: Dict[str, str] = {name: "ctx" for name in roots}

    def resolve(node) -> Optional[str]:
        if isinstance(node, ast.Name):
            return aliases.get(node.id)
        if isinstance(node, ast.Attribute):
            base = resolve(node.value)
            return f"{base}.{node.attr}" if base else None
        return None

    params = {n.arg for n in nodes if isinstance(n, ast.arg)} - roots
    stores: Dict[str, int] = {}
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            stores[node.id] = stores.get(node.id, 0) + 1
    for node in sorted((n for n in nodes if isinstance(n, ast.Assign)), key=lambda n: n.lineno):
        value = resolve(node.value)
        name = node.targets[0].id if isinstance(node.targets[0], ast.Name) else None
        if value and name and len(node.targets) == 1 and stores.get(name) == 1 and name not in params:
            aliases[name] = value
    imported = {}
    for node in nodes:
        if isinstance(node, ast.ImportFrom) and not node.level and (
                node.module or "").split(".")[0] == "kite_algo_worker":
            for alias in node.names:
                if node.module.endswith(".decisions") and alias.name in ("decide", "checkpoint"):
                    imported[alias.asname or alias.name] = f"decisions.{alias.name}"
                elif node.module.endswith(".authoring") and alias.name == "run_paper":
                    imported[alias.asname or alias.name] = "authoring.run_paper"
                elif alias.name == "preview_then_place_order":
                    imported[alias.asname or alias.name] = f"client.{alias.name}"
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in imported:
            if imported[node.id] == "authoring.run_paper":
                yield "ctx.cadence", node.lineno
                yield "ctx.request_decision_execution", node.lineno
            else:
                yield imported[node.id], node.lineno
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            chain = resolve(node)
            if not chain:
                continue
            parts = chain.split(".")[1:]
            if parts[:2] == ["run", "client"]:
                parts = parts[1:]
            if parts[0] == "client" and len(parts) > 1:
                if parts[1] != "options":
                    yield f"client.{parts[1]}", node.lineno
                elif len(parts) > 2:
                    yield f"client.options.{parts[2]}", node.lineno
            elif parts[0] == "run" and len(parts) > 1:
                yield f"run.{parts[1]}", node.lineno
            elif len(parts) == 1:
                yield f"ctx.{parts[0]}", node.lineno


def validate_source(source: str, target: str = "hosted",
                    profile: Optional[dict] = None) -> Dict[str, Any]:
    """Statically check source text. ``ok`` means no error, not a runtime guarantee."""
    evidence = _evidence(target, profile)
    issues: List[Dict[str, Any]] = list(evidence["issues"])
    imports: List[str] = []
    permissions: set = set()

    def result():
        unique = list({(i["code"], i["message"], i["line"]): i for i in issues}.values())
        unique.sort(key=lambda i: i["line"] or 0)
        return {"ok": not any(i["severity"] == "error" for i in unique), "issues": unique,
                "imports": imports, "permissions": sorted(permissions)}

    if target not in TARGETS:
        return result()
    try:
        if not isinstance(source, str) or not source.strip() or len(source.encode()) > MAX_SOURCE_BYTES:
            raise ValueError("source is empty, not text or too large")
        tree = ast.parse(source, filename="<strategy>")
    except SyntaxError as exc:
        issues.append(_issue("error", "SYNTAX_ERROR", str(exc.msg), exc.lineno))
        return result()
    except (ValueError, RecursionError, MemoryError) as exc:
        issues.append(_issue("error", "SOURCE_INVALID", str(exc) or "source cannot be parsed"))
        return result()

    if target == "hosted":
        entrypoint = _check_entrypoint(tree)
        if entrypoint:
            issues.append(entrypoint)

    soft = "warning" if evidence["stale"] else "error"
    found, dynamic = _imports(tree)
    imports.extend(sorted({name for name, _, _ in found}))
    packages = evidence["packages"]
    available = packages if packages is not None else (
        _HOSTED_PACKAGES if target == "hosted" else _BASE_PACKAGES)
    provided = {"kite_algo_worker"} | ({"backend"} if target == "hosted" else set())
    for name, line, guarded in found:
        if name in available or name in provided or _is_stdlib(name):
            continue
        if target == "external" and packages is None:
            issues.append(_issue("warning", "PACKAGE_UNVERIFIED", f"cannot verify package {name!r}", line))
        else:
            issues.append(_issue("warning" if guarded else soft, "PACKAGE_MISSING",
                                 f"package {name!r} is not available on {target}", line))
    issues.extend(_issue("warning", "DYNAMIC_IMPORT", "dynamic or relative code loading", line)
                  for line in dynamic)

    members = set(dir(hosted.ChildContext)) | set(hosted.ChildContext.__dataclass_fields__)
    assigned = {n.attr for n in ast.walk(tree)
                if isinstance(n, ast.Attribute) and isinstance(n.ctx, ast.Store)}
    for operation, line in _references(tree):
        surface, method = operation.split(".", 1)
        permission = None
        if target == "hosted":
            base = method.split(".")[-1]
            key = method if method.startswith("options.") else base
            if surface in ("client", "run") and (
                    key in _DENIED or key.replace("_snapshot", "") in _DENIED
                    or surface == "run" and base in _DENIED):
                issues.append(_issue("error", "HOSTED_MUTATION",
                                     f"{operation} is not permitted for hosted strategies", line))
                continue
            if surface == "ctx":
                if method not in members and method not in assigned:
                    issues.append(_issue("warning", "UNKNOWN_HELPER",
                                         f"{operation} is not in the installed SDK", line))
                permission = _CTX_PERMISSIONS.get(method)
                if method in ("cadence", "session"):
                    issues.append(_issue("info", "CLOCK_REQUIRED", f"{operation} depends on a clock", line))
            elif surface == "decisions":
                permission = "trade"
            else:
                permission = _hosted_permission(method)
        elif method == "refresh_fundamentals":
            permission = "market:read"
        if evidence["operations"].get(operation) is False:
            issues.append(_issue(soft, "OPERATION_UNAVAILABLE",
                                 f"target does not advertise {operation}", line))
        if permission:
            permissions.add(permission)
            granted = evidence["permission"](permission)
            if granted is False:
                issues.append(_issue(soft, "PERMISSION_DENIED",
                                     f"{operation} needs {permission!r}", line))
            elif granted is None:
                issues.append(_issue("info", "PERMISSION_REQUIRED",
                                     f"source needs {permission!r} permission"))
    return result()
