import asyncio
import copy
import time
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.api.services.protection_runtime import WorkerProtectionRuntime, submit_worker_protection_exit
from backend.options.protection.evaluator import advance_trailing_state, trailing_state_key


class _Repo:
    def __init__(self):
        self.saved = []
        self.runs = [
            {
                "strategy_run_id": "run-1",
                "account_scope": "kite:paper-a",
                "execution_mode": "paper",
                "status": "open",
                "runtime_state": {
                    "backend_protection": {
                        "enabled": True,
                        "positions": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "entry_price": 100, "stoploss_pct": 5}],
                    },
                    "backend_protection_state": {"generation": 1},
                },
                "last_heartbeat_at": datetime(2026, 4, 25, 12, 0, tzinfo=timezone.utc),
            }
        ]

    async def list_protection_enabled_runs(self):
        return [dict(item) for item in self.runs]

    async def update_run_runtime_state(self, strategy_run_id, runtime_state):
        self.saved.append((strategy_run_id, runtime_state))
        self.runs[0]["runtime_state"] = runtime_state
        return dict(self.runs[0])

    async def update_run_backend_protection_state(self, strategy_run_id, protection_state, *, expected_generation=None, expected_triggered_rule=None, expected_exit_claim_id=None):
        current = dict(self.runs[0].get("runtime_state", {}).get("backend_protection_state") or {})
        if expected_generation is not None and int(current.get("generation") or 0) != int(expected_generation):
            return None
        if expected_triggered_rule is not None and str(current.get("triggered_rule") or "") != str(expected_triggered_rule):
            return None
        if expected_exit_claim_id is not None and str(current.get("exit_claim_id") or "") != str(expected_exit_claim_id):
            return None
        runtime_state = dict(self.runs[0]["runtime_state"])
        runtime_state["backend_protection_state"] = dict(protection_state)
        self.saved.append((strategy_run_id, runtime_state))
        self.runs[0]["runtime_state"] = runtime_state
        return dict(self.runs[0])


class _StructureRepo(_Repo):
    """A paper run whose protection carries a STRUCTURE identity."""

    def __init__(self, *, structure=None):
        super().__init__()
        protection = dict(self.runs[0]["runtime_state"]["backend_protection"])
        if structure is not None:
            protection["structure"] = structure
        self.runs[0]["runtime_state"]["backend_protection"] = protection


_OWNED_STRUCTURE = {
    "structure_digest": "digest-owned",
    "legs": [
        {"tradingsymbol": "SHORT-CE", "side": "SELL", "quantity": -75,
         "exchange": "NFO", "product": "NRML"},
    ],
    "closed_short_quantities": {},
}


class _OwnerRowRepo(_StructureRepo):
    """A CLOSED worker run that still has an ACTIVE protection owner row (B2.4 S2a).

    The generic per-run list cannot reach this run at all - its status is not
    ``open`` - so anything the loop does here, it does because it read the owner
    row.
    """

    def __init__(self, *, owner_state="active", also_in_run_list=True, owner_policy=None):
        super().__init__(structure=dict(_OWNED_STRUCTURE))
        self.runs[0]["status"] = "closed"
        self.owner_state = owner_state
        self.also_in_run_list = also_in_run_list
        self.owner_policy = dict(owner_policy) if owner_policy is not None else {
            "structure_digest": "digest-owned"
        }
        self.timeline_events = []

    async def list_protection_enabled_runs(self):
        if not self.also_in_run_list:
            return []
        # Deliberately overlapping: if the loop did not give the owner row
        # precedence this run would be evaluated twice.
        return [dict(self.runs[0])]

    async def list_protection_owners(self):
        if self.owner_state != "active":
            return []
        return [
            {
                **dict(self.runs[0]),
                "protection_owner": {
                    "option_run_id": "opt_run_abc123",
                    "owner_run_id": "run-1",
                    "owner_epoch": 1,
                    "action_state": "none",
                    "policy_version": "v" * 64,
                    "policy": dict(self.owner_policy),
                    "option_run_status": "entered",
                },
                    }
                ]

    async def update_run_backend_protection_state_with_events(
        self,
        strategy_run_id,
        protection_state,
        *,
        expected_generation=None,
        expected_triggered_rule=None,
        expected_exit_claim_id=None,
        timeline_events=None,
    ):
        result = await self.update_run_backend_protection_state(
            strategy_run_id,
            protection_state,
            expected_generation=expected_generation,
            expected_triggered_rule=expected_triggered_rule,
            expected_exit_claim_id=expected_exit_claim_id,
        )
        if result is not None:
            self.timeline_events.extend(list(timeline_events or []))
        return result


class _OwnerMirrorStore:
    """Records what the loop mirrored onto the owner row."""

    def __init__(self):
        self.calls = []

    def record_action(self, option_run_id, action_state, stage_digest, observed_epoch):
        self.calls.append((option_run_id, action_state, stage_digest, observed_epoch))


class _OptionRunStore:
    def __init__(self, run):
        self.run = run
        self.metric_updates = 0

    def get_run(self, _option_run_id):
        return self.run

    def update_protection_metrics(
        self, _option_run_id, metrics, *, errors=None, observed_at=None, expected_trades=None
    ):
        self.metric_updates += 1
        self.run.metadata = {
            **(self.run.metadata or {}),
            "protection_metrics": dict(metrics),
            "protection_metric_errors": dict(errors or {}),
            "protection_metrics_observed_at": observed_at,
        }
        return self.run

    def update_trailing_stops(self, _option_run_id, trailing_state, *, generation):
        if trailing_state:
            self.run.metadata = {**(self.run.metadata or {}), "trailing_stops": dict(trailing_state)}
        return self.run


class _Clock:
    def __init__(self, now: datetime):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=float(seconds))


