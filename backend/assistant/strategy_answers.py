"""Plain answers about one pinned strategy scope, from local records only.

`ctx` comes from strategy_context.context, which already authorized the scope. Nothing
here writes, calls a broker or a model, runs strategy code, or looks at another run.
"""

import ast
import copy
from datetime import datetime, timedelta
import logging
from math import isfinite
import re

from fastapi import HTTPException
from sqlalchemy import text

from backend.assistant import journal_review as jr
from backend.assistant import market_history
from backend.assistant import strategy_context as sc
from backend.strategies.redaction import redact_text

log = logging.getLogger(__name__)
MODES = {"paper": "Practice", "live": "Real money", "dry_run": "Dry run"}
ROWS = 10
MAX_TEXT = 4000
MAX_SOURCE = 200_000
WINDOWS = (1, 5, 20)

# Only these names, and only plain values. Everything else is counted, never named.
SETTINGS = frozenset(
    """
    lots lot_size quantity max_quantity capital capital_inr allocation_pct max_positions
    top_n lookback lookback_days rebalance_days stop_loss stop_loss_pct stoploss_pct
    target target_pct trailing_stop_pct trailing_stoploss_pct max_loss max_loss_inr
    max_loss_pct max_daily_loss max_daily_loss_inr max_order_value max_notional_inr
    max_lots max_legs max_trades max_trades_per_day underlying structure expiry strike
    strike_width option_type product entry_time exit_time squareoff_at start_time end_time
    interval_minutes
    """.split()
)
_PLAIN = re.compile(r"[A-Za-z0-9 _:./-]{1,24}")
_CODE_TEXT = re.compile(r"[A-Za-z_ ]{1,12}|\d{1,2}:\d{2}")


def _at(value):
    if value is None:
        return "time not recorded"
    return jr.stamp(datetime.fromisoformat(value) if isinstance(value, str) else value)


def _pct(value):
    return "not available" if value is None else f"{value:+.2f}%"


def _narrow(rows, question):
    """Rows for symbols named in the question, or every row when none is named."""

    def named(symbol):
        if not symbol:
            return False
        # Short lower-case words such as "idea" are usually not symbols.
        flags = re.I if len(symbol) >= 5 else 0
        return re.search(rf"(?<![\w&-]){re.escape(symbol)}(?![\w&-])", question, flags)

    return [r for r in rows if named(r["symbol"])] or rows


def _more(lines, rows):
    if len(rows) > ROWS:
        lines.append(f"{len(rows) - ROWS} more are not shown.")
    return lines


def _optional(db, read, *args):
    """A gap in market data must not hide the strategy's own records."""
    try:
        with db.begin_nested():
            return read(db, *args)
    except Exception as error:
        log.warning("Strategy answer evidence unavailable: %s", type(error).__name__)
        return None


# Answers from the context alone ---------------------------------------------


def _steps(ctx, question):
    rows = _narrow(ctx["execution"]["steps"], question)
    lines = []
    for s in rows[:ROWS]:
        filled, wanted = s["filled_quantity"], s["requested_quantity"]
        count = "no confirmed fill quantity" if filled is None else f"{filled} filled"
        if wanted is not None:
            count += f" of {wanted} requested"
        if s["pending_quantity"]:
            count += f", {s['pending_quantity']} pending"
        name = f"{s['side'] or 'Order'} {s['symbol'] or 'unknown contract'}"
        lines.append(f"- {name}: {count} ({s['status'].replace('_', ' ')}).")
    _more(lines, rows)
    if ctx["execution"].get("truncated"):
        lines.append("This decision has more order steps than were read.")
    return lines


def _exceptions(ctx):
    daily, scope = ctx["daily"], ctx["scope"]
    ours = [e for e in daily["exceptions"] if e["job_id"] in (None, scope["job_id"])]
    other = len(daily["exceptions"]) - len(ours)
    lines = [f"{daily['day']}:"]
    if scope["selection"] == "exact":
        lines[0] += f" {daily['message']}"
    lines += [f"- {_at(e['at'])}: {e['message']}" for e in ours[:ROWS]]
    _more(lines, ours)
    if not ours:
        lines.append("No exception is recorded for this run on that day.")
    if other:
        lines.append(f"{other} more belong to other runs and are not described here.")
    if daily["truncated"]:
        lines.append("The list was cut, so there may be more.")
    return lines, ["Daily exceptions"]


