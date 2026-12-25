"""Only the private Pi endpoint sees the question. No browser headers or account data."""

from contextlib import contextmanager
from contextvars import ContextVar
import os
import re
import secrets
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
    model_validator,
)

MODEL_ID = r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,99}$"
# The model chosen for this turn. None leaves the choice to Pi's default.
MODEL: ContextVar[str | None] = ContextVar("assistant_model", default=None)


@contextmanager
def using(model):
    """Send every chat request in this turn to one model, including its parallel tasks."""
    token = MODEL.set(model)
    try:
        yield
    finally:
        MODEL.reset(token)


def brand():
    """Name shown beside model text. The default chat model is DeepSeek."""
    return "DeepSeek" if "deepseek" in (MODEL.get() or "deepseek").lower() else "AI"


def engine():
    return "deepseek" if brand() == "DeepSeek" else "model"


def models(caps):
    """Chat model IDs that Pi reports as configured."""
    found = caps.get("models")
    if not isinstance(found, list):
        return []
    return list(dict.fromkeys(m for m in found if isinstance(m, str) and re.fullmatch(MODEL_ID, m)))


# Applied only when the question does not state a value.
ANALYSIS_DEFAULTS = dict(
    windows=[60], direction="all", emas=[8, 16, 50], rsi=14, lookback=30
)


def distinct(values):
    if len(set(values)) != len(values):
        raise ValueError("Repeated value")
    return sorted(values)


