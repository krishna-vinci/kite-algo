"""Shared fake PostgreSQL connection and a started writer for broker tests."""

import asyncio
from contextlib import asynccontextmanager
import json

import pytest
import pytest_asyncio


class Database:
    def __init__(self):
        self.owner = None
        self.budget = None
        self.probe = None
        self.reservations = []

    async def connect(self):
        return Connection(self)


class Connection:
    def __init__(self, db):
        self.db = db
        self.closed = False
        self.reachable = True

    def is_closed(self):
        return self.closed

    async def close(self, timeout=None):
        self.closed = True
        if self.db.owner is self:
            self.db.owner = None

    async def fetchval(self, sql):
        if not self.reachable:
            raise OSError("connection lost")
        if "pg_try_advisory_lock" in sql:
            if self.db.owner is not None:
                return False
            self.db.owner = self
            return True
        if self.db.probe:
            await self.db.probe()
        return 1

    async def fetch(self, sql):
        return [] if self.db.budget is None else [self.db.budget]

    async def execute(self, sql, day, count, minute_window):
        assert self.db.owner is self
        window = json.loads(minute_window)
        if window and (self.db.budget is None or count != self.db.budget[1]):
            self.db.reservations.append(window[-1])
        self.db.budget = (day, count, window)


async def until(predicate):
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.001)


@pytest.fixture
def fake_kite_writer(monkeypatch):
    from backend.broker_api.orders import service
    from backend.broker_api.orders.writer import KiteWriter

    @asynccontextmanager
    async def running():
        db = Database()
        writer = KiteWriter()
        with monkeypatch.context() as patch:
            patch.setattr(service, "kite_writer", writer)
            writer.start(db.connect)
            try:
                await until(writer.owns_writer_lock)
                yield writer
            finally:
                await writer.stop()

    return running


@pytest_asyncio.fixture
async def started_kite_writer(fake_kite_writer):
    async with fake_kite_writer() as writer:
        yield writer
