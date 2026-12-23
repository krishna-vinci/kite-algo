"""What changed since a hosted option job entered. Fills and saved samples only."""

from collections import Counter
from datetime import timedelta
from math import gcd

from sqlalchemy import text

from backend.assistant.derivatives import _display, _iv
from backend.assistant.journal_review import stamp
from backend.assistant.observations import _age
from backend.journaling.repositories.strategy_trades import load_strategy_evidence
from backend.market.market_hours import IST

STEP = timedelta(minutes=5)
LATE = timedelta(minutes=6)
CLOSED = ("exited", "settled")


def _job(db, job_id):
    return (
        db.execute(
            text("""
        SELECT j.strategy_id, j.owner_id, j.account_scope, j.execution_mode, j.run_id,
               EXISTS (SELECT 1 FROM strategy_plans p WHERE p.job_id=j.id
                   AND p.strategy_id=j.strategy_id AND p.target_kind='option_structure') AS options
        FROM strategy_jobs j WHERE j.id=:job
    """),
            dict(job=job_id),
        )
        .mappings()
        .first()
    )


def _links(db, job_id, job):
    """Option runs this job planned, executed or now protects, in its own scope."""
    return set(
        db.execute(
            text("""
        SELECT b.option_run_id FROM strategy_plan_option_runs b
        JOIN strategy_plans p ON p.plan_id=b.plan_id
        WHERE b.strategy_id=:strategy AND b.account_id=:account
          AND b.execution_environment=:mode AND (p.job_id=:job OR b.worker_run_id=:run)
        UNION
        SELECT o.option_run_id FROM option_protection_owners o
        WHERE o.strategy_id=:strategy AND o.account_id=:account
          AND o.execution_environment=:mode AND o.owner_run_id=:run
    """),
            dict(
                job=job_id,
                run=job["run_id"],
                strategy=job["strategy_id"],
                account=job["account_scope"],
                mode=job["execution_mode"],
            ),
        ).scalars()
    )


def _samples(db, start, end, tokens):
    return db.execute(
        text("""
        SELECT slot, observed_at, payload->'spot' AS spot, payload->'atm' AS atm,
               COALESCE((SELECT jsonb_agg(leg) FROM jsonb_array_elements(payload->'legs') leg
                   WHERE leg->>'token' = ANY(:tokens)), '[]'::jsonb) AS legs
        FROM assistant_option_samples
        WHERE slot BETWEEN :first_slot AND :end AND observed_at BETWEEN :start AND :end
        ORDER BY slot
    """),
        dict(
            first_slot=start - STEP,
            start=start,
            end=end,
            tokens=[str(token) for token in tokens],
        ),
    ).all()


def _segments(fills, end):
    """Periods with constant holdings. Consecutive fills of one plan are one change."""
    segments, held = [], Counter()
    plan = last = None
    for fill in fills:
        previous, plan = plan, (fill["plan"] or {}).get("plan_id")
        same = (
            last is not None
            and plan == previous
            and (plan is not None or fill["at"] - last <= STEP)
        )
        last = fill["at"]
        if not same:
            if segments:
                segments[-1]["end"] = last
            segments.append(dict(began=last, end=end))
        held[fill["instrument_token"]] += fill["quantity"] * (
            1 if fill["side"] == "BUY" else -1
        )
        segments[-1].update(start=last, held={t: q for t, q in held.items() if q})
    return segments


def _recorded_generations(run):
    meta = run["metadata"] or {}
    current = int(meta.get("structure_generation") or 1)
    recorded = [
        (entry.get("generation"), entry.get("legs") or [])
        for entry in meta.get("structure_generation_history") or []
    ]
    return current, recorded + [(current, run["legs"] or [])]


def _matching_generations(recorded, held, symbols):
    """Generations have no timestamps. Name one only when its legs equal the fills."""
    actual = {symbols[token]: quantity for token, quantity in held.items()}
    matches = []
    for generation, legs in recorded:
        book = Counter()
        for leg in legs:
            sign = 1 if leg.get("transaction_type") == "BUY" else -1
            book[leg.get("tradingsymbol")] += sign * int(leg.get("quantity") or 0)
        if {symbol: q for symbol, q in book.items() if q} == actual:
            matches.append(generation)
    return matches


