import asyncio
import logging
import math
import os
import time
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import quote

import httpx
from redis.exceptions import ConnectionError as RedisConnectionError

from backend.broker_api.orders.order_runtime import order_event_runtime
from backend.broker_api.core.market_runtime_auth import market_runtime_auth
from backend.broker_api.core.redis_events import get_redis, publish_event
from backend.broker_api.core.timestamps import parse_kite_timestamp
from backend.app.monitor import heartbeat
from backend.shared import fastjson


logger = logging.getLogger(__name__)

RUNTIME_TICKS_CHANNEL = "market:ticks"
RUNTIME_STATUS_EVENTS_CHANNEL = "market:status:events"
RUNTIME_ORDER_UPDATES_CHANNEL = "market:order_updates"


def market_runtime_enabled() -> bool:
    value = os.getenv("MARKET_RUNTIME_ENABLED", "false").strip().lower()
    return value in {"1", "true", "yes", "on"}


def market_runtime_http_url() -> str:
    return os.getenv("MARKET_RUNTIME_HTTP_URL", "http://localhost:8780").rstrip("/")


def _normalize_mode(value: str | None, default: str = "quote") -> str:
    mode = str(value or default).strip().lower()
    if mode in {"ltp", "quote", "full"}:
        return mode
    return default


def _parse_iso_datetime(value: Any) -> Any:
    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                return parsed.replace(tzinfo=timezone.utc)
            return parsed.astimezone(timezone.utc)
        except ValueError:
            return value
    return value


def _format_ws_timestamp(value: Any) -> Optional[str]:
    if isinstance(value, str) and value.strip():
        if value.startswith("0001-01-01T00:00:00"):
            return None  # Go's zero time for a missing exchange timestamp.
        return value.strip()
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc).isoformat()
    if isinstance(value, datetime):
        return parse_kite_timestamp(value).astimezone(timezone.utc).isoformat()
    return None


class MarketRuntimeClient:
    def __init__(self, base_url: str, timeout_seconds: float = 5.0):
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            auth=market_runtime_auth(self.base_url),
            follow_redirects=False,
            timeout=httpx.Timeout(self.timeout_seconds),
        )

    async def get_status(self) -> Dict[str, Any]:
        return await self._request_json("GET", "/internal/market-runtime/status")

    async def set_owner_subscriptions(self, owner_id: str, subscriptions: Dict[int, str]) -> Dict[str, Any]:
        payload = {"tokens": {str(int(token)): _normalize_mode(mode) for token, mode in subscriptions.items()}}
        return await self._request_json(
            "PUT",
            f"/internal/market-runtime/subscriptions/{quote(owner_id, safe='')}",
            json=payload,
        )


    async def delete_owner(self, owner_id: str) -> Dict[str, Any]:
        return await self._request_json(
            "DELETE",
            f"/internal/market-runtime/subscriptions/{quote(owner_id, safe='')}",
        )

    async def _request_json(self, method: str, path: str, **kwargs) -> Dict[str, Any]:
        response = await self._client.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()

    async def aclose(self) -> None:
        await self._client.aclose()


class TickSubscription:
    """A bounded, non-blocking view of the market runtime tick feed."""

    def __init__(
        self,
        *,
        maxsize: int,
        on_close: Callable[[], None],
        on_drop: Optional[Callable[[], None]] = None,
        name: str = "unnamed",
    ):
        self._queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        self._on_close = on_close
        self._on_drop = on_drop
        self._closed = False
        self.name = str(name)
        self.dropped = 0
        self._last_drop_warning_at: Optional[float] = None

    async def get(self) -> Dict[str, Any]:
        return await self._queue.get()

    def get_nowait(self) -> Optional[Dict[str, Any]]:
        try:
            return self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return None

    def _put_nowait(self, tick: Dict[str, Any]) -> None:
        if self._closed:
            return
        try:
            self._queue.put_nowait(tick)
            return
        except asyncio.QueueFull:
            pass

        try:
            self._queue.get_nowait()
        except asyncio.QueueEmpty:
            return
        self.dropped += 1
        if self._on_drop is not None:
            self._on_drop()
        try:
            self._queue.put_nowait(tick)
        except asyncio.QueueFull:
            return
        now = time.monotonic()
        if self._last_drop_warning_at is None or now - self._last_drop_warning_at >= 60.0:
            self._last_drop_warning_at = now
            logger.warning(
                "Market tick subscription %s queue full; dropped=%d", self.name, self.dropped
            )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._on_close()

    def __aiter__(self) -> "TickSubscription":
        return self

    async def __anext__(self) -> Dict[str, Any]:
        if self._closed and self._queue.empty():
            raise StopAsyncIteration
        return await self.get()


