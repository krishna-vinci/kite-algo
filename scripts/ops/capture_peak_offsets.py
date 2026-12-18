"""Record redacted arrival offsets from an authorized ordered market feed."""
import argparse
import asyncio
from contextlib import aclosing
from datetime import datetime, timedelta, timezone
import getpass
import hashlib
from itertools import pairwise
import json
from pathlib import Path
import sys
from urllib.parse import urlsplit
import warnings

from kite_algo_worker.async_client import AsyncKiteAlgoWorkerClient
from kite_algo_worker.client import AlgoWorkerConfig


WINDOW = timedelta(minutes=20)
FRESHNESS = timedelta(seconds=5)
MAX_SAMPLES = 2_000_000


class CaptureError(ValueError):
    pass


def timestamp(value):
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            return stamp.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError):
        pass
    raise CaptureError("Expected an ISO timestamp with a timezone.")


def utcnow():
    return datetime.now(timezone.utc)


async def collect_offsets(frames, start, instruments, *, clock=utcnow):
    end = start + WINDOW
    before, inside, after = set(), set(), set()
    shard_ticks = {}
    offsets = []
    previous_now = None
    async for frame in frames:
        now = clock()
        if previous_now is not None and now < previous_now:
            raise CaptureError("Capture clock moved backwards.")
        previous_now = now
        if (not isinstance(frame, dict) or set(frame) != {"ticks"}
                or not isinstance(frame["ticks"], list) or not frame["ticks"]):
            raise CaptureError("Ordered feed stopped or reported a gap or reconstruction.")
        for tick in frame["ticks"]:
            if not isinstance(tick, dict) or tick.get("is_stale") is not False or tick.get("replayed"):
                raise CaptureError("Received an invalid, stale or replayed tick.")
            token = tick.get("instrument_token")
            if type(token) is not int or token not in instruments:
                raise CaptureError("Received a tick outside the capture subscription.")
            stamp = timestamp(tick.get("received_at"))
            if not timedelta(0) <= now - stamp <= FRESHNESS:
                raise CaptureError("Tick arrival time is stale or ahead of the capture clock.")
            shard, epoch, seq = (tick.get(key) for key in ("shard_id", "feed_epoch", "sequence"))
            if (type(shard) is not int or shard <= 0 or not isinstance(epoch, str)
                    or not epoch.isascii() or not epoch.isdecimal() or epoch.startswith("0")
                    or len(epoch) > 20 or type(seq) is not int or seq <= 0):
                raise CaptureError("Missing ordered feed position.")
            if shard in shard_ticks:
                prior_epoch, prior_seq, prior_stamp = shard_ticks[shard]
                # The server checks continuity before filtering by instrument.
                if epoch != prior_epoch or seq <= prior_seq or stamp < prior_stamp:
                    raise CaptureError("Ordered feed epoch, sequence or arrival clock changed.")
            shard_ticks[shard] = (epoch, seq, stamp)

            if stamp < start:
                before.add(token)
            elif stamp < end:
                inside.add(token)
                offsets.append((stamp - start) // timedelta(milliseconds=1))
                if len(offsets) > MAX_SAMPLES:
                    raise CaptureError("Capture exceeds the replay sample limit.")
            else:
                after.add(token)
        if after == instruments:
            if before != instruments or inside != instruments:
                raise CaptureError("Every requested instrument must be observed before, during and after the window.")
            offsets.sort()
            if offsets[0] >= 2000 or offsets[-1] < 1_198_000:
                raise CaptureError("Recorded arrivals do not cover both ends of the 20-minute window.")
            max_gap_ms = FRESHNESS // timedelta(milliseconds=1)
            if any(right - left > max_gap_ms for left, right in pairwise(offsets)):
                raise CaptureError("Recorded arrivals have a gap beyond the stream freshness limit.")
            return offsets
    raise CaptureError("Ordered feed disconnected before capture completed.")


async def capture(base_url, token, start, instruments):
    lead = (start - utcnow()).total_seconds()
    if lead <= 0:
        raise CaptureError("Start the capture before the requested window begins.")
    async with asyncio.timeout(lead + WINDOW.total_seconds() + FRESHNESS.total_seconds()):
        config = AlgoWorkerConfig(base_url=base_url, token=token)
        async with AsyncKiteAlgoWorkerClient(config) as client:
            async with aclosing(client.stream_ticks(sorted(instruments), ordered=True)) as frames:
                return await collect_offsets(frames, start, instruments)


def write_capture(path, offsets, start, instrument_count):
    payload = (json.dumps(offsets, separators=(",", ":")) + "\n").encode("ascii")
    with path.open("xb") as target:
        target.write(payload)
    return {
        "source": "ordered_worker_market_stream",
        "window_start": start.isoformat(),
        "window_end": (start + WINDOW).isoformat(),
        "instrument_count": instrument_count,
        "sample_count": len(offsets),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "review_status": "unreviewed",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="HTTPS worker API origin or loopback HTTP origin")
    parser.add_argument("--start", required=True, help="future ISO timestamp with a timezone")
    parser.add_argument("--instrument-token", required=True, action="append", type=int,
                        help="repeat for every reviewed instrument")
    parser.add_argument("--output", required=True, type=Path, help="new output path for the redacted JSON array")
    args = parser.parse_args(argv)
    instruments = set(args.instrument_token)
    try:
        origin = urlsplit(args.base_url)
        if (not origin.hostname or origin.username is not None or origin.query or origin.fragment
                or origin.path not in ("", "/")
                or (origin.scheme != "https" and not (
                    origin.scheme == "http" and origin.hostname in {"localhost", "127.0.0.1", "::1"}
                ))):
            raise CaptureError("Use an HTTPS origin or loopback HTTP origin with no credentials.")
        if min(instruments) <= 0 or len(instruments) != len(args.instrument_token):
            raise CaptureError("Provide distinct positive instrument tokens.")
        start = timestamp(args.start)
        if start <= utcnow():
            raise CaptureError("Choose a future window start.")
        if args.output.exists() or args.output.is_symlink():
            raise CaptureError("Output already exists.")
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass("Market-only worker token: ").strip()
        if not token:
            raise CaptureError("Provide a market-only worker token.")
        offsets = asyncio.run(capture(args.base_url, token, start, instruments))
        print(json.dumps(write_capture(args.output, offsets, start, len(instruments)), sort_keys=True))
    except CaptureError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except TimeoutError:
        print("Capture timed out before the complete window was observed.", file=sys.stderr)
        return 1
    except (Exception, KeyboardInterrupt):
        # SDK errors may contain raw remote responses. Keep command output redacted.
        print("Capture stopped. Check the terminal, worker feed and output path.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
