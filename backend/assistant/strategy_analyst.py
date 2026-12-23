"""Local strategy analysis and comparison for Ask Journal. Read-only, no model call.

Every word of a question must be understood. Anything left over is refused, never ignored.
"""

from dataclasses import dataclass
from datetime import timedelta
import re

from sqlalchemy import text

from backend.assistant import journal_review as jr
from backend.journaling.strategy_analytics import performance_metrics
from backend.market.market_hours import IST

MAX_TRADES = 2000
REFS_PER_SIDE = 10

_MODE = re.compile(
    r" (?:in|on|using) (?:the )?(same|paper|live)(?: (?:mode|account|journal))?$", re.I
)
_PERIOD = re.compile(
    r" (?:(?:in|for|over|during) )?(?:the )?"
    r"(?:(today|yesterday|this week|this month|last month)"
    r"|(?:(?:last|past|previous) |(?<=for )|(?<=over ))(\d{1,4}) days?)$",
    re.I,
)
_COSTS = re.compile(r" (?:after|net of) (?:all )?(?:costs?|charges|fees)$", re.I)
_COMPARE = re.compile(r"(?:please )?compare (.+)", re.I)
_JOIN = re.compile(r" (?:and|with|to|against|versus|vs\.?) ", re.I)
_VERSUS = re.compile(r" (?:versus|vs\.?) ", re.I)
_SINGLE = re.compile(
    r"(?:please )?(?:analy[sz]e (?P<object>.+?)(?P<when> when .+)?|how (?:did|has|have|is|are) (?P<subject>.+?) "
    r"(?:do|done|doing|perform|performed|performing)(?P<rest> .+)?)",
    re.I,
)
# The existing journal review already answers these, with or without its own conditions.
_GENERAL = re.compile(
    r"i|we|(?:all )?(?:my |the )?(?:trades|trading|strategies|setups|day|week|month|journal|results)",
    re.I,
)
_STRADDLES = re.compile(r"(?:my )?straddles?", re.I)
_REVIEWED = re.compile(r"diverg|heavyweight|breadth|\d{1,2}:\d{2}", re.I)
_THIS = re.compile(r"this (?:setup|strategy)", re.I)
_QUOTED = re.compile(r"[\"“'‘](.+)[\"”'’]")
_FILLER = re.compile(r"^(?:my|the) | (?:setups?|strategy|strategies|trades)$", re.I)
_SHAPE = re.compile(
    r"(?:(nifty|banknifty|finnifty|midcpnifty|sensex|bankex) )?"
    r"((?:short |long )?(?:straddle|strangle)|iron (?:condor|fly)|(?:bull|bear) (?:call|put) spread)s?",
    re.I,
)
_HELP = (
    "Name a setup, a strategy idea or an option shape such as straddle or strangle. "
    "Filters such as volatility, breadth, expiry or weekday are not supported here. "
    "Periods can be today, yesterday, this week, this month, last month or up to the last 93 days."
)


@dataclass(frozen=True)
class Side:
    label: str
    ids: frozenset = frozenset()
    underlying: str | None = None
    family: str | None = None
    shares_name: bool = False

    def has(self, trade):
        if not self.family:
            return trade["strategy_id"] in self.ids
        underlying, _, family = (trade["template_key"] or "").partition(":")
        return (not self.underlying or underlying == self.underlying) and (
            family == self.family or family.endswith("_" + self.family)
        )


def _period(name, days, today):
    if days:
        start = today - timedelta(days=int(days) - 1)
        return dict(period="range", from_date=start, date=today)
    name = name.lower()
    if name == "this week":
        return dict(period="range", from_date=today - timedelta(days=today.weekday()), date=today)
    if name in ("today", "yesterday"):
        day = today - timedelta(days=name == "yesterday")
        return dict(period="day", from_date=None, date=day)
    last = today
    if name == "last month":
        last = today.replace(day=1) - timedelta(days=1)
    return dict(period="range", from_date=last.replace(day=1), date=last)


