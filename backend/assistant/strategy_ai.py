"""Choose up to three read-only intents for a strategy question.

Only listed research words leave this process. Names, ids, numbers and anything unknown become
placeholders. The reply can only be intents from a closed list and a short general explanation,
which never saw a record and is dropped if it reads like a claim, advice or a figure.
"""

import re

from backend.assistant import pi

INTENTS = (
    "decision", "exceptions", "missing", "entry", "positions", "momentum", "performance",
    "rules", "settings", "scenario", "market", "memory", "unsupported",
)
MAX_WORDS, MAX_INTENTS, MAX_NOTE = 80, 3, 320

# Orders, advice and predictions are never a reading of saved records, whatever the model says.
_LEAD = r"^(?:(?:please|just|now|ok|okay|and|then|can|could|would|will|you|go|ahead) )*"
_BLOCKED = re.compile(
    _LEAD + r"(?:buy|sell|short|exit|enter|close|cancel|place|square|pause|resume|hedge|modify|roll)\b"
    r"(?! (?:rules?|reasons?|conditions?|criteria|logic|settings?|plan|price|time|signals?|decisions?)\b)"
    r"|\b(?:should|shall) (?:i|we)\b|\brecommend\w*|\badvi[cs]e\b|\bpredict\w*|\bforecast\w*"
    r"|\b(?:best|good) (?:trade|stock|strike)\b"
    r"|\bwill (?:it|nifty|banknifty|the market) (?:go|rise|fall|move|crash|rally)\b"
)

_ACT = (
    r"(?:trad\w+|enter\w*|bought|buy\w*|sold|sell\w*|exit\w*|clos\w+|open\w*|h[eo]ld\w*|skip\w*|wait\w*"
    r"|act\w*|reject\w*|refus\w*|block\w*|declin\w*|decid\w*|adjust\w*|roll\w*|stop\w*|do that|do this)"
)
# First match wins, so the more specific reading comes first.
_LOCAL = [(intent, re.compile(pattern)) for intent, pattern in (
    ("memory", r"\bremember\w*|\bmemor\w+|\blessons?\b|\blearn(?:ed|t)\b|\bsaved notes?\b"),
    ("scenario", r"\bwhat ?-?if\b|\bsuppose\b|\bscenarios?\b|\bhypothetical\w*|\bassum\w+|\bstress\b"
                 r"|\btime ?-?shift\b|\bwhat (?:happens|would happen) (?:if|when|by|at|after)\b"
                 r"|\bif (?:nifty|banknifty|spot|iv|the market|volatility) \w+"),
    ("exceptions", r"\b(?:any|how many|list|show)\b.*\b(?:reject\w*|refus\w*|block\w*)"),
    ("decision", rf"\bwhy\b.*\b{_ACT}|\breject\w*|\brefus\w*|\bdecisions?\b|\bdecid\w+"
                 rf"|\breasons?\b.*\b{_ACT}|\bdid(?:n't| not)\b.*\b{_ACT}"),
    ("missing", r"\bmissing\b|\bnot recorded\b|\bgaps?\b|\bincomplete\b|\bunavailable\b|\bno data\b"
                r"|\bnot (?:available|known)\b|\bevidence\b"),
    ("exceptions", r"\bexceptions?\b|\bunusual\b|\bwrong\b|\bproblems?\b|\bissues?\b|\berrors?\b"
                   r"|\bfail\w*|\babnormal\b|\banomal\w+|\bstuck\b|\bodd\b|\bstrange\b"),
    ("rules", r"\brules?\b|\blogic\b|\bconditions?\b|\bcriteria\b|\bhow does (?:it|this|the strategy|my strategy) work\b"
              r"|\bstop ?-?loss\b|\btargets?\b|\bexit plan\b|\bwhen (?:does|will) it (?:enter|exit|buy|sell|trade)\b"),
    ("settings", r"\bsettings?\b|\bconfig\w*|\bparam\w*|\bschedul\w*|\bcapital\b|\blimits?\b|\ballocat\w+"
                 r"|\blot size\b|\bversion\b|\benabled\b|\bwhen does it run\b|\b(?:paper|practice|live) mode\b"),
    ("entry", r"\bsince (?:the )?(?:entry|entering|it entered|we entered|i entered)\b|\bentry\b|\biv\b"
              r"|\bvolatility\b|\btheta\b|\bdecay\w*|\bvega\b|\bgreeks?\b|\bpremium\b|\badjustments?\b"),
    ("momentum", r"\b(?:losing|gaining|lost|gained) momentum\b"),
    ("performance", r"\bperform\w*|\bpnl\b|\bprofit\w*|\bloss(?:es)?\b|\blosing\b|\bmade money\b|\bmaking money\b"
                    r"|\bwin rate\b|\bdraw ?down\b|\breturns?\b|\bresults?\b|\bcharges\b"
                    r"|\bhow (?:is|has|did|are) (?:it|this|my strategy|the strategy|we) (?:do\w*|been doing)\b"),
    ("positions", r"\bpositions?\b|\bhold(?:s|ing|ings)?\b|\bopen (?:trades?|legs?|orders?)\b|\bexposure\b"
                  r"|\blegs?\b|\bquantity\b|\bwhat (?:do i|do we|does it) (?:own|have)\b|\bstill in\b"),
    ("momentum", r"\bmomentum\b|\btrend\w*|\brsi\b|\bemas?\b|\bmoving averages?\b|\bvelocity\b"
                 r"|\boverbought\b|\boversold\b|\bstrength\b"),
    ("market", r"\bmarkets?\b|\bbreadth\b|\badvanc\w+|\bdeclin\w+|\bnifty\b|\bbanknifty\b|\bvix\b"
               r"|\bsectors?\b|\bindex\b|\bnews\b|\bevents?\b|\bspot\b"),
)]
# Says nothing new by itself, so it can only continue the last subject.
_FOLLOW = re.compile(
    r"^(?:(?:and|but|so|ok|okay|what|how|about|why|when|is|was|it|that|this|then|now|today|yesterday|before|earlier"
    r"|last|week|month|more|again|tell|show|me|explain|details?|please|the|same|for|go|on|else|still|a|bit|in|simple"
    r"|words|simpler|previous|day|session|one|latest|since|do|you|mean|does|current|currently)(?: |$))+$"
)
# Points back at the last question. Only then is that question sent too, redacted the same way.
_CONTEXT = re.compile(
    r"^(?:and|but|so|then|what about|how about)\b|\b(?:that|those|these|instead|same|again|earlier)\b"
)
_JOIN = re.compile(r"\b(?:and|or|but|despite|although|though|while|whereas|because|given|versus|vs)\b")

