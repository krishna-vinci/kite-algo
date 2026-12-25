import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

from backend.assistant import specialists as skills

NOW = datetime(2026, 1, 6, 12, tzinfo=timezone.utc)


def test_local_matches_deduplicate_links_and_preserve_uncertainty(monkeypatch):
    requests = []

    async def feed(origin, token, now, query, *, category=None):
        assert category == "Markets & Economy"
        requests.append(query)
        return [
            dict(
                id=i,
                title=title,
                link=f"https://example.test/{key}",
                published_at=now.isoformat(),
            )
            for i, (key, title) in enumerate(
                [
                    ("a", "Infosys reports profit up"),
                    ("a#section", "INFY announces earnings"),
                    ("b", "Infosys board meeting to consider earnings"),
                    ("c", "Infosys profit may rise"),
                    ("d", "InfosysX posts results"),
                ]
            )
        ]

    async def agenda(deps, **params):
        requests.append(params)
        return SimpleNamespace(
            to_envelope=lambda: dict(
                source="sample",
                as_of=NOW.isoformat(),
                stale=True,
                data=[
                    dict(country="IN", name="CPI", time="2026-01-07", time_exact=False)
                ],
            )
        )

    monkeypatch.setattr(skills.newsy, "_config", lambda: ("origin", "test"))
    monkeypatch.setattr(skills.newsy, "_get", feed)
    monkeypatch.setattr(skills.calendar, "get_calendar", agenda)
    result = asyncio.run(
        skills.analyze(None, "app:me", dict(kind="company", symbol="INFY"), NOW)
    )
    assert (
        "" in requests
        and {"start": "2026-01-06", "end": "2026-01-08", "countries": "IN"} in requests
    )
    assert result["headlines"] == 3
    rows = result["card"]["rows"]
    assert [r["label"] for r in rows[:3]] == [
        "INFY · Reported results",
        "INFY · Scheduled headline",
        "INFY · Unconfirmed",
    ]
    assert "CPI" in rows[3]["label"] and "Time unavailable" in rows[3]["value"]
    assert any("stale" in w for w in result["card"]["warnings"])


def test_unavailable_sources_leave_local_evidence_intact(monkeypatch):
    async def fail(*args, **kwargs):
        raise RuntimeError("private details")

    monkeypatch.setattr(skills.calendar, "get_calendar", fail)
    monkeypatch.setattr(skills.newsy, "member_headlines", fail)
    monkeypatch.setattr(
        skills,
        "_exposure",
        lambda *a: (["INFY"], [dict(label="Holding", value="INFY")], []),
    )
    result = asyncio.run(skills.analyze(None, "app:me", dict(kind="exposure"), NOW))
    assert result["card"]["rows"] == [dict(label="Holding", value="INFY")]
    assert result["card"]["warnings"] == [
        "Newsy unavailable.",
        "India economic calendar unavailable.",
    ]
    assert "unavailable" in result["summary"]
    assert "private details" not in str(result)
