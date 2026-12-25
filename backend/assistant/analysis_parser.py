import copy
import re

from backend.assistant import analysis

DEFAULTS = {
    "kind": "analysis",
    "analysis": "movement",
    "sector": None,
    "windows": [60],
    "direction": "all",
    "emas": [8, 16, 50],
    "rsi": 14,
    "lookback": 30,
}
WORDS = {
    "forty five": 45,
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "six": 6,
    "seven": 7,
    "eight": 8,
    "nine": 9,
    "ten": 10,
    "fifteen": 15,
    "twenty": 20,
    "thirty": 30,
    "forty": 40,
    "fifty": 50,
    "sixty": 60,
    "ninety": 90,
    "couple of": 2,
}
# "one" is numeric only before a unit or another number.
WORD_RE = r"\b(?:%s)\b" % "|".join(
    w + (r"(?=,? (?:and|or|two|hour|hr|min|day|week|month))" if w == "one" else "")
    for w in WORDS
)
NUM = r"\d+(?:\.\d+)?"
LIST = rf"{NUM}(?:(?:[\s,&/]|and\b|or\b)+{NUM})*"
UNIT = r"(?:mins?|minutes?|m|hrs?|hours?|h|days?|d)\b"
END = rf"(?!\.?\d)(?!\s*{UNIT})"
SECTORS = {
    "tech": r"tech|technology|software",
    "banks": r"banks?|banking",
    "pharma": r"pharma|pharmaceuticals?",
    "healthcare":r"health ?care",
    "auto": r"autos?|automobiles?|automotive",
    "fmcg": r"fmcg|consumer goods",
    "metals": r"metals?|steel|mining",
    "energy": r"energy|oil(?: (?:and|&) gas)?|gas",
    "power": r"power|utilities",
    "financials": r"financials?(?: services)?|finance",
    "telecom": r"telecom",
    "cement": r"cement",
    "infrastructure": r"infra|infrastructure|construction",
}
INDICATORS = (
    r"macd|vwap|sma|adx|bollinger(?: bands?)?|stochastic|supertrend|fibonacci|volumes?|"
    r"dividends?|market cap|p/?e|(?:simple )?moving averages?"
)
INDEX = (
    r"bank ?nifty|fin ?nifty|sensex|nasdaq|dow jones|s&p|(?:nifty )?(?:midcaps?|smallcaps?)|"
    r"nifty (?:next|100|150|200|250|500|(?:bank|tech|auto|pharma|fmcg|metal|energy|realty|financial)\b"
    r"(?! (?:stocks|shares|sector)))"
)
UNSUPPORTED = [
    (rf"\b(?:{INDEX})\b", "This constituent screen needs NIFTY 50 membership. For Bank Nifty I can check breadth since the previous close."),
    (rf"\b(?:{INDICATORS})\b", "This screen supports EMA and RSI. Other indicators need their own verified calculation."),
    (
        r"\b(?:insurance|nbfcs?|realty|real estate|media|defen[cs]e|textiles?|chemicals?|(?:psu|private) banks?)\b",
        "That sector is not supported",
    ),
    (
        r"\b\d+ (?:mins?|minutes?|m|hrs?|hours?|h) (?:emas?|rsi|candles?|charts?|timeframe)\b",
        "Custom candle timeframes are not supported",
    ),
    (
        rf"\b(?:{NUM} )?(?:weeks?|months?|years?|seconds?|secs?|yesterday|few)\b|\bsince \w+|\bbetween\b"
        r"|\d+:\d+|\b\d+ (?:am|pm)\b",
        "Use windows in minutes or hours, or a lookback in days",
    ),
    (
        rf"\b(?:above|below|under)\b(?: {NUM})?|(?:\b(?:over|(?:more|less|greater) than|at (?:least|most))|[<>]=?)"
        rf"\s*{NUM}{END}|{NUM}\s*(?:%|percent\b)|\bcross\w*|\bover(?:sold|bought)\b",
        "Threshold and crossover filters are not supported",
    ),
    (
        r"\b(?:top|bottom|best|worst|first) \d+\b",
        "Limiting the number of results is not supported",
    ),
    (r"\b(?:except|exclud\w+|without|other than)\b", "Exclusions are not supported"),
]
TECH = rf"\b(?:technicals?|emas?|rsi|look ?back|days? clos(?:e|ing)|far from|{INDICATORS})\b"
STRONG = r"\b(?:movements?|movers?|gainers?|losers?)\b"
UP = r"\b(?:gain\w*|up|rose|risen|rising|rall(?:y|ied)|advanc\w+)\b"
DOWN = r"\b(?:los(?:t|e|ers?|ing|ses)|down|fell|fall\w*|declin\w+|drop\w*)\b"
# "Gainers and losers" is one list. Any other mix of moves is a second condition.
# One separator, never a repeated group: _normalize leaves single spaces, and repeats can backtrack without end.
JOIN = r"(?: ?,? ?(?:and/or|and|or|vs|versus) | ?[,/&] ?)"
EACH = r"(?:the )?(?:(?:how many|which|what) (?:(?:stocks|shares|are|were|have) ){0,3})?"
PAIR = rf"{UP}{JOIN}{EACH}{DOWN}|{DOWN}{JOIN}{EACH}{UP}"
# "Today" added to a window as another period, unlike "in the last hour today".
AND_TODAY = (
    r"\b(?:and|but|also|or|vs|versus|than|plus|while|though)\b[a-z ]*\btoday\b|,\s*today\b"
    r"|\btoday\s+(?:and|but|or|vs|versus|plus)\b|\btoday\W+\d"
)
# Phrases that are exactly one saved filter. Any other wording stays in the question and is refused later.
# "RSI above 60 for 3 days" is a different condition, not a 3-day lookback.
HELD = (
    r"(?! (?:for|in)(?: the)?(?: last| past)? \d)"
    r"(?!(?: (?:for|in|on|over|during|each|of|the|last|past|previous))+ \d+ days?\b)"
)
DAY = r"(?:today|(?:on|for) the day|(?:vs|versus|from|against) (?:the )?(?:yesterdays|previous) close)\b"
PHRASES = {
    "day_up": rf"\b(?:still |also )?(?:up|higher|positive|green) {DAY}",
    "day_down": rf"\b(?:still |also )?(?:down|lower|negative|red) {DAY}",
    **{name.replace(" ", "_"): rf"\b(?:still )?(?:{analysis.CHECKS[name]})\b" for name in analysis.MEANING},
    "volatility_up": rf"\b(?:{analysis.CHECKS['more volatile']})\b",
    "rsi_gt": rf"\brsi(?P<period> \d+)? (?:above|over) (?P<level>100|[1-9]\d?|0){END}{HELD}",
    "rsi_lt": rf"\brsi(?P<period> \d+)? (?:below|under) (?P<level>100|[1-9]\d?|0){END}{HELD}",
    "ema_stack": rf"\bbullish(?:ly)? (?:ema )?(?:stack(?:ed)?|alignment|aligned)\b(?: emas?\b(?! \d)|(?! emas?\b(?! \d))){HELD}",
    "above_emas": rf"\babove all(?: of)?(?: their| the)? emas\b(?! \d){HELD}",
}
# A trend of RSI or an EMA itself. No column shows it, so it must not pass as the stock's own move.
TRENDING = (
    r"(?:ris(?:ing|en)|rose|fall(?:ing|en)|fell|declin(?:ing|ed)|dropp(?:ing|ed)|gaining|losing|(?:in|de)creas(?:ing|ed))"
)
INDICATOR = rf"\b(?:rsi|emas?)\b(?: {LIST})?"
TREND = (
    rf"\b{TRENDING} (?:(?:the|their|its) )?(?:{LIST} (?:days? |periods? )?)?(?:rsi|emas?)\b"
    rf"|{INDICATOR}(?: (?:that is|which is|is|was|has|been|still|also))* (?:{TRENDING}|up|down|mov(?:ed|ing))\b"
    rf"|{INDICATOR}(?: (?:above|over|below|under) \d+)? and (?:still |also )?(?:rising|falling|declining|dropping)\b(?! faster)"
)
# "EMA 8, 16 and 50 sessions" could name EMA periods or a lookback. "EMA 8, 16, 50, 30-day return" is clear.
UNCLEAR_DAYS = (
    rf"\b(?:emas?(?: (?:periods?|to|of|with|at|as))* {LIST}|rsi(?: (?:periods?|to|of|at|as))* {NUM}) days?\b"
    r"(?! (?:returns?|clos(?:e|ing)|price|change|performance|move|look ?back|contribut\w*|points)\b)"
)
NEWS_GAP = (
    "I can match a 24-hour headline sample to a screen, but I can’t limit it to the screen’s own window. "
    "A headline may be older than the move, and a match doesn’t show what caused it. "
    "Try ‘NIFTY 50 last-hour gainers and related news’."
)
# Raised when words are left over. The question may be conversation rather than a screen.
UNVERIFIED = (
    "I couldn't verify every condition. Try NIFTY 50 gainers over the last hour or a sector with EMA and RSI."
)
TWO_STEPS = (
    "I can’t combine those conditions in one question. Ask in two steps: "
    "“NIFTY 50 gainers over the last 60 minutes”, then “Which of those are still down today?”."
)
MOVE = r"\b(?:mov(?:e|ed|es|ing)|changed?|perform\w*|contribut\w*|returns?|returned)\b"
CUE = (
    r"^\W*(?:(?:no|ok|okay|please|now|actually|and|sorry|can you)[, ]+)*(?:make|change(?! in| of)|set|use|"
    r"switch|update|replace|same|what about|how about)\b|\binstead\b"
)
IGNORE = (
    r"^\W*(?:why|explain|define)\b|\b(?:code|function|bug|implement|file|tests?|api|script|refactor)\b|"
    r"\bmy (?:bank|account|card)\b|\bset (?:it |this |that )?up\b"
)
FILLER = set(
    """a an and are as at be but by can change close closing did do does each far for from
    give go has have how i in instead intraday is it its just last look make many me much no now of ok okay
    on only or over past percent period periods please points replace same sector sectors set shares show
    sorry stock stocks switch that the their them then these they this those to today too top trading
    update use want was we were what which window windows with you also about actually all both nifty
    niftyfifty index companies previous""".split()
)


