from __future__ import annotations

import asyncio
import gc
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from functools import partial
from typing import Any, Dict, Optional

from fastapi import FastAPI
from sqlalchemy import text

from backend.api.repositories.algo_worker_repo import (
    WORKER_RUN_STALE_ACTION_SECONDS,
    WORKER_SESSION_CLAIM_WITHOUT_HEARTBEAT_SECONDS,
)
from backend.app.background import (
    _account_ingest_loop,
    _strategy_schedule_loop,
    _trading_readiness_loop,
    _bracket_executor_loop,
    _expiry_watch_loop,
    _worker_protection_loop,
    _worker_runtime_recovery_exit_loop,
    _worker_runtime_recovery_runs_loop,
    ensure_attribution_state,
    start_reduction_recovery,
    stop_reduction_recovery,
)
from backend.app.schedulers import daily_token_ready, _schedule_daily_token_refresh, _schedule_exchange_calendar_refresh, _schedule_fundamentals_nightly_refresh, _schedule_monthly_index_refresh
from backend.broker_api.broker_api import (
    run_headless_login_and_persist_system_token,
    schedule_daily_instruments_update,
)
from backend.broker_api.instruments.index_ingestion import refresh_live_metrics_for_indices
from backend.broker_api.instruments.instruments_repository import InstrumentsRepository
from backend.broker_api.orders import order_event_runtime, realtime_positions_service, refresh_processing_stuck_rows
from backend.broker_api.orders import admission as write_admission
from backend.broker_api.orders.order_runtime import order_loop_interval, order_session_open
from backend.broker_api.orders.writer import connect_writer_database, kite_writer
from backend.broker_api.session.kite_auth import API_KEY, login_headless
from backend.broker_api.session.kite_session import KiteSession, build_kite_client, get_system_access_token, make_account_id, rotate_broker_access_token
from backend.broker_api.orders.market_runtime_client import MarketDataRuntime, market_runtime_enabled
from backend.platform.order_alerts import OrderAlertListener, feed_broker_order_book, order_alerts_enabled
from backend.broker_api.options.options_greeks import prewarm_options_engine
from backend.shared.runtime_stats import run_stats_sampler
from backend.app.database import DATABASE_URL, SessionLocal, database as async_db, get_db_connection
from backend.journaling.runtime import JournalRuntimeWorker
from backend.journaling.service import JournalService
from backend.app.monitor import heartbeat, set_component_status, set_meta
from backend.broker_api.market.daily_candle_finalization import schedule_daily_candle_finalization

logger = logging.getLogger(__name__)
market_data_runtime: MarketDataRuntime | None = None

def run_schema_migrations() -> None:
    conn = None
    try:
        conn = get_db_connection()
        logging.info("Schema migrations ensured.")
    except Exception as e:
        logging.error("Schema migration failed: %s", e, exc_info=True)
        raise
    finally:
        if conn:
            try:
                conn.close()
            except Exception:
                pass

async def start_live_outcome_consumer(app: FastAPI) -> Optional[asyncio.Task]:
    """Start the hosted LIVE outcome consumer, or record that it is disabled.

    ``HOSTED_LIVE_ENABLED`` defaults to false, and with it off NOTHING starts: a
    live-disabled deployment performs no live polling and no live writes. When it
    is on, the loop runs as a supervised background task whose health snapshot is
    published through the ordinary component-status surface, so a degraded
    consumer is visible rather than silent.
    """
    try:
        from backend.strategies.live_ingestion import LiveOutcomeConsumer
        from backend.strategies.live_settings import hosted_live_enabled

        if not hosted_live_enabled():
            app.state.live_outcome_consumer = None
            app.state.live_outcome_task = None
            set_component_status(
                "live_outcome_consumer",
                "disabled",
                detail="HOSTED_LIVE_ENABLED is false (hosted live execution disabled)",
            )
            return None

        # The shared sequence release pass is the SAME production executor the
        # public execute route uses, so a withheld dependent leg is released
        # through exactly one implementation (authority, approval, admission,
        # reservation and the lane's own release rule all re-checked there).
        #
        # Phase 2: the releaser is constructed WITH the governed authorization
        # reader. A dependent release re-derives the authority of the request that
        # started the plan - mode, grant, version, source, policy and attempt -
        # inside the release claim transaction, so a revocation (or a switch back
        # to manual mode) between two legs prevents the second submission.
        from backend.strategies.execution_requests import ExecutionRequestService
        from backend.strategies.live_service import LivePlanExecutor, enabled_live_lanes

        # The C2 per-lane allowlist is read here too, so STARTUP (not only the
        # first admitted plan) reports which lanes this deployment will open for
        # new exposure - and an unknown name in ``HOSTED_LIVE_LANES`` warns and is
        # ignored instead of passing unnoticed. The reader is per call, so an env
        # change plus a restart takes effect.
        logger.info(
            "hosted live lanes open for new exposure: %s",
            ",".join(enabled_live_lanes()) or "(none)",
        )

        factory = getattr(app.state, "strategies_session_factory", None)
        if factory is None:
            factory = SessionLocal
        releaser = LivePlanExecutor(
            session_factory=factory,
            authorization=ExecutionRequestService(factory),
        )
        consumer = LiveOutcomeConsumer(sequence_releaser=releaser.release_sequence)
        app.state.live_outcome_consumer = consumer
        app.state.live_sequence_executor = releaser

        def _live_health(snapshot: dict) -> None:
            set_component_status(
                "live_outcome_consumer",
                str(snapshot.get("state") or "unknown"),
                detail=str(snapshot.get("last_error") or "") or None,
                meta={
                    "interval_seconds": consumer.interval_seconds,
                    "resolved_total": snapshot.get("resolved_total"),
                    "partial_total": snapshot.get("partial_total"),
                    "repair_required_total": snapshot.get("repair_required_total"),
                    "pending_observed": snapshot.get("pending_observed"),
                    "last_poll_at": snapshot.get("last_poll_at"),
                },
            )

        task = asyncio.create_task(consumer.run_forever(health_sink=_live_health))
        app.state.live_outcome_task = task
        set_component_status(
            "live_outcome_consumer",
            "starting",
            detail="Hosted live outcome consumer started",
        )
        return task
    except Exception as exc:  # noqa: BLE001 - a broken consumer must not break startup
        logging.error("Failed to start hosted live outcome consumer: %s", exc, exc_info=True)
        set_component_status("live_outcome_consumer", "degraded", detail=str(exc))
        return None