def _expiries(recorded):
    result = {}
    for _, legs in recorded:
        for leg in legs:
            meta = leg.get("metadata") or {}
            expiry = (
                leg.get("expiry_key") or meta.get("expiry_key") or meta.get("expiry")
            )
            if expiry:
                result[leg.get("tradingsymbol")] = str(expiry)[:10]
    return result


def _quotes(sample, held, symbols, expiries):
    """All held contracts at one sample, or nothing. Never a partial premium."""
    found = {}
    for leg in sample.legs:
        symbol = leg.get("symbol")
        if (
            leg["token"] in held
            and symbol == symbols[leg["token"]]
            and expiries.get(symbol, leg["expiry"]) == leg["expiry"]
            and 0 <= _age(sample.observed_at, leg.get("updated_at")) <= 90
        ):
            found[leg["token"]] = leg
    return found if held.keys() == found.keys() else None


def _premium(held, quotes):
    unit = gcd(*held.values())
    sign = 1 if all(q > 0 for q in held.values()) else -1
    return sum(sign * q * quotes[token]["ltp"] for token, q in held.items()) / unit


def _premium_label(held):
    if all(q < 0 for q in held.values()):
        return "Combined premium · sold legs"
    if all(q > 0 for q in held.values()):
        return "Combined premium · bought legs"
    return "Net premium · sold minus bought"


def _contracts(held, symbols):
    return ", ".join(
        f"{'BUY' if q > 0 else 'SELL'} {abs(q)} {symbols[token] or 'unknown contract'}"
        for token, q in held.items()
    )


def _move(first, last):
    """Two timestamped observations and their difference."""
    (at, value), (later, latest) = first, last
    if at == later:
        return f"{_display(value)} at {stamp(at)} · only one observation"
    return (
        f"{_display(value)} at {stamp(at)} → {_display(latest)} at {stamp(later)}"
        f" · change {latest - value:+,.2f} pts"
    )


def _percent(value):
    return f"{value:.2f}%" if value is not None else "unavailable"


def _average_fill(fills, token, quantity):
    side = "BUY" if quantity > 0 else "SELL"
    matching = [
        f for f in fills if f["instrument_token"] == token and f["side"] == side
    ]
    total = sum(f["quantity"] for f in matching)
    return sum(float(f["price"]) * f["quantity"] for f in matching) / total


def _path(samples, segment, symbols, expiries):
    inside = [
        s for s in samples if segment["start"] <= s.observed_at <= segment["end"]
    ]
    complete = []
    for sample in inside:
        quotes = _quotes(sample, segment["held"], symbols, expiries)
        if quotes:
            complete.append((sample.observed_at, quotes))
    return inside, complete


def _check_timing(name, since, first, last, end, warnings):
    if first - since > LATE:
        warnings.append(
            f"First {name} came at {stamp(first)}, after {stamp(since)}. The move before it is unknown."
        )
    if end - last > LATE:
        warnings.append(
            f"Latest {name} is from {stamp(last)}. Later values are unknown."
        )


def _atm_row(samples):
    changes = []
    for sample in samples:
        if sample.atm and (not changes or changes[-1][1] != sample.atm):
            changes.append((sample.observed_at, sample.atm))
    if not changes:
        return None
    parts = [f"{atm:,.0f} from {stamp(at)}" for at, atm in changes]
    if len(parts) > 6:
        parts = [parts[0], f"{len(parts) - 5} more changes", *parts[-4:]]
    return dict(
        label="ATM strike · nearest expiry",
        value=" → ".join(parts) + ("" if len(changes) > 1 else " · no change sampled"),
    )


def _card(now, summary, rows=(), warnings=(), as_of=None):
    return dict(
        title="Since entry",
        summary=summary,
        as_of=(as_of or now).isoformat(),
        source="Trade ledger · saved five-minute NIFTY samples, quotes up to 90 seconds old",
        warnings=list(warnings),
        rows=list(rows),
    )


