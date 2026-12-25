"""Choose which verified public figures to show. The provider picks fact IDs and never writes prose.

Facts are built here from numbers and NSE symbols on one market card. Questions are fixed strings,
so no user text, title, warning or private field is sent.
"""

import asyncio
from copy import deepcopy
import math
import re
import time

from backend.assistant import analysis, pi, store

FOCUSES = ("overview", "drivers", "contrast", "breadth", "unanswerable")
SYMBOL = r"[A-Z0-9][A-Z0-9&.-]{0,29}"
SIGNED = r"[+-]\d+\.\d\d"
RSI = r"RSI \d{1,3}"
# A one-sided leader is shown with its other side.
PAIRS = {"risers": "fallers", "fallers": "risers", "point_adds": "point_drags", "point_drags": "point_adds"}
# The turn has 45 seconds in all. A slow provider must not lose the verified answer.
SECONDS, DEADLINE = 10, 38

# Closed follow-up phrasings: pattern, question sent, facts preferred without the provider.
OVERVIEW = (
    "window_contrast", "day_contrast", "index", "ema_alignment", "rsi_range", "point_adds",
    "risers", "fallers", "balance", "share",
)
THIS = r"(?:this|that|it|these|those)"
ASKS = {
    "summary": (
        rf"summari[sz]e(?: {THIS})?|sum {THIS} up|give me (?:a |the )?summary",
        "Summarise this market result.", OVERVIEW,
    ),
    "explain": (
        rf"explain(?: {THIS})?(?: (?:result|move))?|what does {THIS} mean",
        "Explain this market result.", OVERVIEW,
    ),
    "standout": (
        r"what stands out(?: here)?|anything (?:notable|interesting)",
        "What stands out in this market result?",
        ("day_contrast", "window_contrast", "ema_alignment", "rsi_range", "point_adds", "risers", "balance", "share"),
    ),
    "drivers": (
        rf"what (?:drove|moved|caused) {THIS}|what (?:is |was )?behind {THIS}|why(?: did {THIS} happen)?",
        "What drove this result?",
        ("point_adds", "point_drags", "risers", "fallers", "balance"),
    ),
    "offsets": (
        rf"(?:which|what) (?:names|stocks) (?:were|are) the (?:main )?offsets|what offset {THIS}",
        "Which names were the main offsets?",
        ("point_adds", "point_drags", "risers", "fallers"),
    ),
    "breadth": (
        rf"how broad (?:was|is) {THIS}(?: move)?",
        "How broad was this move?", ("balance", "share", "day_contrast", "ema_alignment", "ema_position", "rsi"),
    ),
    "contrast": (
        rf"(?:how )?(?:do|does) {THIS} compare|compare the (?:periods|windows)",
        "How do the periods in this result compare?",
        ("window_contrast", "prior_contrast", "day_contrast", "rsi_range", "ema_position", "point_adds", "risers"),
    ),
}


def wanted(question):
    """The kind of follow-up, only when the whole question is one of the listed phrasings."""
    text = " ".join(re.sub(r"[?.!,]", " ", question.lower()).split())
    text = re.sub(r"^(?:(?:ok|okay|and|so|now|please|can you|could you) )+", "", text)
    text = re.sub(r"(?: (?:please|properly|briefly|for me))+$", "", text)
    return next((kind for kind, (pattern, *_) in ASKS.items() if re.fullmatch(pattern, text)), None)


def _number(value):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    return value if ok else None


def _movers(records, period="", points=False):
    """The largest moves each way. `records` holds (symbol, value) pairs."""
    unit, sides = "%", (("risers", "Largest listed risers"), ("fallers", "Largest listed fallers"))
    if points:
        unit, sides = "", (
            ("point_adds", "Most estimated points added by listed stocks"),
            ("point_drags", "Most estimated points removed by listed stocks"),
        )
    found = []
    for (kind, label), sign in zip(sides, (1, -1)):
        side = sorted(
            ((s, v) for s, v in records if v is not None and v * sign > 0),
            key=lambda item: (-item[1] * sign, item[0]),
        )[:3]
        if side:
            names = ", ".join(f"{s} {v:+.2f}{unit}" for s, v in side)
            found.append((kind, f"{label}{period}: {names}."))
    return found