def interpret(q, now):
    """Apply a period or mode written at the end. Return the query and the words left."""
    words = " ".join(q.question.split()).rstrip("?.! ")
    if q.trade_id:
        return q, words
    asked = None
    while True:
        if match := _MODE.search(words):
            if match[1].lower() not in ("same", q.mode):
                raise ValueError(
                    f"You selected {q.mode} but asked about {match[1].lower()}. Live and paper stay separate."
                )
        elif match := _PERIOD.search(words):
            if asked:
                raise ValueError("Use only one period in the question")
            asked = _period(match[1], match[2], now.astimezone(IST).date())
        elif not (match := _COSTS.search(words)):
            break
        words = words[: match.start()].rstrip(" ,")
    if asked:
        selected, q = q, q.model_copy(update=asked)
        if (selected.date or selected.from_date or selected.period != "day") and (
            jr.window(selected, now)[:2] != jr.window(q, now)[:2]
        ):
            raise ValueError(
                "The question and the selected dates differ. Use only one of them."
            )
    return q, words


def _options(words):
    """Possible sides, one tuple per way to read the question. Empty means not for the analyst."""
    compare = _COMPARE.fullmatch(words)
    if compare or _VERSUS.search(words):
        body = compare[1] if compare else words
        splits = [(body[: m.start()], body[m.end() :]) for m in _JOIN.finditer(body)]
        if not splits and not _STRADDLES.fullmatch(body):
            raise ValueError("Name two setups or option shapes to compare.")
        return splits
    single = _SINGLE.fullmatch(words)
    if not single:
        return []
    target = single["object"] or single["subject"]
    general = _GENERAL.fullmatch(target)
    if rest := single["rest"] or single["when"]:
        if _REVIEWED.search(rest) and (general or _STRADDLES.fullmatch(target)):
            return []
        raise ValueError(f"I can't apply “{rest.strip()}”. {_HELP}")
    return [] if general else [(target,)]


def _readings(side):
    side = side.strip(" ,")
    if quoted := _QUOTED.fullmatch(side):
        return [quoted[1].strip()], None
    short = _FILLER.sub("", side)
    return list(dict.fromkeys((side, short))), _SHAPE.fullmatch(short)


def setups(db, owner, names):
    """This owner's setups whose own or idea name or ID was written in the question."""
    return (
        db.execute(
            text("""
        SELECT s.id, s.name, s.idea_id, i.name AS idea_name
        FROM strategies s LEFT JOIN strategy_ideas i ON i.id=s.idea_id AND i.owner_id=s.owner_id
        WHERE s.owner_id=:owner AND (
            lower(s.name)=ANY(CAST(:lowered AS text[])) OR lower(i.name)=ANY(CAST(:lowered AS text[]))
            OR s.id=ANY(CAST(:names AS text[])) OR s.idea_id=ANY(CAST(:names AS text[])))
    """),
            dict(owner=owner, names=names, lowered=[n.lower() for n in names]),
        )
        .mappings()
        .all()
    )


def _named(name, rows):
    def find(same):
        ideas = {
            r["idea_id"]
            for r in rows
            if r["idea_id"] and (same(r["idea_id"]) or same(r["idea_name"] or ""))
        }
        found = {
            frozenset({r["id"]}): r["name"]
            for r in rows
            if same(r["id"]) or same(r["name"])
        }
        for idea in ideas:
            members = [r for r in rows if r["idea_id"] == idea]
            found.setdefault(
                frozenset(r["id"] for r in members), members[0]["idea_name"]
            )
        return found

    found = find(lambda v: v == name) or find(lambda v: v.casefold() == name.casefold())
    if len(found) > 1:
        raise ValueError(
            f"“{name}” matches more than one setup or idea. Use the ID from its page address."
        )
    return next((Side(label, ids) for ids, label in found.items()), None)


def _resolve(side, rows):
    names, shape = _readings(side)
    if shape:
        # The answer says so when a setup shares the name, and quotes select that setup.
        stored = {
            (r[key] or "").casefold() for r in rows for key in ("name", "idea_name")
        }
        underlying = shape[1].upper() if shape[1] else None
        family = shape[2].lower()
        return Side(
            f"{underlying} {family}" if underlying else family.capitalize(),
            underlying=underlying,
            family=family.replace(" ", "_"),
            shares_name=any(n.casefold() in stored for n in names),
        )
    return next((found for n in names if (found := _named(n, rows))), None)


