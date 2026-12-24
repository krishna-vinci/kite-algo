import re
from pathlib import Path

import pytest
from datetime import datetime, timezone

from pydantic import ValidationError

from backend.journaling.service import JournalService
from backend.journaling.models import JournalTimelineEvent
from backend.journaling.v2.notes import (
    NOTE_TEMPLATE_ADJUSTMENT,
    NOTE_TEMPLATE_EXIT_REVIEW,
    NOTE_TEMPLATE_EXPERIMENT,
    NOTE_TEMPLATE_LESSON,
    NOTE_TEMPLATE_PSYCHOLOGY,
    NOTE_TEMPLATE_RISK_PLAN,
    NOTE_TEMPLATE_THESIS,
    markdown_to_search_text,
)


ENV_ID = "00000000-0000-4000-8000-000000000001"
EPISODE_ID = "00000000-0000-4000-8000-000000000101"


SCHEMA_SQL = Path("backend/schema.sql").read_text()


def _assert_has(pattern: str) -> None:
    assert re.search(pattern, SCHEMA_SQL, flags=re.IGNORECASE | re.DOTALL), pattern


def test_v2_notes_required_table_names_exist() -> None:
    required_tables = [
        "journal_timeline_events",
        "journal_notes",
        "journal_note_revisions",
        "journal_attachments",
    ]
    for table_name in required_tables:
        assert f"CREATE TABLE IF NOT EXISTS public.{table_name}" in SCHEMA_SQL


def test_notes_schema_includes_markdown_canonical_fields() -> None:
    _assert_has(r"journal_notes\s*\(.*?body_markdown\s+TEXT\s+NOT\s+NULL")
    _assert_has(r"journal_notes\s*\(.*?body_text\s+TEXT\s+NOT\s+NULL\s+DEFAULT\s+''")
    _assert_has(r"journal_notes\s*\(.*?body_json\s+JSONB")
    _assert_has(r"journal_note_revisions\s*\(.*?body_markdown\s+TEXT\s+NOT\s+NULL")
    _assert_has(r"journal_note_revisions\s*\(.*?body_text\s+TEXT\s+NOT\s+NULL\s+DEFAULT\s+''")


def test_notes_timeline_revisions_and_attachments_indexes_exist() -> None:
    _assert_has(
        r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+idx_journal_notes_environment_subject\s+"
        r"ON\s+public\.journal_notes\s*\(\s*environment_id\s*,\s*subject_type\s*,\s*subject_id\s*,\s*updated_at\s+DESC\s*\)"
    )
    _assert_has(
        r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+idx_journal_notes_episode_updated\s+"
        r"ON\s+public\.journal_notes\s*\(\s*episode_id\s*,\s*updated_at\s+DESC\s*\)\s*"
        r"WHERE\s+episode_id\s+IS\s+NOT\s+NULL"
    )
    _assert_has(
        r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+idx_journal_timeline_episode_time\s+"
        r"ON\s+public\.journal_timeline_events\s*\(\s*episode_id\s*,\s*occurred_at\s+ASC\s*\)\s*"
        r"WHERE\s+episode_id\s+IS\s+NOT\s+NULL"
    )
    _assert_has(
        r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+idx_journal_timeline_environment_subject_time\s+"
        r"ON\s+public\.journal_timeline_events\s*\(\s*environment_id\s*,\s*subject_type\s*,\s*subject_id\s*,\s*occurred_at\s+ASC\s*\)"
    )
    _assert_has(
        r"CREATE\s+UNIQUE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+ux_journal_note_revisions_note_revision\s+"
        r"ON\s+public\.journal_note_revisions\s*\(\s*note_id\s*,\s*revision_no\s*\)"
    )
    _assert_has(
        r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+idx_journal_attachments_environment_subject_created\s+"
        r"ON\s+public\.journal_attachments\s*\(\s*environment_id\s*,\s*subject_type\s*,\s*subject_id\s*,\s*created_at\s+DESC\s*\)"
    )
    _assert_has(
        r"CREATE\s+INDEX\s+IF\s+NOT\s+EXISTS\s+idx_journal_attachments_note_created\s+"
        r"ON\s+public\.journal_attachments\s*\(\s*note_id\s*,\s*created_at\s+DESC\s*\)\s*"
        r"WHERE\s+note_id\s+IS\s+NOT\s+NULL"
    )


