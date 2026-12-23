"""
Real-time Candle Aggregator - Aggregates live ticks into candles with automatic DB persistence.
Lightweight, resilient, and handles edge cases properly.
"""

import logging
import asyncio
import json
import time
from datetime import date, datetime, timezone
from typing import List, Dict, Any, Optional, Set, Tuple
from dataclasses import dataclass
from uuid import uuid4

import httpx
from psycopg2.extras import execute_values
from redis.exceptions import ConnectionError as RedisConnectionError

from .candle_storage import CandleStorage, IST
from backend.broker_api.core.redis_events import get_redis
from backend.broker_api.orders.market_runtime_client import get_market_runtime_client, market_runtime_enabled
from backend.app.database import get_db, get_db_connection
from backend.market.market_hours import IST as SESSION_TZ  # fixed offset, not pytz
from sqlalchemy import text

logger = logging.getLogger(__name__)

# Interval definitions in seconds
INTERVAL_SECONDS: Dict[str, int] = {
    'minute': 60,
    '3minute': 180,
    '5minute': 300,
    '10minute': 600,
    '15minute': 900,
    '30minute': 1800,
    '60minute': 3600,
    'day': 86400
}

SUPPORTED_INTERVALS = set(INTERVAL_SECONDS.keys())

# Assistant movement capture: one write per minute, 30 minutes of retry buffer.
CAPTURE_FLUSH_SECOND = 5
CAPTURE_MAX_ROWS = 51 * 30
# Replaces provisional bars only (last written before their minute ended).
CAPTURE_SQL = """
    INSERT INTO historical_candles
        (instrument_token, interval, ts, open, high, low, close, volume, oi)
    VALUES %s
    ON CONFLICT (instrument_token, interval, ts) DO UPDATE SET
        open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low,
        close = EXCLUDED.close, volume = EXCLUDED.volume, oi = EXCLUDED.oi,
        updated_at = NOW()
    WHERE historical_candles.updated_at < historical_candles.ts + interval '1 minute'
"""


@dataclass
class CandleState:
    """State of a forming candle."""
    bucket_start_ts: datetime  # In UTC
    open: float
    high: float
    low: float
    close: float
    volume: int
    oi: Optional[float] = None
    base_volume: int = 0  # For volume delta calculation
    tick_count: int = 0
    

