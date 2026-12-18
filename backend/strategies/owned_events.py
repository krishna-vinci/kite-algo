"""Read recent feedback from the same attributed trades as the owned book."""

import hashlib
import json
from datetime import timedelta

from sqlalchemy import select

from .attribution_models import StrategyRunBinding


def recent_fills(store, run_id, binding, observed_at, *, limit=128, since=None):
    """Fail closed on ambiguous ownership. Never expose broker or trade IDs."""
    account = binding["account_id"]
    mode = binding["execution_environment"]
    if since is None:
        since = observed_at - timedelta(minutes=1)
    if since.tzinfo is None or not observed_at - timedelta(days=1) <= since <= observed_at:
        raise ValueError("Invalid owned fill window")
    window = (since, observed_at)
    with store.session_factory() as db:
        ids = set(db.execute(select(StrategyRunBinding.strategy_run_id).filter_by(**binding)).scalars())
        if run_id not in ids:
            raise ValueError("Run binding changed")
        if mode == "paper":
            facts = store.iter_paper_trade_facts(account_scope=account, bound_run_ids=ids, db=db, window=window)
        elif mode == "live":
            owned, conflicts = store.resolve_owned_orders(account_id=account, db=db)
            if any(ids.intersection(item["runs"]) for item in conflicts):
                raise ValueError("Ambiguous order ownership")
            facts = store.iter_live_trade_facts(
                account_id=account, owned_orders={k: v for k, v in owned.items() if v in ids},
                bound_run_ids=ids, db=db, window=window,
            )
        else:
            raise ValueError("No attributed fill source")
    events = []
    for fact in facts:
        if fact.strategy_run_id not in ids or fact.execution_environment != mode:
            raise ValueError("Inconsistent fill scope")
        if not since <= fact.effective_at <= observed_at:
            continue
        identity = json.dumps([binding, fact.source_key], sort_keys=True).encode()
        events.append(dict(
            event_id=hashlib.sha256(identity).hexdigest(), occurred_at=fact.effective_at,
            instrument_token=fact.instrument_token, product=fact.product,
            signed_quantity=fact.signed_quantity,
        ))
        if len(events) > limit:
            return dict(since=since, events=[], truncated=True)
    events.sort(key=lambda item: (item["occurred_at"], item["event_id"]))
    return dict(since=since, events=events, truncated=False)