class Analysis(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    analysis: Literal["movement", "technicals"]
    sector: str | None = Field(None, pattern=r"^\w[\w &/.,-]{0,59}$")
    windows: Annotated[
        list[Annotated[int, Field(ge=1, le=300)]],
        Field(min_length=1, max_length=5),
        AfterValidator(distinct),
    ] = ANALYSIS_DEFAULTS["windows"]
    direction: Literal["all", "gainers", "losers"] = ANALYSIS_DEFAULTS["direction"]
    emas: Annotated[
        list[Annotated[int, Field(ge=2, le=200)]],
        Field(min_length=1, max_length=5),
        AfterValidator(distinct),
    ] = ANALYSIS_DEFAULTS["emas"]
    rsi: int = Field(ANALYSIS_DEFAULTS["rsi"], ge=2, le=100)
    lookback: int = Field(ANALYSIS_DEFAULTS["lookback"], ge=1, le=50)


class Intent(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    skill: Literal[
        "breadth", "news", "events", "nifty", "workflow", "analysis", "explain", "unsupported"
    ]
    scope: str = Field(pattern=r"^[A-Z0-9][A-Z0-9&.-]{0,29}$")
    detail: Literal["overview", "advances", "declines", "results", "changes"] = (
        "overview"
    )
    follow: bool = False
    angle: Literal["summary", "explain", "standout", "drivers", "offsets", "breadth", "contrast"] | None = None
    workflow: str | None = Field(None, min_length=1, max_length=300)
    below: int | None = Field(None, ge=1, le=50)
    analysis: dict[str, Any] | None = None

    @field_validator("analysis")
    @classmethod
    def complete_analysis(cls, value):
        return None if value is None else Analysis.model_validate(value).model_dump()

    @model_validator(mode="after")
    def exact_analysis(self):
        if (self.skill == "explain") != (self.angle is not None):
            raise ValueError("Explanation angle and skill must match")
        if self.angle and (self.follow or self.detail != "overview" or self.workflow or self.below):
            raise ValueError("Explanations cannot include actions")
        if (self.skill == "analysis") != (self.analysis is not None):
            raise ValueError("Analysis fields and skill must match")
        if self.analysis and (
            self.scope != "NIFTY"
            or self.follow
            or self.detail != "overview"
            or self.workflow is not None
            or self.below is not None
        ):
            raise ValueError("Analysis is an on-demand NIFTY check")
        return self


# Conditions, schedules and metrics that the analysis fields cannot represent.
UNSUPPORTED = re.compile(
    r"[<>%]|\d\.\d|\b(?:above|below|under|cross\w*|greater|at least|at most"
    r"|(?:more|less|fewer|higher|lower) than|oversold|overbought|yesterday"
    r"|alert\w*|notif\w*|remind\w*|monitor\w*|schedul\w*|hourly|weekly|monthly"
    r"|(?:every|each)\b(?! (?:stock|sector|member|compan))|(?:tell me|let me know) (?:when|if)"
    r"|bank ?nifty|buy|sell|recommend\w*|predict\w*|forecast\w*"
    r"|macd|vwap|sma|adx|bollinger|volumes?|oi|open interest)(?!\w)"
)
TECHNICAL = re.compile(
    r"(?<![a-z])(?:emas?|exponential|rsi|technicals?|indicators?)(?![a-z])"
)
EMA = re.compile(r"(?<![a-z])(?:emas?|exponential)(?![a-z])")
UP = re.compile(
    r"\b(?:gain\w*|up(?! (?:to|with)\b)|ris(?:e|es|ing|en)|rose|advanc\w*"
    r"|rall(?:y|ies|ied|ying)|climb\w*|jump\w*|green)\b"
)
DOWN = re.compile(
    r"\b(?:los(?:e|er|ers|es|ing|s|ses)|lost|down|fall\w*|fell|declin\w*|drop\w*|red)\b"
)
DURATION = re.compile(
    r"(\d+(?:-? ?(?:, ?and|,|/|&|and|or) ?\d+)*)[ -]?(m|mins?|minutes?|h|hrs?|hours?)\b"
)
NUMBERS = dict(two=2, three=3, five=5, ten=10, fifteen=15, twenty=20, thirty=30)


def stated(text):
    """Read the values a question states. None if it asks for anything else."""
    s = " ".join(text.lower().split())
    if UNSUPPORTED.search(s):
        return None
    s = re.sub(r"\bnifty ?50\b", "nifty", s)
    s = re.sub(rf"\b(?:{'|'.join(NUMBERS)})\b", lambda m: str(NUMBERS[m[0]]), s)
    s = re.sub(r"\bhalf(?:[ -]an)?[ -]hour\b", "30 minutes", s)
    s = re.sub(r"\b(?:an|one|last|past) hour\b", "60 minutes", s)
    windows = set()

    def duration(match):
        scale = 60 if match[2].startswith("h") else 1
        windows.update(int(n) * scale for n in re.findall(r"\d+", match[1]))
        return " "

    def take(*patterns):
        nonlocal s
        for pattern in patterns:
            if match := re.search(pattern, s):
                s = s[: match.start()] + " " + s[match.end() :]
                return int(match[1])
        return None

    s = DURATION.sub(duration, s)
    if not TECHNICAL.search(s):
        # Movement covers minutes only. Any other number or period is a lost condition.
        if re.search(r"\d", s) or (
            not windows
            and re.search(r"\b(?:today|days?|sessions?|week|month|year|since)\b", s)
        ):
            return None
        up, down = bool(UP.search(s)), bool(DOWN.search(s))
        return dict(
            ANALYSIS_DEFAULTS,
            analysis="movement",
            windows=sorted(windows) or ANALYSIS_DEFAULTS["windows"],
            direction="all" if up == down else "gainers" if up else "losers",
        )
    # Technicals are daily and unfiltered. "Rising EMA20" has no field to hold it.
    if windows or UP.search(s) or DOWN.search(s):
        return None
    lookback = take(
        r"\blook[ -]?back(?: period)?(?: of)?[ =:]*(\d+)",
        r"(\d+)[ -]?(?:trading )?(?:day|session|bar)s?[ -]look[ -]?back\b",
        r"(\d+)[ -]?(?:trading )?(?:sessions?|bars?)\b",
        r"\b(?:last|past) (\d+) (?:trading )?days?\b(?! (?:ema|rsi))",
    )
    rsi = take(
        r"(?<![a-z])rsi(?: period| length)?(?: of)?[ =:(-]*(\d+)",
        r"(\d+)[ -]?(?:period|day)?[ -]?rsi(?![a-z])",
    )
    emas = sorted({int(n) for n in re.findall(r"\d+", s)})
    if emas and not EMA.search(s):
        return None
    return dict(
        ANALYSIS_DEFAULTS,
        analysis="technicals",
        emas=emas or ANALYSIS_DEFAULTS["emas"],
        rsi=ANALYSIS_DEFAULTS["rsi"] if rsi is None else rsi,
        lookback=ANALYSIS_DEFAULTS["lookback"] if lookback is None else lookback,
    )


def grounded(text, analysis):
    """Accept provider fields only when they match the original question."""
    from backend.assistant import analysis_parser

    normalized = analysis_parser._normalize(text)
    if any(re.search(pattern, normalized) for pattern, _ in analysis_parser.UNSUPPORTED):
        return False
    fields = dict(analysis)
    sector = fields.pop("sector")
    mentioned = [name for name, pattern in analysis_parser.SECTORS.items()
                 if re.search(rf"\b(?:{pattern})\b", normalized)]
    if len(mentioned)>1 or (mentioned and not sector):
        return False
    if not sector and not re.search(r"\b(nifty|niftyfifty|stocks|sectors?|breadth|members|shares)\b",normalized):
        return False
    if sector and not re.search(
        rf"(?<!\w){re.escape(' '.join(sector.lower().split()))}(?!\w)",
        " ".join(text.lower().split()),
    ):
        return False
    return fields == stated(text)


async def request(kind, **values):
    secret = os.getenv("KITE_ASSISTANT_SECRET", "")
    origin = os.getenv("KITE_ASSISTANT_PI_URL", "http://frontend-next:3000").rstrip("/")
    parsed = urlsplit(origin)
    local = parsed.hostname in {"localhost", "127.0.0.1"}
    if (
        len(secret) < 32
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path
        or not (
            parsed.scheme == "https"
            or (local and parsed.scheme == "http")
            or origin == "http://frontend-next:3000"
        )
    ):
        return {}
    # Headline labels come from Jev, whichever chat model is chosen.
    if (chosen := MODEL.get()) and kind not in ("status", "classify"):
        values.setdefault("model", chosen)
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(2 if kind == "status" else 17, connect=1), trust_env=False
        ) as client:
            response = await client.post(
                origin + "/internal/assistant/infer",
                json=dict(kind=kind, **values),
                headers={"Authorization": "Bearer " + secret},
            )
            data = response.json() if response.status_code == 200 else {}
            return data if isinstance(data, dict) else {}
    except (httpx.HTTPError, ValueError):
        return {}


def _direct_check(message):
    """Only exact equivalents of the local buttons. Never drop a time window or filter."""
    question = " ".join(message.text.lower().split()).strip(" .?!")
    question = re.sub(r"^(?:please )?(?:show|check|get)(?: me)? (?:the )?", "", question)
    if question in {"news", "latest news", "stock news"}:
        return Intent(skill="news", scope=message.scope)
    if question in {"events", "india events", "india economic events", "economic calendar"}:
        return Intent(skill="events", scope="IN")
    if question in {"nifty brief", "nifty 50 brief"}:
        return Intent(skill="nifty", scope="NIFTY")
    match = re.fullmatch(r"(?:(nifty(?: 50)?|bank ?nifty|nifty bank) )?(?:market )?breadth", question)
    if match:
        index = match[1]
        scope = ("BANKNIFTY" if "bank" in index else "NIFTY") if index else message.scope
        return Intent(skill="breadth", scope=scope)
    return None


async def parse(message, previous):
    if message.skill:
        return Intent(skill=message.skill, scope=message.scope)
    prior = (
        {"skill": previous["skill"], "scope": previous["scope"]}
        if previous
        and previous["skill"]
        in ("breadth", "news", "events", "nifty", "company", "derivatives")
        else None
    )
    data = await request(
        "interpret",
        session=secrets.token_hex(16),
        text=message.text,
        scope=message.scope,
        previous=prior,
    )
    if not data:
        return _direct_check(message)
    try:
        intent = Intent.model_validate(data)
    except ValueError:
        return None
    if intent.angle and (
        intent.scope != message.scope or UNSUPPORTED.search(message.text.lower())
        or re.search(r"\d|\b(?:today|now|hours?|minutes?|days?|weeks?|months?|last|latest|refresh)\b", message.text, re.I)
    ):
        return None
    if intent.analysis and not grounded(message.text, intent.analysis):
        return None
    return intent


async def labels(items):
    if not items:
        return []
    result = await request("classify", titles=[r["title"] for r in items])
    values = result.get("labels")
    if not isinstance(values, list) or len(values) != len(items):
        return [None] * len(items)
    return [v if v in ("results", "meeting", "other") else None for v in values]