def _sides(db, owner, q, options):
    if any(_THIS.fullmatch(side.strip()) for option in options for side in option):
        if not q.strategy:
            raise ValueError("Enter the setup in the Strategy field, or name it")
        options = [
            tuple(f'"{q.strategy}"' if _THIS.fullmatch(s.strip()) else s for s in option)
            for option in options
        ]
    elif q.strategy:
        raise ValueError("Clear the Strategy field and name the setup in the question")
    names = {n for option in options for side in option for n in _readings(side)[0]}
    rows = setups(db, owner, sorted(names))
    matched, missing = [], None
    for option in options:
        sides = [_resolve(side, rows) for side in option]
        if all(sides):
            matched.append(sides)
        else:
            missing = missing or option[sides.index(None)].strip(" ,")
    if not matched:
        raise ValueError(f"I couldn't match “{missing}”. {_HELP}")
    if len(matched) > 1:
        raise ValueError("Those names can be read in two ways. Put each one in quotes.")
    return matched[0]


def _money(value):
    return f"₹{value:,.2f}"


def _uncosted(trade):
    # The journal stores an unknown charge as zero, so a zero is not proof of no cost.
    fills = [f for leg in trade.get("legs") or () for f in leg["fills"]]
    return not trade["pnl"]["charges"] or any(not f["charges"] for f in fills)


def _result(side, cohort):
    m = performance_metrics(cohort)
    closed = jr.settled(cohort)
    known = bool(closed)
    losses = sum(t["pnl"]["net"] < 0 for t in closed)
    result = dict(
        label=side.label,
        settled=len(closed),
        wins=m["wins"],
        losses=losses,
        flat=len(closed) - m["wins"] - losses,
        win_rate=m["win_rate"],
        net=m["net"] if known else None,
        gross=m["gross"] if known else None,
        charges=m["charges"] if known else None,
        average=m["expectancy"],
        avg_win=m["avg_win"],
        avg_loss=m["avg_loss"],
        max_drawdown=m["max_drawdown"] if known else None,
        worst=m["worst_trade"]["net"] if known else None,
        excluded=jr.exclusions(cohort),
        uncosted=sum(map(_uncosted, closed)),
    )
    return result, m, closed


def _drivers(result, m, closed):
    if not closed:
        return []
    gross, charges = result["gross"], result["charges"]
    if gross > 0:
        costs = f"{_money(charges)} of {_money(gross)} gross ({charges / gross:.0%})"
    else:
        costs = f"{_money(charges)} on top of {_money(gross)} gross"
    exits = sorted(
        m["by_exit_reason"].items(), key=lambda item: abs(item[1]["net"]), reverse=True
    )
    rows = [
        ("Charges", costs),
        (
            "Exits with the most effect",
            " · ".join(
                f"{'not recorded' if reason == 'unknown' else reason.replace('_', ' ')}: "
                f"net {_money(e['net'])} ({e['trades']} of {len(closed)})"
                for reason, e in exits[:3]
            ),
        ),
    ]
    if len(closed) > 1:
        best = m["best_trade"]["net"]
        rows.append(
            (
                "Net without the best trade",
                f"{_money(result['net'] - best)} (best {_money(best)})",
            )
        )
    referenced = sum(t["slippage"] is not None for t in closed)
    if referenced:
        slip = m["slippage"]
        rows.append(
            (
                "Fills against planned price",
                f"{_money(abs(slip))} {'worse' if slip < 0 else 'better'} · {referenced} of {len(closed)} trades have a reference",
            )
        )
    return rows


def _describe(r):
    if not r["settled"]:
        return f"{r['label']}: no settled trades."
    return (
        f"{r['label']}: {r['settled']} closed, {r['wins']} won, net {_money(r['net'])} "
        f"after recorded charges, {_money(r['average'])} a trade."
    )


def _verdict(a, b):
    if not (a["settled"] and b["settled"]):
        return "There is nothing to compare until both sides have settled trades."
    if a["uncosted"] or b["uncosted"]:
        return "Some charges are missing, so the after-cost results cannot be ranked."
    if min(a["settled"], b["settled"]) < jr.SMALL_SAMPLE:
        return "There are too few trades to say which works better."
    if a["average"] == b["average"]:
        return "Both averaged the same per trade."
    high, low = (a, b) if a["average"] > b["average"] else (b, a)
    return (
        f"{high['label']} averaged {_money(high['average'] - low['average'])} more per trade. "
        "This describes the period and does not predict the next one."
    )


