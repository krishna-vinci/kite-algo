"""Where the API runs scans: one at a time, on a thread that belongs to scans.

A scan can read the broker and the exchange for minutes. On the app's shared
threads a few of them would leave none for orders, positions and other pages, and
two at once would use up the broker's candle allowance. A request never waits
longer than ``ANSWER_SECONDS``; the page then asks again for the same job.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from typing import Any, Callable, Optional

__all__ = ["ANSWER_SECONDS", "ScanBusy", "ScanLane", "scan_lane"]

#: Below the web server's 30 seconds for any one request.
ANSWER_SECONDS = 20.0
MAX_WAITING = 3
#: Finished answers nobody has collected yet.
MAX_UNCOLLECTED = 4


class ScanBusy(RuntimeError):
    """One scan is running and the queue behind it is full."""


class ScanLane:
    """Used only from its own event loop, so it needs no lock."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="scan")
        self._held = 0
        self._jobs: "OrderedDict[tuple[str, str], asyncio.Future]" = OrderedDict()

    def _start(self, work: Callable[..., Any], *args: Any, **kwargs: Any) -> asyncio.Future:
        if self._held > MAX_WAITING:
            raise ScanBusy
        self._held += 1
        future = self.loop.run_in_executor(self._pool, partial(work, *args, **kwargs))
        future.add_done_callback(self._ended)
        return future

    def _ended(self, future: asyncio.Future) -> None:
        self._held -= 1
        if not future.cancelled():
            future.exception()  # read here, as nobody may come back for it

    async def run(self, work: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Wait for the whole answer, for callers that set their own time limit."""
        return await asyncio.shield(self._start(work, *args, **kwargs))

    def submit(self, owner: str, key: str, work: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        """Queue ``work`` once: the same key joins the job already there."""
        if (owner, key) in self._jobs:
            return
        self._jobs[owner, key] = self._start(work, *args, **kwargs)
        done = [job for job, future in self._jobs.items() if future.done()]
        for job in done[: max(0, len(done) - MAX_UNCOLLECTED)]:
            del self._jobs[job]

    async def answer(self, owner: str, key: str, seconds: Optional[float] = None) -> tuple[bool, Any]:
        """``(finished, result)``. A finished answer is handed over once; KeyError when unknown."""
        future = self._jobs[owner, key]
        await asyncio.wait({future}, timeout=ANSWER_SECONDS if seconds is None else seconds)
        if not future.done():
            return False, None
        self._jobs.pop((owner, key), None)
        return True, future.result()


def scan_lane(app: Any) -> ScanLane:
    """The app's one lane. Call it from a request handler, on the event loop."""
    lane, loop = getattr(app.state, "scan_lane", None), asyncio.get_running_loop()
    if lane is None or lane.loop is not loop:
        lane = app.state.scan_lane = ScanLane(loop)
    return lane
