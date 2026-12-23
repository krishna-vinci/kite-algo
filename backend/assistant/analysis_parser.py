import copy
import re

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
    (rf"\b(?:{INDEX})\b", "Only the NIFTY 50 index is supported"),
    (rf"\b(?:{INDICATORS})\b", "Only EMA and RSI indicators are supported"),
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
    text = re.sub(r"['’]", "", question.lower())
    text = re.sub(r"[-()=?!;\"]|(?<!\d):|\.(?!\d)", " ", text)
    text = re.sub(r"(?<=\d)(?=[a-z])|(?<=[a-z])(?=\d)", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    for pattern, value in [
        (r"\bnifty (?:50|fifty)\b", "niftyfifty"),
        (r"\bit (?=(?:stocks|shares|sector|companies)\b)", "tech "),
        (r"\bexponential moving averages?\b", "ema"),
        (rf"\bmoving averages? (?={LIST}\s*emas?\b)", ""),
        (r"\btrading (?=days?\b)", ""),
        (rf"\bover (?={LIST}\s*{UNIT})", "in "),
        (r"\bhalf (?:an )?hour\b", "30 min"),
        (r"\b(?:an|one|1) hour and a half\b", "90 min"),
        (WORD_RE, lambda m: str(WORDS[m[0]])),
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
    return text


def _ints(raw, factor=1):
    values = [round(float(n) * factor, 6) for n in re.findall(NUM, raw)]
    if any(v <= 0 or v % 1 for v in values):
        raise ValueError("Periods must be positive whole numbers")
    return list(dict.fromkeys(int(v) for v in values))


def parse_question(question: str, previous: dict | None = None) -> dict | None:
    text = rest = _normalize(question)
    if re.search(IGNORE, text):
        return None

    def has(pattern):
        return bool(re.search(pattern, text))

    def take(pattern):
        nonlocal rest
        found = list(re.finditer(pattern, rest))
        rest = re.sub(pattern, " ; ", rest)
        return found

    errors = [message for pattern, message in UNSUPPORTED if take(pattern)]
    rsi = take(rf"\brsi(?: (?:periods?|to|of|at|as))* ({NUM}){END}")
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
        and parsed
        and not set(re.findall(r"[a-z]+", rest)) - FILLER
        and (cue or not fresh)
    )
    if not (fresh or edit or (windows and (weak or has(r"\bbreadth\b")))):
        return None
    if not (windows or tech or edit or has(r"\b(?:velocity|movement|hourly)\b")):
        return None
    if has(
        r"\b(?:buy|sell|alert|notify|schedule|every|monitor|news|recommend|predict)\b"
    ):
        raise ValueError(
            "Run a screener first. Set any recurring checks separately in Screeners."
        )
    if has(r"\bema\s+\d+[,]\s*\d+\s+rsi\b"):
        raise ValueError("Write the RSI period after RSI to distinguish it from an EMA.")
    if windows and tech:
        raise ValueError(
            "Use separate daily technicals and intraday movement screeners."
        )
    if errors:
        raise ValueError(errors[0])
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
        "point",
        "taking",
        "market",
        "velocity",
        "increased",
        "decreased",
        "vs",
        "yesterdays",
    }:
        raise ValueError(
            "I couldn't verify every condition. Try NIFTY 50 gainers over the last hour or a sector with EMA and RSI."
        )
    if stray:
        raise ValueError("Unclear number; specify minutes, hours, days, EMA or RSI")
    if len(sectors) > 1:
        raise ValueError("Only one sector at a time is supported")

    result = copy.deepcopy({**DEFAULTS, **(previous if edit else {})})
    if edit and result.get("title"):
        from backend.assistant.analysis import validate

        if result["title"] == validate({**previous, "title": ""})["title"]:
            result.pop("title")
    if windows:
        result["analysis"] = "movement"
        result.pop("formulas",None)
    elif has(r"\b(?:technicals?|emas?|rsi|close)\b") or tech and not edit:
        if result["analysis"] != "technicals":
            result["direction"] = "all"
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
    return result