def _missing(ctx):
    gaps = [m["message"] for m in ctx["missing"]]
    gaps += (ctx["since_entry"] or {}).get("warnings", [])
    if not gaps:
        return ["No gap was found in this run's decision and order records."], ["Run records"]
    return ["Missing or incomplete:", *(f"- {g}" for g in _more(gaps[:ROWS], gaps))], ["Run records"]


def _entry(ctx, question):
    card = ctx["since_entry"]
    if card:
        lines = [card["summary"]]
        # The run row repeats internal identifiers that the reader does not need.
        rows = [r for r in card["rows"] if r["label"] != "Option run"]
        lines += [f"- {r['label']}: {r['value']}" for r in rows[:14]]
        lines += [f"Note: {w}" for w in card["warnings"][:5]]
        return lines, ["Fills", "Saved option samples"]
    lines = []
    if any(m["code"] == "since_entry_unavailable" for m in ctx["missing"]):
        lines.append("The option entry record could not be read.")
    else:
        lines.append("No option entry is available for this run.")
    lines.append(ctx["execution"]["message"])
    return lines + _steps(ctx, question), ["Order records"]


# Answers that also read the database ----------------------------------------


def _decision(db, ctx, question):
    d = ctx["decision"]
    if d is None:
        reasons = [m["message"] for m in ctx["missing"]] or ["No decision is recorded."]
        return reasons, ["Run records"]
    heading = {
        "hold": "Held",
        "refused": "Refused",
        "proposed": "Proposed a change",
        "undecided": "No answer recorded",
    }[d["outcome"]]
    lines = [f"{heading}, {_at(d['decided_at'])}. {d['explanation']}"]
    linked = [n for n in ctx["notes"] if n["linked"]]
    lines += [f"Strategy's own reason: {n['text']}" for n in linked[:3]]
    if not linked:
        lines.append("The strategy did not record its own reason for this decision.")
    lines.append(f"Orders: {ctx['execution']['message']}")
    lines += _steps(ctx, question)
    sources = ["Decision record", "Order records"]
    market = d["decided_at"] and _optional(db, jr.market_context, d["decided_at"])
    if market:
        lines.append(f"Market before the decision: {market}. This is not a recorded reason.")
        sources.append("Saved market data")
    return lines, sources


def _holdings(db, scope):
    """(rows, published at). An unpublished book is unknown, never empty."""
    published = db.scalar(
        text("""
        SELECT last_rebuild_at FROM strategy_projection_state
        WHERE account_id=:account AND strategy_id=:sid AND execution_environment=:mode
    """),
        scope,
    )
    if published is None:
        return None, None
    rows = db.execute(
        text("""
        SELECT tradingsymbol AS symbol, exchange, product, net_quantity AS quantity,
               instrument_token AS token,
               identity_kind='canonical' AND unresolved_reason IS NULL AS verified
        FROM strategy_position_projection
        WHERE account_id=:account AND strategy_id=:sid AND execution_environment=:mode
          AND (net_quantity<>0 OR unresolved_reason IS NOT NULL)
        ORDER BY tradingsymbol, exchange, product LIMIT 201
    """),
        scope,
    ).mappings()
    return [dict(r) for r in rows], published


def _positions(db, ctx, scope, question):
    if scope["mode"] == "dry_run":
        return ["Dry runs send no orders, so there are no holdings."], ["Run records"]
    rows, published = _holdings(db, scope)
    lines = []
    if rows is None:
        lines.append("Holdings are unknown because no holdings book has been published.")
    elif not rows:
        lines.append(f"The holdings book shows no open quantity. Updated {_at(published)}.")
    else:
        shown = _narrow(rows, question)
        lines.append(f"Holdings book, updated {_at(published)}:")
        for r in shown[:ROWS]:
            value = f"{r['quantity']:+,} units" if r["verified"] else "quantity not verified"
            lines.append(f"- {r['symbol']} ({r['exchange']}, {r['product']}): {value}")
        _more(lines, shown)
    if rows is not None:
        lines.append("The book covers every run of this setup in this mode, not only this run.")
    if ctx["since_entry"]:
        lines.append(f"Option legs from this run: {ctx['since_entry']['summary']}")
    else:
        lines.append("Option legs may be tracked separately and are not confirmed here.")
    return lines, ["Holdings book"]