def _build(db, job, run, plans, fills, now):
    rows, warnings = [], []
    symbols = {f["instrument_token"]: f["symbol"] for f in fills}
    entry = fills[0]["at"]
    segments = _segments(fills, now)
    closed_at = segments[-1]["start"] if not segments[-1]["held"] else None
    if run["status"] in CLOSED and not closed_at:
        # The ledger has no closing fill, so do not present the legs as held now.
        last = segments[-1]
        last["end"] = max(last["start"], min(now, run["updated_at"]))
        warnings.append(
            f"The run is {run['status']} but closing fills are missing. Values stop at its last update, {stamp(last['end'])}."
        )
    segments = [s for s in segments if s["held"]]
    if not segments:
        return _card(
            now,
            f"Entered at {stamp(entry)} and closed by {stamp(closed_at)}, too soon to compare samples.",
        )
    current = segments[-1]
    held, end = current["held"], current["end"]
    live = not closed_at and run["status"] not in CLOSED

    generation, recorded = _recorded_generations(run)
    expiries = _expiries(recorded)

    def generation_text(segment):
        found = _matching_generations(recorded, segment["held"], symbols)
        if found:
            return "generation " + "/".join(str(g) for g in found)
        return "no matching saved generation"

    if live and generation not in _matching_generations(recorded, held, symbols):
        warnings.append(
            f"Holdings from fills differ from the legs saved for generation {generation}. Holdings from fills are shown."
        )
    rows.append(
        dict(
            label="Option run",
            value=f"{job['execution_mode']} · {run['status']} · saved generation {generation} · {run['strategy_run_id']}",
        )
    )
    rows.append(dict(label="First entry fill", value=stamp(entry)))
    if len(segments) > 1:
        rows.append(dict(label="Current legs since", value=stamp(current["start"])))
    if closed_at:
        rows.append(dict(label="Position closed", value=stamp(closed_at)))
    if current["start"] - current["began"] > STEP:
        warnings.append(
            f"Fills for these legs ran from {stamp(current['began'])} to {stamp(current['start'])}. Premium is compared after the last one."
        )

    plan = plans.get(str(run["plan_id"])) or {}
    underlying = (plan.get("resolved_plan") or {}).get("underlying") or (
        run["protection"] or {}
    ).get("underlying")
    samples = []
    if str(underlying or "").upper() == "NIFTY":
        samples = _samples(db, entry, end, symbols)
        if not samples:
            warnings.append("No saved market samples since entry.")
    else:
        warnings.append(
            f"Saved samples cover NIFTY only. No quotes, spot or IV for {underlying or 'an unknown underlying'}."
        )

    inside, complete = _path(samples, current, symbols, expiries)
    summary = []
    if complete:
        path = [(at, _premium(held, quotes)) for at, quotes in complete]
        rows.append(
            dict(label=_premium_label(held) + " (pts)", value=_move(path[0], path[-1]))
        )
        summary.append(f"{_premium_label(held)} {_move(path[0], path[-1])}")
        _check_timing(
            "complete set of quotes",
            current["start"],
            path[0][0],
            path[-1][0],
            end,
            warnings,
        )
    elif samples:
        warnings.append("No sample has every held contract, so premium is unavailable.")

    spots = [(s.observed_at, s.spot) for s in samples if s.spot]
    if spots:
        rows.append(dict(label="NIFTY spot", value=_move(spots[0], spots[-1])))
        summary.append(f"NIFTY {_move(spots[0], spots[-1])}")
        _check_timing(
            "spot sample", entry, spots[0][0], spots[-1][0], end, warnings
        )
    if atm := _atm_row(samples):
        rows.append(atm)

    iv_missing = False
    for token, quantity in held.items():
        side = "BUY" if quantity > 0 else "SELL"
        symbol = symbols[token]
        expiry = expiries.get(symbol)
        value = ""
        if complete:
            first, last = complete[0][1][token], complete[-1][1][token]
            expiry = expiry or first["expiry"]
            before, after = _iv(first), _iv(last)
            iv_missing |= before is None or after is None
            value = (
                f" · quote {_display(first['ltp'])} → {_display(last['ltp'])}"
                f" · IV {_percent(before)} → {_percent(after)}"
            )
        rows.append(
            dict(
                label=symbol or "Unknown contract",
                value=f"{side} {abs(quantity)} · expiry {expiry or 'not recorded'}"
                f" · average {side} fill {_display(_average_fill(fills, token, quantity))}{value}",
            )
        )
    if iv_missing:
        warnings.append(
            "IV is missing for at least one contract. Expiry-wide estimates are not used."
        )

    if inside:
        skipped = sum(
            (b.slot - a.slot) // STEP - 1
            for a, b in zip(inside, inside[1:])
            if a.slot.astimezone(IST).date() == b.slot.astimezone(IST).date()
        )
        value = f"{len(complete)} of {len(inside)} have every current leg"
        if complete:
            prices = [price for _, price in path]
            value += f" · sampled premium range {_display(min(prices))} to {_display(max(prices))}"
        rows.append(dict(label="Samples", value=value))
        if skipped or len(complete) < len(inside):
            warnings.append(
                f"Gaps in the path: {skipped} samples missing within a day, {len(inside) - len(complete)} without every leg. Moves in between are unknown."
            )

    earlier = segments[:-1]
    for segment in earlier[-6:]:
        _, old = _path(samples, segment, symbols, expiries)
        value = f"{_contracts(segment['held'], symbols)} · {generation_text(segment)}"
        if old:
            first, last = (
                (at, _premium(segment["held"], quotes))
                for at, quotes in (old[0], old[-1])
            )
            value += f" · {_premium_label(segment['held']).lower()} {_move(first, last)}"
        else:
            value += " · no complete quotes"
        rows.append(
            dict(
                label=f"Earlier legs · {stamp(segment['start'])} to {stamp(segment['end'])}",
                value=value,
            )
        )
    if len(earlier) > 6:
        warnings.append(f"{len(earlier) - 6} older leg changes are not shown.")
    if earlier:
        warnings.append(
            "Legs changed after entry. Premium is compared only while the same legs were held."
        )

    head = f"{'Holding' if live else 'Last held'} {_contracts(held, symbols)}."
    tail = ". ".join(summary) + "." if summary else "No market comparison available."
    return _card(
        now,
        f"{head} {tail} Quotes are not fills or P&L.",
        rows,
        warnings,
        samples[-1].observed_at if samples else None,
    )


