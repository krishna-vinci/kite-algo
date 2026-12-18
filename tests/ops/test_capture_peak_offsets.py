from datetime import datetime, timedelta, timezone
import hashlib
import json
from unittest.mock import AsyncMock

import httpx
import pytest

from scripts.ops import capture_peak_offsets as capture


START = datetime(2026, 12, 18, 9, tzinfo=timezone.utc)
INSTRUMENTS = {101, 102}
MIDDLE = range(4_000, 1_200_000, 4_000)


def tick(token, shard, seq, milliseconds):
    return {
        "instrument_token": token,
        "shard_id": shard,
        "feed_epoch": "42",
        "sequence": seq,
        "received_at": (START + timedelta(milliseconds=milliseconds)).isoformat(),
        "is_stale": False,
    }


def observations():
    return [
        {"ticks": [tick(101, 1, 10, -200), tick(102, 2, 4, -150)]},
        {"ticks": [tick(101, 1, 12, 100), tick(102, 2, 5, 100)]},
        *({"ticks": [tick(101, 1, seq, ms)]} for seq, ms in enumerate(MIDDLE, 13)),
        {"ticks": [tick(101, 1, 320, 1_199_990), tick(102, 2, 9, 1_199_980)]},
        {"ticks": [tick(101, 1, 321, 1_200_000), tick(102, 2, 11, 1_200_001)]},
    ]


async def replay(frames):
    now = START - timedelta(milliseconds=100)

    async def stream():
        nonlocal now
        for frame in frames:
            for item in frame.get("ticks", []):
                try:
                    now = max(now, capture.timestamp(item.get("received_at")))
                except capture.CaptureError:
                    pass
            yield frame

    return await capture.collect_offsets(stream(), START, INSTRUMENTS, clock=lambda: now)


@pytest.mark.asyncio
async def test_export_preserves_repeated_milliseconds_and_records_digest(tmp_path):
    offsets = await replay(observations())
    assert offsets == [100, 100, *MIDDLE, 1_199_980, 1_199_990]
    path = tmp_path / "offsets.json"
    metadata = capture.write_capture(path, offsets, START, len(INSTRUMENTS))
    exported = path.read_bytes()
    assert json.loads(exported) == offsets
    assert metadata == {
        "source": "ordered_worker_market_stream",
        "window_start": START.isoformat(),
        "window_end": (START + timedelta(minutes=20)).isoformat(),
        "instrument_count": 2,
        "sample_count": 4 + len(MIDDLE),
        "sha256": hashlib.sha256(exported).hexdigest(),
        "review_status": "unreviewed",
    }
    with pytest.raises(FileExistsError):
        capture.write_capture(path, offsets, START, len(INSTRUMENTS))
    assert path.read_bytes() == exported


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("frame", "message"),
    [
        ({"reason": "attempt_closed"}, "stopped"),
        ({"detail": "FEED_GAP"}, "gap"),
        ({"reconstruction": {}}, "reconstruction"),
        ({"ticks": [{**tick(101, 1, 12, 10), "is_stale": True}]}, "stale"),
        ({"ticks": [{**tick(101, 1, 12, 10), "replayed": True}]}, "replayed"),
        ({"ticks": [{**tick(101, 1, 12, 10), "feed_epoch": "43"}]}, "epoch"),
        ({"ticks": [tick(101, 1, 10, 10)]}, "sequence"),
        ({"ticks": [tick(101, 1, 12, -201)]}, "arrival clock"),
        ({"ticks": [{**tick(101, 1, 12, 10), "received_at": "2026-12-18T09:00:00"}]}, "timezone"),
        ({"ticks": [tick(103, 1, 12, 10)]}, "outside the capture subscription"),
    ],
)
async def test_stops_on_invalid_or_incomplete_stream_frame(frame, message):
    frames = observations()
    frames[1] = frame
    with pytest.raises(capture.CaptureError, match=message):
        await replay(frames)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda frames: frames.pop(), "disconnected"),
        (lambda frames: frames[0]["ticks"].pop(), "before, during and after"),
        (lambda frames: frames[-2].update(ticks=[tick(101, 1, 320, 1_197_900)]), "both ends"),
        (lambda frames: frames.pop(5), "gap beyond"),
    ],
)
async def test_refuses_to_export_when_instrument_or_window_coverage_is_missing(change, message):
    frames = observations()
    change(frames)
    with pytest.raises(capture.CaptureError, match=message):
        await replay(frames)


@pytest.mark.asyncio
async def test_rejects_future_arrival_time_from_the_feed():
    async def stream():
        yield {"ticks": [tick(101, 1, 11, 1)]}

    with pytest.raises(capture.CaptureError, match="ahead"):
        await capture.collect_offsets(stream(), START, INSTRUMENTS, clock=lambda: START)


@pytest.mark.asyncio
async def test_capture_consumes_only_the_ordered_worker_market_stream(monkeypatch):
    now = START - timedelta(seconds=1)
    requests = []

    class MarketFrames(httpx.AsyncByteStream):
        async def __aiter__(self):
            nonlocal now
            for frame in observations():
                now = max(capture.timestamp(item["received_at"]) for item in frame["ticks"])
                yield f"event: ticks\ndata: {json.dumps(frame)}\n\n".encode()

    def worker(request):
        requests.append(request)
        return httpx.Response(200, stream=MarketFrames())

    real_client = httpx.AsyncClient
    original_collector = capture.collect_offsets

    def fixture_client(**kwargs):
        return real_client(transport=httpx.MockTransport(worker), **kwargs)

    async def fixture_collector(*args):
        return await original_collector(*args, clock=lambda: now)

    monkeypatch.setattr(httpx, "AsyncClient", fixture_client)
    monkeypatch.setattr(capture, "collect_offsets", fixture_collector)
    monkeypatch.setattr(capture, "utcnow", lambda: now)
    assert await capture.capture("https://test.invalid", "fixture", START, INSTRUMENTS) == [
        100, 100, *MIDDLE, 1_199_980, 1_199_990,
    ]
    request, = requests
    assert request.method == "GET"
    assert request.url.path == "/api/algo-workers/worker/market/ticks/stream"
    assert request.url.params["ordered"] == "true"
    assert request.url.params["tokens"] == "101,102"
    assert request.headers["authorization"] == "Bearer fixture"


def test_cli_consumes_token_from_hidden_prompt_and_sanitizes_stream_error(monkeypatch, tmp_path, capsys):
    path = tmp_path / "offsets.json"
    monkeypatch.setattr(capture, "utcnow", lambda: START - timedelta(seconds=10))
    monkeypatch.setattr(capture.getpass, "getpass", lambda _: "test-secret")
    fetch = AsyncMock(side_effect=RuntimeError("test-secret in remote response"))
    monkeypatch.setattr(capture, "capture", fetch)
    assert capture.main([
        "--base-url", "https://test.invalid", "--start", START.isoformat(),
        "--instrument-token", "101", "--instrument-token", "102", "--output", str(path),
    ]) == 1
    fetch.assert_awaited_once_with("https://test.invalid", "test-secret", START, INSTRUMENTS)
    assert capsys.readouterr() == ("", "Capture stopped. Check the terminal, worker feed and output path.\n")
    assert not path.exists()