def _returns(db, tokens, now):
    """{symbol: {sessions: % change}} between exact closed sessions, and the last one."""
    last = market_history.last_completed(db, now)
    calendar = market_history._calendar(db, last, now)[-(max(WINDOWS) + 1) :]
    days = [s.session_date for s in calendar]
    result = {}
    # This also loads NIFTY 50, and leaves out bars saved before their session closed.
    for symbol, bars in market_history._candles(db, dict(tokens), calendar, now).items():
        close = {day: bar["close"] for day, bar in bars.items()}
        result[symbol] = {}
        for n in WINDOWS:
            a = close.get(days[-1 - n]) if len(days) > n else None
            b = close.get(days[-1])
            sound = a and b and isfinite(a) and isfinite(b) and a > 0 and b > 0
            result[symbol][n] = (b / a - 1) * 100 if sound else None
    return result, last


def _describe_returns(values):
    return ", ".join(f"{n}-session {_pct((values or {}).get(n))}" for n in WINDOWS)


def _momentum(db, scope, question, now):
    if scope["mode"] == "dry_run":
        return ["Dry runs have no holdings to measure."], ["Run records"]
    rows, published = _holdings(db, scope)
    if rows is None:
        return ["Holdings are unknown, so their momentum cannot be measured."], ["Holdings book"]
    held = [r for r in rows if r["verified"] and r["quantity"] and r["token"]]
    skipped = len(rows) - len(held)
    if not held:
        lines = ["The holdings book has no verified open holding to measure."]
        return lines, ["Holdings book"]
    held = _narrow(held, question)
    found = _optional(db, _returns, {int(r["token"]): r["symbol"] for r in held}, now)
    if found is None:
        return ["Closed daily prices could not be read, so momentum is unknown."], ["Holdings book"]
    returns, last = found
    nifty = returns.get("NIFTY 50")

    def signed(row):
        # A rise hurts a short holding.
        side = 1 if row["quantity"] > 0 else -1
        return {n: v * side for n, v in (returns.get(row["symbol"]) or {}).items() if v is not None}

    held.sort(key=lambda r: signed(r).get(20, signed(r).get(5, float("inf"))))
    lines = [
        f"Closed daily prices to {last:%d %b %Y}, weakest first. Holdings updated {_at(published)}.",
        f"- NIFTY 50: {_describe_returns(nifty)}",
    ]
    for r in held[:ROWS]:
        values, moves = returns.get(r["symbol"]), signed(r)
        side = "long" if r["quantity"] > 0 else "short"
        line = f"- {r['symbol']} ({side} {abs(r['quantity']):,}): {_describe_returns(values)}"
        if 5 in moves and 20 in moves:
            if moves[5] < 0 and moves[20] < 0:
                line += ". Moving against the holding over both 5 and 20 sessions"
            elif moves[5] < 0:
                line += ". Weaker over 5 sessions, but not over 20"
        if values and nifty and None not in (values[20], nifty[20]):
            line += f". 20-session gap to NIFTY {values[20] - nifty[20]:+.2f} points"
        lines.append(line)
    _more(lines, held)
    if skipped:
        lines.append(f"{skipped} holdings lack a verified quantity or instrument and are left out.")
    lines.append("These are price moves, not the strategy's own score, its P&L or a forecast.")
    return lines, ["Holdings book", "Closed daily prices"]


def _history(db, owner, scope, now, days):
    trades, _ = jr.load_trades(
        db, environment=scope["mode"], owner=owner, strategy_id=scope["sid"],
        cutoff=now, observations=False,
    )
    start = now.astimezone(sc.IST).date() - timedelta(days=days - 1)
    closed = [t for t in trades if t["closed_at"] and t["closed_at"].astimezone(sc.IST).date() >= start]
    summary = jr.describe(jr.metrics(closed)) if closed else "No closed trades recorded"
    return [f"Last {days} calendar days through {now.astimezone(sc.IST).date()}, all versions of this setup in this mode.",
            summary, "Open P&L is excluded."], ["Strategy journal"]