# General ideas only. Keep in step with `general` in frontend-next/lib/server/assistant/pi.ts.
_NOTE = re.compile(r"[A-Z](?:[A-Za-z&,;:'() -]|[.](?= |$))*[.]")
_CLAIM = re.compile(
    r"\b(?:i|you|your|yours|we|our|my|me|buy|sell|should|must|recommend\w*|consider|avoid|will|predict\w*"
    r"|forecast\w*|guarantee\w*|today|yesterday|tomorrow|currently|now|click|visit|run|http\w*|www|percent"
    r"|two|three|four|five|six|seven|eight|nine|ten|hundred|thousand|lakh|crore"
    r"|(?:the|this|that) (?:strategy|position|trade|holding|account|run)s?"
    r"|it (?:bought|sold|entered|exited|held|traded|lost|made))\b",
    re.I,
)
_NAME = re.compile(r"(?<![.] )(?<!^)\b(?!(?:IV|RSI|EMA|VIX|NIFTY|P&L)\b)[A-Z]")

_WORDS = frozenset("""
affect affects also although both cause caused causes combined despite differ difference effect given instead interact
later longer matter matters meaning meant related relationship sooner though together understand versus vs whereas
a about above abnormal account act acted action active actual adjust adjusted adjustment adjustments advance advances
advancing after again against ago all allocated allocation am an and any anything are as assume at available average
averages away banknifty be because been before behind being below best better between big biggest block blocked bought
breadth but buy buying by call calls can cannot can't capital change changed changes charges check checked checks close
closed compare compared condition conditions config configuration configured could criteria current currently data day
days decay decide decided decision decisions decline declining delta did didn't different do does doesn't doing done down
drawdown drop dropped during each earlier edge either else ema emas enabled end enter entered entering entries entry error
errors even event events ever evidence exception exceptions exit exited exiting exits expiry explain exposure fail failed
failure fall falling falls far first flat for from gain gained gains gap gaps get getting give go going good greeks had
happen happened happening happens has have held help high higher hold holding holdings holds hour hours how i i'm if in
incomplete increase index is issue issues it it's its iv just keep know last late latest learned leg legs lesson lessons
less let like limit limits list live logic long look looking lose losing loss losses lot lots low lower made make making
many margin mark market markets me mean means memory minute minutes miss missed missing mode momentum money month more
morning most move moved movement moves moving much my near need new news next nifty no normal not nothing now number odd of
off oi ok okay on one only open opened or order orders other our out over overbought oversold p&l paper parameter
parameters part past per performance performed performing plan please pnl portfolio position positions practice premium
price prices problem problems profit profitable profits put puts quantity range rate reason reasons recent recently record
recorded refusal refuse refused reject rejected rejection rejections remember remind report result results return returns
rise rises rising risk roll rolled rsi rule rules run running runs same saved scenario schedule scheduled sector sectors
sell selling session sessions set setting settings setup shift short should show signal signals since size skip skipped
small so sold some something spot start started status still stock stocks stop stopped strange strategy strength stress
strike strong stuck suppose target targets tell than that that's the their them then there these they theta thing things
this those time times to today tomorrow total trade traded trades trading trend trending trends trigger triggered unavailable
under underlying unknown unusual up us value vega velocity version vix volatility wait waited waiting was wasn't watch we
weak week weeks well went were what what's when where whether which while who why will win winning with without won work
working works worst would wrong yes yesterday yet you your
""".split())
_CAPS = {"I", "IV", "PNL", "P&L", "EMA", "EMAS", "RSI", "NIFTY", "BANKNIFTY", "VIX", "OI"}
_QUOTED = re.compile(r"\"[^\"]*\"?|`[^`]*`?|(?<!\w)'[^']*'(?!\w)")
_NAMED = re.compile(r"\b(called|named|titled)\b[^,.;:?!\n]*", re.I)