def _gap(a, b):
    # Net is gross less charges, so these two parts always add up to the gap.
    def each(r, key):
        return r[key] / r["settled"]

    gross = each(a, "gross") - each(b, "gross")
    charges = each(b, "charges") - each(a, "charges")
    return (
        f"{a['label']} minus {b['label']}: {_money(gross + charges)} "
        f"({_money(gross)} from gross P&L, {_money(charges)} from charges)"
    )


def _refs(side, m, closed, mode):
    by_id = {t["id"]: t for t in closed}
    ordered = [by_id[m[k]["trade_id"]] for k in ("worst_trade", "best_trade") if m[k]]
    ordered += sorted(closed, key=lambda t: t["closed_at"], reverse=True)
    refs = []
    for t in list({t["id"]: t for t in ordered}.values())[:REFS_PER_SIDE]:
        ref = jr.trade_ref(t, mode)
        parts = (side.label, ref["label"], _money(t["pnl"]["net"]))
        refs.append(dict(ref, label=" · ".join(dict.fromkeys(parts))))
    return refs


def answer(db, owner, q, words, now):
    """Analyse one side or compare two. None leaves the question to the journal review."""
    options = [] if q.trade_id else _options(words)
    if not options:
        return None
    start, end, strict = jr.window(q, now)
    if strict:
        raise ValueError(
            "Strategy results use the current ledger. Remove the cutoff time."
        )
    sides = _sides(db, owner, q, options)
    only = next(iter(sides[0].ids)) if len(sides) == len(sides[0].ids) == 1 else None
    trades, _ = jr.load_trades(
        db,
        environment=q.mode,
        owner=owner,
        strategy_id=only,
        cutoff=end,
        historical=end < now,
        observations=False,
    )
    trades = [t for t in trades if not t["closed_at"] or t["closed_at"] >= start]
    cohorts = [[t for t in trades if side.has(t)] for side in sides]
    if sum(map(len, cohorts)) > MAX_TRADES:
        raise ValueError(f"More than {MAX_TRADES} trades match. Choose fewer days.")
    if len(sides) == 2:
        shared = {t["id"] for t in cohorts[0]} & {t["id"] for t in cohorts[1]}
        if sides[0] == sides[1] or shared:
            raise ValueError(
                "Both sides include the same trades. Choose two that do not overlap."
            )

    results, rows, refs = [], [], []
    for side, cohort in zip(sides, cohorts):
        result, m, closed = _result(side, cohort)
        results.append(result)
        rows += [
            dict(label=f"{side.label} · {label}", value=value)
            for label, value in _drivers(result, m, closed)
        ]
        refs += _refs(side, m, closed, q.mode)
    summary = " ".join(map(_describe, results))
    if len(results) == 2:
        summary += " " + _verdict(*results)
        if all(r["settled"] for r in results):
            rows.insert(0, dict(label="Average gap per trade", value=_gap(*results)))

    warnings = []
    small = [r for r in results if 0 < r["settled"] < jr.SMALL_SAMPLE]
    if small:
        counts = ", ".join(f"{r['label']} {r['settled']}" for r in small)
        warnings.append(
            f"Small sample: {counts} settled. Read these as individual outcomes, not a pattern."
        )
    for r in results:
        if r["uncosted"]:
            warnings.append(
                f"{r['label']}: charges are zero or missing on {r['uncosted']} of {r['settled']} trades. Net may be overstated."
            )
    for side in sides:
        if side.shares_name:
            warnings.append(
                f"{side.label} means the option shape across all setups. Put the name in quotes to choose your setup or idea."
            )
    if any(side.family for side in sides):
        unknown = sum(not t["template_key"] for t in trades)
        warnings.append(
            f"Shapes come from recorded plans. Trades without a recorded shape, not counted: {unknown}."
        )
    warnings.append(
        "Open, unresolved and unpriced trades are left out. Drawdown uses closed trades only, not swings within a trade."
    )
    warnings.append("Rupee results are not adjusted for lots, margin or market conditions.")
    kind = "comparison" if len(sides) == 2 else "analysis"
    return dict(
        summary=summary,
        card=dict(
            title=f"{q.mode.title()} {kind} · {start:%d %b} – {end.astimezone(IST):%d %b}",
            as_of=end.isoformat(),
            source="Journal v3 · IST",
            rows=rows,
            warnings=warnings,
        ),
        analysis=results,
        trades=refs,
        metrics=None,
        previous=None,
        evidence=None,
        watch_request=None,
    )
