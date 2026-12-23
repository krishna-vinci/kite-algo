from __future__ import annotations

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict

from fastapi import FastAPI

from backend.api.repositories.algo_worker_repo import (
    WORKER_RUN_STALE_ACTION_SECONDS,
    WORKER_SESSION_CLAIM_WITHOUT_HEARTBEAT_SECONDS,
)
from backend.api.services.runtime_recovery import build_worker_runtime_recovery_service
from backend.broker_api.orders import bracket_runtime_store, get_bracket_executor_wakeup_event, run_bracket_executor_once
from backend.app.monitor import heartbeat, set_component_status


def _probe_system_broker() -> tuple[bool, str | None, str]:
    from backend.app.database import SessionLocal
    from backend.broker_api.session.kite_session import build_kite_client, get_system_access_token

    try:
        with SessionLocal() as db:
            token = get_system_access_token(db)
        if not token:
            return False, None, "No system broker token is recorded"
        profile = build_kite_client(token, session_id="system").profile()
        user_id = str((profile or {}).get("user_id") or "").strip()
        if not user_id:
            return False, None, "Broker profile lacked a user id"
    except Exception as exc:
        return False, None, f"Broker profile probe failed ({type(exc).__name__})"
    return True, user_id, "Broker profile verified"


async def _broker_probe_loop() -> None:
    from backend.platform import trading_readiness

    interval = trading_readiness.BROKER_PROBE_INTERVAL_S
    while True:
        started = asyncio.get_running_loop().time()
        ok, user_id, detail = await asyncio.to_thread(_probe_system_broker)
        trading_readiness.record_broker_probe(
            ok=ok, user_id=user_id, detail=detail, at=datetime.now(timezone.utc)
        )
        heartbeat("broker_probe", detail=detail, meta={"interval_seconds": interval})
        await asyncio.sleep(max(0.0, interval - (asyncio.get_running_loop().time() - started)))


async def _trading_readiness_loop() -> None:
    from backend.platform import trading_readiness

    async def refresh():
        while True:
            # Use the same evaluation as order entry, even when nobody is submitting work.
            await trading_readiness.entry_gate()
            await asyncio.sleep(trading_readiness.REFRESH_INTERVAL_S)

    from backend.platform.account_loss_alerts import monitor_loop

    await asyncio.gather(_broker_probe_loop(), refresh(), monitor_loop(trading_readiness.REFRESH_INTERVAL_S))


def _worker_protection_squareoff_schedule() -> dict[str, str]:
    defaults = {
        "NSE:MIS": "15:20",
        "BSE:MIS": "15:20",
        "NFO:MIS": "15:25",
        "BFO:MIS": "15:25",
        "CDS:MIS": "16:45",
        "MCX:MIS": "23:20",
    }
    raw = os.getenv("WORKER_PROTECTION_SQUAREOFF_SCHEDULE_JSON")
    if not raw:
        return defaults
    try:
        override = json.loads(raw)
        if not isinstance(override, dict):
            raise ValueError("schedule must be a JSON object")
        return {**defaults, **{str(key): str(value) for key, value in override.items()}}
    except Exception:
        logging.warning("Invalid WORKER_PROTECTION_SQUAREOFF_SCHEDULE_JSON; using defaults", exc_info=True)
        return defaults