def test_journal_timeline_event_requires_nonblank_subject_and_event_fields() -> None:
    with pytest.raises(ValidationError):
        JournalTimelineEvent(
            environment_id="env-1",
            subject_type="   ",
            subject_id="subject-1",
            event_type="episode_opened",
        )

    with pytest.raises(ValidationError):
        JournalTimelineEvent(
            environment_id="env-1",
            subject_type="episode",
            subject_id="   ",
            event_type="episode_opened",
        )

    with pytest.raises(ValidationError):
        JournalTimelineEvent(
            environment_id="env-1",
            subject_type="episode",
            subject_id="subject-1",
            event_type="   ",
        )


def test_markdown_to_search_text_preserves_readable_content() -> None:
    markdown = """
# Heading
**Bold** and _italic_ with [docs link](https://example.com).
![Chart Alt](https://cdn/x.png)
- item one
1. item two
> quoted line
`inline code`
"""
    text = markdown_to_search_text(markdown)

    assert "Heading" in text
    assert "Bold" in text
    assert "docs link" in text
    assert "Chart Alt" in text
    assert "item one" in text
    assert "item two" in text
    assert "quoted line" in text
    assert "inline code" in text
    assert "https://example.com" not in text


def test_note_templates_are_non_empty_markdown() -> None:
    templates = [
        NOTE_TEMPLATE_THESIS,
        NOTE_TEMPLATE_RISK_PLAN,
        NOTE_TEMPLATE_ADJUSTMENT,
        NOTE_TEMPLATE_EXIT_REVIEW,
        NOTE_TEMPLATE_LESSON,
        NOTE_TEMPLATE_PSYCHOLOGY,
        NOTE_TEMPLATE_EXPERIMENT,
    ]
    for item in templates:
        assert isinstance(item, str)
        assert item.strip()
        assert "#" in item


class _FakeServiceNoteRepository:
    def __init__(self) -> None:
        self._envs = {ENV_ID: {"id": ENV_ID}}
        self._episodes = {EPISODE_ID: {"id": EPISODE_ID, "environment_id": ENV_ID, "execution_context_id": None}}
        self._timeline: list[JournalTimelineEvent] = []

    def get_execution_environment(self, environment_id: str):
        return self._envs.get(environment_id)

    def get_episode_detail(self, episode_id: str):
        payload = self._episodes.get(episode_id)
        if payload is None:
            return None

        class _Episode:
            def __init__(self, data: dict) -> None:
                self.id = data["id"]
                self.environment_id = data["environment_id"]
                self.execution_context_id = data.get("execution_context_id")

        return _Episode(payload)

    def append_timeline_event(self, event: JournalTimelineEvent):
        event_id = f"evt-{len(self._timeline) + 1}"
        payload = event.model_dump(mode="python")
        payload["id"] = event_id
        self._timeline.append(JournalTimelineEvent(**payload))
        return event_id

    def list_timeline_events(self, **kwargs):
        items = list(self._timeline)
        if kwargs.get("episode_id") is not None:
            items = [item for item in items if item.episode_id == kwargs["episode_id"]]
        items.sort(key=lambda item: (item.occurred_at, item.id or ""))
        offset = int(kwargs.get("offset") or 0)
        limit = int(kwargs.get("limit") or 200)
        return items[offset : offset + limit]

def test_timeline_events_are_ordered_by_occurred_at_then_event_id() -> None:
    repo = _FakeServiceNoteRepository()
    service = JournalService(repository=repo)  # type: ignore[arg-type]

    at = datetime(2026, 5, 1, 10, 0, tzinfo=timezone.utc)
    service.append_timeline_event(
        environment_id=ENV_ID,
        episode_id=EPISODE_ID,
        subject_type="episode",
        subject_id=EPISODE_ID,
        event_type="episode_opened",
        occurred_at=at,
    )
    service.append_timeline_event(
        environment_id=ENV_ID,
        episode_id=EPISODE_ID,
        subject_type="episode",
        subject_id=EPISODE_ID,
        event_type="intent_created",
        occurred_at=at,
    )
    service.append_timeline_event(
        environment_id=ENV_ID,
        episode_id=EPISODE_ID,
        subject_type="episode",
        subject_id=EPISODE_ID,
        event_type="note_created",
        occurred_at=datetime(2026, 5, 1, 10, 1, tzinfo=timezone.utc),
    )

    events = service.list_v2_timeline(episode_id=EPISODE_ID, environment_id=ENV_ID)
    assert [item["event_type"] for item in events] == ["episode_opened", "intent_created", "note_created"]
