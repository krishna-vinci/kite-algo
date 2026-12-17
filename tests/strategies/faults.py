"""Offline fault injection. The simulated venue survives replacement of the app."""

from collections import deque
from copy import deepcopy
from datetime import datetime, timedelta, timezone

from backend.broker_api.orders.writer import KiteWriteNotSent


class ProcessStopped(BaseException):
    """Bypass ordinary error handling, as a process loss would."""


class Faults:
    def __init__(self, *script: str):
        self.script = deque(script)
        self.now = datetime(2026, 12, 17, 5, tzinfo=timezone.utc)
        self.ticks = {}
        self.attempts = []
        self.accepted = {}
        self.fills = []

    def advance(self, seconds):
        if seconds < 0:
            raise ValueError("time cannot move backwards")
        self.now += timedelta(seconds=seconds)

    def publish(self, token, price):
        self.ticks[token] = {"last_price": price, "timestamp": self.now}

    def checkpoint(self, point):
        if self.script and self.script[0] == point:
            self.script.popleft()
            if point == "before_send":
                raise KiteWriteNotSent("KITE_WRITER_NOT_OWNED")
            if point == "reply_lost":
                raise TimeoutError(point)
            raise ProcessStopped(point)

    def place(self, leg, key):
        # Never deduplicate here. A second send must be observable even with the same key.
        attempt = {"at": self.now, "key": key, "leg": deepcopy(leg)}
        self.attempts.append(attempt)
        self.checkpoint("before_send")
        order_id = f"close-{len(self.accepted) + 1}"
        self.accepted[order_id] = attempt
        self.checkpoint("reply_lost")
        return order_id

    def fill(self, order_id, quantity):
        leg = self.accepted[order_id]["leg"]
        filled = sum(row["quantity"] for row in self.fills if row["order_id"] == order_id)
        if not 0 < quantity <= leg["quantity"] - filled:
            raise ValueError("invalid fill quantity")
        self.fills.append({**leg, "order_id": order_id, "quantity": quantity,
                           "trade_id": f"trade-{len(self.fills) + 1}", "at": self.now})