def _normalize(question):
    if question != question.upper():
        question = re.sub(r"\bIT\b", "tech", question)
    # "Nifty 50's" must not leave a stray "s" behind. Other possessives keep theirs.
    text = re.sub(r"(?<=\d)['’]s\b|['’]", "", question.lower())
    text = re.sub(r"[-()=?!;\"]|(?<!\d):|\.(?!\d)", " ", text)
    text = re.sub(r"(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pattern, value in [
        (r"\bnifty (?:50|fifty)\b", "niftyfifty"),
        (r"\bit (?=(?:stocks|shares|sector|companies)\b)", "tech "),
        # A leading "screen" asks for a list. "Screen those" points at an earlier one, so it is left alone.
        (
            r"^(?:(?:please|can you|could you) )*(?:screen|scan|check|find)\b"
            r"(?! (?:for )?(?:those|these|them|it|that)\b)(?=.*\b(?:stocks|shares|niftyfifty)\b)",
            "show",
        ),
        (r"\bexponential moving averages?\b", "ema"),
        (rf"\bmoving averages? (?={LIST}\s*emas?\b)", ""),
        (r"\btrading (?=days?\b)", ""),
        (r"\bhalf (?:an )?hour\b", "30 min"),
        (r"\b(?:an|one|1) hour and a half\b", "90 min"),
        (WORD_RE, lambda m: str(WORDS[m[0]])),
        (r"\b(\d+) (?:trading )?sessions?\b", r"\1 days"),  # a lookback counts sessions
        (rf"\bover (?={LIST}\s*{UNIT})", "in "),
        (r"\b(\d+) and a half\b", r"\1.5"),
        (r"\b(last|past|previous|an|a) (?=(?:hour|minute|day)\b)", r"\1 1 "),
        (
            r"\b(\d+) (?:hours?|hrs?|h) (\d+) (?:minutes?|mins?|m)\b",
            lambda m: f"{int(m[1]) * 60 + int(m[2])} min",
        ),
        (
            r"\bfar (?:\w+ ){0,3}?(?:above|below)(?: (?:or|and) (?:above|below))?\b",
            "far from",
        ),
        (rf"\bfrom {NUM}(?: {UNIT})? to\b", "to"),
        (
            rf"\blook ?back(?: (?:period|window|days?))?(?: (?:to|of|is|as))? ({NUM}){END}",
            r"lookback \1 days",
        ),
    ]:
        text = re.sub(pattern, value, text)
    # "The last 1 hour and 15 minutes" is one period, unless other periods make it a list.
    one = re.search(
        r"\b(last|past|previous) (\d+) (?:hours?|hrs?|h) and (\d+) (?:minutes?|mins?|m)\b", text
    )
    if one and int(one[3]) < 60 and len(re.findall(rf"\b{UNIT}", text)) == 2:
        minutes = int(one[2]) * 60 + int(one[3])
        text = f"{text[: one.start()]}{one[1]} {minutes} min{text[one.end() :]}"
    return text