class WorkerProtectionRuntimeTests(unittest.IsolatedAsyncioTestCase):
    async def test_evaluate_runs_only_touches_the_requested_runs(self):
        repo = _Repo()
        run_b = copy.deepcopy(repo.runs[0])
        run_b["strategy_run_id"] = "run-2"
        repo.runs.append(run_b)
        pnl_loader = AsyncMock(
            return_value={
                "legs": [
                    {
                        "symbol": "NSE:INFY",
                        "product": "CNC",
                        "side": "BUY",
                        "quantity": 1,
                        "net_quantity": 1,
                        "average_price": 100,
                        "last_price": 100,
                    }
                ]
            }
        )
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=pnl_loader,
            exit_submitter=AsyncMock(),
        )

        result = await runtime.evaluate_runs({"run-1"})

        self.assertEqual(result, {"evaluated": 1, "triggered": 0, "errors": 0})
        self.assertEqual(pnl_loader.await_count, 1)
        self.assertEqual(
            pnl_loader.await_args.args[0]["strategy_run_id"], "run-1"
        )

    async def test_tick_fanout_shares_discovery_but_dirty_run_does_not_wait_for_sibling(self):
        from backend.api.services.protection_scheduler import ProtectionScheduler

        repo = _Repo()
        repo.runs = [{"strategy_run_id": str(i)} for i in range(20)]
        runtime = WorkerProtectionRuntime(repo=repo, pnl_loader=AsyncMock(), exit_submitter=AsyncMock())
        runtime.pending_runs = AsyncMock(wraps=runtime.pending_runs)
        runtime.run_tokens = lambda: {str(i): {1} for i in range(20)}
        slow = asyncio.Event()
        release = asyncio.Event()
        repeated = asyncio.Event()
        seen = []

        async def evaluate(run):
            key = run["strategy_run_id"]
            seen.append(key)
            if key == "0":
                slow.set()
                await release.wait()
            elif key == "1" and seen.count(key) == 2:
                repeated.set()
            return False

        runtime._evaluate_run = evaluate
        scheduler = ProtectionScheduler(runtime, debounce_ms=0)
        scheduler.refresh_tokens()
        scheduler.on_tick(1, {})
        try:
            await asyncio.wait_for(slow.wait(), 1)
            self.assertEqual(runtime.pending_runs.await_count, 1)
            scheduler.schedule("1")
            scheduler.schedule("1")
            await asyncio.wait_for(repeated.wait(), 1)
            self.assertEqual(runtime.pending_runs.await_count, 2)
        finally:
            release.set()
            await scheduler.drain()
        self.assertCountEqual(seen, [str(i) for i in range(20)] + ["1"])

    async def test_the_same_run_is_never_evaluated_concurrently(self):
        repo = _Repo()
        started = asyncio.Event()
        release = asyncio.Event()

        async def load_pnl(_run):
            started.set()
            await release.wait()
            return {"legs": []}

        pnl_loader = AsyncMock(side_effect=load_pnl)
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=pnl_loader,
            exit_submitter=AsyncMock(),
        )

        first = asyncio.create_task(runtime.evaluate_runs({"run-1"}))
        await started.wait()
        second = asyncio.create_task(runtime.evaluate_runs({"run-1"}))
        await asyncio.sleep(0.05)
        self.assertEqual(pnl_loader.await_count, 1)
        release.set()
        await asyncio.gather(first, second)
        self.assertEqual(pnl_loader.await_count, 2)

    async def test_blocked_staged_submit_frees_evaluation_slot_but_keeps_run_lock(self):
        repo = _StructureRepo(structure=dict(_OWNED_STRUCTURE))
        repo.runs[0].update(execution_mode="live", account_scope="kite:fixture")
        second = copy.deepcopy(repo.runs[0])
        second["strategy_run_id"] = "run-2"
        repo.runs.append(second)
        sending, release, sibling = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def submit(run, state):
            sending.set()
            await release.wait()
            return {"submitted": True, "complete": True}

        async def load(run):
            if run["strategy_run_id"] == "run-2":
                sibling.set()
                return {"legs": []}
            return {"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY",
                              "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}

        with patch.dict("os.environ", PROTECTION_MAX_CONCURRENCY="1"):
            runtime = WorkerProtectionRuntime(
                repo=repo, pnl_loader=load, exit_submitter=AsyncMock(), structure_exit_submitter=submit,
                now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc), squareoff_schedule={},
            )
        first = asyncio.create_task(runtime.evaluate_runs({"run-1"}))
        try:
            await asyncio.wait_for(sending.wait(), 1)
            await asyncio.wait_for(runtime.evaluate_runs({"run-2"}), 1)
            self.assertTrue(sibling.is_set())
            self.assertTrue(runtime._lock_for("run-1").locked())
        finally:
            release.set()
            result = await first
        self.assertEqual(result["triggered"], 1)
        self.assertFalse(runtime._lock_for("run-1").locked())

    async def test_paper_exits_do_not_queue_a_live_submission(self):
        entered, release = asyncio.Event(), asyncio.Event()

        async def submit(run, state):
            if run["execution_mode"] == "paper":
                entered.set()
                await release.wait()
            return {"submitted": True}

        with patch.dict("os.environ", PROTECTION_MAX_CONCURRENCY="1"):
            runtime = WorkerProtectionRuntime(
                repo=_Repo(), pnl_loader=AsyncMock(), exit_submitter=AsyncMock(), structure_exit_submitter=submit,
            )
        paper = asyncio.create_task(runtime._submit_structure_exit(
            {"execution_mode": "paper"}, {}, {}, claim_id="practice",
        ))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            live = await asyncio.wait_for(runtime._submit_structure_exit(
                {"execution_mode": "live"}, {}, {}, claim_id="live",
            ), 1)
            self.assertTrue(live["submitted"])
        finally:
            release.set()
            await paper

    async def test_evaluate_once_runs_runs_concurrently(self):
        repo = _Repo()
        run_b = copy.deepcopy(repo.runs[0])
        run_b["strategy_run_id"] = "run-2"
        repo.runs.append(run_b)

        async def load_pnl(_run):
            await asyncio.sleep(0.2)
            return {"legs": []}

        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(side_effect=load_pnl),
            exit_submitter=AsyncMock(),
        )

        started_at = time.monotonic()
        result = await runtime.evaluate_once()
        elapsed = time.monotonic() - started_at

        self.assertEqual(result["evaluated"], 2)
        self.assertLess(elapsed, 0.35)

    async def test_runtime_submits_exit_and_persists_state_when_triggered(self):
        repo = _Repo()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["evaluated"], 1)
        self.assertEqual(result["triggered"], 1)
        self.assertEqual(repo.saved[-1][1]["backend_protection_state"]["triggered_rule"], "position_stoploss")
        self.assertEqual(repo.saved[-1][1]["backend_protection_state"]["action"], "exit_strategy")
        self.assertTrue(repo.saved[-1][1]["backend_protection_state"]["exit_submitted"])

    async def test_exit_submitter_failure_alerts_owner_as_unresolved(self):
        repo = _Repo()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=AsyncMock(side_effect=RuntimeError("broker down")),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        with patch("backend.api.services.protection_runtime.alert_owner_nowait") as alert:
            await runtime.evaluate_once()

        unresolved = [
            call for call in alert.call_args_list if "unresolved" in call.kwargs["title"]
        ]
        self.assertEqual(len(unresolved), 1)
        self.assertTrue(unresolved[0].kwargs["key"].startswith("protection:"))

    async def test_stalled_timeline_publish_never_holds_claimed_exit(self):
        repo = _Repo()
        publishing = asyncio.Event()
        cancelled = asyncio.Event()

        async def persist(run_id, state, *, timeline_events, **expected):
            saved = await repo.update_run_backend_protection_state(run_id, state, **expected)
            return {"run": saved, "timeline_events": [
                {**row, "strategy_run_id": run_id} for row in timeline_events
            ]}

        async def stalled(*_args):
            publishing.set()
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        repo.update_run_backend_protection_state_with_events = persist
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{
                "symbol": "NSE:INFY", "product": "CNC", "side": "BUY",
                "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94,
            }]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
        )
        with patch("backend.api.services.protection_runtime.alert_owner_nowait"), patch(
            "backend.api.services.protection_runtime.publish_event", side_effect=stalled,
        ) as publish:
            result = await asyncio.wait_for(runtime.evaluate_once(), 1)
            await asyncio.wait_for(publishing.wait(), 1)
            self.assertFalse(cancelled.is_set())
            self.assertEqual(result["triggered"], 1)
            runtime.exit_submitter.assert_awaited_once()
            self.assertTrue(repo.saved[0][1]["backend_protection_state"]["exit_claim_id"])
            self.assertTrue(repo.saved[-1][1]["backend_protection_state"]["exit_submitted"])
            runtime._queue_timeline_rows([{"strategy_run_id": "run-1"}] * 500)
            self.assertEqual(len(runtime._timeline_rows), 128)
            await asyncio.wait_for(runtime._timeline_task, 1)
            publish.assert_awaited_once()
            self.assertTrue(cancelled.is_set())
            self.assertFalse(runtime._timeline_rows)

    async def test_trigger_alerts_owner_after_claim_persist(self):
        repo = _Repo()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        with patch("backend.api.services.protection_runtime.alert_owner_nowait") as alert:
            await runtime.evaluate_once()

        alert.assert_called_once()
        self.assertTrue(alert.call_args.kwargs["key"].startswith("protection-trigger:"))
        self.assertEqual(alert.call_args.kwargs["title"], "Protection triggered")

    async def test_a_structure_aware_trigger_claims_and_submits_through_the_seam(self):
        """Gap C: a structure-aware trigger must actually SUBMIT its exits.

        The evaluator recommending orders is not a submission, and a protection rule
        that only recommends is a rule that does not protect.
        """
        structure = {
            "structure_digest": "digest-abc",
            "legs": [
                {"tradingsymbol": "SHORT-CE", "side": "SELL", "quantity": -75,
                 "exchange": "NFO", "product": "NRML", "structure_leg_id": "short"},
                {"tradingsymbol": "HEDGE-CE", "side": "BUY", "quantity": 75,
                 "exchange": "NFO", "product": "NRML", "structure_leg_id": "hedge",
                 "hedge_for": "SHORT-CE"},
            ],
            "closed_short_quantities": {"SHORT-CE": 75},
        }
        repo = _StructureRepo(structure=structure)
        exit_submitter = AsyncMock(return_value={"status": "closed"})
        structure_exit_submitter = AsyncMock(
            return_value={
                "submitted": True,
                "complete": True,
                "orders": [{"tradingsymbol": "HEDGE-CE"}],
                "trace": {
                    "structure_digest": "digest-abc",
                    "order_count": 1,
                    "naked_short_quantity": 0,
                },
            }
        )
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=exit_submitter,
            structure_exit_submitter=structure_exit_submitter,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 1)
        # The exit went through the SAME durable claim path the generic exit uses,
        # so idempotency and single-claim-per-exit are inherited rather than
        # re-implemented.
        structure_exit_submitter.assert_awaited_once()
        exit_submitter.assert_not_awaited()
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertTrue(state["exit_submitted"])
        # And the whole chain is traced, so a reader can see which link ran.
        trace = state["structure_exit"]
        self.assertEqual(trace["trace"]["structure_digest"], "digest-abc")
        self.assertEqual(trace["trace"]["order_count"], 1)  # the hedge releases
        self.assertEqual(trace["trace"]["naked_short_quantity"], 0)
        self.assertEqual(
            [order["tradingsymbol"] for order in trace["orders"]], ["HEDGE-CE"]
        )

    async def test_a_structure_trigger_with_no_claim_path_records_the_failure(self):
        """Fail-closed: an unavailable seam must not look like a submission."""
        repo = _StructureRepo(structure={
            "structure_digest": "digest-abc",
            "legs": [{"tradingsymbol": "SHORT-CE", "side": "SELL", "quantity": -75,
                      "exchange": "NFO", "product": "NRML"}],
        })
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=AsyncMock(side_effect=RuntimeError("claim path down")),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        # A failed submission is NOT counted as triggered, exactly as the generic
        # path behaves for a failing submitter — the counter means "an exit was
        # submitted", not "a rule fired".
        self.assertEqual(result["triggered"], 0)
        state = repo.saved[-1][1]["backend_protection_state"]
        # And the failure is recorded as evidence rather than dropped: the run never
        # reaches a pretend-submitted state.
        self.assertNotEqual(state.get("exit_submission_status"), "submitted")
        self.assertFalse(state["exit_submitted"])
        self.assertEqual(state["exit_submission_status"], "staged_exit_not_wired")
        self.assertFalse(state["structure_exit"]["submitted"])

    async def test_a_run_without_a_structure_keeps_todays_behaviour(self):
        """Regression: the non-structure path is untouched, key for key."""
        repo = _Repo()
        exit_submitter = AsyncMock(return_value={"status": "closed"})
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=exit_submitter,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 1)
        exit_submitter.assert_awaited_once()
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertTrue(state["exit_submitted"])
        # No structure keys appear anywhere on a non-structure run.
        self.assertNotIn("structure_exit", state)


    async def test_runtime_persists_error_without_breaking_loop(self):
        repo = _Repo()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(side_effect=RuntimeError("pnl broken")),
            exit_submitter=AsyncMock(),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["errors"], 1)
        self.assertEqual(repo.saved[0][1]["backend_protection_state"]["status"], "error")

    async def test_already_exit_submitted_does_not_duplicate_exit(self):
        repo = _Repo()
        repo.runs[0]["runtime_state"]["backend_protection_state"] = {"generation": 1, "exit_submitted": True, "status": "triggered"}
        exit_submitter = AsyncMock(return_value={"status": "closed"})
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=exit_submitter,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)
        exit_submitter.assert_not_awaited()

    async def test_generation_conflict_skips_stale_exit_submission(self):
        repo = _Repo()

        async def stale_generation_update(strategy_run_id, protection_state, *, expected_generation=None, expected_triggered_rule=None, expected_exit_claim_id=None):
            return None

        repo.update_run_backend_protection_state = stale_generation_update
        exit_submitter = AsyncMock(return_value={"status": "closed"})
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=exit_submitter,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)
        exit_submitter.assert_not_awaited()

    async def test_recent_exit_claim_prevents_duplicate_exit_submission(self):
        repo = _Repo()
        repo.runs[0]["runtime_state"]["backend_protection_state"] = {
            "generation": 1,
            "status": "triggered",
            "triggered_rule": "position_stoploss",
            "exit_claim_id": "claim-1",
            "exit_claimed_at": "2026-04-25T12:00:59+00:00",
            "exit_submitted": False,
        }
        exit_submitter = AsyncMock(return_value={"status": "closed"})
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=exit_submitter,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)
        exit_submitter.assert_not_awaited()

    async def test_submit_exception_records_unresolved_state_without_claiming_submission(self):
        repo = _Repo()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=AsyncMock(side_effect=RuntimeError("broker timeout")),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertEqual(state["status"], "triggered")
        self.assertFalse(state["exit_submitted"])
        self.assertEqual(state["exit_submission_status"], "unresolved")
        self.assertTrue(state["exit_claim_id"])

    async def test_unresolved_exit_adopts_acceptance_without_resubmitting(self):
        repo = _Repo()
        repo.runs[0]["runtime_state"]["backend_protection_state"] = {
            "generation": 2,
            "status": "triggered",
            "triggered_rule": "position_stoploss",
            "exit_claim_id": "claim-1",
            "exit_claimed_at": "2026-04-25T11:59:00+00:00",
            "exit_idempotency_key": "backend-protection:run-1:g2:position_stoploss:abc",
            "exit_submitted": False,
            "exit_submission_status": "unresolved",
        }
        submitter = AsyncMock()
        reconciler = AsyncMock(
            return_value={"status": "accepted", "broker_order_ids": ["OID-1"]}
        )
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(),
            exit_submitter=submitter,
            exit_reconciler=reconciler,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)
        submitter.assert_not_awaited()
        reconciler.assert_awaited_once()
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertTrue(state["exit_submitted"])
        self.assertEqual(state["exit_submission_status"], "reconciled_accepted")

    async def test_unresolved_exit_resubmits_only_after_non_acceptance_is_proven(self):
        repo = _Repo()
        repo.runs[0]["runtime_state"]["backend_protection_state"] = {
            "generation": 2,
            "status": "triggered",
            "triggered_rule": "position_stoploss",
            "exit_claim_id": "claim-1",
            "exit_claimed_at": "2026-04-25T11:59:00+00:00",
            "exit_idempotency_key": "backend-protection:run-1:g2:position_stoploss:abc",
            "exit_submitted": False,
            "exit_submission_status": "unresolved",
        }
        submitter = AsyncMock(return_value={"status": "closed"})
        reconciler = AsyncMock(return_value={"status": "not_accepted"})
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(
                return_value={
                    "legs": [
                        {
                            "symbol": "NSE:INFY",
                            "product": "CNC",
                            "side": "BUY",
                            "quantity": 1,
                            "net_quantity": 1,
                            "average_price": 100,
                            "last_price": 94,
                        }
                    ]
                }
            ),
            exit_submitter=submitter,
            exit_reconciler=reconciler,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 1)
        reconciler.assert_awaited_once()
        submitter.assert_awaited_once()
        self.assertTrue(repo.saved[-1][1]["backend_protection_state"]["exit_submitted"])

    async def test_deferred_exit_result_keeps_claim_for_retry_without_marking_exit_submitted(self):
        repo = _Repo()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=AsyncMock(return_value={"status": "deferred", "deferred": True, "message": "attribution pending"}),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertEqual(state["status"], "triggered")
        self.assertFalse(state["exit_submitted"])
        self.assertEqual(state["exit_submission_status"], "deferred")
        self.assertEqual(state["exit_result"]["status"], "deferred")
        self.assertTrue(state["exit_claim_id"])

    async def test_successful_exit_forces_terminal_state_if_final_cas_fails(self):
        repo = _Repo()
        calls = {"count": 0}

        async def flaky_update(strategy_run_id, protection_state, *, expected_generation=None, expected_triggered_rule=None, expected_exit_claim_id=None):
            calls["count"] += 1
            if calls["count"] == 2:
                return None
            runtime_state = dict(repo.runs[0]["runtime_state"])
            runtime_state["backend_protection_state"] = dict(protection_state)
            repo.saved.append((strategy_run_id, runtime_state))
            repo.runs[0]["runtime_state"] = runtime_state
            return dict(repo.runs[0])

        repo.update_run_backend_protection_state = flaky_update
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 94}]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 1)
        self.assertTrue(repo.saved[-1][1]["backend_protection_state"]["exit_submitted"])
        self.assertEqual(calls["count"], 3)

    async def test_non_trigger_update_does_not_overwrite_concurrent_claim(self):
        repo = _Repo()

        async def claimed_update(strategy_run_id, protection_state, *, expected_generation=None, expected_triggered_rule=None, expected_exit_claim_id=None):
            self.assertEqual(expected_triggered_rule, "")
            self.assertEqual(expected_exit_claim_id, "")
            return None

        repo.update_run_backend_protection_state = claimed_update
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [{"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1, "net_quantity": 1, "average_price": 100, "last_price": 100}]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result["triggered"], 0)

    async def test_submit_worker_protection_exit_forwards_claimed_idempotency_key(self):
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()), headers={})
        run = {"strategy_run_id": "run-1", "account_scope": "kite:paper-a"}
        state = {"triggered_rule": "basket_stoploss", "exit_idempotency_key": "backend-protection:run-1:g1:basket_stoploss:abc"}

        with patch("backend.api.services.control_plane.exit_control_strategy", new=AsyncMock(return_value={"status": "closed"})) as exit_mock:
            result = await submit_worker_protection_exit(request, run, state)

        self.assertEqual(result["status"], "closed")
        self.assertIsNotNone(exit_mock.await_args)
        kwargs = getattr(exit_mock.await_args, "kwargs", {})
        self.assertEqual(kwargs["idempotency_key"], "backend-protection:run-1:g1:basket_stoploss:abc")

    async def test_an_active_owner_row_keeps_a_closed_structure_protected(self):
        """B2.4 S2a: protection follows the OWNER ROW, not the worker run's status.

        The worker run here is ``closed``, so it is not in the generic
        per-run list. The structure is still owed its protective exit, and the
        owner row is the only reason the loop evaluates it at all.
        """
        repo = _OwnerRowRepo()
        owner_store = _OwnerMirrorStore()
        structure_exit = AsyncMock(
            return_value={
                "submitted": True,
                "complete": True,
                "reason": "submitted",
                "option_run_id": "opt_run_abc123",
                "stage_digest": "stage-1",
            }
        )
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            structure_exit_submitter=structure_exit,
            owner_store=owner_store,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 1, "triggered": 1, "errors": 0})
        structure_exit.assert_awaited_once()
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertTrue(state["exit_submitted"])
        # The claim is mirrored BEFORE the stage, and the stage verdict after it,
        # onto the option run's own owner row at its observed epoch.
        self.assertEqual(
            [(call[0], call[1]) for call in owner_store.calls],
            [("opt_run_abc123", "claimed"), ("opt_run_abc123", "none")],
        )
        self.assertEqual(owner_store.calls[0][3], 1)
        self.assertEqual(owner_store.calls[1][2], "stage-1")

    async def test_an_owner_row_supplies_the_missing_run_structure_identity(self):
        """An active option owner never falls through to whole-book liquidation."""
        repo = _OwnerRowRepo()
        repo.runs[0]["runtime_state"]["backend_protection"].pop("structure")
        owner_store = _OwnerMirrorStore()
        structure_exit = AsyncMock(
            return_value={
                "submitted": True,
                "complete": True,
                "reason": "submitted",
                "option_run_id": "opt_run_abc123",
                "stage_digest": "stage-1",
            }
        )
        exit_submitter = AsyncMock(return_value={"status": "closed"})
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=exit_submitter,
            structure_exit_submitter=structure_exit,
            owner_store=owner_store,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 1, "triggered": 1, "errors": 0})
        structure_exit.assert_awaited_once()
        exit_submitter.assert_not_awaited()

    async def test_an_owner_row_without_a_resolvable_structure_refuses(self):
        """Unknown structure identity is an error, never generic liquidation."""
        repo = _OwnerRowRepo(owner_policy={})
        repo.runs[0]["runtime_state"]["backend_protection"].pop("structure")
        exit_submitter = AsyncMock()
        structure_exit = AsyncMock()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=exit_submitter,
            structure_exit_submitter=structure_exit,
            owner_store=_OwnerMirrorStore(),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 1, "triggered": 0, "errors": 1})
        exit_submitter.assert_not_awaited()
        structure_exit.assert_not_awaited()
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertEqual(state["status"], "error")
        self.assertIn("OPTION_PROTECTION_STRUCTURE_UNKNOWN", state["error"])

    async def test_a_released_owner_row_is_not_evaluated(self):
        """Twin: no owner row, no evaluation - even for a structure we know about."""
        repo = _OwnerRowRepo(owner_state="released", also_in_run_list=False)
        owner_store = _OwnerMirrorStore()
        structure_exit = AsyncMock()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": []}),
            exit_submitter=AsyncMock(),
            structure_exit_submitter=structure_exit,
            owner_store=owner_store,
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 0, "triggered": 0, "errors": 0})
        structure_exit.assert_not_awaited()
        self.assertEqual(owner_store.calls, [])

    async def test_an_owner_row_whose_run_has_protection_off_is_not_evaluated(self):
        """Twin: the owner row carries ownership, not the on/off switch.

        A structure whose run declares no protection rule has nothing to fire and
        no structure identity to exit, so it stays on the path it had before the
        owner row existed - otherwise every plan-created structure would be
        re-written every pass for no decision at all.
        """
        repo = _OwnerRowRepo(also_in_run_list=False)
        repo.runs[0]["runtime_state"]["backend_protection"] = {"enabled": False}
        structure_exit = AsyncMock()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": []}),
            exit_submitter=AsyncMock(),
            structure_exit_submitter=structure_exit,
            owner_store=_OwnerMirrorStore(),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 0, "triggered": 0, "errors": 0})
        structure_exit.assert_not_awaited()

    async def test_a_structure_with_an_owner_row_is_evaluated_exactly_once(self):
        """One structure, one evaluation: the owner row wins over the run list.

        A worker run that appears in BOTH enumerations must not be claimed - and
        could not be submitted - twice by the same pass.
        """
        repo = _OwnerRowRepo(also_in_run_list=True)
        structure_exit = AsyncMock(
            return_value={"submitted": True, "complete": True, "reason": "submitted"}
        )
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            structure_exit_submitter=structure_exit,
            owner_store=_OwnerMirrorStore(),
            now_fn=lambda: datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc),
            squareoff_schedule={},
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 1, "triggered": 1, "errors": 0})
        structure_exit.assert_awaited_once()

    async def test_a_still_owed_stage_is_staging_and_an_unknown_send_is_unresolved(self):
        """The mirror carries the run's own stage verdict onto the owner row."""
        repo = _OwnerRowRepo()
        owner_store = _OwnerMirrorStore()
        structure_exit = AsyncMock(side_effect=[
            {
                "submitted": True,
                "complete": False,
                "reason": "submitted",
                "option_run_id": "opt_run_abc123",
                "stage_digest": "stage-2",
            },
            {
                "submitted": False,
                "complete": False,
                "reason": "stage_send_unknown",
                "option_run_id": "opt_run_abc123",
                "stage_digest": "stage-3",
            },
        ])
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(return_value={"legs": [
                {"symbol": "NSE:INFY", "product": "CNC", "side": "BUY", "quantity": 1,
                 "net_quantity": 1, "average_price": 100, "last_price": 94}
            ]}),
            exit_submitter=AsyncMock(return_value={"status": "closed"}),
            structure_exit_submitter=structure_exit,
            owner_store=owner_store,
            now_fn=clock,
            squareoff_schedule={},
        )

        await runtime.evaluate_once()
        self.assertEqual(owner_store.calls[-1][1], "staging")
        self.assertEqual(owner_store.calls[-1][2], "stage-2")

        # Past the claim's own throttle window, so the next pass re-derives the
        # stage instead of inheriting it, and this time cannot resolve it.
        clock.advance(180)
        await runtime.evaluate_once()
        self.assertEqual(owner_store.calls[-1][1], "unresolved")
        self.assertEqual(owner_store.calls[-1][2], "stage-3")

    async def test_a_staged_exit_continues_on_the_next_pass_without_a_long_wait(self):
        repo = _OwnerRowRepo()
        structure_exit = AsyncMock(
            side_effect=[
                {"submitted": True, "complete": False, "reason": "submitted"},
                {"submitted": True, "complete": True, "reason": "submitted"},
            ]
        )
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(
                return_value={
                    "legs": [
                        {
                            "symbol": "NSE:INFY",
                            "product": "CNC",
                            "side": "BUY",
                            "quantity": 1,
                            "net_quantity": 1,
                            "average_price": 100,
                            "last_price": 94,
                        }
                    ]
                }
            ),
            exit_submitter=AsyncMock(),
            structure_exit_submitter=structure_exit,
            owner_store=_OwnerMirrorStore(),
            now_fn=clock,
        )

        await runtime.evaluate_once()
        first_claim = repo.runs[0]["runtime_state"]["backend_protection_state"][
            "exit_claim_id"
        ]
        clock.advance(2.5)
        await runtime.evaluate_once()

        self.assertEqual(structure_exit.await_count, 2)
        self.assertEqual(
            repo.runs[0]["runtime_state"]["backend_protection_state"][
                "exit_claim_id"
            ],
            first_claim,
        )

    async def test_a_fresh_claim_is_not_re_submitted_inside_the_inflight_grace(self):
        repo = _StructureRepo(structure=dict(_OWNED_STRUCTURE))
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        repo.runs[0]["runtime_state"]["backend_protection_state"] = {
            "generation": 2,
            "status": "triggered",
            "triggered_rule": "position_stoploss",
            "exit_claim_id": "claim-1",
            "exit_claimed_at": (clock.now - timedelta(seconds=1)).isoformat(),
            "exit_submitted": False,
            "structure_exit_complete": False,
            "exit_submission_status": "submitted",
        }
        structure_exit = AsyncMock()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(),
            exit_submitter=AsyncMock(),
            structure_exit_submitter=structure_exit,
            now_fn=clock,
        )

        await runtime.evaluate_once()

        structure_exit.assert_not_awaited()

    async def _evaluate_option_metrics(self, *, index_tick, clock):
        from backend.options.execution.models import OptionRunState

        option_run = OptionRunState(
            strategy_run_id="opt_run_abc123",
            strategy_name="index_guard",
            product="NRML",
            status="entered",
            legs=[
                {
                    "leg_id": "plan:1",
                    "transaction_type": "SELL",
                    "tradingsymbol": "NIFTY22500CE",
                    "quantity": 75,
                    "instrument_token": 101,
                    "price": 100.0,
                }
            ],
            trades=[
                {
                    "leg_id": "plan:1",
                    "transaction_type": "SELL",
                    "quantity": 75,
                    "price": 100.0,
                    "phase": "entry",
                }
            ],
            protection={
                "underlying": "NIFTY",
                "structure_digest": "digest-owned",
                "rules": [
                    {
                        "key": "index-stop",
                        "metric": "index_ltp",
                        "operator": "lte",
                        "threshold": 22000.0,
                        "action": "exit",
                    }
                ],
            },
            metadata={},
        )
        repo = _OwnerRowRepo(
            owner_policy={
                "structure_digest": "digest-owned",
                "rules": [
                    {
                        "key": "index-stop",
                        "metric": "index_ltp",
                        "operator": "lte",
                        "threshold": 22000.0,
                        "action": "exit",
                    }
                ],
            }
        )
        repo.runs[0]["runtime_state"]["backend_protection"] = {"enabled": False}
        option_store = _OptionRunStore(option_run)

        async def index_token(_underlying, _exchange):
            return 1

        async def read_tick(token):
            if token == 1:
                return index_tick
            return {"last_price": 100.0, "received_at": clock.now.isoformat()}

        structure_exit = AsyncMock(
            return_value={"submitted": True, "complete": True, "reason": "submitted"}
        )
        generic_exit = AsyncMock()
        owner_store = _OwnerMirrorStore()
        runtime = WorkerProtectionRuntime(
            repo=repo,
            pnl_loader=AsyncMock(),
            exit_submitter=generic_exit,
            structure_exit_submitter=structure_exit,
            owner_store=owner_store,
            option_run_store=option_store,
            index_tick_loader=read_tick,
            option_tick_loader=read_tick,
            index_token_resolver=index_token,
            now_fn=clock,
            squareoff_schedule={},
        )
        return runtime, repo, option_store, structure_exit, generic_exit, owner_store

    async def test_a_fresh_option_index_stop_claims_one_staged_exit(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        runtime, repo, option_store, structure_exit, generic_exit, owner_store = (
            await self._evaluate_option_metrics(
                index_tick={
                    "last_price": 21900.0,
                    "received_at": clock.now.isoformat(),
                },
                clock=clock,
            )
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 1, "triggered": 1, "errors": 0})
        self.assertEqual(option_store.run.metadata["protection_metrics"]["index_ltp"], 21900.0)
        structure_exit.assert_awaited_once()
        generic_exit.assert_not_awaited()
        self.assertEqual(owner_store.calls[-1][1], "none")
        state = repo.saved[-1][1]["backend_protection_state"]
        self.assertTrue(state["exit_submitted"])
        self.assertEqual(state["triggered_rule"], "option:index-stop")

        clock.advance(10)
        await runtime.evaluate_once()
        structure_exit.assert_awaited_once()
        generic_exit.assert_not_awaited()

    async def test_closed_worker_owner_guards_survive_invalid_greeks(self):
        clock = _Clock(datetime(2026, 4, 27, 9, 31, tzinfo=timezone.utc))
        for packet, guard in [
            ({"token": 999}, "index-stop"),
            ({"gamma": "unreadable"}, "time_exit"),
            ({"theta": float("nan")}, "time_exit"),
        ]:
            with self.subTest(packet=packet):
                runtime, repo, store, stage, generic, _ = await self._evaluate_option_metrics(
                    index_tick={"last_price": 21900.0, "received_at": clock.now.isoformat()}
                    if guard == "index-stop" else None,
                    clock=clock,
                )
                store.run.legs[0]["expiry_key"] = "2026-05-26"
                repo.owner_policy["rules"][:0] = [
                    {"key": "theta", "metric": "net_theta", "operator": "gte", "threshold": 100},
                    {"key": "gamma", "metric": "net_gamma", "operator": "lte", "threshold": -0.05},
                ]
                repo.owner_policy["rules"].append(
                    {"key": "time_exit", "metric": "nse_minutes", "operator": "gte", "threshold": 900}
                )
                runtime.option_greeks_loader = AsyncMock(return_value={"contracts": [{"ce": {
                    "tsym": "NIFTY22500CE", "token": 101, "delta": 0.4, "gamma": 0.001,
                    "theta": -2.0, "vega": 8.0, "updated_at": clock.now.isoformat(), **packet,
                }}]})
                with patch("backend.api.services.protection_runtime.verified_session_window", return_value=object()):
                    await runtime.evaluate_once()

                self.assertIn("net_gamma", store.run.metadata["protection_metric_errors"])
                self.assertNotIn("net_theta", store.run.metadata["protection_metrics"])
                self.assertEqual(repo.saved[-1][1]["backend_protection_state"]["triggered_rule"], f"option:{guard}")
                stage.assert_awaited_once()
                generic.assert_not_awaited()

    async def test_an_exit_in_progress_continues_after_the_metric_clears(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        index_tick = {
            "last_price": 21900.0,
            "received_at": clock.now.isoformat(),
        }
        runtime, repo, _option_store, structure_exit, generic_exit, _owner_store = (
            await self._evaluate_option_metrics(index_tick=index_tick, clock=clock)
        )
        structure_exit.side_effect = [
            {"submitted": True, "complete": False, "reason": "submitted"},
            {"submitted": True, "complete": True, "reason": "submitted"},
        ]

        await runtime.evaluate_once()
        first_claim = repo.runs[0]["runtime_state"]["backend_protection_state"][
            "exit_claim_id"
        ]
        clock.advance(2.5)
        index_tick.update(
            {"last_price": 23000.0, "received_at": clock.now.isoformat()}
        )
        await runtime.evaluate_once()

        self.assertEqual(structure_exit.await_count, 2)
        generic_exit.assert_not_awaited()
        self.assertEqual(
            repo.runs[0]["runtime_state"]["backend_protection_state"][
                "exit_claim_id"
            ],
            first_claim,
        )

    async def test_option_metric_tokens_join_the_positions_subscription_set(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        runtime, _repo, _option_store, _structure_exit, _generic_exit, _owner_store = (
            await self._evaluate_option_metrics(
                index_tick={
                    "last_price": 21900.0,
                    "received_at": clock.now.isoformat(),
                },
                clock=clock,
            )
        )

        tokens = await runtime.collect_option_metric_subscription_tokens()

        # The index plus the open short leg; both are required to evaluate every
        # rule on this run without a silent missing-metric fallback.
        self.assertEqual(tokens, {1, 101})

    async def test_metric_only_changes_are_persisted_at_most_every_five_seconds(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        index_tick = {
            "last_price": 23000.0,
            "received_at": clock.now.isoformat(),
        }
        runtime, _repo, option_store, structure_exit, _generic_exit, _owner_store = (
            await self._evaluate_option_metrics(index_tick=index_tick, clock=clock)
        )

        for _ in range(3):
            index_tick["received_at"] = clock.now.isoformat()
            await runtime.evaluate_once()
            clock.advance(1)
        self.assertEqual(option_store.metric_updates, 1)

        clock.advance(5)
        index_tick["received_at"] = clock.now.isoformat()
        await runtime.evaluate_once()
        self.assertEqual(option_store.metric_updates, 2)

        clock.advance(1)
        index_tick.update(
            {"last_price": 21900.0, "received_at": clock.now.isoformat()}
        )
        await runtime.evaluate_once()
        self.assertEqual(option_store.metric_updates, 3)
        structure_exit.assert_awaited_once()

    async def test_a_stale_option_index_tick_is_omitted_and_never_exits(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        runtime, repo, option_store, structure_exit, generic_exit, _owner_store = (
            await self._evaluate_option_metrics(
                index_tick={
                    "last_price": 21900.0,
                    "received_at": "2026-04-25T12:00:40+00:00",
                },
                clock=clock,
            )
        )

        result = await runtime.evaluate_once()

        self.assertEqual(result, {"evaluated": 1, "triggered": 0, "errors": 0})
        self.assertNotIn("index_ltp", option_store.run.metadata["protection_metrics"])
        self.assertIn("index_ltp", option_store.run.metadata["protection_metric_errors"])
        structure_exit.assert_not_awaited()
        generic_exit.assert_not_awaited()

        # The first stale observation anchors the outage only.
        self.assertEqual(repo.timeline_events, [])
        self.assertIn("first_seen_at", repo.runs[0]["runtime_state"]["backend_protection_state"]["option_metric_unavailable"])

        # Below the 60-second threshold: no event, no alert.
        clock.advance(30)
        with patch("backend.api.services.protection_runtime.alert_owner_nowait") as alert:
            await runtime.evaluate_once()
            alert.assert_not_called()
            self.assertEqual(repo.timeline_events, [])
            # Crossing it writes the event and alerts the owner once; the outage
            # marker then suppresses repetition. The run never auto-exits.
            clock.advance(30)
            await runtime.evaluate_once()
            clock.advance(30)
            await runtime.evaluate_once()
            alert.assert_called_once()
        structure_exit.assert_not_awaited()
        unavailable_events = [
            event
            for event in repo.timeline_events
            if event["event_type"] == "OPTION_PROTECTION_METRIC_UNAVAILABLE"
        ]
        self.assertEqual(len(unavailable_events), 1)
        self.assertEqual(
            unavailable_events[0]["payload"]["missing_metrics"],
            [
                {
                    "metric": "index_ltp",
                    "reason": "underlying index LTP is missing or older than 10 seconds",
                }
            ],
        )


class TrailingStopRuntimeTests(unittest.IsolatedAsyncioTestCase):
    """Short 75 at 100; MTM = (100 - price) * 75. Trail arms at 1000 and follows by 500."""

    RULE = {
        "key": "trailing_stop", "metric": "strategy_mtm", "role": "trailing_stop", "operator": "lte",
        "threshold": 1000.0, "activate_at": 1000.0, "trail_by": 500.0, "action": "exit",
    }
    RULE_KEY = trailing_state_key(RULE)

    def _runtime(self, clock, prices, *, paper=False, option_store=None):
        from backend.options.execution.models import OptionRunState

        if option_store is None:
            option_run = OptionRunState(
                strategy_run_id="opt_run_abc123", strategy_name="trail", product="NRML", status="entered",
                legs=[{"leg_id": "plan:1", "transaction_type": "SELL", "tradingsymbol": "NIFTY22500CE",
                       "quantity": 75, "instrument_token": 101, "price": 100.0}],
                trades=[{"leg_id": "plan:1", "transaction_type": "SELL", "quantity": 75, "price": 100.0, "phase": "entry"}],
                protection={"underlying": "NIFTY", "structure_digest": "digest-owned", "rules": [dict(self.RULE)]},
                metadata={"execution_environment": "paper"} if paper else {},
            )
            option_store = _OptionRunStore(option_run)
        repo = _OwnerRowRepo(owner_policy={"structure_digest": "digest-owned", "rules": [dict(self.RULE)]})
        repo.runs[0]["runtime_state"]["backend_protection"] = {"enabled": False}
        repo.runs[0]["execution_mode"] = "paper" if paper else "live"
        repo.session_factory = None  # every paper fill here is already priced, so it is never opened

        async def index_token(_underlying, _exchange):
            return 1

        async def read_tick(token):
            if token == 1:
                return {"last_price": 22400.0, "received_at": clock.now.isoformat()}
            price = prices["price"]
            return None if price is None else {
                "last_price": price, "received_at": prices.get("at", clock.now.isoformat()),
                "exchange_timestamp": prices.get("exchange_at"),
            }

        structure_exit = AsyncMock(return_value={"submitted": True, "complete": True, "reason": "submitted"})
        runtime = WorkerProtectionRuntime(
            repo=repo, pnl_loader=AsyncMock(), exit_submitter=AsyncMock(), structure_exit_submitter=structure_exit,
            owner_store=_OwnerMirrorStore(), option_run_store=option_store, index_tick_loader=read_tick,
            option_tick_loader=read_tick, index_token_resolver=index_token, now_fn=clock, squareoff_schedule={},
        )
        return runtime, repo, option_store, structure_exit

    async def _drive(self, paper):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        prices = {"price": 95.0}  # MTM 375: below activation
        runtime, repo, store, structure_exit = self._runtime(clock, prices, paper=paper)

        async def tick(price):
            prices["price"] = price
            prices.pop("at", None)
            clock.advance(2.5)
            return await runtime.evaluate_once()

        await tick(95.0)
        self.assertNotIn("trailing_stops", store.run.metadata)  # not armed yet
        await tick(85.0)  # MTM 1125: armed
        self.assertEqual(store.run.metadata["trailing_stops"][self.RULE_KEY]["best"], 1125.0)
        await tick(80.0)  # MTM 1500
        await tick(83.0)  # MTM 1275: above 1000, holds, best does not drop
        self.assertEqual(store.run.metadata["trailing_stops"][self.RULE_KEY]["best"], 1500.0)
        structure_exit.assert_not_awaited()

        # A stale quote omits MTM: nothing moves and nothing fires, even far below the trail level.
        prices.update({"price": 99.0, "at": "2026-04-25T12:00:00+00:00"})
        clock.advance(2.5)
        await runtime.evaluate_once()
        structure_exit.assert_not_awaited()
        self.assertEqual(store.run.metadata["trailing_stops"][self.RULE_KEY]["best"], 1500.0)

        # Restart: a new runtime on the same durable run keeps best and fires from it.
        restarted, repo2, _, structure_exit2 = self._runtime(clock, prices, paper=paper, option_store=store)
        await self._tick_again(restarted, clock, prices, 86.0)  # MTM 1050: above 1000
        structure_exit2.assert_not_awaited()
        result = await self._tick_again(restarted, clock, prices, 92.0)  # MTM 600 <= 1500 - 500
        self.assertEqual(result, {"evaluated": 1, "triggered": 1, "errors": 0})
        structure_exit2.assert_awaited_once()
        state = repo2.saved[-1][1]["backend_protection_state"]
        self.assertEqual(state["triggered_rule"], "option:trailing_stop")

    async def _tick_again(self, runtime, clock, prices, price):
        prices["price"] = price
        prices.pop("at", None)
        clock.advance(2.5)
        return await runtime.evaluate_once()

    async def test_live_trailing_arms_ratchets_survives_restart_and_fires(self):
        await self._drive(paper=False)

    async def test_paper_trailing_uses_the_same_logic(self):
        await self._drive(paper=True)

    async def test_fresh_receipt_cannot_arm_a_trail_with_a_stale_exchange_timestamp(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        prices = {"price": 80.0, "exchange_at": "2026-04-25T12:00:30+00:00"}
        runtime, _, store, submit = self._runtime(clock, prices)
        await runtime.evaluate_once()
        self.assertNotIn("strategy_mtm", store.run.metadata["protection_metrics"])
        self.assertNotIn("trailing_stops", store.run.metadata)
        submit.assert_not_awaited()

    async def test_exit_decision_uses_the_peak_merged_under_the_run_lock(self):
        clock = _Clock(datetime(2026, 4, 25, 12, 1, tzinfo=timezone.utc))
        prices = {"price": 86.0}  # MTM 1050, too high to fire from the observed peak of 1200
        runtime, _, store, submit = self._runtime(clock, prices)
        def state(peak):
            return advance_trailing_state(metrics={"strategy_mtm": peak}, rules=[self.RULE], state={})

        store.run.metadata["trailing_stops"] = state(1200)
        committed = copy.deepcopy(store.run)
        committed.metadata["trailing_stops"] = state(1800)
        store.update_trailing_stops = Mock(return_value=committed)
        result = await runtime.evaluate_once()
        self.assertEqual(result, {"evaluated": 1, "triggered": 1, "errors": 0})
        submit.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
