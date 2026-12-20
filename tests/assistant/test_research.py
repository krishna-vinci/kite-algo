import asyncio
from datetime import datetime, time
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from backend.assistant import pi, recipes, service, workflows
from backend.assistant.router import Message
from backend.market.market_hours import IST


@pytest.mark.parametrize(
    "request_text",
    [
        "INFY company report every morning",
        "Portfolio events every morning",
        "NIFTY straddle 2026-12-22 25000 after close",
        "Paper journal review every Friday after close",
        "Live journal review after close",
    ],
)
def test_editable_local_workflows(request_text):
    rule = recipes.parse(request_text)
    assert recipes.parse(rule["request"]) == rule
    with pytest.raises(ValueError):
        recipes.validate({**rule, "account_id": "other"})


def test_expiry_ends_schedule(monkeypatch):
    rule = recipes.parse("NIFTY straddle 2026-12-22 25000 after close")
    monkeypatch.setattr(
        workflows, "verified_session_window", lambda *_: (time(9, 15), time(15, 30))
    )
    now = datetime(2026, 12, 22, 15, 44, tzinfo=IST)
    assert workflows.next_run(rule, now).minute == 45
    assert workflows.next_run(rule, now.replace(minute=46)) is None
    for invalid in [
        "NIFTY straddle 2026-12-22 after close",
        "NIFTY straddle tomorrow",
        "journal review after close",
    ]:
        with pytest.raises(ValueError):
            recipes.parse(invalid)


def test_private_chat_does_not_leave_the_app(monkeypatch):
    model = AsyncMock()
    monkeypatch.setattr(pi, "request", model)
    for question in [
        "What losses did I have in my journal?",
        "Check my holdings",
        "What did I know at 10:15?",
        "Did my trades follow the plan?",
        "My P&L was 5000",
    ]:
        msg = Message(
            message_id=uuid4(), thread_id=uuid4(), text=question, scope="INFY"
        )
        answer = asyncio.run(service.answer(msg, [], None, None, "app:alice"))
        assert "local" in answer["answer"].lower()
    model.assert_not_called()


def test_public_index_leadership_is_not_private(monkeypatch):
    infer = AsyncMock(return_value=dict(skill="unsupported", scope="NIFTY"))
    monkeypatch.setattr(pi, "request", infer)
    msg = Message(
        message_id=uuid4(),
        thread_id=uuid4(),
        text="Who is holding up the index?",
        scope="NIFTY",
    )
    asyncio.run(
        service.answer(
            msg, [{"skill": "journal", "scope": "INFY"}], None, None, "app:alice"
        )
    )
    assert infer.await_args.kwargs["previous"] is None
