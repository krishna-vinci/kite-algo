import threading
from datetime import datetime, timezone
from typing import Any, Dict, Optional


_LOCK = threading.Lock()
_COMPONENTS: Dict[str, Dict[str, Any]] = {}
_META: Dict[str, Any] = {}


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def set_component_status(name: str, status: str, *, detail: Optional[str] = None, meta: Optional[dict] = None) -> None:
    with _LOCK:
        existing = _COMPONENTS.get(name, {})
        _COMPONENTS[name] = {
            **existing,
            "name": name,
            "status": status,
            "detail": detail,
            "meta": meta or existing.get("meta") or {},
            "last_heartbeat": _utcnow(),
        }


def heartbeat(name: str, *, detail: Optional[str] = None, meta: Optional[dict] = None) -> None:
    current_status = _COMPONENTS.get(name, {}).get("status", "healthy")
    set_component_status(name, current_status, detail=detail, meta=meta)


def set_meta(key: str, value: Any) -> None:
    with _LOCK:
        _META[key] = value


def get_meta() -> Dict[str, Any]:
    with _LOCK:
        return dict(_META)


def get_components() -> Dict[str, Dict[str, Any]]:
    with _LOCK:
        return {k: dict(v) for k, v in _COMPONENTS.items()}