def ensure_governed_execution_state(app: FastAPI) -> None:
    """Wire the shared plan pipeline into app state (idempotent).

    The operator routes and the background dispatcher must take the SAME path
    from a frozen plan to an execution, so the pipeline is built once here from
    the app's session factory and executors. Injected state wins, so a test can
    supply SQLite-backed collaborators.
    """
    if getattr(app.state, "plan_execution_pipeline", None) is not None:
        return
    from backend.strategies.admission import AdmissionService
    from backend.strategies.approvals import ApprovalService
    from backend.strategies.execution import PaperPlanExecutor
    from backend.strategies.execution_requests import ExecutionRequestService
    from backend.strategies.live_service import LivePlanExecutor
    from backend.strategies.plan_pipeline import PlanExecutionPipeline
    from backend.strategies.proposals import ProposalStore
    from backend.strategies.reservations import ReservationLedger

    factory = getattr(app.state, "strategies_session_factory", None) or SessionLocal

    def _live_executor() -> Any:
        def _option_chain_reader(plan: dict) -> dict:
            from backend.options.api.market_router import get_options_session_manager
            from backend.options.market.service import OptionsMarketService

            resolved = plan.get("resolved_plan") or {}
            manager = get_options_session_manager(app)
            return OptionsMarketService(manager).get_chain(
                str(resolved.get("underlying") or ""),
                str(resolved.get("expiry") or ""),
            )

        return LivePlanExecutor(
            session_factory=factory,
            authorization=ExecutionRequestService(factory),
            option_chain_reader=_option_chain_reader,
        )

    def _paper_executor() -> Any:
        return PaperPlanExecutor(
            session_factory=factory,
            paper_service=getattr(app.state, "paper_runtime_service", None),
        )

    app.state.plan_execution_pipeline = PlanExecutionPipeline(
        factory,
        proposal_store=ProposalStore(session_factory=factory),
        admission_service=AdmissionService(session_factory=factory),
        reservation_ledger=ReservationLedger(session_factory=factory),
        approval_service=ApprovalService(session_factory=factory),
        paper_executor_factory=_paper_executor,
        live_executor_factory=_live_executor,
    )


async def start_hosted_execution_dispatcher(app: FastAPI) -> Optional[asyncio.Task]:
    """Start the bounded governed-execution dispatcher, or record it as disabled.

    Phase 2 queues durable execution requests: an owner approval or a matching
    autonomous grant marks work ready, and THIS loop is what turns it into an
    execution through the shared pipeline. ``HOSTED_EXECUTION_DISPATCH_ENABLED``
    (default on) is the deployment switch; the health snapshot is published
    through the ordinary component-status surface so a degraded dispatcher is
    visible rather than silent.
    """
    try:
        from backend.strategies.execution_dispatcher import (
            HostedExecutionDispatcher,
            hosted_execution_dispatch_enabled,
        )
        from backend.strategies.execution_requests import ExecutionRequestService

        factory = getattr(app.state, "strategies_session_factory", None)
        if factory is None:
            factory = SessionLocal
        pipeline = app.state.plan_execution_pipeline
        dispatcher = HostedExecutionDispatcher(
            factory,
            service=ExecutionRequestService(factory, pipeline=pipeline),
        )
        app.state.hosted_execution_dispatcher = dispatcher
        app.state.notify_execution_work_ready = dispatcher.notify_work_ready

        def _dispatcher_health(snapshot: dict) -> None:
            set_component_status(
                "hosted_execution_dispatcher",
                str(snapshot.get("state") or "unknown"),
                detail=str(snapshot.get("last_error") or "") or None,
                meta={
                    "interval_seconds": snapshot.get("interval_seconds"),
                    "enabled": snapshot.get("enabled"),
                    "last_pass_at": snapshot.get("last_pass_at"),
                    "last_counts": snapshot.get("last_counts"),
                },
            )

        if not hosted_execution_dispatch_enabled():
            app.state.hosted_execution_dispatcher_task = None
            set_component_status(
                "hosted_execution_dispatcher",
                "disabled",
                detail="Hosted execution dispatch disabled by HOSTED_EXECUTION_DISPATCH_ENABLED",
            )
            return None
        task = asyncio.create_task(dispatcher.run_forever(health_sink=_dispatcher_health))
        app.state.hosted_execution_dispatcher_task = task
        set_component_status(
            "hosted_execution_dispatcher",
            "starting",
            detail="Hosted execution dispatcher started",
        )
        return task
    except Exception as exc:  # noqa: BLE001 - a broken dispatcher must not break startup
        logging.error(
            "Failed to start hosted execution dispatcher: %s", exc, exc_info=True
        )
        set_component_status("hosted_execution_dispatcher", "degraded", detail=str(exc))
        return None


async def stop_hosted_execution_dispatcher(app: FastAPI) -> None:
    """Cancel the dispatcher task and wait for it, so shutdown is deterministic."""
    task = getattr(app.state, "hosted_execution_dispatcher_task", None)
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - shutdown continues regardless
        pass
    app.state.hosted_execution_dispatcher_task = None


async def stop_live_outcome_consumer(app: FastAPI) -> None:
    """Cancel the consumer task and wait for it, so shutdown is deterministic."""
    task = getattr(app.state, "live_outcome_task", None)
    if task is None:
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception:  # noqa: BLE001 - shutdown continues regardless
        pass
    app.state.live_outcome_task = None