class CandleAggregator:
    """
    Real-time candle aggregator that:
    1. Consumes normalized live ticks from the Go market-runtime
    2. Aggregates ticks into candles for multiple intervals
    3. Writes forming candles to Redis
    4. Publishes completed candles to Redis Pub/Sub
    5. Automatically persists completed candles to PostgreSQL
    """
    
    def __init__(self, api_key: str, tick_source=None):
        self.api_key = api_key
        self.tick_source = tick_source
        self.access_token: Optional[str] = None
        self.redis = None
        self.owner_id: Optional[str] = None
        
        # Configuration
        self.intervals: List[str] = []
        self.owner_scope: str = "all"
        self.refresh_seconds: int = 30
        
        # State
        self.running: bool = False
        self.subscribed_tokens: Set[int] = set()
        self._runtime_has_subscriptions = False
        self._last_logged_subscription_count: Optional[int] = None
        self._candles_since_summary = 0
        self._persisted_since_summary = 0
        self.external_token_sources: Dict[str, Set[int]] = {}
        # Nifty 50 + index, only while a saved movement rule asks for it.
        self._capture_tokens: Set[int] = set()
        self._capture_only: Set[int] = set()  # no watchlist/alert/external use
        self._capture_pending: Dict[Tuple[int, datetime], tuple] = {}  # -> SQL row
        self._session_windows: Dict[date, Optional[tuple]] = {}
        self._subscription_lock = asyncio.Lock()
        self.candle_states: Dict[Tuple[int, str], CandleState] = {}  # (token, interval) -> state
        
        # Background tasks
        self.tasks: Dict[str, asyncio.Task] = {}
        
        # Stats
        self.stats = {
            'candles_completed': 0,
            'candles_persisted': 0,
            'persist_errors': 0,
            'last_persist_error': None,
            'last_candle_time': None,
            'last_subscription_refresh': None,
            'last_runtime_tick': None,
        }
    
    async def start(
        self,
        access_token: str,
        intervals: List[str],
        owner_scope: str = "all",
        refresh_seconds: int = 30
    ):
        """Start the aggregator."""
        if self.running:
            logger.warning("Aggregator already running")
            return
        
        self.access_token = access_token
        self.intervals = [i for i in intervals if i in SUPPORTED_INTERVALS]
        self.owner_scope = owner_scope
        self.refresh_seconds = refresh_seconds
        
        if not self.intervals:
            raise ValueError("No valid intervals provided")
        
        # Initialize Redis
        self.redis = get_redis()
        if not market_runtime_enabled():
            raise RuntimeError("CandleAggregator requires MARKET_RUNTIME_ENABLED=true because the Go market-runtime is the only websocket owner")
        self.owner_id = f"candles:{self.owner_scope}:{uuid4()}"

        self.running = True

        # Start background tasks
        self.tasks['watchlist_refresh'] = asyncio.create_task(self._watchlist_refresh_loop())
        self.tasks['persist_loop'] = asyncio.create_task(self._persist_loop())
        self.tasks['runtime_ticks'] = asyncio.create_task(self._market_runtime_tick_loop())
        self.tasks['runtime_lease'] = asyncio.create_task(self._market_runtime_lease_loop())
        self.tasks['capture_flush'] = asyncio.create_task(self._capture_flush_loop())
        
        logger.info(f"Aggregator started for intervals: {self.intervals}")
    
    async def stop(self):
        """Stop the aggregator gracefully."""
        if not self.running:
            return
        
        self.running = False
        
        # Cancel background tasks
        for name, task in self.tasks.items():
            if not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self.tasks.clear()
        
        if self.owner_id:
            try:
                client = await get_market_runtime_client()
                await client.delete_owner(self.owner_id)
            except Exception:
                logger.warning("Failed to clean up candle aggregator runtime owner %s", self.owner_id, exc_info=True)
        
        # Final persistence of any remaining candles
        await self._persist_pending_candles()
        await self._flush_capture()
        
        # Clear state
        self.candle_states.clear()
        self.subscribed_tokens.clear()
        self._capture_tokens.clear()
        self._capture_only.clear()
        self._capture_pending.clear()
        
        logger.info("Aggregator stopped")
    
    def get_status(self) -> Dict[str, Any]:
        """Get current aggregator status."""
        return {
            'running': self.running,
            'source': 'market_runtime',
            'owner_id': self.owner_id,
            'intervals': self.intervals,
            'subscribed_tokens': len(self.subscribed_tokens),
            'external_token_count': len(self._external_tokens()),
            'external_owner_count': len(self.external_token_sources),
            'assistant_capture_tokens': len(self._capture_tokens),
            'active_candles': len(self.candle_states),
            'stats': self.stats
        }

    
    # ===== Tick Processing =====
    
    async def _process_ticks(self, ticks: List[Dict]):
        """Process a batch of ticks."""
        for tick in ticks:
            try:
                token = tick.get("instrument_token")
                last_price = tick.get("last_price")
                
                if not token or not last_price:
                    continue

                self.stats['last_runtime_tick'] = datetime.now(timezone.utc).isoformat()
                
                # Get timestamp (prefer exchange_timestamp)
                tick_ts = self._normalize_tick_timestamp(tick.get("exchange_timestamp"))
                
                # Process tick for each configured interval
                for interval in self._intervals_for(token):
                    await self._update_candle(token, tick, tick_ts, interval)
                    
            except Exception as e:
                logger.error(f"Error processing tick for token {tick.get('instrument_token')}: {e}", exc_info=True)

    def _normalize_tick_timestamp(self, raw_ts: Any) -> datetime:
        """Normalize tick timestamp values from websocket/runtime payloads into UTC datetimes."""
        if raw_ts is None:
            return datetime.now(timezone.utc)
        if isinstance(raw_ts, datetime):
            if raw_ts.tzinfo is None:
                return raw_ts.replace(tzinfo=timezone.utc)
            return raw_ts.astimezone(timezone.utc)
        if isinstance(raw_ts, str):
            try:
                parsed = datetime.fromisoformat(raw_ts.replace('Z', '+00:00'))
                if parsed.tzinfo is None:
                    return parsed.replace(tzinfo=timezone.utc)
                return parsed.astimezone(timezone.utc)
            except ValueError:
                logger.warning("Invalid tick timestamp string %r; falling back to current time", raw_ts)
                return datetime.now(timezone.utc)
        return datetime.now(timezone.utc)

    async def _market_runtime_tick_loop(self):
        """Consume normalized ticks from the market-runtime Redis channel."""
        if self.tick_source is not None:
            subscription = self.tick_source.subscribe_ticks(name="candle_aggregator")
            try:
                async for payload in subscription:
                    if not self.running:
                        break
                    token = payload.get("instrument_token")
                    if token is None:
                        continue
                    try:
                        token = int(token)
                    except (TypeError, ValueError):
                        continue
                    if token not in self.subscribed_tokens:
                        continue
                    await self._process_ticks([payload])
            finally:
                subscription.close()
            return

        pubsub = None
        retry_delay = 1.0
        try:
            while self.running:
                try:
                    if pubsub is None:
                        pubsub = self.redis.pubsub()
                        await pubsub.subscribe("market:ticks")
                        retry_delay = 1.0

                    message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                    if not message or message.get("type") != "message":
                        continue

                    payload = json.loads(message.get("data"))
                    token = payload.get("instrument_token")
                    if token is None:
                        continue
                    try:
                        token = int(token)
                    except (TypeError, ValueError):
                        continue
                    if token not in self.subscribed_tokens:
                        continue
                    await self._process_ticks([payload])
                except RedisConnectionError:
                    logger.warning("Candle aggregator lost Redis pubsub connection; retrying in %.1fs", retry_delay)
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
                except Exception as e:
                    logger.error("Error in market runtime tick loop: %s", e, exc_info=True)
                    await asyncio.sleep(1)
        finally:
            if pubsub is not None:
                try:
                    await pubsub.unsubscribe("market:ticks")
                except Exception:
                    pass
                try:
                    await pubsub.aclose()
                except Exception:
                    pass

    async def _market_runtime_lease_loop(self):
        """Refresh runtime subscription lease while running."""
        while self.running and self.owner_id:
            try:
                await asyncio.sleep(25)
                await self._lease_step()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.warning("Candle aggregator runtime lease refresh failed: %s", e, exc_info=True)

    async def _lease_step(self) -> None:
        """Refresh the lease only while the runtime owner has tokens."""
        if not self.subscribed_tokens:
            return
        await self._sync_market_runtime_subscriptions(self.subscribed_tokens)
    
    async def _update_candle(self, token: int, tick: Dict, tick_ts: datetime, interval: str):
        """Update candle state for a specific token and interval."""
        key = (token, interval)
        bucket_start = self._get_bucket_start(tick_ts, interval)
        current_state = self.candle_states.get(key)
        quiet = self._quiet(token, interval)
        # Shared alert tokens also feed capture. Never reopen a completed minute.
        if (interval == 'minute' and int(token) in self._capture_tokens
                and current_state and bucket_start < current_state.bucket_start_ts):
            return
        
        # Check if we need to finalize current candle and start a new one
        if current_state and current_state.bucket_start_ts != bucket_start:
            # Finalize the completed candle
            await self._finalize_candle(token, interval, current_state)
            current_state = None
        
        # Initialize new candle if needed
        if not current_state:
            self.candle_states[key] = CandleState(
                bucket_start_ts=bucket_start,
                open=tick['last_price'],
                high=tick['last_price'],
                low=tick['last_price'],
                close=tick['last_price'],
                volume=0,
                base_volume=tick.get('volume_traded', 0),
                oi=tick.get('oi'),
                tick_count=1
            )
        else:
            # Update existing candle
            current_state.high = max(current_state.high, tick['last_price'])
            current_state.low = min(current_state.low, tick['last_price'])
            current_state.close = tick['last_price']
            
            # Handle volume delta (account for daily reset)
            current_volume = tick.get('volume_traded', 0)
            if current_volume < current_state.base_volume:
                # Volume reset detected (new trading day)
                current_state.base_volume = current_volume
            current_state.volume = max(0, current_volume - current_state.base_volume)
            
            if 'oi' in tick:
                current_state.oi = tick['oi']
            
            current_state.tick_count += 1
        
        # Write forming candle to Redis
        if not quiet:
            await self._write_forming_candle_to_redis(token, interval, self.candle_states[key])
    
    def _get_bucket_start(self, ts: datetime, interval: str) -> datetime:
        """Calculate the bucket start timestamp for an interval."""
        seconds = INTERVAL_SECONDS[interval]
        
        if interval == 'day':
            # NSE trading days are defined in IST, not by the UTC date.
            return (
                ts.astimezone(IST)
                .replace(hour=0, minute=0, second=0, microsecond=0)
                .astimezone(timezone.utc)
            )
        
        # For intraday intervals, align to interval boundaries
        epoch = int(ts.timestamp())
        bucket_start_epoch = (epoch // seconds) * seconds
        return datetime.fromtimestamp(bucket_start_epoch, tz=timezone.utc)
    
    # ===== Redis Operations =====
    
    async def _write_forming_candle_to_redis(self, token: int, interval: str, state: CandleState):
        """Write the currently forming candle to Redis."""
        try:
            key = f"candle:{token}:{interval}:current"
            
            candle_data = [
                state.bucket_start_ts.isoformat().replace('+00:00', 'Z'),
                state.open,
                state.high,
                state.low,
                state.close,
                state.volume
            ]
            if state.oi is not None:
                candle_data.append(state.oi)
            
            # Set with TTL (2x interval duration)
            ttl = INTERVAL_SECONDS[interval] * 2
            await self.redis.set(key, json.dumps(candle_data), ex=ttl)
            
        except Exception as e:
            logger.warning(f"Failed to write forming candle to Redis for {token}|{interval}: {e}")
    
    async def _finalize_candle(self, token: int, interval: str, state: CandleState):
        """Finalize a completed candle: write to Redis, publish, and mark for persistence."""
        if interval == 'minute' and int(token) in self._capture_tokens:
            self._buffer_capture(int(token), state)
        if self._quiet(token, interval):
            return
        try:
            candle_data = [
                state.bucket_start_ts.isoformat().replace('+00:00', 'Z'),
                state.open,
                state.high,
                state.low,
                state.close,
                state.volume
            ]
            if state.oi is not None:
                candle_data.append(state.oi)
            
            # Store as latest completed candle
            latest_key = f"candle:{token}:{interval}:latest"
            await self.redis.set(latest_key, json.dumps(candle_data))
            
            # Delete the forming candle
            current_key = f"candle:{token}:{interval}:current"
            await self.redis.delete(current_key)
            
            # Publish to Pub/Sub
            channel = f"realtime_candles:{token}:{interval}"
            payload = {
                "event": "candle",
                "instrument_token": token,
                "interval": interval,
                "candle": candle_data
            }
            await self.redis.publish(channel, json.dumps(payload))
            
            self.stats['candles_completed'] += 1
            self._candles_since_summary += 1
            self.stats['last_candle_time'] = datetime.now(timezone.utc).isoformat()
            
            logger.debug(f"Finalized candle for {token}|{interval} at {state.bucket_start_ts.isoformat()}")
            
        except Exception as e:
            logger.error(f"Failed to finalize candle for {token}|{interval}: {e}", exc_info=True)
    
    # ===== Database Persistence =====
    
    async def _persist_loop(self):
        """Background task to periodically persist completed candles to DB."""
        while self.running:
            try:
                await asyncio.sleep(60)  # Persist every minute
                self._log_candle_summary()
                await self._persist_step()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in persist loop: {e}", exc_info=True)
                await asyncio.sleep(60)

    async def _persist_step(self) -> None:
        """Persist completed candles only when a token needs them."""
        if not self.subscribed_tokens:
            return
        await self._persist_pending_candles()

    def _log_candle_summary(self) -> None:
        logger.info(
            "Candle aggregator minute summary: finalized=%d persisted=%d subscribed_tokens=%d active_candles=%d",
            self._candles_since_summary,
            self._persisted_since_summary,
            len(self.subscribed_tokens),
            len(self.candle_states),
        )
        self._candles_since_summary = 0
        self._persisted_since_summary = 0
    
    async def _persist_pending_candles(self):
        """
        Fetch completed candles from Redis and persist to DB.
        This is a resilience mechanism - even if real-time persistence fails,
        we can recover candles from Redis.
        """
        try:
            # For each subscribed token and interval, check for latest candle
            # Capture-only tokens never use Redis; _flush_capture stores them.
            for token in list(self.subscribed_tokens - self._capture_only):
                for interval in self.intervals:
                    try:
                        latest_key = f"candle:{token}:{interval}:latest"
                        raw_data = await self.redis.get(latest_key)
                        
                        if not raw_data:
                            continue
                        
                        candle_data = json.loads(raw_data)
                        
                        # Handle both list and dict formats (for backward compatibility)
                        if isinstance(candle_data, dict):
                            # Old dict format: {'type': 'realtime', 'ts': '...', 'o': 1, 'h': 2, ...}
                            if 'ts' in candle_data and 'o' in candle_data:
                                ts_str = candle_data.get('ts')
                                ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
                                candle_dict = {
                                    'ts': ts,
                                    'open': candle_data.get('o'),
                                    'high': candle_data.get('h'),
                                    'low': candle_data.get('l'),
                                    'close': candle_data.get('c'),
                                    'volume': candle_data.get('v', 0),
                                    'oi': candle_data.get('oi')
                                }
                            else:
                                logger.warning(f"Invalid dict format for {token}|{interval}: {candle_data}")
                                # Clean up invalid data
                                await self.redis.delete(latest_key)
                                continue
                                
                        elif isinstance(candle_data, list) and len(candle_data) >= 6:
                            # New list format: [timestamp, open, high, low, close, volume, oi?]
                            ts_str = candle_data[0]
                            ts = datetime.fromisoformat(ts_str.replace('Z', '+00:00'))
                            candle_dict = {
                                'ts': ts,
                                'open': candle_data[1],
                                'high': candle_data[2],
                                'low': candle_data[3],
                                'close': candle_data[4],
                                'volume': candle_data[5],
                                'oi': candle_data[6] if len(candle_data) > 6 else None
                            }
                        else:
                            logger.warning(f"Invalid candle data format for {token}|{interval}: {candle_data}")
                            # Clean up invalid data
                            await self.redis.delete(latest_key)
                            continue
                        
                        # Check if this candle is already in DB
                        latest_db_ts = CandleStorage.get_latest_timestamp(token, interval)
                        
                        if latest_db_ts and candle_dict['ts'] <= latest_db_ts:
                            # Already persisted
                            continue
                        
                        inserted, updated = CandleStorage.upsert_candles(token, interval, [candle_dict])
                        self.stats['candles_persisted'] += 1
                        self._persisted_since_summary += inserted + updated
                        
                    except Exception as e:
                        logger.error(f"Failed to persist candle for {token}|{interval}: {e}", exc_info=True)
                        self.stats['persist_errors'] += 1
                        self.stats['last_persist_error'] = str(e)
                        
        except Exception as e:
            logger.error(f"Error in persist_pending_candles: {e}", exc_info=True)
    
    # ===== Assistant Movement Capture =====

    def _intervals_for(self, token: int) -> List[str]:
        token = int(token)
        if token in self._capture_only:
            return ['minute']
        if token in self._capture_tokens and 'minute' not in self.intervals:
            return [*self.intervals, 'minute']
        return self.intervals

    def _quiet(self, token: int, interval: str) -> bool:
        """Candles that exist only for capture never touch Redis."""
        token = int(token)
        return token in self._capture_only or (
            token in self._capture_tokens and interval == 'minute' and 'minute' not in self.intervals
        )

    def _buffer_capture(self, token: int, state: CandleState) -> None:
        """Keep every completed minute for the next batched write."""
        self._capture_pending[(token, state.bucket_start_ts)] = (
            token, state.bucket_start_ts,
            float(state.open), float(state.high), float(state.low), float(state.close),
            int(state.volume), None if state.oi is None else int(state.oi),
        )
        while len(self._capture_pending) > CAPTURE_MAX_ROWS:
            del self._capture_pending[next(iter(self._capture_pending))]

    async def _capture_flush_loop(self):
        while self.running:
            try:
                # Once a minute, after the next minute's ticks have closed the bars.
                await asyncio.sleep((CAPTURE_FLUSH_SECOND - time.time()) % 60 or 60)
                await self._flush_capture()
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in capture flush loop: {e}", exc_info=True)

    async def _flush_capture(self) -> None:
        batch = dict(self._capture_pending)
        if not batch:
            return
        try:
            saved = await asyncio.to_thread(self._save_capture_batch, list(batch.values()))
        except Exception as e:
            self.stats['persist_errors'] += 1
            self.stats['last_persist_error'] = str(e)
            logger.warning("Failed to store captured minutes; will retry", exc_info=True)
            return
        for key, row in batch.items():
            if self._capture_pending.get(key) is row:
                del self._capture_pending[key]
        self.stats['candles_persisted'] += saved
        self._persisted_since_summary += saved

    def _save_capture_batch(self, rows: List[tuple]) -> int:
        """Write all tokens in one statement, off the event loop.

        Only bars inside a verified NSE session are stored. A date whose
        calendar cannot be verified is discarded.
        """
        from backend.strategies.market_session import verified_session_window

        local_times = [row[1].astimezone(SESSION_TZ) for row in rows]
        for day in {local.date() for local in local_times} - self._session_windows.keys():
            try:
                self._session_windows[day] = verified_session_window("NSE", day)
            except Exception:
                logger.warning("Unverified NSE calendar for %s; minute bars discarded", day, exc_info=True)
        keep = []
        for row, local in zip(rows, local_times):
            hours = self._session_windows.get(local.date())
            if hours and hours[0] <= local.time() < hours[1]:
                keep.append(row)
        if not keep:
            return 0
        conn = get_db_connection()
        try:
            with conn, conn.cursor() as cur:  # commits, or rolls back on error
                execute_values(
                    cur, CAPTURE_SQL, keep,
                    template="(%s, 'minute', %s, %s, %s, %s, %s, %s, %s)",
                    page_size=len(keep),
                )
                return cur.rowcount
        finally:
            conn.close()

    async def _get_capture_tokens(self) -> Set[int]:
        """Nifty 50 + index tokens, only while an owner-confirmed rule needs them.

        Requires the assistant and watches flags and an unpaused saved
        analysis/movement/interval rule with retention > 0. An incomplete
        universe or a failed read captures nothing.
        """
        try:
            from backend.assistant import watches

            if not watches.enabled():
                return set()
            db_session = next(get_db())
            try:
                rows = db_session.execute(text(
                    "SELECT recipe FROM assistant_workflows WHERE NOT paused AND NOT archived"
                )).fetchall()
                if not any(self._wants_capture(row[0]) for row in rows):
                    return set()
                members = db_session.execute(text(
                    "SELECT instrument_token FROM kite_ticker_tickers "
                    "WHERE source_list = 'Nifty50' AND exchange = 'NSE'"
                )).fetchall()
                index = db_session.execute(text(
                    "SELECT instrument_token FROM kite_indices "
                    "WHERE tradingsymbol = 'NIFTY 50' AND exchange = 'NSE'"
                )).fetchall()
            finally:
                db_session.close()
            tokens = {int(row[0]) for row in [*members, *index] if row[0]}
            if len(members) != 50 or len(index) != 1 or len(tokens) != 51:
                logger.warning("Assistant minute capture skipped: NIFTY 50 universe incomplete")
                return set()
            return tokens
        except Exception as e:
            logger.warning("Failed to read assistant capture opt-in: %s", e, exc_info=True)
            return set()

    @staticmethod
    def _wants_capture(recipe: Any) -> bool:
        try:
            if isinstance(recipe, str):
                recipe = json.loads(recipe)
            return (
                recipe.get('kind') == 'analysis'
                and recipe.get('analysis') == 'movement'
                and recipe.get('schedule') == 'interval'
                and type(recipe.get('retention')) is int
                and recipe['retention'] > 0
            )
        except (ValueError, AttributeError):
            return False

    # ===== Watchlist Management =====
    
    async def _watchlist_refresh_loop(self):
        """Periodically refresh subscriptions based on watchlist."""
        while self.running:
            try:
                await self._refresh_subscriptions()
                await asyncio.sleep(self.refresh_seconds)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Error in watchlist refresh loop: {e}", exc_info=True)
                await asyncio.sleep(self.refresh_seconds)
    
    async def _refresh_subscriptions(self):
        """Refresh runtime subscriptions based on current watchlist and external owners."""
        async with self._subscription_lock:
            try:
                desired_tokens = await self._get_watchlist_tokens()
                desired_tokens.update(await self._get_alert_tokens())
                desired_tokens.update(self._external_tokens())
                capture_tokens = await self._get_capture_tokens()
                capture_only = capture_tokens - desired_tokens
                combined = desired_tokens | capture_only
                if combined or self._runtime_has_subscriptions:
                    try:
                        await self._sync_market_runtime_subscriptions(combined)
                    except httpx.HTTPError:
                        if not capture_only:
                            raise
                        # Optional capture must never block watchlist or alert tokens.
                        capture_tokens, capture_only, combined = set(), set(), desired_tokens
                        await self._sync_market_runtime_subscriptions(combined)
                # A forming bar for a dropped token would be stale if it returned.
                for token in self._capture_tokens - combined:
                    for interval in SUPPORTED_INTERVALS:
                        self.candle_states.pop((token, interval), None)
                self._capture_tokens = capture_tokens
                self._capture_only = capture_only
                self.subscribed_tokens = combined
                self.stats['last_subscription_refresh'] = datetime.now(timezone.utc).isoformat()

            except Exception as e:
                logger.error(f"Error refreshing subscriptions: {e}", exc_info=True)

    async def _sync_market_runtime_subscriptions(self, desired_tokens: Set[int]):
        """Sync current desired tokens to the market-runtime using full mode."""
        if not self.owner_id:
            return
        if not desired_tokens and not self._runtime_has_subscriptions:
            return
        client = await get_market_runtime_client()
        payload = {int(token): "full" for token in desired_tokens}
        try:
            await client.set_owner_subscriptions(self.owner_id, payload)
            self._runtime_has_subscriptions = bool(desired_tokens)
            token_count = len(desired_tokens)
            if self._last_logged_subscription_count != token_count:
                logger.info("Runtime candle subscriptions synced: %s tokens", token_count)
                self._last_logged_subscription_count = token_count
        except httpx.HTTPError as e:
            logger.error("Failed to sync candle subscriptions to market-runtime: %s", e, exc_info=True)
            raise
    
    async def _get_watchlist_tokens(self) -> Set[int]:
        """Fetch instrument tokens from user watchlists."""
        try:
            db_session = next(get_db())
            try:
                if self.owner_scope == "all":
                    stmt = text("SELECT DISTINCT instrument_token FROM public.user_watchlists")
                    results = db_session.execute(stmt).fetchall()
                else:
                    stmt = text("SELECT instrument_token FROM public.user_watchlists WHERE owner_id = :owner_id")
                    results = db_session.execute(stmt, {"owner_id": self.owner_scope}).fetchall()
                
                return {row[0] for row in results}
            finally:
                db_session.close()
        except Exception as e:
            logger.error(f"Failed to fetch watchlist tokens: {e}", exc_info=True)
            return set()

    async def _get_alert_tokens(self) -> Set[int]:
        """Broker tokens that ACTIVE alert subscriptions need candles for.

        The alerts worker subscribes instruments under its own market-runtime
        owner, but the aggregator builds candles only for the tokens it tracks
        — and its original source was ``user_watchlists`` (plus in-process
        external tokens, which nothing sets for the alerts path). Those two
        sources are disjoint, so a candle-close workflow evaluated nothing at
        all in production: no history in ``historical_candles`` and no live
        completion ever published. Reading the platform's OWN active
        subscriptions (rather than requiring an operator to mirror them into a
        watchlist by hand) is what makes candle-close conditions — including
        every Phase 4 breadth/advanced condition, which validation restricts to
        that clock — actually run.

        Only stages declared with ``clock: candle_close`` are included: an
        LTP-only subscription needs no candle, and subscribing tokens nobody
        reads would waste market-data quota.

        Best-effort by construction: this runs on the aggregator's refresh
        loop, so any failure returns what it resolved rather than raising.
        """
        try:
            from backend.broker_api.instruments.catalog import (
                CatalogUnavailableError,
                InstrumentCatalog,
                InstrumentNotFoundError,
            )
            from backend.workflows.parser import parse_workflow_dict

            db_session = next(get_db())
            try:
                # Unqualified names, like the ORM models: PostgreSQL resolves
                # them through search_path, which keeps the query working for a
                # non-public schema too.
                rows = db_session.execute(text(
                    """
                    SELECT DISTINCT s.revision_id, s.instrument_key, r.document
                    FROM alert_subscriptions s
                    JOIN workflow_revisions r ON r.id = s.revision_id
                    JOIN workflows w ON w.id = r.workflow_id
                    WHERE s.state = 'active'
                      AND r.status = 'active'
                      AND w.archived_at IS NULL
                    """
                )).fetchall()
            finally:
                db_session.close()

            # Parse each revision once, and only keep instruments whose stage
            # is actually dispatched on the candle clock.
            candle_keys_by_revision: Dict[str, Set[str]] = {}
            keys: Set[str] = set()
            for revision_id, instrument_key, document in rows:
                revision_key = str(revision_id)
                cached = candle_keys_by_revision.get(revision_key)
                if cached is None:
                    cached = set()
                    try:
                        payload = document
                        if isinstance(payload, str):
                            # A JSON column read through raw SQL comes back as
                            # text on SQLite (PostgreSQL decodes jsonb for us).
                            payload = json.loads(payload) if payload.strip() else {}
                        parsed = parse_workflow_dict(payload or {})
                        cached = {
                            stage.id for stage in parsed.stages
                            if stage.clock == "candle_close"
                        }
                    except Exception:
                        cached = set()
                    candle_keys_by_revision[revision_key] = cached
                if not cached:
                    continue
                keys.add(str(instrument_key))

            if not keys:
                return set()

            catalog = InstrumentCatalog()
            tokens: Set[int] = set()
            for key in sorted(keys):
                try:
                    descriptor = catalog.resolve_public_key(key)
                except (CatalogUnavailableError, InstrumentNotFoundError):
                    # A key that is not in the catalog has no token to track.
                    continue
                except Exception:
                    # Unexpected failures stay non-fatal (one bad key must not
                    # drop every candle), but they are LOGGED: a silent `pass`
                    # here is how this whole path stayed invisible before.
                    logger.warning(
                        "candle token lookup failed for %s", key, exc_info=True
                    )
                    continue
                token = descriptor.broker_token
                if isinstance(token, int) and token > 0:
                    tokens.add(token)
                else:
                    logger.warning(
                        "catalog returned no broker token for %s", key
                    )
            return tokens
        except Exception as e:
            logger.error(f"Failed to fetch active alert candle tokens: {e}", exc_info=True)
            return set()

    def _external_tokens(self) -> Set[int]:
        tokens: Set[int] = set()
        for owner_tokens in self.external_token_sources.values():
            tokens.update(int(token) for token in owner_tokens)
        return tokens


# Global singleton instance
_aggregator_instance: Optional[CandleAggregator] = None


def get_aggregator(api_key: str, tick_source=None) -> CandleAggregator:
    """Get or create the global aggregator instance."""
    global _aggregator_instance
    if _aggregator_instance is None:
        _aggregator_instance = CandleAggregator(api_key, tick_source=tick_source)
    elif tick_source is not None:
        _aggregator_instance.tick_source = tick_source
    return _aggregator_instance