class FeedGap(RuntimeError):
    """The ordered consumer must rebuild before processing more live input."""


def _feed_position(tick: Dict[str, Any]) -> tuple[int, str, int]:
    shard, epoch, sequence = (tick.get(key) for key in ("shard_id", "feed_epoch", "sequence"))
    if (type(shard) is not int or not 1 <= shard <= 3 or type(sequence) is not int or sequence <= 0
            or not isinstance(epoch, str) or not epoch.isascii() or not epoch.isdecimal()
            or epoch.startswith("0") or len(epoch) > 20):
        raise FeedGap("invalid_cursor")
    return shard, epoch, sequence


class OrderedTickSubscription(TickSubscription):
    """A single consumer of all shards. Filter instruments only after checking continuity."""

    def __init__(self, *, max_age_seconds, cursors, replay=None, **kwargs):
        super().__init__(**kwargs)
        if isinstance(max_age_seconds, bool) or not math.isfinite(max_age_seconds) or max_age_seconds <= 0:
            raise ValueError("max_age_seconds must be positive and finite")
        self._max_age_seconds = max_age_seconds
        self._replay = replay
        # Last enqueued positions are private. Only the caller knows which
        # delivered positions were committed with strategy state.
        self._positions = dict(cursors or {})
        for shard, (epoch, sequence) in self._positions.items():
            _feed_position({"shard_id": shard, "feed_epoch": epoch, "sequence": sequence})
        self.gap: Optional[str] = None

    def _fail(self, reason: str) -> None:
        if self.gap is not None:
            return
        self.gap = reason
        if self._queue.empty():
            self._queue.put_nowait({})  # wake a waiting get()
        self.close()

    def _put_nowait(self, tick: Dict[str, Any]) -> None:
        if self._closed:
            return
        try:
            shard, epoch, sequence = _feed_position(tick)
        except FeedGap as exc:
            self._fail(str(exc))
            return
        previous = self._positions.get(shard)
        if previous is not None:
            if epoch != previous[0]:
                self._fail("epoch_changed")
                return
            if sequence <= previous[1]:
                self._fail("duplicate_or_reordered")
                return
            if sequence > previous[1] + 1:
                if self._replay is None or sequence - previous[1] - 1 > self._queue.maxsize:
                    self._fail("sequence_gap")
                    return
                # Only the opted-in consumer does Redis I/O. Never stall the
                # live fanout, nor overwrite the shared live tick with old data.
                tick = (previous[1], tick)
        if self._queue.full():
            self.dropped += 1
            if self._on_drop is not None:
                self._on_drop()
            self._fail("queue_overflow")
            return
        self._positions[shard] = (epoch, sequence)
        self._queue.put_nowait(tick)

    def _checked(self, tick):
        if self.gap:
            raise FeedGap(self.gap)
        if tick is None:
            return None
        # Validate at consumption, since a fresh queued tick can expire while
        # an earlier decision runs. Exchange time is optional on LTP ticks.
        now = datetime.now(timezone.utc)
        for field in ("received_at", "exchange_timestamp"):
            stamp = tick.get(field)
            if stamp is None and field == "exchange_timestamp":
                continue
            if (not isinstance(stamp, datetime) or stamp.tzinfo is None
                    or not 0 <= (now - stamp).total_seconds() <= self._max_age_seconds):
                self._fail("stale_or_invalid_timestamp")
                raise FeedGap(self.gap)
        # Normalized JSON scalars and parsed timestamps are immutable.
        # Isolate every nested container from the live cache and other readers.
        return {key: deepcopy(value) if isinstance(value, (dict, list)) else value
                for key, value in tick.items()}

    async def get(self, *, poll_seconds=None) -> Dict[str, Any] | list[Dict[str, Any]]:
        if self.gap:
            raise FeedGap(self.gap)
        try:
            timeout = min(self._max_age_seconds, poll_seconds) if poll_seconds is not None else self._max_age_seconds
            # Buffered bursts need no timer or extra task per tick. Both
            # paths still pass through replay and freshness checks below.
            if self._queue.empty():
                async with asyncio.timeout(timeout):
                    tick = await self._queue.get()
            else:
                tick = self._queue.get_nowait()
        except asyncio.TimeoutError:
            if timeout < self._max_age_seconds:
                raise  # SSE polls for disconnects only while waiting for input.
            self._fail("feed_timeout")
            raise FeedGap(self.gap) from None
        if isinstance(tick, tuple):
            after, live = tick
            shard, epoch, sequence = _feed_position(live)
            try:
                history = await asyncio.wait_for(
                    self._replay(shard, epoch, after, sequence - 1), timeout=min(self._max_age_seconds, 5.0),
                )
            except asyncio.CancelledError:
                self._fail("replay_interrupted")
                raise
            except (FeedGap, asyncio.TimeoutError) as exc:
                self._fail(str(exc) or "replay_timeout")
                raise FeedGap(self.gap) from exc
            current = self._checked(live)
            previous = None
            for item in history:
                received = item.get("received_at")
                if (not isinstance(received, datetime) or received.tzinfo is None
                        or received > current["received_at"] or previous is not None and received < previous
                        or item["instrument_token"] <= 0):
                    self._fail("replay_mismatch")
                    raise FeedGap(self.gap)
                previous = received
            return [*history, current]
        return self._checked(tick)

    def get_nowait(self) -> Optional[Dict[str, Any]]:
        tick = super().get_nowait()
        if isinstance(tick, tuple):
            self._fail("sequence_gap")  # Reconstruction needs the async reader.
        return self._checked(tick)