async def autostart_option_sessions(
    app: FastAPI,
    market_data_runtime: MarketDataRuntime,
    *,
    manager=None,
) -> Dict[str, Any]:
    """Create the options session manager and auto-start configured underlyings.

    A live option plan freezes against the live chain, so a session must exist
    without waiting for an operator ``POST /api/options/sessions``. Each
    underlying is independent: one failure is logged and never blocks the others
    or startup. Returns the started/failed names for status reporting.
    """
    from backend.broker_api.options.options_sessions import (
        OptionsSessionManager,
    )
    from backend.platform.options_settings import read_options_settings

    if manager is None:
        manager = OptionsSessionManager(
            market_data_runtime,
            InstrumentsRepository(db=SessionLocal),
            session_factory=SessionLocal,
        )
    app.state.options_session_manager = manager

    started: list[str] = []
    failed: list[str] = []
    settings = read_options_settings()
    apply_settings = getattr(manager, "apply_settings", None)
    if callable(apply_settings):
        outcomes = await apply_settings(settings)
        for underlying in settings.always_on:
            (started if outcomes.get(underlying) else failed).append(underlying)
    else:
        for underlying in settings.always_on:
            try:
                ok = await manager.ensure_session(underlying)
            except Exception as exc:  # noqa: BLE001 - one bad underlying must not stop the rest
                ok = False
                logging.warning(
                    "Options session autostart failed for %s: %s",
                    underlying,
                    exc,
                    exc_info=True,
                )
            (started if ok else failed).append(underlying)
    return {"started": started, "failed": failed}


async def _paper_broker_ltp_fallback(exchange: str, tradingsymbol: str) -> Optional[float]:
    """Fresh broker LTP for a paper order with no tick and no cached price.

    Reuses the same system Kite session and LTP path as the worker/SDK quotes
    route (``WorkerMarketDataService._get_broker_quotes``, which falls through to
    ``kite.quote``) so a hosted paper MARKET order still prices when the tick
    cache has nothing. Blocking work runs off the event loop; the paper service
    bounds the whole call with ``LTP_FALLBACK_TIMEOUT_SECONDS``.
    """

    def _fetch() -> Optional[float]:
        db = SessionLocal()
        try:
            access_token = get_system_access_token(db)
        finally:
            db.close()
        if not access_token:
            return None
        kite = build_kite_client(access_token, session_id="system")
        instrument = f"{str(exchange).strip()}:{str(tradingsymbol).strip()}"
        payload = (kite.quote([instrument]) or {}).get(instrument) or {}
        price = payload.get("last_price")
        return float(price) if price is not None else None

    try:
        return await asyncio.to_thread(_fetch)
    except Exception:
        logger.warning("Paper LTP fallback failed for %s:%s", exchange, tradingsymbol, exc_info=True)
        return None


def _kite_writer_health(owned: bool) -> None:
    set_component_status(
        "kite_writer",
        "healthy" if owned else "degraded",
        detail="Kite writer lock held" if owned else "Kite writer lock unavailable",
        meta={"interval_seconds": 10},
    )


@asynccontextmanager
async def combined_lifespan(app: FastAPI):
    try:
        async with _app_lifespan(app):
            yield
    finally:
        await stop_reduction_recovery(app)
        await kite_writer.stop()
        set_component_status("kite_writer", "stopped", detail="Kite writer stopped")