def _performance(db, ctx, owner, scope, now, question=""):
    if scope["mode"] != "dry_run" and not re.search(r"\b(?:this|selected|that) run\b", question, re.I):
        days = re.search(r"\b(\d+) days?\b", question, re.I)
        if days or re.search(r"\b(?:history|historical|past|strategy|setup|overall|today|week|month)\b", question, re.I):
            period = int(days[1]) if days else 1 if "today" in question.lower() else 7 if "week" in question.lower() else 30
            if not 1 <= period <= 365:
                return ["Choose 1 to 365 calendar days."], ["Strategy journal"]
            return _history(db, owner, scope, now, period)

    counts = {}
    for d in ctx["decisions"]:
        counts[d["outcome"]] = counts.get(d["outcome"], 0) + 1
    recent = ", ".join(f"{n} {k}" for k, n in counts.items()) or "none recorded"
    lines = [f"Recent decisions read for this run: {recent}."]
    job_id = ctx["scope"]["job_id"]
    if scope["mode"] == "dry_run" or not job_id:
        why = "No run is recorded" if not job_id else "Dry runs have no fills"
        return [f"{why}, so there is no trading result.", *lines], ["Run records"]
    from backend.assistant import since_entry

    job = since_entry._job(db, job_id)
    links = since_entry._links(db, job_id, job) if job else set()
    trades = []
    if links:
        trades, _ = jr.load_trades(
            db,
            environment=scope["mode"],
            owner=owner,
            strategy_id=scope["sid"],
            cutoff=now,
            historical=False,
            observations=False,
        )
        trades = [t for t in trades if t.get("option_run_id") in links]
    if not trades:
        lines.insert(0, "No journal trade can be tied to this run, so its result is unknown.")
        lines.append("Results from other runs are not used in its place.")
        return lines, ["Run records", "Journal"]
    result = jr.metrics(trades)
    lines.insert(0, f"Trades this run opened or managed: {jr.describe(result)}.")
    if result["trades"]:
        lines.append(f"Closed-trade drawdown: ₹{result['max_drawdown']:,.2f}.")
        if result["trades"] < jr.SMALL_SAMPLE:
            lines.append("This is a small sample, not a pattern.")
    if excluded := jr.exclusions(trades):
        parts = ", ".join(f"{n} {k}" for k, n in sorted(excluded.items()))
        lines.append(f"Not in the net result: {parts}.")
    return lines, ["Journal", "Run records"]


class _HideText(ast.NodeTransformer):
    def visit_Constant(self, node):
        hide = isinstance(node.value, bytes) or (
            isinstance(node.value, str) and not _CODE_TEXT.fullmatch(node.value)
        )
        return ast.Constant("[text]") if hide else node


def _code(node):
    """One safe line of source text, or None. The tree is only printed, never run."""
    try:
        if sc._SECRET.search(ast.unparse(node)):
            return None
        line = " ".join(ast.unparse(_HideText().visit(copy.deepcopy(node))).split())
    except (ValueError, RecursionError):
        return None
    line = redact_text(line)
    return line if len(line) <= 160 else line[:157] + "..."


def _source_rules(source):
    """(line, text) for number settings at the top of the file and every condition."""
    tree, rules = ast.parse(source), []
    for node in tree.body:
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
            try:
                value = ast.literal_eval(node.value)
            except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
                continue
            if type(value) in (int, float, bool) and (line := _code(node)):
                rules.append((node.lineno, line))
    for node in ast.walk(tree):
        if not isinstance(node, ast.If) or "__name__" in ast.dump(node.test):
            continue
        if not (line := _code(node.test)):
            continue
        first = node.body[0]
        simple = (ast.Return, ast.Assign, ast.AugAssign, ast.Expr, ast.Continue, ast.Break)
        action = _code(first) if isinstance(first, simple) else None
        rules.append((node.lineno, f"if {line}" + (f" then {action}" if action else "")))
    return sorted(rules)


# Plain words for recognized code shapes only. Anything else stays as code.

_COMPARE = {
    ast.Eq: "equals", ast.NotEq: "differs from", ast.Lt: "is below", ast.LtE: "is at most",
    ast.Gt: "is above", ast.GtE: "is at least", ast.In: "is in", ast.NotIn: "is not in",
}
_HEADING = "What the saved code checks:"
_MATCHING = "Matching lines, in plain words:"
# The last two head answers saved before plain words were added.
_HEADS = (_HEADING, _MATCHING, "Conditions in the saved code:", "Matching lines in the saved code:")


