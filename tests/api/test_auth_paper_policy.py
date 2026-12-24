import unittest
from types import SimpleNamespace
from unittest.mock import patch

from fastapi import HTTPException

from tests.support.test_support import install_dependency_stubs

install_dependency_stubs()

from backend.api.routers.auth import (  # noqa: E402
    PaperAccountResetRequest,
    PaperAccountUpsertRequest,
    PaperPracticeMoneyRequest,
    PaperStrategyExitRequest,
    exit_paper_strategy,
    list_paper_strategies,
    reset_paper_account,
    runtime_status,
    set_paper_practice_money,
    upsert_paper_account,
)


class _FakePaperRuntimeService:
    def __init__(self):
        self.reset_calls = []
        self.ensure_calls = []
        self.exit_calls = []
        self.summary = {"account": {"account_scope": "default"}, "strategies": []}

    async def reset_account(self, account_scope, *, starting_balance=None):
        self.reset_calls.append({"account_scope": account_scope, "starting_balance": starting_balance})
        return {"ok": True, "account_scope": account_scope}

    async def set_practice_cash(self, account_scope, *, amount):
        self.practice_calls = getattr(self, "practice_calls", []) + [(account_scope, amount)]
        return {"changed": True, "available_funds": float(amount), "blocked_funds": 0.0}

    async def ensure_account(self, account_scope, *, starting_balance=None):
        self.ensure_calls.append({"account_scope": account_scope, "starting_balance": starting_balance})
        return SimpleNamespace(model_dump=lambda mode=None: {"account_scope": account_scope, "starting_balance": starting_balance})

    async def get_strategy_summary(self, account_scope):
        return self.summary

    async def exit_strategy(self, *, account_scope: str, strategy_id: str):
        self.exit_calls.append({"account_scope": account_scope, "strategy_id": strategy_id})
        return {"status": "success", "strategy_id": strategy_id, "results": []}


class _FakePaperMarketEngine:
    def __init__(self):
        self.sync_calls = 0

    async def sync_subscriptions(self):
        self.sync_calls += 1

    def status(self):
        return {"status": "running"}


class AuthPaperPolicyTests(unittest.IsolatedAsyncioTestCase):
    async def test_runtime_status_keeps_paper_fields_without_an_evaluator(self):
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    paper_runtime_service=_FakePaperRuntimeService(),
                    paper_market_engine=_FakePaperMarketEngine(),
                )
            )
        )

        with patch("backend.api.routers.auth.require_app_user"):
            status = await runtime_status(request)

        self.assertIsNone(status["algo_runtime"])
        self.assertEqual(
            status["paper_runtime"],
            {"available": True, "market_engine": {"status": "running"}},
        )

    async def test_reset_succeeds_without_an_evaluator_and_syncs_subscriptions(self):
        paper_service = _FakePaperRuntimeService()
        market_engine = _FakePaperMarketEngine()
        request = SimpleNamespace(
            app=SimpleNamespace(
                state=SimpleNamespace(
                    paper_runtime_service=paper_service,
                    paper_market_engine=market_engine,
                )
            )
        )

        with patch("backend.api.routers.auth.require_app_user", return_value=SimpleNamespace(username="admin", role="admin")):
            result = await reset_paper_account(request, "kite:paper-a", PaperAccountResetRequest(starting_balance=500000))

        self.assertEqual(result["ok"], True)
        self.assertEqual(len(paper_service.reset_calls), 1)
        self.assertEqual(paper_service.reset_calls[0]["starting_balance"], 500000)
        self.assertEqual(market_engine.sync_calls, 1)

    async def test_upsert_account_requires_auth(self):
        paper_service = _FakePaperRuntimeService()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(paper_runtime_service=paper_service)))

        with patch("backend.api.routers.auth.require_app_user", side_effect=HTTPException(status_code=401, detail="Unauthorized")):
            with self.assertRaises(HTTPException) as ctx:
                await upsert_paper_account(request, "kite:paper-a", PaperAccountUpsertRequest(starting_balance=150000))

        self.assertEqual(ctx.exception.status_code, 401)
        self.assertEqual(paper_service.ensure_calls, [])

    async def test_list_paper_strategies_exposes_exit_capabilities_for_manual_and_tracked_groups(self):
        paper_service = _FakePaperRuntimeService()
        paper_service.summary = {
            "account": {"account_scope": "default"},
            "strategies": [
                {
                    "strategy_id": "run-1",
                    "is_open": True,
                    "mode": "paper",
                    "summary_fields": [],
                    "capabilities": {"can_exit_strategy": False, "exit_reason": "pending"},
                },
                {
                    "strategy_id": "manual:256265:MIS",
                    "is_open": True,
                    "mode": "paper",
                    "summary_fields": [],
                    "capabilities": {"can_exit_strategy": False, "exit_reason": "manual"},
                },
            ],
        }
        store = SimpleNamespace(get_run=lambda run_id: {"execution_mode": "paper", "canonical_strategy": {}, "algo_instance_id": "algo-1"} if run_id == "run-1" else None)
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(paper_runtime_service=paper_service, option_strategy_store=store, journal_service=None)))

        with patch("backend.api.routers.auth.require_app_user", return_value=SimpleNamespace(username="admin", role="admin")):
            result = await list_paper_strategies(request, account_scope="default")

        tracked = next(item for item in result["strategies"] if item["strategy_id"] == "run-1")
        manual = next(item for item in result["strategies"] if item["strategy_id"].startswith("manual:"))
        self.assertEqual(tracked["capabilities"]["can_exit_strategy"], True)
        self.assertIsNone(tracked["capabilities"]["exit_reason"])
        self.assertIn("exit_strategy", tracked["capabilities"]["allowed_actions"])
        self.assertEqual(tracked["capabilities"]["risk_schema"], [])
        self.assertEqual(manual["capabilities"]["can_exit_strategy"], False)
        self.assertIn("manual paper activity", manual["capabilities"]["exit_reason"].lower())
        self.assertEqual(manual["capabilities"]["allowed_actions"], [])
        self.assertEqual(manual["capabilities"]["risk_schema"], [])

    async def test_exit_strategy_rejects_manual_groups_before_store_lookup(self):
        paper_service = _FakePaperRuntimeService()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(paper_runtime_service=paper_service, option_strategy_store=SimpleNamespace(get_run=lambda _run_id: None), journal_service=None)))

        with patch("backend.api.routers.auth.require_app_user", return_value=SimpleNamespace(username="admin", role="admin")):
            with self.assertRaises(HTTPException) as ctx:
                await exit_paper_strategy(request, "default", PaperStrategyExitRequest(strategy_id="manual:256265:MIS"))

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(paper_service.exit_calls, [])

    async def test_practice_money_route_passes_the_amount_to_the_paper_service(self):
        service = _FakePaperRuntimeService()
        request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(paper_runtime_service=service)))
        with patch("backend.api.routers.auth.require_app_user"):
            result = await set_paper_practice_money(request, "kite:paper-a", PaperPracticeMoneyRequest(amount=200000))

        self.assertTrue(result["changed"])
        self.assertEqual(service.practice_calls[0][0], "kite:paper-a")
        self.assertEqual(float(service.practice_calls[0][1]), 200000.0)