def _ints(raw, factor=1):
    values = [round(float(n) * factor, 6) for n in re.findall(NUM, raw)]
    if any(v <= 0 or v % 1 for v in values):
        raise ValueError("Periods must be positive whole numbers")
    return list(dict.fromkeys(int(v) for v in values))


def _filters(text):
    """Take whole filter phrases out of the question. What is left must still make sense by itself."""
    tokens = []
    timed = re.search(r"\d (?:mins?|minutes?|m|hrs?|hours?|h)\b", text)
    for token, pattern in PHRASES.items():
        if not (m := re.search(pattern, text)):
            continue
        if token.startswith("rsi_"):
            token += "_" + m["level"]
        kind = analysis.filter_spec(token)[0]
        # A technical phrase still marks the question as daily, and keeps any RSI period.
        mark = f"rsi{m['period'] or ''}" if "rsi" in token else "technicals" if kind == "technicals" else ""
        left = f"{text[: m.start()]}{mark} ; {text[m.end() :]}"
        # "Down today in the last hour" has no other move, so "down" is the move itself.
        if token.startswith("day_") and not (timed and re.search(rf"{UP}|{DOWN}|{STRONG}|\bvelocity\b", left)):
            continue
        text = left
        tokens.append(token)
    return text, tokens


def _replaces(new, old):
    """Whether an edit's filter takes the place of an earlier one: the same RSI side, or a clash."""
    if any({new, old} <= group for group in analysis.EXCLUSIVE):
        return True
    levels = [re.fullmatch(r"rsi_(gt|lt)_(\d+)", token) for token in (new, old)]
    if None in levels:
        return False
    sides = {m[1]: int(m[2]) for m in levels}
    return len(sides) == 1 or sides["gt"] >= sides["lt"]