def _operand(node):
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _operand(node.value) if isinstance(node.value, (ast.Name, ast.Attribute)) else None
        return base and f"{base}.{node.attr}"
    if isinstance(node, ast.Constant):
        if node.value == "[text]":
            return "hidden text"
        return repr(node.value) if type(node.value) in (str, int, float, bool, type(None)) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        value = _operand(node.operand)
        return value and f"-{value}"
    if isinstance(node, ast.Tuple):
        values = [_operand(v) for v in node.elts]
        return f"({', '.join(values)})" if values and all(values) else None
    if isinstance(node, ast.Call) and _operand(node.func) == "len" and len(node.args) == 1:
        value = _operand(node.args[0])
        return value and f"the count of {value}"
    return None


def _condition(node, nested=False):
    if isinstance(node, ast.BoolOp) and not nested:
        parts = [_condition(v, True) for v in node.values]
        joiner = " and " if isinstance(node.op, ast.And) else " or "
        return joiner.join(parts) if all(parts) else None
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        value = _operand(node.operand)
        return value and f"{value} is false, zero or empty"
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        op, left, right = node.ops[0], _operand(node.left), _operand(node.comparators[0])
        if left is None or right is None:
            return None
        if isinstance(op, (ast.Is, ast.IsNot)):
            if right != "None":
                return None
            return f"{left} has {'no' if isinstance(op, ast.Is) else 'a'} value"
        return f"{left} {_COMPARE[type(op)]} {right}"
    if isinstance(node, (ast.Name, ast.Attribute)) and (value := _operand(node)):
        return f"{value} is true or not empty"
    return None


def _lead(step):
    """How the first step under a condition reads."""
    if isinstance(step, ast.Continue):
        return "Skips to the next item if"
    if isinstance(step, ast.Break):
        return "Ends a loop if"
    value = getattr(step, "value", None)
    called = _operand(value.func) if isinstance(value, ast.Call) else None
    if isinstance(step, ast.Return):
        if value is None or (isinstance(value, ast.Constant) and value.value is None):
            return "Returns early if"
        return f"Calls {called} and returns if" if called else "Returns a result if"
    if isinstance(step, ast.Expr) and called:
        return f"Calls {called} if"
    targets = getattr(step, "targets", None) or [getattr(step, "target", None)]
    name = _operand(targets[0]) if len(targets) == 1 else None
    return f"Updates {name} if" if name else "Runs a step if"


def _restate(rule):
    """(lead, phrase) for a recognized line, else None."""
    if rule.endswith("..."):  # Cut short, so its meaning is not known.
        return None
    try:
        if not rule.startswith("if "):
            node = ast.parse(rule).body[0]
            return ("Fixed values:", rule) if isinstance(node, (ast.Assign, ast.AnnAssign)) else None
        test, _, step = rule[3:].partition(" then ")
        condition = _condition(ast.parse(test, mode="eval").body)
        if not condition:
            return None
        return _lead(ast.parse(step).body[0]) if step else "Checks whether", condition
    except (SyntaxError, ValueError, IndexError, RecursionError, MemoryError):
        return None


def _plain_rules(rules, heading):
    """A short reading of which checks exist. It never says that one was met."""
    groups, used = {}, 0
    for number, rule in rules:
        if used < 6 and (found := _restate(rule)):
            groups.setdefault(found[0], []).append(f"{found[1]} (line {number})")
            used += 1
    joiners = {"Fixed values:": ", ", "Checks whether": ", or whether "}
    lines = [heading]
    lines += [f"• {lead} {joiners.get(lead, ', or if ').join(found)}." for lead, found in groups.items()]
    if not used:
        lines.append("• These lines are too complex to restate safely. See the code lines.")
    elif len(rules) > used:
        lines.append(f"• Other code lines not restated here: {len(rules) - used}.")
    if any(rule.startswith("if ") for _, rule in rules):
        lines.append("• Some checks may apply only after earlier ones.")
    return lines


# A request to shorten the last answer, with no new subject in it.
_PLAINLY = r"(?:in )?(?:plain|simple) (?:english|words|terms|language)"
_SUMMARY = re.compile(
    r"(?:(?:please|can you|could you|just|ok|okay|and|so|now) )*"
    r"(?:(?:summari[sz]e|simplify|shorten|recap)(?: (?:it|this|that|the (?:last )?answer|the above))?"
    r"|(?:explain|say|put|write)(?: (?:it|this|that))?(?: more)? (?:simply|briefly|" + _PLAINLY + r")"
    r"|" + _PLAINLY +
    r"|(?:(?:give me|i need|can i have) )?(?:a )?(?:(?:short|brief|proper|simple|quick) )?summary"
    r"|(?:a )?(?:short|brief|simple|simpler|shorter) version"
    r"|(?:make (?:it|this|that) )?(?:simpler|shorter)"
    r"|tl ?dr)"
    r"(?: (?:properly|please|again|briefly|simply|better|for me|" + _PLAINLY + r"))*"
)
_CODE_LINE = re.compile(r"- Line (\d+): (.*)")
_FROM = "From the earlier answer:"
MEMORY = "Approved strategy memory"