def _records(columns, rows, key):
    """Rows with a safe NSE symbol. The first column of a name is the built-in one, not a formula."""
    if any(len(row) != len(columns) for row in rows):
        raise ValueError("uneven table")
    records = [dict(zip(columns[::-1], row[::-1])) for row in rows]
    return [r for r in records if isinstance(r[key], str) and re.fullmatch(SYMBOL, r[key])]


def _listed(count, what="result"):
    return ("listed", f"{count} {'stock is' if count == 1 else 'stocks are'} listed in this {what}.")


def _technicals(columns, rows):
    """Daily-close facts from the standard columns only. Formula columns are never read."""
    records, count = _records(columns, rows, "Symbol"), len(rows)
    found = [_listed(count, "daily-close result")]

    def known(total):
        return f"({total} of {count} listed stocks known)"

    def numbers(name):
        return [(r["Symbol"], v) for r in records if (v := _number(r.get(name))) is not None]

    emas = sorted((c for c in columns if re.fullmatch(r"EMA \d{1,3}", c)), key=lambda c: int(c[4:]))
    periods = "EMA " + "/".join(c[4:] for c in emas)
    states = [r.get("EMA alignment") for r in records]
    states = [s for s in states if s in ("Up", "Down", "Mixed")]
    if emas and states:
        up, down, mixed = (states.count(s) for s in ("Up", "Down", "Mixed"))
        found.append(("ema_alignment", f"{periods} alignment: {up} up, {down} down, {mixed} mixed {known(len(states))}."))
    name = next(c for c in columns if re.fullmatch(RSI, c))
    rsi = sorted((p for p in numbers(name) if 0 <= p[1] <= 100), key=lambda p: (-p[1], p[0]))
    if len(rsi) > 1:
        (top, high), (bottom, low) = rsi[0], rsi[-1]
        found.append(("rsi_range", f"{name} highest {top} {high:.2f}, lowest {bottom} {low:.2f} {known(len(rsi))}."))
    if points := next((c for c in columns if re.fullmatch(r"Points \(\d{1,2}\)", c)), None):
        values = numbers(points)
        period = f" over {points[8:-1]} sessions, {len(values)} of {count} known"
        found += _movers(values, period, points=True)
    if rsi:
        above, below = sum(v > 60 for _, v in rsi), sum(v < 40 for _, v in rsi)
        found.append(("rsi", f"{name}: {above} above 60, {below} below 40 {known(len(rsi))}."))
    lines = [[_number(r.get(c)) for c in ("Close", *emas)] for r in records]
    lines = [line for line in lines if None not in line]
    if emas and lines:
        above = sum(close > max(rest) for close, *rest in lines)
        below = sum(close < min(rest) for close, *rest in lines)
        found.append(("ema_position", f"{above} closed above and {below} below all of {periods} {known(len(lines))}."))
    return found