async def _account_ingest_loop(app: FastAPI):
    """Bounded account-wide fill ingestion, one cycle per interval.

    Account truth cannot be assembled on demand at exit time: a fill the platform
    never tracked must already be persisted before reconciliation can tell a
    missing-ingest divergence from a real one. Each account is isolated, so one
    broker error leaves that account's ingest state ``stale`` without stalling
    the others.
    """
    from backend.strategies.account_truth import AccountTruthService, AccountTruthStore

    interval = max(
        5.0,
        float(os.getenv("ACCOUNT_INGEST_INTERVAL_SECONDS", "60")),
    )

    def _accounts() -> list:
        from backend.broker_api.orders.admission import system_account
        from backend.strategies.corporate_actions import watches_holdings

        raw = str(os.getenv("ACCOUNT_INGEST_ACCOUNT_SCOPES", "") or "")
        accounts = [item.strip() for item in raw.split(",") if item.strip()]
        with store.session_factory() as db:
            account = system_account(db)
        restart_enabled = os.getenv("HOSTED_LIVE_SESSION_RESTART") == "1" and any(
            value.strip() for value in os.getenv("HOSTED_LIVE_SESSION_RESTART_STRATEGIES", "").split(",")
        )
        if account and account not in accounts and (restart_enabled or watches_holdings(store.session_factory, account)):
            accounts.append(account)
        return accounts

    store = getattr(app.state, "account_truth_store", None)
    if store is None:
        store = AccountTruthStore()
        app.state.account_truth_store = store
    service = getattr(app.state, "account_truth_service", None)
    if service is None:
        service = AccountTruthService(store)
        app.state.account_truth_service = service

    wakeup = app.state.account_ingest_wakeup
    set_component_status("account_ingest", "healthy", detail="Account ingest runtime started")
    while True:
        try:
            account_ids = await asyncio.to_thread(_accounts)
            if account_ids:
                results = await service.ingest_accounts(account_ids)
                errors = sorted(a for a, r in results.items() if r.get("error"))
                for account in errors:
                    logging.error("Account trade check failed for %s: %s %s", account,
                                  results[account]["error"], results[account].get("detail"))
                heartbeat(
                    "account_ingest",
                    detail="Ingested account-wide fill truth",
                    meta={"accounts": len(results), "failed": errors, "interval_seconds": interval},
                )
            else:
                heartbeat(
                    "account_ingest",
                    detail="No accounts configured for ingest",
                    meta={"interval_seconds": interval},
                )
        except asyncio.CancelledError:
            set_component_status("account_ingest", "stopped", detail="Account ingest runtime cancelled")
            break
        except Exception as exc:
            logging.warning("Account ingest loop failed: %s", exc, exc_info=True)
            set_component_status("account_ingest", "degraded", detail=str(exc))
        try:
            await asyncio.wait_for(wakeup.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass
        wakeup.clear()


def ensure_attribution_state(app: FastAPI) -> None:
    """Wire the attribution store and service into app state (idempotent).

    G1 adds **no scheduler and no loop**: publication is on-demand through the
    service, and the owner-facing rebuild endpoint is the operational remedy.
    This only constructs the long-lived objects so every request shares one
    store/service bound to the app's session factory.

    Injected state wins, so tests can supply a SQLite-backed store.
    """
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService

    store = getattr(app.state, "attribution_store", None)
    if store is None:
        repo = getattr(app.state, "algo_worker_repository", None)
        session_factory = getattr(repo, "session_factory", None)
        store = (
            SqlAttributionStore(session_factory=session_factory)
            if session_factory is not None
            else SqlAttributionStore()
        )
        app.state.attribution_store = store
    if getattr(app.state, "attribution_service", None) is None:
        app.state.attribution_service = StrategyAttributionService(store)


def _protection_tick_loader(market_data_runtime):
    from backend.options.protection.live_metrics import CachedTickLoader

    async def redis_ticks(tokens: list[int]) -> dict[int, Any]:
        from backend.broker_api.core.redis_events import get_redis

        # Bound the whole basket read below the default 250 ms tick debounce.
        values = await asyncio.wait_for(
            get_redis().mget([f"market:tick:{token}" for token in tokens]), timeout=0.1,
        )
        ticks = {}
        for token, raw in zip(tokens, values):
            if not raw:
                continue
            try:
                tick = json.loads(raw)
            except (ValueError, TypeError):
                continue
            if isinstance(tick, dict) and tick.get("instrument_token") == token:
                ticks[token] = tick
        return ticks

    local = market_data_runtime.latest_ticks if market_data_runtime is not None else {}
    if os.getenv("PROTECTION_REST_QUOTES") != "1":
        return CachedTickLoader(local, redis_ticks)

    from backend.market.sources.kite_source import KiteSource

    async def system_client():
        from backend.app.database import SessionLocal
        from backend.options.execution.basket_margin import system_kite_client

        client = await asyncio.to_thread(system_kite_client, SessionLocal)
        if client is None:
            raise RuntimeError("Protection quote session unavailable")
        return client

    source = KiteSource(client_factory=system_client)

    async def protection_quotes(keys):
        return await source.quote(keys, protection=True)

    return CachedTickLoader(local, redis_ticks, quotes=protection_quotes)


async def _worker_protection_loop(app: FastAPI):
    from types import SimpleNamespace

    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.services.protection_runtime import (
        WorkerProtectionRuntime,
        load_worker_run_pnl_for_protection,
        reconcile_worker_protection_exit,
        submit_worker_protection_exit,
        submit_worker_protection_structure_exit,
    )
    from backend.api.services.protection_scheduler import ProtectionScheduler

    interval = max(1.0, float(os.getenv("WORKER_PROTECTION_INTERVAL_SECONDS", "5")))
    request = SimpleNamespace(headers={}, app=app, is_disconnected=lambda: False)
    repo = getattr(app.state, "algo_worker_repository", None)
    if repo is None:
        repo = SqlAlchemyAlgoWorkerRepository()
        app.state.algo_worker_repository = repo
    ensure_attribution_state(app)
    market_data_runtime = getattr(app.state, "market_data_runtime", None)

    cached_tick_loader = _protection_tick_loader(market_data_runtime)

    async def option_greeks_loader(underlying: str, expiry_key: str):
        """Net Greeks evidence: this app's own live chain session."""
        from fastapi import HTTPException

        from backend.options.api.market_router import get_options_session_manager
        from backend.options.market.service import OptionsMarketService

        def read() -> dict | None:
            try:
                manager = get_options_session_manager(request)
                return OptionsMarketService(manager).get_greeks(underlying, expiry_key)
            except HTTPException:
                return None

        return await asyncio.to_thread(read)

    runtime = WorkerProtectionRuntime(
        repo=repo,
        pnl_loader=lambda run: load_worker_run_pnl_for_protection(request, run),
        exit_submitter=lambda run, state: submit_worker_protection_exit(request, run, state),
        exit_reconciler=lambda run, state: reconcile_worker_protection_exit(
            request, run, state
        ),
        # An option STRUCTURE is never liquidated as a whole book: its exits are
        # derived server-side from the durable option run's own legs and own
        # confirmed fills, staged short-first, through the platform's own
        # risk-reducing authority.
        structure_exit_submitter=lambda run, state: submit_worker_protection_structure_exit(
            request, run, state
        ),
        squareoff_schedule=_worker_protection_squareoff_schedule(),
        option_greeks_loader=option_greeks_loader,
        index_tick_loader=cached_tick_loader,
        option_tick_loader=cached_tick_loader,
    )
    from backend.strategies.setup_loss_monitor import SetupLossMonitor

    loss_monitor = SetupLossMonitor(
        getattr(repo, "session_factory", None), getattr(app.state, "reduction_executor", None),
        getattr(market_data_runtime, "latest_ticks", {}),
    )
    scheduler = ProtectionScheduler(runtime)
    scheduler.refresh_tokens()
    unsubscribe = []
    if market_data_runtime is not None:
        unsubscribe.extend(
            [
                market_data_runtime.add_tick_listener(scheduler.on_tick),
                market_data_runtime.add_tick_listener(loss_monitor.wake),
                market_data_runtime.add_order_update_listener(loss_monitor.wake),
                market_data_runtime.add_order_update_listener(
                    scheduler.on_order_update
                ),
            ]
        )
    # Replace the previous loop's sweep evidence even on an in-process restart.
    set_component_status(
        "worker_protection", "starting", detail="Awaiting first protection sweep",
        meta={"interval_seconds": interval},
    )
    loss_task = asyncio.create_task(loss_monitor.run(), name="setup-loss-monitor")
    try:
        while True:
            try:
                result = await runtime.evaluate_once()
                scheduler.refresh_tokens()
                set_component_status(
                    "worker_protection",
                    "degraded" if result.get("errors") else "healthy",
                    detail="Evaluated worker backend protection",
                    meta={
                        **result,
                        "interval_seconds": interval,
                        "last_breach_to_submit_ms": (
                            scheduler.last_breach_to_submit_ms
                        ),
                    },
                )
                await asyncio.sleep(interval)
            except asyncio.CancelledError:
                set_component_status(
                    "worker_protection",
                    "stopped",
                    detail="Worker protection runtime cancelled",
                )
                break
            except Exception as exc:
                logging.warning("Worker protection loop failed: %s", exc, exc_info=True)
                set_component_status("worker_protection", "degraded", detail=str(exc))
                await asyncio.sleep(interval)
    finally:
        for remove_listener in unsubscribe:
            remove_listener()
        loss_task.cancel()
        await asyncio.gather(loss_task, return_exceptions=True)
        # Let already scheduled evaluations finish while the writer still owns
        # its lock. Timing out this wait must not cancel a pending exit.
        try:
            await asyncio.wait_for(scheduler.drain(), timeout=5)
        except asyncio.TimeoutError:
            logging.error("Protection shutdown timed out with work pending. Reconcile before resuming.")

async def _notify_option_run_owner(request: Any, *, run: Dict[str, Any], text: str, subject: str, idempotency_key: str) -> bool:
    """Notify a hosted option run's app OWNER, on its own enabled channels.

    Mirrors the existing account-truth reconciliation notifier
    (``backend.strategies.account_truth._owner_channels`` +
    ``enqueue_run_notification``): the owner is resolved from the run's
    persisted hosted job (never the account scope), and an owner with no
    enabled channel is a silent no-op rather than a raised error, exactly like
    that path - a notification outcome never blocks or fails the watch.
    """
    from backend.api.services.hosted_attempt import hosted_job_for_run
    from backend.notifications.repository import SqlAlchemyNotificationRepository
    from backend.strategies.account_truth import _owner_channels

    job = await hosted_job_for_run(request, run)
    owner_id = str(getattr(job, "owner_id", "") or "")
    if not owner_id:
        return False
    repository = getattr(request.app.state, "notification_repository", None)
    if repository is None:
        repository = SqlAlchemyNotificationRepository()
    channels = await asyncio.to_thread(_owner_channels, repository, owner_id)
    if not channels:
        return False
    try:
        await asyncio.to_thread(
            repository.enqueue_run_notification,
            owner_id=owner_id,
            run_id=str(run.get("strategy_run_id") or ""),
            channel_names=channels,
            text=text,
            subject=subject,
            idempotency_key=idempotency_key,
        )
        return True
    except Exception:  # noqa: BLE001 - notification delivery is never load-bearing
        return False


async def _expiry_watch_loop(app: FastAPI):
    """Warn on approaching expiry and escalate a reached option cutoff (P4).

    No platform scheduler previously watched a held position's own expiry
    after entry: ``OptionExpiryPolicy.check`` only ran at entry time, and
    futures' ``check_expiry_cutoff`` had no production caller at all. This is
    that scheduler. It never rolls anything (rolling stays the strategy's own
    decision) and it never blocks a reduction; the only actions it can take are
    a warning and - options only, on expiry day, past cutoff, and only for a
    structure frozen ``exit_before_cutoff`` - submitting that structure's own
    already-defined staged exit.
    """
    from types import SimpleNamespace

    from backend.api.repositories.algo_worker_repo import SqlAlchemyAlgoWorkerRepository
    from backend.api.services.expiry_watch import ExpiryWatchService, build_roll_escalator, notify_roll_expiry
    from backend.api.services.protection_runtime import submit_worker_protection_structure_exit
    from backend.broker_api.core.redis_events import publish_event
    from backend.strategies.rolls import RollStateMachine

    interval = max(30.0, float(os.getenv("EXPIRY_WATCH_INTERVAL_SECONDS", "300")))
    request = SimpleNamespace(headers={}, app=app, is_disconnected=lambda: False)
    repo = getattr(app.state, "algo_worker_repository", None)
    if repo is None:
        repo = SqlAlchemyAlgoWorkerRepository()
        app.state.algo_worker_repository = repo
    roll_machine = RollStateMachine(notifier=notify_roll_expiry)

    async def _publish_timeline(row: Dict[str, Any]) -> None:
        strategy_run_id = str(row.get("strategy_run_id") or "")
        if not strategy_run_id:
            return
        await publish_event(f"worker.execution.events:{strategy_run_id}", dict(row))

    service = ExpiryWatchService(
        repo=repo,
        roll_lister=lambda: asyncio.to_thread(roll_machine.list_open),
        roll_escalator=build_roll_escalator(roll_machine),
        structure_exit_submitter=lambda run, state: submit_worker_protection_structure_exit(
            request, run, state
        ),
        notify_option_run=lambda run, text, subject, idempotency_key: _notify_option_run_owner(
            request, run=run, text=text, subject=subject, idempotency_key=idempotency_key
        ),
        publish_timeline=_publish_timeline,
    )
    set_component_status("expiry_watch", "healthy", detail="Expiry watch runtime started")
    while True:
        try:
            result = await service.evaluate_once()
            heartbeat("expiry_watch", detail="Evaluated expiry warnings and cutoffs", meta={**result, "interval_seconds": interval})
        except asyncio.CancelledError:
            set_component_status("expiry_watch", "stopped", detail="Expiry watch runtime cancelled")
            break
        except Exception as exc:
            logging.warning("Expiry watch loop failed: %s", exc, exc_info=True)
            set_component_status("expiry_watch", "degraded", detail=str(exc))
        await asyncio.sleep(interval)

async def _worker_runtime_recovery_runs_loop(app: FastAPI):
    interval = max(1.0, float(os.getenv("WORKER_RUNTIME_STALE_RECOVERY_INTERVAL_SECONDS", "30")))
    service = build_worker_runtime_recovery_service(
        app,
        stale_action_seconds=WORKER_RUN_STALE_ACTION_SECONDS,
        claimed_without_heartbeat_seconds=WORKER_SESSION_CLAIM_WITHOUT_HEARTBEAT_SECONDS,
    )
    set_component_status("worker_runtime_stale_recovery", "healthy", detail="Worker stale recovery runtime started")
    while True:
        try:
            result = await service.recover_stale_runs_once()
            heartbeat(
                "worker_runtime_stale_recovery",
                detail="Recovered stale worker runs",
                meta={**result, "interval_seconds": interval},
            )
        except asyncio.CancelledError:
            set_component_status("worker_runtime_stale_recovery", "stopped", detail="Worker stale recovery runtime cancelled")
            break
        except Exception as exc:
            logging.warning("Worker stale recovery loop failed: %s", exc, exc_info=True)
            set_component_status("worker_runtime_stale_recovery", "degraded", detail=str(exc))
        await asyncio.sleep(interval)

async def _worker_runtime_recovery_exit_loop(app: FastAPI):
    interval = max(1.0, float(os.getenv("WORKER_RUNTIME_EXITING_RECOVERY_INTERVAL_SECONDS", "10")))
    service = build_worker_runtime_recovery_service(
        app,
        stale_action_seconds=WORKER_RUN_STALE_ACTION_SECONDS,
        claimed_without_heartbeat_seconds=WORKER_SESSION_CLAIM_WITHOUT_HEARTBEAT_SECONDS,
    )
    set_component_status("worker_runtime_exiting_recovery", "healthy", detail="Worker exiting recovery runtime started")
    while True:
        try:
            result = await service.recover_exiting_runs_once()
            heartbeat(
                "worker_runtime_exiting_recovery",
                detail="Recovered exiting worker runs",
                meta={**result, "interval_seconds": interval},
            )
        except asyncio.CancelledError:
            set_component_status("worker_runtime_exiting_recovery", "stopped", detail="Worker exiting recovery runtime cancelled")
            break
        except Exception as exc:
            logging.warning("Worker exiting recovery loop failed: %s", exc, exc_info=True)
            set_component_status("worker_runtime_exiting_recovery", "degraded", detail=str(exc))
        await asyncio.sleep(interval)

async def _bracket_executor_loop(app: FastAPI):
    poll_seconds = max(0.5, float(os.getenv("BRACKET_EXECUTOR_POLL_SECONDS", "1.0")))
    claim_limit = max(1, int(os.getenv("BRACKET_EXECUTOR_CLAIM_LIMIT", "10")))
    wake_event = get_bracket_executor_wakeup_event()
    set_component_status("bracket_executor", "healthy", detail="Bracket executor runtime started")

    async def _place_order_fn(*, strategy_run_id: str, account_id: str, bracket_intent_id: str, action_type: str, payload: Dict[str, Any], idempotency_key: str):
        from backend.broker_api.orders import OrdersService, PlaceOrderRequest
        from backend.api.routers.worker_shared import _load_live_kite_for_account

        kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
        orders_service = getattr(app.state, "algo_worker_orders_service", None) or OrdersService()
        order_payload = dict(payload or {})
        client_order_ref = order_payload.pop("client_order_ref")
        order_payload.setdefault("variety", "regular")
        order_payload.setdefault("validity", "DAY")
        order_payload.setdefault("market_protection", -1)
        if action_type == "place_stoploss":
            order_payload.setdefault("order_type", "SL")
        else:
            order_payload.setdefault("order_type", "LIMIT")
        order_payload["attribution"] = {
            "strategy_run_id": strategy_run_id,
            "strategy_family": "indicator_strategy",
            "strategy_name": "worker_bracket",
            "execution_mode": "live",
            "account_ref": account_id,
            "entry_surface": "backend_bracket_executor",
            "source": "backend_bracket_executor",
            "client_order_ref": client_order_ref,
            "idempotency_key": idempotency_key,
            "bracket_intent_id": bracket_intent_id,
            "metadata": {"bracket_intent_id": bracket_intent_id},
        }
        req = PlaceOrderRequest.model_validate(order_payload)

        def guard_exit(db, _claim_id):
            bracket_runtime_store.require_active_exit(
                db, strategy_run_id=strategy_run_id, bracket_intent_id=bracket_intent_id,
            )

        async def before_send():
            await bracket_runtime_store.check_exit_at_handoff(
                kite, req, strategy_run_id=strategy_run_id, account_id=account_id,
                bracket_intent_id=bracket_intent_id, action_type=action_type,
            )

        result = await orders_service.place_order(
            kite,
            req,
            corr_id=f"bracket-executor-{bracket_intent_id}",
            idempotency_key=idempotency_key,
            session_id=f"backend:bracket:{bracket_intent_id}",
            purpose="other", priority="reduction", claim_source="bracket_exit", on_claim=guard_exit,
            before_send=before_send,
        )
        return {"order_id": str(result.order_id)}

    async def _cancel_order_fn(*, account_id: str, order_id: str):
        from backend.broker_api.orders import OrdersService
        from backend.api.routers.worker_shared import _load_live_kite_for_account

        kite = await asyncio.to_thread(_load_live_kite_for_account, account_id)
        orders_service = getattr(app.state, "algo_worker_orders_service", None) or OrdersService()
        await orders_service.cancel_order(
            kite,
            "regular",
            order_id,
            corr_id=f"bracket-executor-cancel-{order_id}", priority="reduction",
        )

    while True:
        try:
            claimed = await run_bracket_executor_once(
                store=bracket_runtime_store,
                place_order_fn=_place_order_fn,
                cancel_order_fn=_cancel_order_fn,
                claim_limit=claim_limit,
            )
            heartbeat(
                "bracket_executor",
                detail="Processed bracket actions",
                meta={"claimed_actions": claimed, "poll_seconds": poll_seconds, "claim_limit": claim_limit},
            )
        except asyncio.CancelledError:
            set_component_status("bracket_executor", "stopped", detail="Bracket executor runtime cancelled")
            break
        except Exception as exc:
            logging.warning("Bracket executor loop failed: %s", exc, exc_info=True)
            set_component_status("bracket_executor", "degraded", detail=str(exc))
        try:
            await asyncio.wait_for(wake_event.wait(), timeout=poll_seconds)
            wake_event.clear()
        except asyncio.TimeoutError:
            pass


async def _strategy_schedule_loop(app: FastAPI):
    """Materialise and fire scheduled portfolio occurrences (G11).

    The loop is deliberately thin: :class:`ScheduleScheduler` owns the policy
    (fencing, misfire grace, overlap) and this only drives it on an interval and
    reports health. One schedule's failure is isolated inside the tick, so a bad
    schedule cannot stall the others, and the loop never raises out of its
    iteration — a scheduler that dies is worse than one that reports degraded.

    The scheduler is constructed with the production job submitter: a due
    occurrence creates the pinned hosted job that the supervisor's existing
    lifecycle launches. A construction failure (a missing database, a bad
    import) is retried on the next interval and reported as ``degraded`` rather
    than killing the task, so health is truthful about whether scheduling works.
    """
    from backend.strategies.scheduling import HostedJobSubmitter, ScheduleScheduler

    interval = max(5.0, float(os.getenv("STRATEGY_SCHEDULE_INTERVAL_SECONDS", "60")))

    while True:
        delay = interval
        try:
            scheduler = getattr(app.state, "strategy_scheduler", None)
            if scheduler is None:
                session_factory = _strategies_session_factory(app)
                scheduler = ScheduleScheduler(
                    session_factory,
                    job_submitter=HostedJobSubmitter(session_factory),
                )
                app.state.strategy_scheduler = scheduler
                set_component_status(
                    "strategy_scheduler", "healthy", detail="Strategy scheduler started"
                )
            result = await asyncio.to_thread(scheduler.tick)
            if getattr(scheduler, "has_interval_schedules", False):
                delay = min(interval, 15.0)
            heartbeat(
                "strategy_scheduler",
                detail="Evaluated scheduled portfolio occurrences",
                meta={
                    "fired": len(result.get("fired") or []),
                    "skipped": len(result.get("skipped") or []),
                    "expired": len(result.get("expired") or []),
                    "deferred": len(result.get("deferred") or []),
                    "errors": len(result.get("errors") or []),
                    "interval_seconds": delay,
                },
            )
        except asyncio.CancelledError:
            set_component_status(
                "strategy_scheduler", "stopped", detail="Strategy scheduler cancelled"
            )
            break
        except Exception as exc:
            logging.warning("Strategy scheduler loop failed: %s", exc, exc_info=True)
            set_component_status("strategy_scheduler", "degraded", detail=str(exc))
        await asyncio.sleep(delay)


def _strategies_session_factory(app: FastAPI):
    """The hosted-strategy session factory, exactly as the owner routes resolve it."""
    factory = getattr(app.state, "strategies_session_factory", None)
    if factory is not None:
        return factory
    from backend.app.database import SessionLocal

    return SessionLocal


def start_reduction_recovery(app: FastAPI):
    from backend.app.database import SessionLocal
    from backend.api.services.option_run_repair import OwnerExitRecovery
    from backend.api.routers.worker_shared import _load_live_kite_for_account
    from backend.broker_api.orders.service import OrdersService
    from backend.execution.reduction.executor import ReductionExecutor
    from backend.execution.reduction.account_close import AccountCloseService
    from backend.execution.reduction.recovery import recovery_loop
    from backend.strategies.attribution import SqlAttributionStore, StrategyAttributionService
    from backend.api.routers.platform import _kill_switch_service
    from types import SimpleNamespace

    executor = ReductionExecutor(
        session_factory=SessionLocal, kite_for_account=_load_live_kite_for_account, orders_service=OrdersService(),
        attribution_service=StrategyAttributionService(SqlAttributionStore(session_factory=SessionLocal)),
    )
    app.state.reduction_executor = executor
    app.state.account_close_service = AccountCloseService(executor)
    request = SimpleNamespace(app=app)
    app.state.owner_exit_recovery = OwnerExitRecovery(request, _strategies_session_factory(app))
    app.state.reduction_metadata_task = asyncio.create_task(executor.warm_metadata(), name="reduction-metadata")
    app.state.reduction_recovery_task = asyncio.create_task(
        recovery_loop(executor, app.state.account_close_service,
                      _kill_switch_service(request, SessionLocal),
                      owner_exit=app.state.owner_exit_recovery), name="reduction-recovery",
    )


async def stop_reduction_recovery(app: FastAPI):
    from backend.api.services.kill_switch import drain_kill_switch

    task = getattr(app.state, "reduction_recovery_task", None)
    if task is not None:
        app.state.reduction_recovery_task = None
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        warm_task = app.state.reduction_metadata_task
        warm_task.cancel()
        await asyncio.gather(warm_task, return_exceptions=True)
        await drain_kill_switch()
        await app.state.account_close_service.stop()
        await app.state.reduction_executor.stop()