class MarketDataRuntime:
    def __init__(self, *, realtime_positions_service=None, tick_flush_ms: int = 100):
        self.redis = get_redis()
        self.realtime_positions_service = realtime_positions_service
        self.tick_flush_ms = max(20, int(tick_flush_ms))

        self.latest_ticks: Dict[int, Dict[str, Any]] = {}
        self.runtime_status: Dict[str, Any] = {"status": "unknown"}
        self.last_order_update_at: Optional[datetime] = None
        self.order_updates_enabled: bool = True

        self._owners: Dict[str, Dict[int, str]] = {}
        self._owners_lock = asyncio.Lock()
        self._tasks: Dict[str, asyncio.Task] = {}
        self._running = False
        self._pending_position_ticks: Dict[int, Dict[str, Any]] = {}
        self._tick_lock = asyncio.Lock()
        self._tick_listeners: List[Callable[[int, Dict[str, Any]], None]] = []
        self._tick_subscriptions: List[TickSubscription] = []
        self._ordered_subscriptions: List[OrderedTickSubscription] = []
        self._feed_gap_total = 0
        self._dropped_tick_total = 0
        self._order_update_listeners: List[Callable[[Dict[str, Any]], None]] = []

    def add_tick_listener(
        self, callback: Callable[[int, Dict[str, Any]], None]
    ) -> Callable[[], None]:
        """Call ``callback(token, tick)`` for every tick, after the cache update.

        Listeners run inline on the tick loop, so they must only schedule work.
        A failing listener is logged and never breaks the loop.
        """
        self._tick_listeners.append(callback)
        return lambda: self._tick_listeners.remove(callback) if callback in self._tick_listeners else None

    def subscribe_ticks(self, maxsize: int = 10000, *, name: str = "unnamed") -> TickSubscription:
        if maxsize <= 0:
            raise ValueError("maxsize must be positive")
        subscription: TickSubscription

        def remove_subscription() -> None:
            if subscription in self._tick_subscriptions:
                self._tick_subscriptions.remove(subscription)
            unsubscribe()

        subscription = TickSubscription(
            maxsize=maxsize,
            on_close=remove_subscription,
            on_drop=lambda: setattr(self, "_dropped_tick_total", self._dropped_tick_total + 1),
            name=name,
        )
        unsubscribe = self.add_tick_listener(
            lambda _token, tick: subscription._put_nowait(tick)
        )
        self._tick_subscriptions.append(subscription)
        return subscription

    def subscribe_ordered_ticks(
        self, *, max_age_seconds: float, maxsize: int = 1024,
        cursors: Optional[Dict[int, tuple[str, int]]] = None, name: str = "strategy",
        reconstruct: bool = False,
    ) -> OrderedTickSubscription:
        """Start at live attachment or resume after explicitly committed shard cursors."""
        if type(maxsize) is not int or maxsize <= 0:
            raise ValueError("maxsize must be a positive integer")

        def remove() -> None:
            self._ordered_subscriptions.remove(subscription)
            if subscription.gap:
                self._feed_gap_total += 1

        subscription = OrderedTickSubscription(
            maxsize=maxsize, max_age_seconds=max_age_seconds, cursors=cursors, name=name,
            replay=self.replay_ticks if reconstruct and self.runtime_status.get("replay_enabled") is True else None,
            on_close=remove, on_drop=lambda: setattr(self, "_dropped_tick_total", self._dropped_tick_total + 1),
        )
        self._ordered_subscriptions.append(subscription)
        return subscription

    def _feed_gap(self, reason: str) -> None:
        for subscription in list(self._ordered_subscriptions):
            subscription._fail(reason)

    async def replay_ticks(
        self, shard_id: int, feed_epoch: str, after_sequence: int, through_sequence: int,
    ) -> tuple[Dict[str, Any], ...]:
        """Read a complete bounded range for reconstruction only. Never update live caches."""
        _feed_position({"shard_id": shard_id, "feed_epoch": feed_epoch, "sequence": through_sequence})
        if type(after_sequence) is not int or not 0 <= after_sequence < through_sequence:
            raise FeedGap("invalid_cursor")
        count = through_sequence - after_sequence
        if count > 4096:
            raise FeedGap("outside_retention")
        if self.runtime_status.get("replay_enabled") is False:
            raise FeedGap("replay_disabled")
        try:
            rows = await self.redis.xrange(
                f"market:ordered:{shard_id}", min=f"{feed_epoch}-{after_sequence + 1}",
                max=f"{feed_epoch}-{through_sequence}", count=count,
            )
            if len(rows) != count:
                raise FeedGap("replay_incomplete")
            ticks = []
            for sequence, (event_id, values) in enumerate(rows, start=after_sequence + 1):
                tick = self._normalize_tick_payload(fastjson.loads(values["tick"]))
                if (event_id != f"{feed_epoch}-{sequence}" or tick is None
                        or _feed_position(tick) != (shard_id, feed_epoch, sequence)):
                    raise FeedGap("replay_mismatch")
                ticks.append({**tick, "replayed": True})
            return tuple(ticks)
        except FeedGap:
            raise
        except Exception as exc:
            raise FeedGap("replay_unavailable") from exc

    @property
    def tick_listener_count(self) -> int:
        return len(self._tick_listeners)

    @property
    def total_dropped_ticks(self) -> int:
        return self._dropped_tick_total

    @property
    def dropped(self) -> int:
        return self.total_dropped_ticks

    def tick_status_meta(self) -> Dict[str, int]:
        return {
            "tick_listener_count": self.tick_listener_count,
            "dropped": self.dropped,
            "ordered_consumers": len(self._ordered_subscriptions),
            "feed_gaps": self._feed_gap_total,
        }

    def add_order_update_listener(
        self, callback: Callable[[Dict[str, Any]], None]
    ) -> Callable[[], None]:
        """Call ``callback(update)`` for every broker order update, after ingestion."""
        self._order_update_listeners.append(callback)
        return (
            lambda: self._order_update_listeners.remove(callback)
            if callback in self._order_update_listeners
            else None
        )

    @staticmethod
    def _notify(listeners: List[Callable[..., None]], *args: Any) -> None:
        for listener in list(listeners):
            try:
                listener(*args)
            except Exception:  # noqa: BLE001 - a listener never breaks the feed
                logger.warning("market runtime listener failed", exc_info=True)

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        try:
            self.runtime_status = await (await get_market_runtime_client()).get_status()
        except Exception as exc:
            logger.warning("Failed to fetch initial market runtime status: %s", exc, exc_info=True)
            self.runtime_status = {"status": "degraded", "detail": str(exc)}

        self._tasks["ticks"] = asyncio.create_task(self._ticks_loop())
        self._tasks["status"] = asyncio.create_task(self._status_loop())
        self._tasks["orders"] = asyncio.create_task(self._order_updates_loop())
        self._tasks["lease"] = asyncio.create_task(self._owner_lease_loop())
        self._tasks["positions"] = asyncio.create_task(self._positions_tick_loop())

    async def stop(self) -> None:
        if not self._running:
            return
        self._running = False
        self._feed_gap("runtime_stopped")
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._tasks.clear()

        owners = await self._copy_owner_subscriptions()
        if owners:
            client = await get_market_runtime_client()
            for owner_id in list(owners.keys()):
                try:
                    await client.delete_owner(owner_id)
                except Exception:
                    logger.warning("Failed to delete runtime owner %s during shutdown", owner_id, exc_info=True)
        async with self._owners_lock:
            self._owners.clear()

    def get_websocket_status(self) -> str:
        status = str(self.runtime_status.get("status") or "unknown").lower()
        mapping = {
            "healthy": "CONNECTED",
            "connected": "CONNECTED",
            "degraded": "DEGRADED",
            "reconnecting": "RECONNECTING",
            "waiting_for_token": "WAITING_FOR_TOKEN",
            "exhausted": "EXHAUSTED",
            "unknown": "UNKNOWN",
        }
        return mapping.get(status, status.upper())


    async def set_owner_subscriptions(self, owner_id: str, subscriptions: Dict[int, str]) -> Dict[str, Any]:
        normalized = {int(token): _normalize_mode(mode) for token, mode in subscriptions.items()}
        client = await get_market_runtime_client()
        response = await client.set_owner_subscriptions(owner_id, normalized)
        async with self._owners_lock:
            self._owners[owner_id] = dict(normalized)
        await self.prime_tick_cache(normalized.keys())
        return response

    async def delete_owner(self, owner_id: str) -> Dict[str, Any]:
        client = await get_market_runtime_client()
        response = await client.delete_owner(owner_id)
        async with self._owners_lock:
            self._owners.pop(owner_id, None)
        return response

    async def prime_tick_cache(self, tokens) -> None:
        token_list = sorted({int(token) for token in tokens if token is not None})
        missing = [token for token in token_list if token not in self.latest_ticks]
        if not missing:
            return
        try:
            raw_values = await self.redis.mget([f"market:tick:{token}" for token in missing])
        except RedisConnectionError:
            logger.warning("Redis unavailable while priming market runtime tick cache")
            return
        for token, raw_value in zip(missing, raw_values):
            if not raw_value:
                continue
            try:
                payload = fastjson.loads(raw_value)
            except Exception:
                continue
            tick = self._normalize_tick_payload(payload)
            if tick and not tick.get("replayed"):
                self.latest_ticks[token] = tick

    async def get_tick(self, token: int) -> Optional[Dict[str, Any]]:
        tick = self.latest_ticks.get(int(token))
        if tick is not None:
            return tick
        await self.prime_tick_cache([token])
        return self.latest_ticks.get(int(token))

    async def get_last_price(self, token: int) -> Optional[float]:
        tick = await self.get_tick(token)
        if isinstance(tick, dict) and tick.get("last_price") is not None:
            return float(tick["last_price"])
        return None

    async def _copy_owner_subscriptions(self) -> Dict[str, Dict[int, str]]:
        async with self._owners_lock:
            return {owner_id: dict(subscriptions) for owner_id, subscriptions in self._owners.items()}

    async def _owner_lease_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(25)
                owners = await self._copy_owner_subscriptions()
                if not owners:
                    continue
                client = await get_market_runtime_client()
                for owner_id, subscriptions in owners.items():
                    try:
                        await client.set_owner_subscriptions(owner_id, subscriptions)
                    except Exception:
                        logger.warning("Failed to refresh market runtime owner %s", owner_id, exc_info=True)
            except asyncio.CancelledError:
                break
            except Exception:
                logger.warning("Market runtime lease loop failed", exc_info=True)

    async def _ticks_loop(self) -> None:
        await self._pubsub_loop(
            channels=[RUNTIME_TICKS_CHANNEL],
            on_message=self._handle_tick_message,
            loop_name="ticks",
        )

    async def _status_loop(self) -> None:
        await self._pubsub_loop(
            channels=[RUNTIME_STATUS_EVENTS_CHANNEL],
            on_message=self._handle_status_message,
            loop_name="status",
        )

    async def _order_updates_loop(self) -> None:
        await self._pubsub_loop(
            channels=[RUNTIME_ORDER_UPDATES_CHANNEL],
            on_message=self._handle_order_update_message,
            loop_name="order updates",
        )

    async def _pubsub_loop(self, *, channels: list[str], on_message, loop_name: str) -> None:
        pubsub = None
        retry_delay = 1.0
        burst = 0
        try:
            while self._running:
                try:
                    if pubsub is None:
                        pubsub = self.redis.pubsub()
                        await pubsub.subscribe(*channels)
                        retry_delay = 1.0
                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if not message or message.get("type") != "message":
                        continue
                    raw_payload = message.get("data")
                    payload = fastjson.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
                    await on_message(payload)
                    # Redis can return many messages without suspending.
                    # Give protection, orders and ordered consumers a turn.
                    burst += 1
                    if burst == 64:
                        burst = 0
                        await asyncio.sleep(0)
                except RedisConnectionError:
                    if loop_name in {"ticks", "status"}:
                        self._feed_gap("redis_disconnect")
                    logger.warning("Market runtime %s loop lost Redis pubsub; retrying in %.1fs", loop_name, retry_delay)
                    if pubsub is not None:
                        try:
                            await pubsub.aclose()
                        except Exception:
                            pass
                        pubsub = None
                    await asyncio.sleep(retry_delay)
                    retry_delay = min(retry_delay * 2, 10.0)
                except asyncio.CancelledError:
                    break
                except Exception:
                    if loop_name in {"ticks", "status"}:
                        self._feed_gap("feed_error")
                    logger.error("Market runtime %s loop failed", loop_name, exc_info=True)
                    await asyncio.sleep(1)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe(*channels)
                except Exception:
                    pass
                try:
                    await pubsub.aclose()
                except Exception:
                    pass

    async def _handle_tick_message(self, payload: Dict[str, Any]) -> None:
        tick = self._normalize_tick_payload(payload)
        if not tick:
            self._feed_gap("invalid_tick")
            return
        if tick.get("replayed"):
            self._feed_gap("replayed_input")
            return
        token = int(tick["instrument_token"])
        self.latest_ticks[token] = tick
        async with self._tick_lock:
            self._pending_position_ticks[token] = tick
        self._notify(self._tick_listeners, token, tick)
        if self._ordered_subscriptions:
            for subscription in list(self._ordered_subscriptions):
                subscription._put_nowait(tick)

    async def _positions_tick_loop(self) -> None:
        while self._running:
            try:
                await asyncio.sleep(self.tick_flush_ms / 1000.0)
                if self.realtime_positions_service is None:
                    continue
                async with self._tick_lock:
                    if not self._pending_position_ticks:
                        continue
                    batch = list(self._pending_position_ticks.values())
                    self._pending_position_ticks.clear()
                await self.realtime_positions_service.process_ticks(batch, corr_id="market_runtime_tick")
            except asyncio.CancelledError:
                break
            except Exception:
                logger.error("Market runtime positions tick loop failed", exc_info=True)

    async def _handle_status_message(self, payload: Dict[str, Any]) -> None:
        if isinstance(payload, dict):
            if self._ordered_subscriptions:
                if payload.get("replay_dropped", 0) != self.runtime_status.get("replay_dropped", 0):
                    self._feed_gap("replay_loss")
                shards = {item["shard_id"]: item for item in payload.get("shards") or ()}
                for subscription in list(self._ordered_subscriptions):
                    for shard_id, cursor in subscription._positions.items():
                        shard = shards.get(shard_id, {})
                        if not shard.get("connected") or shard.get("status") != "connected":
                            subscription._fail("shard_disconnected")
                            break
                        if shard.get("feed_epoch") != cursor[0]:
                            subscription._fail("epoch_changed")
                            break
            self.runtime_status = payload
            heartbeat("market_runtime", detail="Market runtime status received", meta=self.tick_status_meta())

    async def _handle_order_update_message(self, payload: Dict[str, Any]) -> None:
        if not isinstance(payload, dict):
            return
        self.last_order_update_at = datetime.now(timezone.utc)
        if not self.order_updates_enabled:
            return

        order = payload.get("order") if isinstance(payload.get("order"), dict) else payload
        payload_dict = self._normalize_order_update_payload(order)
        if payload_dict is None:
            return
        try:
            ingest_result = await order_event_runtime.ingest_ws_event(payload_dict, corr_id="market_runtime_order_update")
            self._notify(self._order_update_listeners, payload_dict)
            if ingest_result.get("duplicate"):
                return
            event_timestamp = payload_dict.get("exchange_update_timestamp") or payload_dict.get("order_timestamp")
            await publish_event(
                "orders.events",
                {
                    "source": "ws",
                    "id": ingest_result.get("canonical_event_id"),
                    "order_id": payload_dict.get("order_id"),
                    "user_id": payload_dict.get("user_id"),
                    "status": payload_dict.get("status"),
                    "event_timestamp": event_timestamp,
                    "exchange": payload_dict.get("exchange"),
                    "tradingsymbol": payload_dict.get("tradingsymbol"),
                    "instrument_token": payload_dict.get("instrument_token"),
                    "transaction_type": payload_dict.get("transaction_type"),
                    "quantity": payload_dict.get("quantity"),
                    "filled_quantity": payload_dict.get("filled_quantity"),
                    "average_price": payload_dict.get("average_price"),
                    "payload": payload_dict,
                },
            )
        except Exception:
            logger.error("Failed to ingest market runtime order update", exc_info=True)

    def _normalize_tick_payload(self, payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(payload, dict):
            return None
        token = payload.get("instrument_token")
        if token is None:
            return None
        try:
            normalized = dict(payload)
            normalized["instrument_token"] = int(token)
            if normalized.get("last_price") is not None:
                normalized["last_price"] = float(normalized["last_price"])
            for field in ("exchange_timestamp", "last_trade_time", "received_at"):
                normalized[field] = _parse_iso_datetime(normalized.get(field))
            return normalized
        except Exception:
            logger.debug("Failed to normalize market runtime tick payload", exc_info=True)
            return None

    def _normalize_order_update_payload(self, order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if not isinstance(order, dict):
            return None
        if not order.get("order_id"):
            return None
        try:
            return {
                "user_id": order.get("account_id") or order.get("user_id") or order.get("placed_by") or "unknown",
                "app_id": int(order.get("app_id") or 0),
                "checksum": "",
                "source": "websocket",
                "placed_by": order.get("placed_by") or order.get("user_id") or "unknown",
                "order_id": order.get("order_id"),
                "exchange_order_id": order.get("exchange_order_id"),
                "parent_order_id": order.get("parent_order_id"),
                "status": order.get("status") or "UPDATE",
                "status_message": order.get("status_message"),
                "status_message_raw": order.get("status_message_raw"),
                "order_timestamp": _format_ws_timestamp(order.get("order_timestamp")),
                "exchange_update_timestamp": _format_ws_timestamp(order.get("exchange_update_timestamp")),
                "exchange_timestamp": _format_ws_timestamp(order.get("exchange_timestamp")),
                "variety": order.get("variety") or "regular",
                "exchange": order.get("exchange"),
                "tradingsymbol": order.get("tradingsymbol"),
                "instrument_token": int(order.get("instrument_token") or 0),
                "order_type": order.get("order_type") or "MARKET",
                "transaction_type": order.get("transaction_type"),
                "validity": order.get("validity") or "DAY",
                "validity_ttl": order.get("validity_ttl"),
                "product": order.get("product"),
                "quantity": int(order.get("quantity") or order.get("filled_quantity") or 0),
                "disclosed_quantity": int(order.get("disclosed_quantity") or 0),
                "price": float(order.get("price") or 0.0),
                "trigger_price": float(order.get("trigger_price") or 0.0),
                "average_price": float(order.get("average_price") or 0.0),
                "filled_quantity": int(order.get("filled_quantity") or 0),
                "pending_quantity": int(order.get("pending_quantity") or 0),
                "cancelled_quantity": int(order.get("cancelled_quantity") or 0),
                "unfilled_quantity": int(order.get("unfilled_quantity") or 0),
                "market_protection": float(order.get("market_protection") or 0),
                "modified": order.get("modified") is True,
                "meta": order.get("meta") or {},
                "tag": order.get("tag"),
                "tags": order.get("tags"),
                "guid": order.get("guid"),
            }
        except Exception:
            logger.error("Failed to normalize market runtime order update payload", exc_info=True)
            return None


_client_lock = asyncio.Lock()
_client: MarketRuntimeClient | None = None


async def get_market_runtime_client() -> MarketRuntimeClient:
    global _client
    if _client is not None:
        return _client
    async with _client_lock:
        if _client is None:
            _client = MarketRuntimeClient(market_runtime_http_url())
            logger.info("Initialized market runtime client for %s", _client.base_url)
    return _client