def _shorten(block):
    lines = block.split("\n")
    code = [(i, int(m[1]), m[2]) for i, line in enumerate(lines) if (m := _CODE_LINE.fullmatch(line))]
    if code:
        def kept(part):
            return [x for x in part if not x.startswith("• ") and x not in _HEADS and not _CODE_LINE.fullmatch(x)]

        first = code[0][0]
        heading = _MATCHING if any(x.startswith("Matching lines") for x in lines) else _HEADING
        return "\n".join([
            *kept(lines[:first]),
            *_plain_rules([(n, rule) for _, n, rule in code], heading),
            *(lines[i] for i, _, _ in code),
            *kept(lines[first:]),
        ])
    # Headlines and caveats all stay. Only long lists are cut.
    short, items = [], 0
    for line in lines:
        items += line.startswith("- ")
        if not (line.startswith("- ") and items > 4):
            short.append(line)
    if items > 4:
        short.append(f"{items - 4} more are in the earlier answer.")
    return "\n".join(short)


def follow_up(question, turns):
    """A shorter reading of the last answer in this thread, or None for any other question.

    Only the saved text is used. No record, code, market data or model is read again.
    """
    if not _SUMMARY.fullmatch(" ".join(re.sub(r"[^a-z0-9]+", " ", question.lower()).split())):
        return None
    # Refusals and offers to save are passed over. A failed read is not.
    prior = next((
        t for t in reversed(turns)
        if t.get("answer") and not t.get("preview")
        and (t.get("sources") or t.get("intent") not in (None, "unsupported"))
    ), None)
    nothing = dict(sources=[], intent="unsupported", engine="local")
    if not prior or not prior.get("sources"):
        return dict(nothing, answer="There is no earlier answer to summarise here. Ask about rules, a decision or holdings first.")
    sources = [s for s in prior["sources"] if s != MEMORY]
    if prior.get("intent") == "memory" or not sources:
        return dict(nothing, answer="Saved notes are not repeated in summaries.")
    blocks = prior["answer"].split("\n\nYour note · ")[0].split("\n\n")
    skip = (_FROM, "General AI context · ", "Saved research notes")
    body = [_shorten(b) for b in blocks if not b.startswith(skip)]
    turn = dict(
        answer=redact_text("\n\n".join([_FROM, *body])),
        sources=sources,
        intent=prior.get("intent", "unsupported"),
        engine="local",
    )
    if prior.get("as_of"):
        turn["as_of"] = prior["as_of"]
    return turn


def _rules(db, ctx, owner, scope, question):
    source = db.scalar(
        text("""
        SELECT v.source FROM hosted_strategy_versions v
        JOIN hosted_strategies h ON h.id=v.strategy_id
        WHERE v.id=:version AND v.strategy_id=:sid AND h.owner_id=:owner
    """),
        dict(version=ctx["scope"]["version_id"], sid=scope["sid"], owner=owner),
    )
    if not source:
        return ["No saved code is available for this scope."], ["Saved code"]
    if len(source) > MAX_SOURCE:
        return ["The saved code is too long to read here."], ["Saved code"]
    try:
        rules = _source_rules(source)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return ["The saved code could not be read as Python."], ["Saved code"]
    if not rules:
        return ["No simple condition was found in the saved code."], ["Saved code"]
    skip = {"what", "when", "does", "rule", "rules", "strategy", "that", "this", "with", "then",
            "summarise", "summarize", "explain", "simple", "plain", "words", "properly"}
    words = set(re.findall(r"[a-z]{4,}", question.lower())) - skip
    matched = [r for r in rules if any(w in r[1].lower() for w in words)]
    shown = matched or rules
    lines = _plain_rules(shown[:12], _MATCHING if matched else _HEADING)
    lines += [f"- Line {n}: {rule}" for n, rule in shown[:12]]
    if len(shown) > 12:
        lines.append(f"{len(shown) - 12} more are not shown.")
    lines.append("This is what the code says, not proof that a condition was met. Long text is hidden.")
    return lines, ["Saved code"]