def _movement(card):
    primary, later, index = [], [], {}
    first, filtered = None, False
    for row in card.get("rows") or []:
        label = re.fullmatch(
            r"(Before filters · )?(Breadth|NIFTY 50|Estimated points), (\d{1,3})m", row["label"]
        )
        if not label:
            continue
        before, name, window = label.groups()
        filtered |= bool(before)
        lead = f"{'Before filters, over' if before else 'Over'} {window} min"
        value = row["value"]
        first = first or window
        group = primary if window == first else later
        if name == "Breadth":
            if m := re.fullmatch(r"(\d+) up, (\d+) down, (\d+) unchanged \((\d+) of (\d+) priced\)", value):
                up, down, flat, priced, total = m.groups()
                group.append((
                    "breadth",
                    f"{lead}: {up} rose, {down} fell, {flat} unchanged ({priced} of {total} screened stocks priced).",
                ))
        elif name == "NIFTY 50":
            if m := re.match(rf"({SIGNED})% net, ", value):
                index[window] = float(m[1])
                group.append(("index", f"NIFTY 50 moved {m[1]}% over {window} min."))
                if p := re.search(rf", ({SIGNED})% in the preceding \d+m$", value):
                    group.append((
                        "prior_contrast",
                        f"NIFTY 50 moved {m[1]}% over the latest {window} min and {p[1]}% in the {window} min before.",
                    ))
        elif m := re.match(rf"({SIGNED}) positive, ({SIGNED}) negative, ({SIGNED}) net from (\d+) of (\d+) stocks", value):
            gained, lost, net, covered, total = m.groups()
            group.append((
                "points",
                f"{lead}, estimated points: {gained} up, {lost} down, {net} net ({covered} of {total} stocks).",
            ))
    if (up := next((w for w, v in index.items() if v > 0), None)) and (
        down := next((w for w, v in index.items() if v < 0), None)
    ):
        primary.append((
            "window_contrast",
            f"NIFTY 50 rose {index[up]:+.2f}% over {up} min but moved {index[down]:+.2f}% over {down} min.",
        ))

    table = card.get("table") or {}
    columns = table.get("columns") or []
    move = next((c for c in columns if re.fullmatch(r"\d{1,3}m %", c)), None)
    if not move and "Original move %" in columns:
        move = "Original move %"
    key = "Stock" if "Stock" in columns else "Symbol"
    if not move and "Symbol" in columns and any(re.fullmatch(RSI, c) for c in columns):
        return _technicals(columns, table["rows"])
    if not move or key not in columns:
        return primary + later if primary and not table else []
    records = _records(columns, table["rows"], key)
    period = f" over {move[:-3]} min" if move != "Original move %" else " over the original window"
    listed = _listed(len(table["rows"]))

    facts = _movers([(r[key], _number(r[move])) for r in records], period)
    for sign, side, day in ((1, "risers", "down"), (-1, "fallers", "up")):
        both = [
            r["Day %"] for r in records
            if (_number(r[move]) or 0) * sign > 0 and _number(r.get("Day %")) is not None
        ]
        if against := sum(value * sign < 0 for value in both):
            facts.append((
                "day_contrast",
                f"{against} of {len(both)} listed {side}{period} are still {day} versus the previous close.",
            ))
    if "Est. points" in columns:
        facts += _movers([(r[key], _number(r["Est. points"])) for r in records], period, points=True)
    # The first fact states the coverage of what is shown.
    if filtered or not primary or primary[0][0] != "breadth":
        return [listed, *primary, *facts, *later]
    return [*primary, *facts, listed, *later]


def _breadth(card):
    values = {row["label"]: row["value"] for row in card.get("rows") or []}
    counts = [str(values.get(k, "")) for k in ("Advancing", "Declining", "Unchanged")]
    priced = re.fullmatch(r"(\d+)/(\d+)", str(values.get("Priced", "")))
    if not priced or not all(re.fullmatch(r"\d+", c) for c in counts) or not int(priced[1]):
        return []
    up, down, flat = map(int, counts)
    known, total = int(priced[1]), int(priced[2])
    if up + down + flat != known or known > total:
        return []
    base = "the previous close" if values.get("Period") == "1D" else "the period start"
    gap = up - down
    balance = (
        f"Advancers outnumber decliners by {gap}." if gap > 0
        else f"Decliners outnumber advancers by {-gap}." if gap < 0
        else "Advancers and decliners are level."
    )
    moves = [
        (label, float(value[:-1]))
        for label, value in values.items()
        if re.fullmatch(SYMBOL, label) and re.fullmatch(rf"{SIGNED}%", str(value))
    ]
    return [
        ("breadth", f"{up} advanced, {down} declined, {flat} unchanged versus {base} ({known} of {total} priced)."),
        ("balance", balance),
        ("share", f"{round(100 * up / known)}% of priced stocks advanced."),
        *_movers(moves),
    ]


def facts(turn):
    """(type, text) pairs from one public market card. Empty when it holds no such evidence."""
    card = turn.get("card")
    build = {"analysis": _movement, "breadth": _breadth}.get(turn.get("skill"))
    if not card or not build:
        return []
    try:
        return [f for f in build(card) if len(f[1]) <= 160][:12]
    except (ArithmeticError, AttributeError, KeyError, TypeError, ValueError, IndexError):
        return []


def _stale(card):
    notes = [*(card.get("warnings") or [])]
    notes += [r.get("value") for r in card.get("rows") or [] if isinstance(r, dict) and r.get("label") == "Prices"]
    return any(
        term in str(note).lower()
        for note in notes
        for term in ("stale", "stored price", "last stored", "fallback")
    )