@asynccontextmanager
async def _app_lifespan(app: FastAPI):
    global market_data_runtime
    # Perform headless login at startup and store the KiteConnect instance
    token_watcher_task = None
    scheduler_task = None
    daily_instruments_refresh_task = None
    index_refresh_task = None
    calendar_refresh_task = None
    strategy_schedule_task = None
    fundamentals_sync_task = None
    daily_candle_finalization_task = None
    order_runtime_task = None
    positions_runtime_task = None
    worker_protection_task = None
    expiry_watch_task = None
    worker_runtime_stale_recovery_task = None
    worker_runtime_exiting_recovery_task = None
    bracket_executor_task = None
    journal_runtime_worker = None
    alerts_components = None
    alerts_stop = None
    alerts_task = None
    loop_lag_stop = None
    loop_lag_task = None
    trading_readiness_task = None
    set_component_status("app", "starting", detail="Application startup in progress")
    try:
        # Ensure the schema is applied before any other database operations
        run_schema_migrations()
        kite_writer.start(
            partial(connect_writer_database, DATABASE_URL),
            on_ownership=_kite_writer_health,
            before_ownership=lambda conn: write_admission.recover_pending(conn, SessionLocal),
        )
        # Hosted-strategy decisions join the auto-journal in the app process.
        from backend.strategies import journal_bridge

        journal_bridge.set_recorder(journal_bridge.JournalDecisionRecorder())
        try:
            prewarmed = await asyncio.to_thread(prewarm_options_engine)
            if prewarmed:
                logging.info("Options Black-76/IV kernels prewarmed successfully.")
                set_component_status("options_math_engine", "healthy", detail="Black-76/IV kernels prewarmed")
            else:
                set_component_status("options_math_engine", "degraded", detail="Black-76/IV kernel prewarm returned false")
        except Exception as e:
            logging.warning("Options math engine prewarm failed; continuing startup: %s", e, exc_info=True)
            set_component_status("options_math_engine", "degraded", detail=str(e))
        # Determine system access_token from DB; validate and fallback to headless login
        at = None
        kite = None
        db = None
        startup_status = "healthy"
        startup_detail = "Application startup complete"
        try:
            db = SessionLocal()
            # Prefer explicit "system" session_id token
            system_at = get_system_access_token(db)
            if system_at:
                kite = build_kite_client(system_at, session_id="system")
                at = system_at
                try:
                    # Lightweight validation
                    profile = await asyncio.to_thread(kite.profile)
                    broker_user_id = str((profile or {}).get("user_id") or "").strip() or None
                    if broker_user_id:
                        rotate_broker_access_token(db, at, broker_user_id=broker_user_id)
                        db.commit()
                    logging.info("Using system access_token from DB (..%s)", at[-6:] if isinstance(at, str) else "")
                    set_meta("daily_broker_login", {
                        "mode": "startup_existing_token",
                        "last_success_at": datetime.utcnow().isoformat(),
                        "token_suffix": at[-6:] if isinstance(at, str) else "",
                        "status": "healthy",
                    })
                    set_component_status("broker_bootstrap", "healthy", detail="Validated persisted system broker token")
                except Exception as e:
                    logging.warning("System token validation failed (..%s); performing headless login: %s", (at[-6:] if isinstance(at, str) else ""), e)
                    _kite, at = login_headless()
                    kite = build_kite_client(at, session_id="system")
                    profile = await asyncio.to_thread(kite.profile)
                    broker_user_id = str((profile or {}).get("user_id") or "").strip() or None
                    rotate_broker_access_token(db, at, broker_user_id=broker_user_id)
                    db.commit()
                    logging.info("Refreshed system access_token via headless login (..%s)", at[-6:] if isinstance(at, str) else "")
                    set_meta("daily_broker_login", {
                        "mode": "startup_refresh",
                        "last_success_at": datetime.utcnow().isoformat(),
                        "token_suffix": at[-6:] if isinstance(at, str) else "",
                        "status": "healthy",
                    })
                    set_component_status("broker_bootstrap", "healthy", detail="Refreshed expired system broker token at startup")
            else:
                # No system token; perform headless login and persist
                _kite, at = login_headless()
                kite = build_kite_client(at, session_id="system")
                profile = await asyncio.to_thread(kite.profile)
                broker_user_id = str((profile or {}).get("user_id") or "").strip() or None
                rotate_broker_access_token(db, at, broker_user_id=broker_user_id)
                db.commit()
                logging.info("Obtained system access_token via headless login (..%s)", at[-6:] if isinstance(at, str) else "")
                set_meta("daily_broker_login", {
                    "mode": "startup_new_login",
                    "last_success_at": datetime.utcnow().isoformat(),
                    "token_suffix": at[-6:] if isinstance(at, str) else "",
                    "status": "healthy",
                })
                set_component_status("broker_bootstrap", "healthy", detail="Performed startup broker login and persisted system token")
        finally:
            try:
                if db:
                    db.close()
            except Exception:
                pass

        app.state.journal_service = JournalService()
        journal_runtime_worker = JournalRuntimeWorker(service=app.state.journal_service)
        await journal_runtime_worker.start()
        app.state.journal_runtime_worker = journal_runtime_worker
        set_component_status("journal_runtime", "healthy", detail="Trading journal runtime worker started")

        # Ensure async DB is connected (required for Meilisearch reindex and other async ops)
        try:
            # Check if 'is_connected' property exists (databases < 0.8.0) or just connect
            # 'databases' library usually handles idempotency of connect()
            if not async_db.is_connected:
                await async_db.connect()
                logging.info("Async database connected.")
        except Exception as e:
             logging.error(f"Failed to connect to async database: {e}")

        if not market_runtime_enabled():
            raise RuntimeError("MARKET_RUNTIME_ENABLED must be true because the Go market-runtime is the only websocket owner")

        logging.info("Initializing Go market runtime bridge...")
        market_data_runtime = MarketDataRuntime(realtime_positions_service=realtime_positions_service)
        await market_data_runtime.start()
        app.state.market_data_runtime = market_data_runtime
        if order_alerts_enabled():
            order_alert_listener = OrderAlertListener()
            app.state.order_alert_listener = order_alert_listener
            app.state.order_alert_unsubscribe = market_data_runtime.add_order_update_listener(
                order_alert_listener
            )
        else:
            app.state.order_alert_unsubscribe = None
        runtime_status = dict(getattr(market_data_runtime, "runtime_status", {}) or {})
        set_component_status(
            "market_runtime",
            runtime_status.get("status", "healthy"),
            detail="Go market runtime bridge started",
            meta={
                "active_shards": runtime_status.get("active_shards"),
                "effective_tokens": runtime_status.get("effective_tokens"),
                **market_data_runtime.tick_status_meta(),
            },
        )

        from backend.app.loop_lag import ActivityTracker, LoopLagWatchdog

        alerts_activity = ActivityTracker()
        embedded_alerts = os.environ.get("ALERTS_EMBEDDED", "true").strip().lower() in {
            "1", "true", "yes", "on",
        }
        if embedded_alerts:
            try:
                from backend.app.database import engine as app_engine
                from backend.workflows.worker_entry import (
                    build_alerts_components,
                    run_alerts,
                )

                alerts_components = await build_alerts_components(
                    engine=app_engine,
                    session_factory=SessionLocal,
                    tick_source=market_data_runtime,
                    embedded=True,
                    activity_tracker=alerts_activity,
                )
                alerts_stop = asyncio.Event()
                alerts_task = asyncio.create_task(
                    run_alerts(alerts_components, alerts_stop),
                    name="embedded-alerts-runtime",
                )
                app.state.alerts_components = alerts_components
                app.state.alerts_task = alerts_task
            except Exception as exc:  # noqa: BLE001 - alerts never breaks app startup
                logging.error("Embedded alerts startup failed: %s", exc, exc_info=True)
                set_component_status("alerts", "degraded", detail=str(exc))
        else:
            set_component_status(
                "alerts", "disabled", detail="ALERTS_EMBEDDED is false"
            )

        def _pause_alert_screeners(seconds: float) -> None:
            scheduler = getattr(alerts_components, "screener_scheduler", None)
            if scheduler is not None:
                scheduler.pause_for(seconds)

        loop_lag_stop = asyncio.Event()
        loop_lag_task = asyncio.create_task(
            LoopLagWatchdog(
                activity_tracker=alerts_activity,
                pause_screeners=_pause_alert_screeners,
            ).run(loop_lag_stop),
            name="app-loop-lag-watchdog",
        )
        app.state.loop_lag_task = loop_lag_task

        # Option-chain sessions are created eagerly and the configured
        # underlyings auto-started, so a live option plan has a chain to freeze
        # against without waiting for an operator POST. This must never block
        # startup: a missing instrument catalog or broker session is a warning.
        try:
            autostarted = await autostart_option_sessions(app, market_data_runtime)
            set_component_status(
                "options_sessions",
                "healthy" if not autostarted["failed"] else "degraded",
                detail=(
                    "Autostarted option sessions: "
                    + (", ".join(autostarted["started"]) or "(none)")
                ),
                meta=autostarted,
            )
        except Exception as exc:  # noqa: BLE001 - autostart must never break startup
            logging.warning(
                "Options session autostart unavailable; continuing startup: %s",
                exc,
                exc_info=True,
            )
            set_component_status("options_sessions", "degraded", detail=str(exc))

        async def _order_runtime_worker():
            last_reconcile_monotonic = 0.0
            # kite.orders() for the REST order-alert fallback: bounded, not every loop.
            last_order_book_poll_monotonic = 0.0
            try:
                order_book_poll_seconds = max(1.0, float(os.getenv("ORDER_ALERT_POLL_SECONDS", "5")))
            except ValueError:
                order_book_poll_seconds = 5.0
            startup_recovered = False
            cached_token = at
            kite_client = build_kite_client(cached_token, session_id="system")
            set_component_status("order_runtime_worker", "healthy", detail="Order runtime worker started")
            while True:
                try:
                    if not startup_recovered:
                        await refresh_processing_stuck_rows()
                        startup_recovered = True
                    poll_seconds, reconcile_seconds = order_loop_interval(
                        datetime.now(timezone.utc), session_open_fn=order_session_open
                    )

                    def read_poll_account():
                        with SessionLocal() as db:
                            system = db.query(KiteSession).filter_by(session_id="system").first()
                            account = make_account_id(getattr(system, "broker_user_id", None))
                            token = getattr(system, "access_token", None)
                            has_claims = bool(account and write_admission.has_open_claims(db, account))
                            return token, account, has_claims

                    current_token, account_id, has_claims = await asyncio.to_thread(read_poll_account)
                    await asyncio.sleep(min(poll_seconds, order_book_poll_seconds) if has_claims else poll_seconds)
                    # Read the token and account together after sleeping, so a token rotation or
                    # an account change cannot mislabel this snapshot.
                    current_token, account_id, _ = await asyncio.to_thread(read_poll_account)
                    if current_token and current_token != cached_token:
                        kite_client = build_kite_client(current_token, session_id="system")
                        cached_token = current_token

                    poll_now = asyncio.get_running_loop().time()
                    if current_token and account_id and poll_now - last_order_book_poll_monotonic >= order_book_poll_seconds:
                        last_order_book_poll_monotonic = poll_now
                        try:
                            broker_order_book = await asyncio.to_thread(kite_client.orders)
                            await order_event_runtime.ingest_order_book(account_id, broker_order_book)
                        except Exception:
                            logging.warning("REST order book poll failed", exc_info=True)
                        else:
                            listener = getattr(app.state, "order_alert_listener", None)
                            if listener is not None:
                                try:
                                    feed_broker_order_book(listener, broker_order_book)
                                except Exception:
                                    logging.warning("REST order alert feed failed", exc_info=True)

                    processed = await order_event_runtime.process_pending_events(batch_size=100)
                    synced = await order_event_runtime.sync_dirty_orders(
                        kite_client, realtime_positions_service, batch_size=25, account_id=account_id,
                    ) if current_token and account_id else 0

                    now_monotonic = asyncio.get_running_loop().time()
                    if current_token and account_id and (now_monotonic - last_reconcile_monotonic) >= reconcile_seconds:
                        await realtime_positions_service.reconcile_account_positions(kite_client, account_id, corr_id="periodic_reconcile")
                        last_reconcile_monotonic = now_monotonic

                    heartbeat(
                        "order_runtime_worker",
                        detail="Processed canonical order events and synced dirty orders",
                        meta={
                            "processed_events": processed,
                            "synced_orders": synced,
                            "poll_seconds": poll_seconds,
                            "reconcile_seconds": reconcile_seconds,
                            "account_id": account_id,
                        },
                    )
                except asyncio.CancelledError:
                    set_component_status("order_runtime_worker", "stopped", detail="Order runtime worker cancelled")
                    break
                except Exception as exc:
                    logging.error("Order runtime worker error: %s", exc, exc_info=True)
                    set_component_status("order_runtime_worker", "degraded", detail=str(exc))

        order_runtime_task = asyncio.create_task(_order_runtime_worker())

        async def _positions_runtime_subscription_worker():
            owner_id = "backend:realtime-positions"
            poll_seconds = max(5.0, float(os.getenv("POSITIONS_RUNTIME_SUBS_POLL_SECONDS", "10")))
            set_component_status("positions_runtime_subscriptions", "healthy", detail="Syncing runtime subscriptions for active positions")
            while True:
                try:
                    db = SessionLocal()
                    try:
                        rows = db.execute(
                            text(
                                """
                                SELECT DISTINCT instrument_token
                                FROM account_positions
                                WHERE net_quantity <> 0
                                  AND instrument_token IS NOT NULL
                                """
                            )
                        ).fetchall()
                    finally:
                        db.close()

                    subscriptions = {int(row[0]): "ltp" for row in rows if row and row[0] is not None}
                    try:
                        from backend.api.services.protection_runtime import (
                            collect_worker_option_protection_subscription_tokens,
                        )

                        option_tokens = await collect_worker_option_protection_subscription_tokens(
                            getattr(app.state, "algo_worker_repository", None)
                        )
                        subscriptions.update({int(token): "ltp" for token in option_tokens})
                    except Exception:
                        logging.exception("Failed to enumerate option protection runtime subscriptions")
                    if subscriptions:
                        await market_data_runtime.set_owner_subscriptions(owner_id, subscriptions)
                    else:
                        await market_data_runtime.delete_owner(owner_id)

                    heartbeat(
                        "positions_runtime_subscriptions",
                        detail="Synced runtime subscriptions for active positions",
                        meta={"tracked_tokens": len(subscriptions), "poll_seconds": poll_seconds},
                    )
                    await asyncio.sleep(poll_seconds)
                except asyncio.CancelledError:
                    set_component_status("positions_runtime_subscriptions", "stopped", detail="Positions runtime subscription worker cancelled")
                    break
                except Exception as exc:
                    logging.error("Positions runtime subscription worker error: %s", exc, exc_info=True)
                    set_component_status("positions_runtime_subscriptions", "degraded", detail=str(exc))
                    await asyncio.sleep(poll_seconds)

        positions_runtime_task = asyncio.create_task(_positions_runtime_subscription_worker())

        async def _system_token_watcher():
            poll_seconds = int(os.getenv("SYSTEM_TOKEN_POLL_SEC", "45"))
            last_token = at
            set_component_status("system_token_watcher", "healthy", detail="Watching for system token changes")
            while True:
                try:
                    await asyncio.sleep(max(30, min(poll_seconds, 60)))
                    heartbeat("system_token_watcher", detail="Polling for token changes", meta={"poll_seconds": poll_seconds})
                    _db = SessionLocal()
                    try:
                        new_token = get_system_access_token(_db)
                    finally:
                        _db.close()
                    if new_token and new_token != last_token:
                        old_fp = (last_token[-6:] if isinstance(last_token, str) else "")
                        new_fp = (new_token[-6:] if isinstance(new_token, str) else "")
                        logging.info("System token change detected; market runtime will rotate from DB token (..%s -> ..%s)", old_fp, new_fp)
                        set_component_status("market_runtime", "healthy", detail="Market runtime observing rotated system token", meta={"token_suffix": new_fp})
                        last_token = new_token
                except asyncio.CancelledError:
                    set_component_status("system_token_watcher", "stopped", detail="Token watcher cancelled")
                    break
                except Exception as e:
                    logging.error("Token watcher error: %s", e, exc_info=True)
                    set_component_status("system_token_watcher", "degraded", detail=str(e))
                    # Continue watching
                    continue

        token_watcher_task = asyncio.create_task(_system_token_watcher())
        # Initialize daily token gate in app state and start scheduler
        app.state.daily_token_ready = daily_token_ready
        if not daily_token_ready.is_set():
            daily_token_ready.set()
        logging.info("[GATE] Initialized and open at startup (will close at next 08:00 IST)")
        set_meta("daily_token_gate", {"ready": True, "last_changed_at": datetime.utcnow().isoformat()})
        scheduler_task = asyncio.create_task(_schedule_daily_token_refresh())
        daily_instruments_refresh_task = asyncio.create_task(schedule_daily_instruments_update())
        index_refresh_task = asyncio.create_task(_schedule_monthly_index_refresh())
        calendar_refresh_task = asyncio.create_task(_schedule_exchange_calendar_refresh())
        strategy_schedule_task = asyncio.create_task(_strategy_schedule_loop(app))
        fundamentals_sync_task = asyncio.create_task(_schedule_fundamentals_nightly_refresh())
        daily_candle_finalization_task = asyncio.create_task(schedule_daily_candle_finalization())
        try:
            startup_index_result = await asyncio.to_thread(refresh_live_metrics_for_indices, ["Nifty50", "NiftyBank"])
            set_meta("index_runtime_startup_refresh", {"last_result": startup_index_result, "last_success_at": datetime.utcnow().isoformat()})
            set_component_status("index_runtime_refresh", "healthy", detail="Startup index runtime refresh completed")
        except Exception as e:
            logging.error("Failed startup index runtime refresh: %s", e, exc_info=True)
            set_component_status("index_runtime_refresh", "degraded", detail=str(e))

        # Auto-start Candle Aggregator with all supported intervals
        try:
            from backend.broker_api.market.candle_aggregator import get_aggregator
            logging.info("Starting Candle Aggregator...")
            aggregator = get_aggregator(API_KEY, tick_source=market_data_runtime)
            
            if not aggregator.running:
                # Start with ALL supported intervals including 3minute, 30minute, and day
                await aggregator.start(
                    access_token=at,
                    intervals=["minute", "3minute", "5minute", "10minute", "15minute", "30minute", "60minute", "day"],
                    owner_scope="all",
                    refresh_seconds=30
                )
                logging.info("Candle Aggregator started successfully with all intervals")
                app.state.candle_aggregator = aggregator
                set_component_status("candle_aggregator", "healthy", detail="Candle aggregator started")
            else:
                logging.info("Candle Aggregator already running")
                app.state.candle_aggregator = aggregator
                set_component_status("candle_aggregator", "healthy", detail="Candle aggregator already running")
        except Exception as e:
            logging.error("Failed to start Candle Aggregator: %s", e, exc_info=True)
            set_component_status("candle_aggregator", "degraded", detail=str(e))

        # Initialize modular algo runtime service scaffold after market/candle/options services are ready
        try:
            from backend.algo_runtime.live import AlgoRuntimeLiveWorker
            from backend.algo_runtime.kernel import AlgoKernel
            from backend.algo_runtime.intent_bridge import IntentBridge, KiteOrdersIntentHandler
            from backend.algo_runtime.indicators import BuiltInIndicatorReader
            from backend.algo_runtime.registry import AlgoRegistry
            from backend.algo_runtime.repository import SqlAlchemyAlgoRepository
            from backend.algo_runtime.service import AlgoRuntimeService
            from backend.algo_runtime.snapshot_builder import (
                DependencyFilteredSnapshotBuilder,
                OptionsSnapshotReader,
                OrderProjectionReader,
                PositionsSnapshotReader,
                RedisCandleDataReader,
                RuntimeMarketDataReader,
            )
            from backend.algo_runtime.state_store import InMemoryAlgoStateStore
            from backend.broker_api.market.candle_aggregator import INTERVAL_SECONDS
            from backend.broker_api.market.candle_storage import CandleStorage
            from backend.broker_api.core.redis_events import get_redis
            from backend.paper_runtime import DryRunIntentHandler, PaperIntentHandler, PaperMarketEngine, PaperTradingService

            options_session_manager = getattr(app.state, "options_session_manager", None)
            algo_registry = AlgoRegistry()

            snapshot_builder = DependencyFilteredSnapshotBuilder(
                market_reader=RuntimeMarketDataReader(market_data_runtime),
                candle_reader=RedisCandleDataReader(
                    redis_client=get_redis(),
                    candle_storage=CandleStorage,
                    interval_seconds=INTERVAL_SECONDS,
                ),
                indicator_reader=BuiltInIndicatorReader(),
                options_reader=OptionsSnapshotReader(options_session_manager) if options_session_manager else None,
                positions_reader=PositionsSnapshotReader(realtime_positions_service),
                orders_reader=OrderProjectionReader(),
            )
            paper_runtime_service = PaperTradingService(
                market_data_runtime=market_data_runtime,
                ltp_fallback=_paper_broker_ltp_fallback,
                journal_service=getattr(app.state, "journal_service", None),
            )
            app.state.paper_runtime_service = paper_runtime_service
            algo_runtime_service = AlgoRuntimeService(
                AlgoKernel(
                    registry=algo_registry,
                    repository=SqlAlchemyAlgoRepository(),
                    state_store=InMemoryAlgoStateStore(),
                    snapshot_builder=snapshot_builder,
                    journal_service=getattr(app.state, "journal_service", None),
                    intent_bridge=IntentBridge(
                        live_order_intent_handler=KiteOrdersIntentHandler(),
                        paper_order_intent_handler=PaperIntentHandler(paper_runtime_service),
                        dry_run_order_intent_handler=DryRunIntentHandler(),
                    ),
                )
            )
            await algo_runtime_service.start()
            app.state.algo_runtime_service = algo_runtime_service
            algo_runtime_live_worker = AlgoRuntimeLiveWorker(
                service=algo_runtime_service,
                market_data_runtime=market_data_runtime,
                tick_source=market_data_runtime,
                candle_aggregator=getattr(app.state, "candle_aggregator", None),
            )
            await algo_runtime_live_worker.start()
            app.state.algo_runtime_live_worker = algo_runtime_live_worker
            paper_market_engine = PaperMarketEngine(
                service=paper_runtime_service,
                market_data_runtime=market_data_runtime,
                tick_source=market_data_runtime,
                redis_client=get_redis(),
            )
            await paper_market_engine.start()
            app.state.paper_market_engine = paper_market_engine
            set_component_status("paper_runtime", "healthy", detail="Paper runtime started", meta={"market_engine": paper_market_engine.status()})
            algo_status = await algo_runtime_service.status()
            load_summary = algo_status.get("load_summary", {})
            active_count = int(load_summary.get("active_count") or 0)
            loaded_count = int(load_summary.get("loaded_count") or 0)
            skipped = load_summary.get("skipped", []) or []
            algo_component_status = "healthy"
            algo_detail = "Modular algo runtime scaffold started"
            if active_count > 0 and loaded_count == 0:
                algo_component_status = "degraded"
                algo_detail = "Algo runtime started but no active instances could be loaded"
            elif skipped:
                algo_component_status = "degraded"
                algo_detail = "Algo runtime started with skipped instances"
            set_component_status(
                "algo_runtime",
                algo_component_status,
                detail=algo_detail,
                meta={
                    "instance_count": algo_status.get("instance_count", 0),
                    "registered_types": algo_status.get("registered_types", []),
                    "active_count": active_count,
                    "loaded_count": loaded_count,
                    "skipped": skipped,
                    "instances": algo_status.get("instances", []),
                    "live_worker": algo_runtime_live_worker.status(),
                },
            )
        except Exception as e:
            logging.error("Failed to initialize modular algo runtime: %s", e, exc_info=True)
            set_component_status("algo_runtime", "degraded", detail=str(e))

        # Durable strategy attribution: construct the shared store/service up
        # front. Publication stays on-demand (no loop is started here).
        ensure_attribution_state(app)

        # Hosted LIVE execution (Phase 1). The deployment setting defaults to
        # false: with it off the outcome consumer is not started at all, so a
        # live-disabled deployment performs no live polling or writes. The plan
        # route constructs the live executor on demand; the setting is enforced
        # inside it.
        await start_live_outcome_consumer(app)

        # Governed hosted execution (Phase 2): the bounded dispatcher turns an
        # owner approval or a matching autonomous grant into work through the
        # SAME shared pipeline the operator routes use. The paper/live executors
        # are constructed lazily and read the app-state services, so a
        # deployment without a paper runtime refuses paper execution by name.
        ensure_governed_execution_state(app)
        await start_hosted_execution_dispatcher(app)

        if os.getenv("ACCOUNT_INGEST_ENABLED", "true").lower() in {"1", "true", "yes"}:
            account_ingest_task = asyncio.create_task(_account_ingest_loop(app))
        else:
            set_component_status("account_ingest", "disabled", detail="Account ingest disabled by ACCOUNT_INGEST_ENABLED")

        trading_readiness_task = asyncio.create_task(_trading_readiness_loop(), name="trading-readiness")

        if os.getenv("WORKER_PROTECTION_ENABLED", "true").lower() in {"1", "true", "yes"}:
            worker_protection_task = asyncio.create_task(_worker_protection_loop(app))
        else:
            set_component_status("worker_protection", "disabled", detail="Worker protection runtime disabled by WORKER_PROTECTION_ENABLED")

        if os.getenv("EXPIRY_WATCH_ENABLED", "true").lower() in {"1", "true", "yes"}:
            expiry_watch_task = asyncio.create_task(_expiry_watch_loop(app))
        else:
            set_component_status("expiry_watch", "disabled", detail="Expiry watch runtime disabled by EXPIRY_WATCH_ENABLED")

        worker_runtime_stale_recovery_task = asyncio.create_task(_worker_runtime_recovery_runs_loop(app))
        worker_runtime_exiting_recovery_task = asyncio.create_task(_worker_runtime_recovery_exit_loop(app))
        bracket_executor_task = asyncio.create_task(_bracket_executor_loop(app))
    except Exception as e:
        logging.error(f"Failed to initialize broker bootstrap or market runtime: {e}", exc_info=True)
        startup_status = "degraded"
        startup_detail = f"Broker startup degraded: {e}"
        set_component_status("broker_bootstrap", "degraded", detail=str(e))
        set_component_status("market_runtime", "degraded", detail="Go market runtime unavailable because broker bootstrap failed")
        set_meta("daily_broker_login", {
            "status": "degraded",
            "last_error": str(e),
            "last_failure_at": datetime.utcnow().isoformat(),
        })
        raise

    set_component_status("app", startup_status, detail=startup_detail)

    stats_sampler_task = asyncio.create_task(
        run_stats_sampler(
            logging.getLogger("backend.app.bootstrap"),
            interval_s=float(os.environ.get("APP_STATS_INTERVAL_S", "60")),
            component="finance-app",
        )
    )

    start_reduction_recovery(app)

    # Keep long-lived startup objects out of future GC collections.
    gc.collect()
    gc.freeze()

    yield
    
    # Cleanup on shutdown
    set_component_status("app", "stopping", detail="Application shutdown in progress")
    # Drain handed-off callbacks before cancelling their calling loops. The
    # writer keeps its lock until the rest of the lifespan has stopped.
    await stop_reduction_recovery(app)
    await kite_writer.quiesce()
    if trading_readiness_task is not None:
        trading_readiness_task.cancel()
        await asyncio.gather(trading_readiness_task, return_exceptions=True)
    if loop_lag_stop is not None:
        loop_lag_stop.set()
    if loop_lag_task is not None:
        try:
            await asyncio.wait_for(loop_lag_task, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError):
            loop_lag_task.cancel()
            await asyncio.gather(loop_lag_task, return_exceptions=True)
    if alerts_stop is not None:
        alerts_stop.set()
    if alerts_task is not None:
        try:
            await asyncio.wait_for(alerts_task, timeout=10.0)
        except asyncio.TimeoutError:
            logging.warning("Embedded alerts shutdown exceeded 10 seconds; cancelling")
            alerts_task.cancel()
            await asyncio.gather(alerts_task, return_exceptions=True)
    try:
        if 'stats_sampler_task' in locals() and stats_sampler_task:
            stats_sampler_task.cancel()
            try:
                await stats_sampler_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    try:
        if 'token_watcher_task' in locals() and token_watcher_task:
            token_watcher_task.cancel()
            try:
                await token_watcher_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel daily scheduler
    try:
        if 'scheduler_task' in locals() and scheduler_task:
            scheduler_task.cancel()
            try:
                await scheduler_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel daily instruments refresh scheduler
    try:
        if 'daily_instruments_refresh_task' in locals() and daily_instruments_refresh_task:
            daily_instruments_refresh_task.cancel()
            try:
                await daily_instruments_refresh_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel monthly index refresh scheduler
    try:
        if 'index_refresh_task' in locals() and index_refresh_task:
            index_refresh_task.cancel()
            try:
                await index_refresh_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel daily exchange calendar refresh scheduler
    try:
        if 'strategy_schedule_task' in locals() and strategy_schedule_task:
            strategy_schedule_task.cancel()
            try:
                await strategy_schedule_task
            except asyncio.CancelledError:
                pass
        if 'calendar_refresh_task' in locals() and calendar_refresh_task:
            calendar_refresh_task.cancel()
            try:
                await calendar_refresh_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel nightly fundamentals refresh scheduler
    try:
        if 'fundamentals_sync_task' in locals() and fundamentals_sync_task:
            fundamentals_sync_task.cancel()
            try:
                await fundamentals_sync_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel post-close daily candle finalization scheduler
    try:
        if 'daily_candle_finalization_task' in locals() and daily_candle_finalization_task:
            daily_candle_finalization_task.cancel()
            try:
                await daily_candle_finalization_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
    except Exception:
        pass
    # Cancel order runtime worker
    try:
        if 'order_runtime_task' in locals() and order_runtime_task:
            order_runtime_task.cancel()
            try:
                await order_runtime_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel positions runtime worker
    try:
        if 'positions_runtime_task' in locals() and positions_runtime_task:
            positions_runtime_task.cancel()
            try:
                await positions_runtime_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel worker protection runtime
    try:
        if 'worker_protection_task' in locals() and worker_protection_task:
            worker_protection_task.cancel()
            try:
                await worker_protection_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel expiry watch runtime
    try:
        if 'expiry_watch_task' in locals() and expiry_watch_task:
            expiry_watch_task.cancel()
            try:
                await expiry_watch_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel worker runtime stale recovery runtime
    try:
        if 'worker_runtime_stale_recovery_task' in locals() and worker_runtime_stale_recovery_task:
            worker_runtime_stale_recovery_task.cancel()
            try:
                await worker_runtime_stale_recovery_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel worker runtime exiting recovery runtime
    try:
        if 'worker_runtime_exiting_recovery_task' in locals() and worker_runtime_exiting_recovery_task:
            worker_runtime_exiting_recovery_task.cancel()
            try:
                await worker_runtime_exiting_recovery_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel bracket executor runtime
    try:
        if 'bracket_executor_task' in locals() and bracket_executor_task:
            bracket_executor_task.cancel()
            try:
                await bracket_executor_task
            except (asyncio.CancelledError, Exception):
                pass
    except Exception:
        pass
    # Cancel hosted live outcome consumer
    await stop_hosted_execution_dispatcher(app)
    await stop_live_outcome_consumer(app)
    # Stop Candle Aggregator
    try:
        aggregator = getattr(app.state, "candle_aggregator", None)
        if aggregator and aggregator.running:
            logging.info("Stopping Candle Aggregator...")
            await aggregator.stop()
            logging.info("Candle Aggregator stopped.")
            set_component_status("candle_aggregator", "stopped", detail="Candle aggregator stopped")
    except Exception as e:
        logging.error("Error stopping Candle Aggregator: %s", e, exc_info=True)

    # Stop modular algo runtime service
    try:
        journal_runtime_worker = getattr(app.state, "journal_runtime_worker", None)
        if journal_runtime_worker:
            await journal_runtime_worker.stop()
            set_component_status("journal_runtime", "stopped", detail="Trading journal runtime worker stopped")
    except Exception:
        pass

    try:
        algo_runtime_live_worker = getattr(app.state, "algo_runtime_live_worker", None)
        if algo_runtime_live_worker:
            await algo_runtime_live_worker.stop()
    except Exception:
        pass

    try:
        paper_market_engine = getattr(app.state, "paper_market_engine", None)
        if paper_market_engine:
            await paper_market_engine.stop()
            set_component_status("paper_runtime", "stopped", detail="Paper runtime stopped")
    except Exception:
        pass

    try:
        algo_runtime_service = getattr(app.state, "algo_runtime_service", None)
        if algo_runtime_service:
            await algo_runtime_service.stop()
            set_component_status("algo_runtime", "stopped", detail="Modular algo runtime stopped")
    except Exception:
        pass

    options_session_manager = getattr(app.state, "options_session_manager", None)
    if options_session_manager is not None:
        options_session_manager.close()

    if market_data_runtime:
        unsubscribe_order_alerts = getattr(app.state, "order_alert_unsubscribe", None)
        if unsubscribe_order_alerts is not None:
            try:
                unsubscribe_order_alerts()
            except Exception:
                pass
            app.state.order_alert_unsubscribe = None
        logging.info("Stopping Go market runtime bridge...")
        await market_data_runtime.stop()
        logging.info("Go market runtime bridge stopped.")
        set_component_status("market_runtime", "stopped", detail="Go market runtime bridge stopped")

    set_component_status("app", "stopped", detail="Application shutdown complete")
