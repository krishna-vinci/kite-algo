"""One durable event source per hosted session. All observations use the decision ledger."""

import hashlib
import json
import math
from datetime import datetime, timezone

from .cadence import _plain, _readonly, instant
from .decisions import checkpoint


def _digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _token(value):
    if type(value) is not int or value <= 0:
        raise ValueError("positive instrument token required")
    return value


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError("finite number required")
    return float(value)


def _edge(kind, prior, current):
    if kind in {"indicator", "fill"}:
        return current
    if prior is None:
        return None
    if kind == "price":
        above = current["price"] >= current["threshold"]
        if above != (prior["price"] >= current["threshold"]):
            return dict(current, direction="up" if above else "down")
    if kind == "screener":
        old, new = set(prior["members"]), set(current["members"])
        if new != old:
            return dict(entered=sorted(new - old), left=sorted(old - new))
    if kind == "position":
        deltas = []
        for key in sorted(current.keys() | prior.keys()):
            change = current.get(key, {}).get("quantity", 0) - prior.get(key, {}).get("quantity", 0)
            if change:
                deltas.append(dict(current.get(key) or prior[key], quantity=change))
        if deltas:
            return dict(deltas=deltas)
    return None


class EventSource:
    """Persist a baseline even on no-op observations. User state excludes the reserved cursor."""

    def __init__(self, cadence):
        if cadence.trigger.kind != "event" or not cadence.ctx.session:
            raise ValueError("hosted session event cadence required")
        self.cadence = cadence
        self.kind = cadence.trigger.event_kind
        self.ctx = cadence.ctx

    def _dispatch(self, kind, callback, source, revision, occurred_at, values, now, *, saved=None):
        if kind != self.kind or type(revision) is not int or revision < 0:
            raise ValueError("event kind or revision invalid")
        stamp = instant(occurred_at).isoformat()
        producer = _digest(kind, self.cadence.trigger.exchange, source)
        event_id = values["event_id"] if kind == "fill" else _digest(producer, revision)
        event = dict(values, kind=kind, occurred_at=stamp, revision=revision, producer=producer, event_id=event_id)
        saved = saved or checkpoint(self.ctx)
        state = dict(saved["state"])
        previous = state.pop("_event_source", {})
        cursor = previous if saved["watermark"] else {}
        digest = _digest(values if kind == "position" else event)
        if saved.get("pending_trigger"):
            raise RuntimeError("resolve the pending event before continuing")
        if cursor:
            if cursor["producer"] != producer:
                raise ValueError("event source changed during session")
            if kind == "fill" and event_id in cursor["seen"]:
                return {"status": "duplicate"}
            if revision < cursor["revision"]:
                raise ValueError("event out of order")
            if kind != "fill" and revision == cursor["revision"]:
                if cursor["digest"] != digest:
                    raise ValueError("conflicting event revision")
                return {"status": "duplicate"}
            if instant(stamp) < instant(cursor["stamp"]):
                raise ValueError("event out of order")

        def compute(inputs):
            if inputs["revision"] != saved["revision"]:
                raise RuntimeError("event state advanced concurrently")
            next_cursor = dict(producer=producer, revision=revision, stamp=stamp, digest=digest)
            if kind == "fill":
                next_cursor["seen"] = (cursor.get("seen", []) + [event_id])[-128:]
            else:
                next_cursor["values"] = values
            edge = _edge(kind, cursor.get("values"), values)
            result = {"next_state": state, "proposal": None}
            if edge is not None:
                result = _plain(callback(_readonly(dict(inputs, state=state, event=edge))))
            if set(result) != {"proposal", "next_state"} or "_event_source" in result["next_state"]:
                raise ValueError("invalid event decision or reserved state key")
            return dict(result, next_state=dict(result["next_state"], _event_source=next_cursor))

        return self.cadence.dispatch(compute, data=event, now=now)

    def price(self, callback, *, instrument_token, threshold, price, revision, occurred_at, now=None):
        token, threshold, price = _token(instrument_token), _number(threshold), _number(price)
        if price <= 0 or threshold <= 0:
            raise ValueError("positive prices required")
        values = dict(instrument_token=token, threshold=threshold, price=price)
        return self._dispatch("price", callback, [token, threshold], revision, occurred_at, values, now)

    def indicator(self, callback, *, name, instrument_token, value, closed_at, is_complete, now=None):
        if is_complete is not True or not name.strip():
            raise ValueError("named completed bar required")
        token = _token(instrument_token)
        revision = int(instant(closed_at).timestamp() * 1_000_000)
        return self._dispatch("indicator", callback, [token, name], revision, closed_at,
                              dict(instrument_token=token, value=_number(value)), now)

    def screener(self, callback, *, name, members, revision, occurred_at, now=None):
        if not name.strip() or len(members) > 500:
            raise ValueError("named bounded screener required")
        values = dict(members=sorted({_token(token) for token in members}))
        return self._dispatch("screener", callback, name, revision, occurred_at, values, now)

    def poll_owned(self, callback, *, now=None):
        """Poll one bounded feedback page. Never infer flatness from unknown coverage."""
        if self.kind not in {"position", "fill"}:
            raise ValueError("owned feedback cadence required")
        book = self.ctx.client.get_owned_work(self.ctx.run_id, include_recent_fills=self.kind == "fill")
        projection = book["projection"]
        if (book["strategy_run_id"] != self.ctx.run_id or book["account_id"] != self.ctx.run.config.account_scope
                or f"hosted:{book['strategy_id']}" != self.ctx.template_id
                or book["execution_environment"] != self.ctx.execution_mode):
            raise ValueError("owned event scope mismatch")
        if book["coverage"] != "known" or not projection["published"] or not projection["fresh"]:
            raise ValueError("owned coverage unavailable")
        source = [book["strategy_id"], book["account_id"], book["execution_environment"]]
        if self.kind == "fill":
            page = book["recent_fills"]
            if page["truncated"] or len(page["events"]) > min(128, self.cadence.trigger.backlog):
                raise ValueError("fill backlog exceeded")
            results = []
            saved = checkpoint(self.ctx)
            if saved.get("pending_trigger"):
                raise RuntimeError("resolve the pending event before continuing")
            for row in page["events"]:
                stamp = instant(row["occurred_at"])
                if not self.cadence._fresh(stamp, instant(now or datetime.now(timezone.utc))):
                    results.append({"status": "skipped"})
                    continue
                values = dict(event_id=row["event_id"], instrument_token=_token(row["instrument_token"]),
                              product=row["product"], signed_quantity=row["signed_quantity"])
                result = self._dispatch("fill", callback, source, int(stamp.timestamp() * 1_000_000),
                                        stamp, values, now, saved=saved)
                if result["status"] == "noop":
                    saved = None
                results.append(result)
                if result["status"] == "warming":
                    break
            return results

        positions = {}
        for row in book["positions"]:
            key = _digest(row["identity_key"], row["product"])
            if row["identity_kind"] != "canonical" or row.get("unresolved_reason") or key in positions:
                raise ValueError("ambiguous position identity")
            positions[key] = dict(instrument_token=_token(row["instrument_token"]), product=row["product"],
                                  quantity=row["net_quantity"])
        # An unchanged paper book retains its original publication timestamp.
        # A freshly verified opening balance is a baseline, never a new fill.
        saved = checkpoint(self.ctx)
        stamp = projection["last_rebuild_at"] if saved["watermark"] else book["observed_at"]
        return [self._dispatch("position", callback, source, projection["projection_version"],
                               stamp, positions, now, saved=saved)]