def _settings(db, ctx, owner, scope):
    pinned = ctx["scope"]
    row = db.execute(
        text("""
        SELECT v.risk_policy, j.id AS job_id, j.params_snapshot,
               j.max_duration_s
        FROM hosted_strategy_versions v
        JOIN hosted_strategies h ON h.id=v.strategy_id AND h.owner_id=:owner
        LEFT JOIN strategy_jobs j ON j.id=:job AND j.version_id=v.id
          AND j.strategy_id=v.strategy_id AND j.owner_id=:owner
          AND j.account_scope=:account AND j.execution_mode=:mode
        WHERE v.id=:version AND v.strategy_id=:sid
    """),
        dict(scope, owner=owner, job=pinned["job_id"], version=pinned["version_id"]),
    ).first()
    if row is None:
        return ["No saved settings are available for this scope."], ["Saved settings"]
    values = {
        **sc._flat(row.params_snapshot or {}, "Run"),
        **sc._flat(row.risk_policy or {}, "Risk"),
    }
    lines, hidden = [], 0
    for key, value in sorted(values.items()):
        plain = type(value) in (int, float, bool) or (
            isinstance(value, str)
            and _PLAIN.fullmatch(value)
            and not sc._SECRET.search(value)
        )
        group, *path = key.split(".")
        if not plain or path[-1:] == [] or path[-1] not in SETTINGS or sc._SECRET.search(key):
            hidden += value not in (None, {})
            continue
        # Parents are not on the list, so only the setting itself is named.
        lines.append(f"- {group}: {path[-1].replace('_', ' ')} = {value}")
    if not lines:
        lines = ["No listed setting is recorded for this scope."]
    shown = lines[:20]
    if len(lines) > 20:
        shown.append(f"{len(lines) - 20} more are not shown.")
    if row.job_id is None:
        shown.append("No run is recorded, so only the risk settings of the saved code were read.")
    else:
        shown.append(f"Longest allowed run: {row.max_duration_s / 60:g} minutes.")
    if hidden:
        shown.append(f"{hidden} other settings exist but are not shown here.")
    return shown, ["Saved settings"]


def _asked_minutes(question):
    q = question.lower()
    found = {int(n) for n in re.findall(r"\b(\d{1,3})\s*-?\s*(?:m|mins?|minutes?)\b", q)}
    found |= {int(n) * 60 for n in re.findall(r"\b([1-6])\s*-?\s*(?:h|hrs?|hours?)\b", q)}
    if "half an hour" in q or "half hour" in q:
        found.add(30)
    return {n for n in sorted(found)[:4] if 0 < n <= 375}


def _nifty_level(db, end, now):
    """NIFTY 50 at one exact minute close inside a verified session, or None."""
    return db.scalar(
        text("""
        SELECT c.close FROM historical_candles c
        WHERE c.interval='minute' AND c.ts=:bar
          AND c.instrument_token IN (SELECT instrument_token FROM kite_indices
              WHERE exchange='NSE' AND UPPER(tradingsymbol)='NIFTY 50')
          AND c.updated_at >= c.ts + interval '1 minute' AND c.updated_at <= :now
          AND EXISTS (SELECT 1 FROM exchange_calendar_sessions
              WHERE exchange='NSE' AND segment='CM' AND verified
                AND session_date=(CAST(:end AS timestamptz) AT TIME ZONE 'Asia/Kolkata')::date
                AND (session_date + closes_at) AT TIME ZONE 'Asia/Kolkata' >= :end
                AND calendar_version=(
                    SELECT max(calendar_version) FROM exchange_calendar_source_documents
                    WHERE exchange='NSE' AND segment='CM' AND imported_at <= :now))
    """),
        dict(bar=end - sc.MINUTE, end=end, now=now),
    )


