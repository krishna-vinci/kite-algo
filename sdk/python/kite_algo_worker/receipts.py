"""One conservative outcome vocabulary for decisions, proposals and execution requests.

States are observed, skipped, awaiting_approval, pending, partial, complete,
refused and unknown. A receipt alone never yields partial or complete: only
``fill_outcome`` does, from the strategy's own book. Nothing here sends or retries.
"""

from typing import Any, Mapping, NamedTuple, Optional


class Outcome(NamedTuple):
    state: str
    reason: str
    next_action: str


_NEXT = {
    "observed": "Nothing has been requested.",
    "skipped": "No new request from this evaluation. Check any earlier request separately.",
    "awaiting_approval": "The owner reviews the request in the app.",
    "pending": "Recheck the same request and the strategy book. Do not resend.",
    "partial": "Reconcile remaining units before any dependent action. Do not resend.",
    "complete": "The strategy book matches the target.",
    "refused": "Fix the named refusal before a new decision.",
    "unknown": "Reconcile the request, orders and strategy book. Do not resend.",
}


def _result(state, reason):
    return Outcome(state, str(reason), _NEXT[state])


def outcome(receipt: Optional[Mapping[str, Any]]) -> Outcome:
    """Map a worker response. ``None`` stands for a timeout or lost response."""
    if not isinstance(receipt, Mapping):
        return _result("unknown", "No response received")
    if "execution_request" in receipt:  # propose_and_execute convenience shape
        if receipt["execution_request"] is not None:
            return outcome(receipt["execution_request"])
        refusal = receipt.get("refusal")
        return _result("refused", _refusal(refusal)) if refusal else _result("unknown", "No execution request")
    status = receipt.get("status")
    if "request_id" in receipt:
        detail = receipt.get("refusal_code") or receipt.get("outcome_state") or status
        if status == "awaiting_approval":
            return _result("awaiting_approval", detail)
        if status in ("queued", "dispatching"):
            return _result("pending", detail)
        if status == "executed":
            return _result("pending", "Dispatched; fills are not confirmed by this receipt")
        if status in ("refused", "rejected"):
            return _result("refused", detail)
        return _result("unknown", detail or "Request has no status")
    if status == "refused":
        return _result("refused", _refusal(receipt.get("refusal")))
    if status == "validated":
        return _result("observed", "Plan validated, execution not requested")
    if status == "delivered":
        proposal = receipt.get("proposal_result")
        if isinstance(proposal, Mapping) and proposal.get("status") in ("validated", "refused"):
            return outcome(proposal)
        return _result("unknown", "Delivered without a proposal result")
    if status in ("noop", "skipped", "warming", "duplicate"):
        return _result("skipped", receipt.get("reason") or status)
    if status == "claimed":
        return _result("pending", "Decision claimed but not committed")
    return _result("unknown", f"Unrecognized status: {status}")


def _refusal(refusal):
    if isinstance(refusal, Mapping):
        return refusal.get("rejection_reason") or refusal.get("message") or "Refused"
    return refusal or "Refused"


def fill_outcome(receipt, work, *, before: Mapping[str, int], target: Mapping[str, int]) -> Outcome:
    """Compare an executed request's CNC targets with ``owned_work()``.

    ``before`` is the book frozen with the decision and ``target`` the absolute
    units proposed, both keyed EXCHANGE:SYMBOL. Read ``work`` after the receipt.
    """
    current = outcome(receipt)
    if (not isinstance(receipt, Mapping) or receipt.get("status") != "executed"
            or "request_id" not in receipt):
        return current
    if not isinstance(work, Mapping) or work.get("coverage") != "known" or not (
            isinstance(work.get("pending"), list) and isinstance(work.get("positions"), list)):
        return _result("unknown", "Strategy book coverage is not known")
    held = {symbol: 0 for symbol in target}
    for row in work["positions"]:
        symbol = f"{row.get('exchange')}:{row.get('tradingsymbol')}"
        if symbol in held and row.get("product") == "CNC":
            units = row.get("net_quantity")
            if row.get("unresolved_reason") or type(units) is not int:
                return _result("unknown", f"Unresolved holding: {symbol}")
            held[symbol] += units
    if not target or set(target) - set(before):
        return _result("unknown", "Missing targets or starting quantities")
    if any(not min(before[s], target[s]) <= held[s] <= max(before[s], target[s]) for s in target):
        return _result("unknown", "Holdings moved outside the requested change")
    if all(held[s] == target[s] for s in target):
        return (_result("pending", "Target held while work is still pending") if work["pending"]
                else _result("complete", "Book matches every target"))
    if any(held[s] != before[s] for s in target):
        return _result("partial", "Only part of the requested change is in the book")
    if work["pending"]:
        return _result("pending", "No fills in the book yet")
    return _result("unknown", "Dispatched with no fills or pending work")