def parse_question(question: str, previous: dict | None = None) -> dict | None:
    text = _normalize(question)
    if re.search(IGNORE, text):
        return None
    # Require an explicit daily indicator cue so an hourly RSI never becomes a daily one.
    daily = bool(re.search(r"\bdaily (?=(?:emas?|rsi|technicals?|bullish)\b)", text))
    if daily:
        text = re.sub(r"\bdaily (?=(?:emas?|rsi|technicals?|bullish)\b)", "", text)
    # Read before the filters are taken out: they leave a "technicals" mark and could take "rising faster".
    technicals, trend = (re.search(pattern, text) for pattern in (r"\btechnicals?\b", TREND))
    text, tokens = _filters(text)
    rest = text

    def has(pattern):
        return bool(re.search(pattern, text))

    def take(pattern):
        nonlocal rest
        found = list(re.finditer(pattern, rest))
        rest = re.sub(pattern, " ; ", rest)
        return found

    errors = [message for pattern, message in UNSUPPORTED if take(pattern)]
    rsi = take(rf"\brsi(?: (?:periods?|to|of|at|as))* ({NUM}){END}")
    rsi_stated = bool(rsi)  # the period follows RSI, so it cannot be an EMA
    emas = take(rf"({LIST})\s*(?:periods? |days? )?emas?\b") or take(
        rf"\bemas?(?: (?:periods?|to|of|with|at|as))* ({LIST}){END}"
    )
    rsi = rsi or take(rf"({NUM}) (?:periods? |days? )?rsi\b")
    times = take(rf"({LIST})\s*({UNIT})")
    windows = [m for m in times if m[2][0] != "d"]
    days = [m for m in times if m[2][0] == "d"]
    all_sectors = take(r"\b(?:all|any|every) sectors?\b")
    sectors = [name for name, pattern in SECTORS.items() if take(rf"\b(?:{pattern})\b")]
    up, down = has(UP), has(DOWN)
    direction = (
        "all"
        if up and down
        else "gainers"
        if up
        else "losers"
        if down
        else "all"
        if re.search(r"\b(?:all|both)\b", rest)
        else None
    )
    tech, strong, nifty = has(TECH), has(STRONG), has(r"\bniftyfifty\b")
    market = has(rf"\b(?:stocks?|shares?|nifty|niftyfifty|{INDEX})\b")
    plural = has(rf"\b(?:stocks|shares|nifty|niftyfifty|{INDEX})\b")
    weak = up or down or has(MOVE)
    fresh = (
        tech
        and (market or sectors)
        or strong
        and (market or sectors or windows)
        or weak
        and (plural or sectors and (windows or has(r"\bhow much\b")))
        or nifty
        and windows
    )
    for pattern in (TECH, STRONG, UP, DOWN, MOVE):
        take(pattern)
    cue, stray = has(CUE), re.search(r"\d", rest)
    parsed = (
        rsi
        or emas
        or times
        or sectors
        or all_sectors
        or direction
        or errors
        or tech
        or strong
        or cue
        and stray
    )
    edit = (
        isinstance(previous, dict)
        and previous.get("kind") == "analysis"
        # "What changed in the last hour?" names a new window, not the last sector or filter.
        and not (windows and has(r"^(?:what|which stocks) changed (?:in |over |during )?(?:the )?(?:last|past)\b"))
        and parsed
        and not set(re.findall(r"[a-z]+", rest)) - FILLER
        and (cue or not fresh)
    )
    if tokens and has(r"\b(?:stocks|shares)\b") and not (windows or tech or edit):
        raise ValueError("Name a period for that filter, such as the last 60 minutes.")
    if not (fresh or edit or (windows and (weak or has(r"\bbreadth\b")))):
        return None
    if not (windows or tech or edit or has(r"\b(?:velocity|movement|hourly)\b")):
        return None
    if has(r"\b(?:news|headlines)\b"):
        raise ValueError(NEWS_GAP)
    if has(
        r"\b(?:buy|sell|alert|notify|schedule|every|monitor|recommend|predict)\b"
    ):
        raise ValueError(
            "Run a screener first. Set any recurring checks separately in Screeners."
        )
    if not rsi_stated and has(r"\bema\s+\d+[,]\s*\d+\s+rsi\b"):
        raise ValueError("Write the RSI period after RSI to distinguish it from an EMA.")
    if windows and tech and not daily:
        raise ValueError(
            "For completed daily values, ask for last-hour gainers with daily EMA or daily RSI."
        )
    if trend:
        raise ValueError(
            "I can’t check whether RSI or an EMA is rising or falling. Ask for a level, such as daily RSI above 55."
        )
    if errors:
        raise ValueError(errors[0])
    if has(UNCLEAR_DAYS):
        raise ValueError("Say which number is the EMA or RSI period and which is the lookback, such as EMA 50 and return over 30 sessions.")
    if tokens and has(r"\b(?:or|either|no)\b"):
        raise ValueError(TWO_STEPS)  # filters always apply together, and never in reverse
    single = re.sub(PAIR, " gained ", text)
    rises, falls = (len(re.findall(pattern, single)) for pattern in (UP, DOWN))
    day = re.search(r"\b(?:today|yesterdays)\b", single)
    if rises and falls or windows and (re.search(AND_TODAY, single) or day and rises + falls > 1):
        raise ValueError(TWO_STEPS)
    if not edit and set(re.findall(r"[a-z]+", rest)) - FILLER - {
        "breadth",
        "price",
        "prices",
        "list",
        "stocks",
        "during",
        "contribution",
        "technicals",
        "indicators",
        "now",
        "are",
        "niftyfifty",
        "did",
        "show",
        "have",
        "their",
        "what",
        "towards",
        "been",
        "given",
        "numbers",
        "plus",
        "point",
        "taking",
        "market",
        "velocity",
        "increased",
        "decreased",
        "vs",
        "yesterdays",
    }:
        raise ValueError(UNVERIFIED)
    if stray:
        raise ValueError("Unclear number; specify minutes, hours, days, EMA or RSI")
    if len(sectors) > 1:
        raise ValueError("Only one sector at a time is supported")

    result = copy.deepcopy({**DEFAULTS, **(previous if edit else {})})
    if edit and result.get("title"):
        if result["title"] == analysis.validate({**previous, "title": ""})["title"]:
            result.pop("title")
    if windows:
        if daily and tech:
            result["include_daily"] = True
        result["analysis"] = "movement"
        result.pop("formulas",None)
    elif result.get("include_daily") and not technicals:
        pass  # an EMA or RSI edit changes the daily columns, not the intraday screen beside them
    elif has(r"\b(?:technicals?|emas?|rsi|close)\b") or tech and not edit:
        if result["analysis"] != "technicals":
            result["direction"] = "all"
        result.pop("include_daily", None)
        result["analysis"] = "technicals"
    elif has(r"\b(?:movements?|movers?)\b"):
        result["analysis"] = "movement"
    if result["analysis"] == "movement" and (days or has(r"\btoday\b") and not windows):
        raise ValueError(
            "Movement needs minutes or hours; day lookbacks apply only to technicals"
        )
    if sectors or all_sectors:
        result["sector"] = sectors[0] if sectors else None
    if direction:
        result["direction"] = direction
    if windows:
        result["windows"] = list(
            dict.fromkeys(
                v for m in windows for v in _ints(m[1], 60 if m[2][0] == "h" else 1)
            )
        )
    if emas:
        result["emas"] = list(dict.fromkeys(v for m in emas for v in _ints(m[1])))
    for key, matches in (("rsi", rsi), ("lookback", days)):
        values = {v for m in matches for v in _ints(m[1])}
        if len(values) > 1:
            raise ValueError(f"Only one {key} period is supported")
        if values:
            result[key] = values.pop()
    kept = [old for old in result.get("filters", []) if not any(_replaces(new, old) for new in tokens)]
    filters = list(dict.fromkeys([*kept, *tokens]))
    if not result.get("include_daily") and any(analysis.filter_spec(token)[0] != result["analysis"] for token in filters):
        raise ValueError(TWO_STEPS)
    if filters:
        result["filters"] = filters
    return result