def _plain(question):
    return question.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')


def redact(question: str) -> str:
    """Listed words only. "#" stands for a number and "_" for anything else."""
    text = _NAMED.sub(" _ ", _QUOTED.sub(" _ ", _plain(question)))
    words, starts = [], True
    for chunk in text.split():
        core = chunk.strip("\"'()[]{}<>,.;:?!*")
        if re.fullmatch(r"[+-]?[\u20b9$]?\d[\d,.:]*%?", core):
            found = ["#"]
        elif re.search(r"[\d_@\\]", core):
            found = ["_"]
        else:
            found = []
            for part in filter(None, re.split(r"[-/\u2013\u2014]", core)):
                # A capital inside a sentence usually starts a name, even an ordinary word.
                named = part != part.lower() and part not in _CAPS and part != "Nifty" and not (
                    starts and part[1:] == part[1:].lower()) and not part.startswith("I'")
                found.append("_" if named or part.lower() not in _WORDS else part.lower())
        for word in found:
            if word != "_" or words[-1:] != ["_"]:
                words.append(word)
        starts = chunk[-1] in ".?!"
    return " ".join(words[:MAX_WORDS])


def _normal(question):
    text = re.sub(r"\bp ?& ?l\b", "pnl", _plain(question).lower())
    text = re.sub(r"\bnifty ?50\b", "nifty", text)
    return " ".join(re.sub(r"[^\w'&-]+", " ", text).split())


def local(question: str, previous: str | None) -> str:
    """The same choice without a model. Anything unclear is unsupported, not guessed."""
    text = _normal(question)
    if not text or _BLOCKED.search(text):
        return "unsupported"
    for intent, pattern in _LOCAL:
        if pattern.search(text):
            return intent
    if _FOLLOW.match(text):
        if previous in INTENTS:
            return previous
        if text in ("why", "but why", "explain why"):
            return "decision"
    return "unsupported"


def local_all(question: str, previous: str | None) -> list[str]:
    """The main subject first, then the subject of each joined part."""
    main = local(question, previous)
    if main == "unsupported":
        return [main]
    # "Entry and exit rules" is one subject.
    text = re.sub(r"\b(entry|exit) (?:and|or) (entry|exit)\b", r"\2", _normal(question))
    parts = [local(part.strip(), None) for part in _JOIN.split(text)]
    return list(dict.fromkeys([main, *(p for p in parts if p != "unsupported")]))[:MAX_INTENTS]


def general(note) -> str:
    """A short general explanation, or nothing when it is not plainly one."""
    if not isinstance(note, str) or len(note) > MAX_NOTE or not _NOTE.fullmatch(note):
        return ""
    return "" if _CLAIM.search(note) or _NAME.search(note) else note


def _reply(data):
    if not isinstance(data, dict) or set(data) != {"intents", "explanation"}:
        return None
    found = data["intents"]
    if (not isinstance(found, list) or not 1 <= len(found) <= MAX_INTENTS
            or not all(isinstance(i, str) and i in INTENTS for i in found)):
        return None
    intents = list(dict.fromkeys(found))
    return intents, general(data["explanation"]) if intents != ["unsupported"] else ""


async def plan(
    question: str, previous: str | None, previous_question: str | None = None
) -> tuple[list[str], bool, str]:
    """Ordered intents, whether Pi chose them, and an optional general explanation.

    The explanation is general AI context. It never describes the user's strategy or records.
    "unsupported" beside other intents means one part of the question cannot be answered.
    """
    text = _normal(question)
    if _BLOCKED.search(text):
        return ["unsupported"], False, ""
    safe = redact(question)
    if re.search(r"[a-z]", safe):
        follows = previous_question and (_FOLLOW.match(text) or _CONTEXT.search(text))
        reply = _reply(await pi.request(
            "strategy",
            text=safe,
            previous=previous if previous in INTENTS else None,
            previous_text=(redact(previous_question) or None) if follows else None,
        ))
        if reply:
            return reply[0], True, reply[1]
    return local_all(question, previous), False, ""