def _scenario(db, ctx, question, now):
    d = ctx["decision"]
    if d is None:
        return ["No decision is recorded, so there is no starting time to compare."], ["Run records"]
    move = ctx["nifty_after"] or sc._optional_nifty_after(db, d["decided_at"], now)
    limits = (
        "This is a NIFTY proxy only. It does not estimate the strategy's fills, "
        "option prices, costs or P&L, or show that waiting was better."
    )
    if not move["start"]:
        return [f"A delayed entry cannot be compared. {move['message']}", limits], ["Decision record"]
    start = move["start"]
    points = {p["minutes"]: p for p in move["points"]}
    lines = [f"NIFTY 50 after the {_at(d['decided_at'])} decision, from {start['level']:,.2f}:"]
    reasons = {
        "pending": "not finished yet",
        "after_close": "after the market close",
        "missing": "no price recorded",
    }
    for minutes in sorted({15, 60} | (_asked_minutes(question) or {30})):
        if point := points.get(minutes):
            level, why = point["level"], reasons.get(point["status"], "not available")
        else:
            end = start["at"] + timedelta(minutes=minutes)
            level, why = None, "not finished yet"
            if end <= now:
                level = _optional(db, _nifty_level, end, now)
                why = "no price recorded during market hours"
        level = float(level) if level is not None else None
        if level is None or not isfinite(level) or level <= 0:
            lines.append(f"- +{minutes} min: {why}")
        else:
            change = round((level / start["level"] - 1) * 100, 2) + 0.0
            lines.append(f"- +{minutes} min: {level:,.2f} ({_pct(change)})")
    return [*lines, limits], ["Decision record", "NIFTY minute prices"]


def _market(db, ctx, now):
    lines, sources = [], ["Saved market data"]
    d = ctx["decision"]
    if d and d["decided_at"]:
        seen = _optional(db, jr.market_context, d["decided_at"])
        lines.append(f"Before the {_at(d['decided_at'])} decision: {seen or 'could not be read'}.")
    latest = _optional(db, jr.market_context, now)
    lines.append(f"Latest saved view: {latest or 'could not be read'}.")
    found = _optional(db, _returns, {}, now)
    if found and found[0].get("NIFTY 50"):
        values, last = found
        lines.append(f"NIFTY 50 to {last:%d %b %Y}: {_describe_returns(values['NIFTY 50'])}.")
        sources.append("Closed daily prices")
    else:
        lines.append("Closed NIFTY daily prices are not available.")
    if ctx["since_entry"]:
        lines.append(f"Since entry: {ctx['since_entry']['summary']}")
        sources.append("Fills")
    lines.append("Market conditions are background. They are not a recorded reason for a decision.")
    return lines, sources


def _read(db, owner, ctx, intent, question, now):
    pinned = ctx["scope"]
    strategy = sc.setup(db, owner, pinned["strategy_id"])
    scope = dict(sid=strategy.id, account=strategy.account, mode=pinned["mode"])
    if intent == "decision":
        return _decision(db, ctx, question)
    if intent == "positions":
        return _positions(db, ctx, scope, question)
    if intent == "momentum":
        return _momentum(db, scope, question, now)
    if intent == "performance":
        return _performance(db, ctx, owner, scope, now, question)
    if intent == "rules":
        return _rules(db, ctx, owner, scope, question)
    if intent == "settings":
        return _settings(db, ctx, owner, scope)
    if intent == "scenario":
        return _scenario(db, ctx, question, now)
    return _market(db, ctx, now)


def answer(factory, owner, ctx, intent, question, now) -> tuple[str, list[str]]:
    """Answer text and short source labels for exactly the scope in `ctx`."""
    question = (question or "")[:500]
    if intent == "exceptions":
        lines, sources = _exceptions(ctx)
    elif intent == "missing":
        lines, sources = _missing(ctx)
    elif intent == "entry":
        lines, sources = _entry(ctx, question)
    elif intent in (
        "decision", "positions", "momentum", "performance",
        "rules", "settings", "scenario", "market",
    ):
        try:
            with factory() as db:
                sc.read_only(db)
                lines, sources = _read(db, owner, ctx, intent, question, now)
        except HTTPException:
            raise  # A refused scope must stay refused.
        except Exception as error:
            log.warning("Strategy answer unavailable: %s", type(error).__name__)
            return "These records could not be read, so there is no answer.", []
    else:
        return "This question cannot be answered from the strategy's records.", []
    number = ctx["scope"]["version_number"]
    label = MODES[ctx["scope"]["mode"]] + (f" · version {number}" if number else "")
    body = redact_text("\n".join(lines))
    if len(body) > MAX_TEXT:
        body = body[:MAX_TEXT].rsplit("\n", 1)[0] + "\nThe rest is not shown."
    return body, [label, *sources]