async def _select(question, found, started):
    """(focus, chosen facts) from a valid provider reply, otherwise None."""
    budget = min(SECONDS, DEADLINE - (time.monotonic() - started))
    if len(found) < 3 or budget < 1:
        return None
    ids = {f"f{n}": fact for n, fact in enumerate(found, 1)}
    try:
        data = await asyncio.wait_for(
            pi.request(
                "explain",
                question=question,
                facts=[dict(id=i, type=kind, text=text) for i, (kind, text) in ids.items()],
            ),
            budget,
        )
    except Exception:  # An optional extra must never lose the verified answer.
        return None
    if not isinstance(data, dict) or data.get("focus") not in FOCUSES:
        return None
    if data["focus"] == "unanswerable":
        return "unanswerable", []
    support = data.get("support")
    if set(data) != {"focus", "lead", "support"} or not isinstance(support, list) or len(support) > 2:
        return None
    chosen = [data["lead"], *support]
    if not all(isinstance(i, str) and i in ids for i in chosen) or len(set(chosen)) != len(chosen):
        return None
    return data["focus"], [ids[i] for i in chosen]


def _shown(chosen, found):
    """Up to three sentences beyond the coverage line, with opposite sides kept together."""
    if any(name in ("window_contrast", "prior_contrast") for name, _ in chosen):
        chosen = [f for f in chosen if f[0] != "index"]  # the contrast already states it
    picked = []
    for fact in chosen:
        group = [fact, *(f for f in found if f[0] == PAIRS.get(fact[0]))]
        group = [f for f in group if f != found[0] and f not in picked]
        if len(picked) + len(group) <= 3:
            picked += group
    return [text for _, text in picked]


async def follow_up(message, kind, prior, started):
    """Explain the last answer from its own card. Reads no data and offers no action."""
    result = {
        **message.model_dump(mode="json", exclude={"model"}),
        "created_at": store.now().isoformat(),
        "skill": "unsupported",
    }
    same = prior.get("scope") == message.scope
    if same:
        result["skill"] = prior.get("skill", "unsupported")
    found = facts(prior) if same else []
    if not found:
        return dict(result, answer="I can’t explain that from the last answer. Ask for NIFTY movement, technicals or breadth first.")
    _, question, preferred = ASKS[kind]
    card = prior["card"]
    stale = _stale(card)
    choice = None if stale else await _select(question, found, started)
    cutoff = analysis._cutoff(card)
    parts = [f"As of {cutoff}." if cutoff else "The time of this result is not known."]
    if stale:
        parts.append("These prices are stale or stored.")
    parts.append(found[0][1])
    if choice and choice[0] == "unanswerable":
        parts.append("The figures here can’t answer that.")
    else:
        parts += _shown(choice[1] if choice else [f for name in preferred for f in found if f[0] == name], found)
        if kind == "offsets" and not any(name in ("fallers", "point_drags") for name, _ in found):
            parts.append("No negative figure is available for these listed stocks.")
        if kind == "drivers":
            parts.append("This shows what moved, not why.")
    return dict(
        result,
        answer=" ".join(parts),
        card=deepcopy(card),
        explained_by=pi.engine() if choice and choice[0] != "unanswerable" else "local",
        explains=True,
    )


async def enrich(message, result, started):
    """Add chosen facts after the local summary of a fresh market answer."""
    card = result.get("card")
    if (
        message.skill
        or result.get("skill") not in ("analysis", "breadth")
        or not card
        or "reference" in result  # a local filter of an earlier answer
        or _stale(card)
    ):
        return result
    found = facts(result)
    direction = (result.get("recipe") or {}).get("direction")
    if re.search(r"\b(?:drove|driv\w+|contribut\w*|drag\w*|offset\w*|why)\b", message.text, re.I):
        question = ASKS["drivers"][1]
    elif direction in ("gainers", "losers"):
        question = f"What stands out among the {direction}?"
    else:
        question = ASKS["standout"][1]
    choice = await _select(question, found, started)
    # The local summary already states the coverage.
    extra = _shown(choice[1], found) if choice else []
    if not extra:
        return result
    return dict(result, answer=" ".join([result["answer"], *extra]), explained_by=pi.engine())
