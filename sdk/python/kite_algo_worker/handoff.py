"""Create a review document. No app, file system or broker access."""
from __future__ import annotations

import hashlib
import json
import re

from .capabilities import validate_source


_SECRET = re.compile(
    r"""(?ix)
    -----BEGIN\s+(?:\w+\s+)?PRIVATE\s+KEY-----
    |\b(?:api[_-]?key|secret|password|access[_-]?token|refresh[_-]?token|api[_-]?secret|authorization)
      ["']?\s*[:=]\s*["'][^"'\n]+
    |\b(?:ghp_|sk-|AKIA)[\w-]{14,}
    |\bBearer\s+[\w.-]{12,}
    """
)


def make_draft(source, parameters_schema=None, capabilities=None, risk_policy=None):
    """Build the exact hosted version payload and fingerprint for a Practice import."""
    schema = {} if parameters_schema is None else parameters_schema
    if not isinstance(schema, dict) or (risk_policy is not None and not isinstance(risk_policy, dict)):
        raise ValueError("Provide JSON objects for the schema and risk policy.")
    flags = dict(data=True, trade=False, notify=False)
    if capabilities is not None:
        if (not isinstance(capabilities, dict) or capabilities.keys() - flags.keys()
                or not all(type(v) is bool for v in capabilities.values())):
            raise ValueError("Use boolean data, trade and notify capabilities only.")
        flags.update(capabilities)
    result = validate_source(source)
    if not result["ok"]:
        raise ValueError(next(i["message"] for i in result["issues"] if i["severity"] == "error"))
    for name in result["permissions"]:
        if not flags.get(name):
            raise ValueError(f"Review the required {name} permission and export with --{name}.")
    for item in (source, json.dumps(schema), json.dumps(risk_policy)):
        if _SECRET.search(item):
            raise ValueError("Possible embedded credential. Remove it before exporting.")
    payload = json.dumps(dict(target="hosted", source=source, parameters_schema=schema,
                              capabilities=flags, risk_policy=risk_policy),
                         ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    if len(payload.encode()) > 512 * 1024:
        raise ValueError("Review document exceeds 512 KiB.")
    return {"format": "kite-algo/v1", "payload": payload,
            "sha256": hashlib.sha256(payload.encode()).hexdigest()}