def for_job(db, job_id, now):
    """Evidence card for one job, or None when it has no option work.

    The caller must have checked that the signed-in owner may read this job.
    """
    job = _job(db, job_id)
    if not job:
        return None
    links = _links(db, job_id, job)
    if not links and not job["options"]:
        return None
    if job["execution_mode"] not in ("paper", "live"):
        return _card(now, "Dry runs have no fills, so there is no entry to compare.")

    runs, plans, fills = {}, {}, []
    if links:
        for account, _, found, plans_found, ledger, _, _ in load_strategy_evidence(
            db,
            environment=job["execution_mode"],
            cutoff=now,
            owner=job["owner_id"],
            strategy_id=job["strategy_id"],
        ):
            if account == job["account_scope"]:
                runs, plans, fills = found, plans_found, ledger
    by_run = {}
    for fill in fills:
        if fill["option_run_id"] in links and fill["option_run_id"] in runs:
            by_run.setdefault(fill["option_run_id"], []).append(fill)
    if not by_run:
        return _card(
            now,
            "No recorded entry fill for this job.",
            warnings=["Entry time and price are unknown without a fill."],
        )

    active = [
        run
        for run, ledger in by_run.items()
        if runs[run]["status"] not in CLOSED and _segments(ledger, now)[-1]["held"]
    ]
    if len(active) > 1:
        return _card(
            now,
            f"This job has {len(active)} open option runs, so there is no single entry to compare.",
            [
                dict(
                    label=run,
                    value=f"{runs[run]['status']} · first fill {stamp(by_run[run][0]['at'])}",
                )
                for run in active
            ],
        )
    selected = active[0] if active else max(by_run, key=lambda r: by_run[r][-1]["at"])
    card = _build(db, job, runs[selected], plans, by_run[selected], now)
    if len(by_run) > 1:
        card["warnings"].append(
            f"This job has {len(by_run)} option runs with fills. Showing the {'open' if active else 'latest'} one."
        )
    return card
