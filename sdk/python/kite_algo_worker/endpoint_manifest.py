"""Audited public worker endpoint contract used by SDK coverage checks.

The manifest deliberately describes the public worker surface instead of the
whole application OpenAPI document.  It is a reviewable maintenance contract:
new backend worker operations must add an explicit entry and both clients must
expose the mapped helper.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class EndpointContract:
    method: str
    path: str
    public_method: str
    response_kind: str = "json"
    mutates: bool = False
    async_public_method: str | None = None

    @property
    def resolved_async_method(self) -> str:
        return self.async_public_method or self.public_method


def _e(
    method: str,
    path: str,
    public_method: str,
    *,
    response_kind: str = "json",
    mutates: bool = False,
    async_public_method: str | None = None,
) -> EndpointContract:
    return EndpointContract(
        method=method,
        path=path,
        public_method=public_method,
        response_kind=response_kind,
        mutates=mutates,
        async_public_method=async_public_method,
    )


WORKER_HTTP_ENDPOINTS = (
    _e("GET", "/worker/account/portfolio", "get_account_portfolio"),
    _e("POST", "/worker/decisions/begin", "begin_decision", mutates=True),
    _e("POST", "/worker/decisions/commit", "commit_decision", mutates=True),
    _e("POST", "/worker/decisions/checkpoint", "decision_checkpoint"),
    _e("GET", "/worker/fundamentals/export.csv", "export_fundamentals_csv", response_kind="text"),
    _e("GET", "/worker/fundamentals/features", "get_fundamentals_features"),
    _e("GET", "/worker/fundamentals/statements", "get_fundamentals_statements"),
    _e("GET", "/worker/fundamentals/status", "get_fundamentals_status"),
    _e("POST", "/worker/fundamentals/sync", "refresh_fundamentals", mutates=True),
    _e("GET", "/worker/funds", "get_funds"),
    _e("GET", "/worker/gtt/triggers", "list_gtts"),
    _e("POST", "/worker/gtt/triggers", "place_gtt", mutates=True),
    _e("DELETE", "/worker/gtt/triggers/{trigger_id}", "delete_gtt", mutates=True),
    _e("GET", "/worker/gtt/triggers/{trigger_id}", "get_gtt"),
    _e("PUT", "/worker/gtt/triggers/{trigger_id}", "modify_gtt", mutates=True),
    _e("GET", "/worker/health", "health"),
    _e("POST", "/worker/indicators", "calculate_indicator"),
    _e("POST", "/worker/heartbeat", "heartbeat", mutates=True),
    _e("POST", "/worker/market/cadence/preview", "preview_cadence"),
    _e("GET", "/worker/market/calendar", "get_market_calendar"),
    _e("GET", "/worker/market/calendar/status", "get_market_calendar_status"),
    _e("GET", "/worker/market/candles", "get_candles"),
    _e("GET", "/worker/market/candles/stream", "stream_candles", response_kind="sse"),
    _e("GET", "/worker/market/history", "get_historical_candles"),
    _e("GET", "/worker/market/indices/{source_list}", "get_index_constituents"),
    _e("GET", "/worker/market/indices/{source_list}/status", "get_index_constituent_status"),
    _e("GET", "/worker/market/instruments/resolve", "resolve_ticker"),
    _e("POST", "/worker/market/instruments/resolve", "resolve_tickers"),
    _e("GET", "/worker/market/instruments/search", "search_tickers"),
    _e("POST", "/worker/market/quotes", "get_quotes"),
    _e("POST", "/worker/market/snapshot", "get_market_snapshot"),
    _e("GET", "/worker/market/ticks/stream", "stream_ticks", response_kind="sse"),
    _e("GET", "/worker/market-data/indices", "get_market_indices"),
    _e("GET", "/worker/market-data/candles", "get_market_candles"),
    _e("GET", "/worker/market-data/movers", "get_market_movers"),
    _e("GET", "/worker/market-data/volatility", "get_market_volatility"),
    _e("GET", "/worker/market-data/returns", "get_market_returns"),
    _e("GET", "/worker/market-data/options-snapshot", "get_market_options_snapshot"),
    _e("GET", "/worker/market-data/global", "get_global_markets"),
    _e("GET", "/worker/market-data/calendar", "get_economic_calendar"),
    _e("POST", "/worker/options/runs", "options.create_run", mutates=True),
    _e("POST", "/worker/options/runs/{strategy_run_id}/enter", "options.enter", mutates=True),
    _e("POST", "/worker/options/runs/{strategy_run_id}/exit", "options.exit", mutates=True),
    _e("POST", "/worker/options/runs/{strategy_run_id}/preview-entry", "options.preview_run_entry"),
    _e("POST", "/worker/options/runs/{strategy_run_id}/preview-exit", "options.preview_exit"),
    _e("PUT", "/worker/options/runs/{strategy_run_id}/protection", "options.update_protection", mutates=True),
    _e("POST", "/worker/options/runs/{strategy_run_id}/protection/replay", "options.replay_protection"),
    _e("GET", "/worker/options/runs/{strategy_run_id}/protection/state", "options.get_protection_state"),
    _e("GET", "/worker/options/runs/{strategy_run_id}/state", "options.get_run_state"),
    _e("POST", "/worker/options/strategies/preview", "options.preview_strategy"),
    _e("GET", "/worker/options/underlyings/{underlying}/analytics/max-pain", "options.get_max_pain"),
    _e("GET", "/worker/options/underlyings/{underlying}/analytics/pcr", "options.get_pcr"),
    _e("GET", "/worker/options/underlyings/{underlying}/chain", "options.get_chain"),
    _e("GET", "/worker/options/underlyings/{underlying}/expiries", "options.list_expiries"),
    _e("GET", "/worker/options/underlyings/{underlying}/greeks", "options.get_greeks"),
    _e("GET", "/worker/options/underlyings/{underlying}/mini-chain", "options.get_mini_chain"),
    _e("POST", "/worker/options/underlyings/{underlying}/selection/resolve", "options.resolve_contracts"),
    _e("GET", "/worker/options/underlyings/{underlying}/session", "options.ensure_session"),
    _e("GET", "/worker/orders", "list_orders"),
    _e("GET", "/worker/orders/{order_id}", "get_order_snapshot"),
    _e("POST", "/worker/orders/{order_id}/cancel", "cancel_order", mutates=True),
    _e("GET", "/worker/orders/{order_id}/history", "get_order_history"),
    _e("POST", "/worker/orders/{order_id}/modify", "modify_order", mutates=True),
    # proposals and frozen plans (G5)
    _e("POST", "/worker/proposals", "submit_proposal", mutates=True),
    _e("POST", "/worker/executions", "request_execution", mutates=True),
    _e("POST", "/worker/runs/{strategy_run_id}/conversion", "convert_position", mutates=True),
    _e("GET", "/worker/executions", "list_execution_requests"),
    _e("GET", "/worker/executions/{request_id}", "get_execution_request"),
    _e("GET", "/worker/runs/{strategy_run_id}/positions", "get_owned_work"),
    _e("POST", "/worker/runs", "create_run", mutates=True),
    _e("GET", "/worker/runs", "list_runs"),
    _e("GET", "/worker/runs/{strategy_run_id}", "get_run"),
    _e("GET", "/worker/runs/{strategy_run_id}/baskets", "list_baskets"),
    _e("GET", "/worker/runs/{strategy_run_id}/baskets/{basket_execution_id}", "get_basket"),
    _e("GET", "/worker/runs/{strategy_run_id}/brackets", "list_brackets"),
    _e("POST", "/worker/runs/{strategy_run_id}/brackets", "create_bracket", mutates=True),
    _e("GET", "/worker/runs/{strategy_run_id}/brackets/{bracket_intent_id}", "get_bracket"),
    _e("POST", "/worker/runs/{strategy_run_id}/brackets/{bracket_intent_id}/cancel", "cancel_bracket", mutates=True),
    _e("DELETE", "/worker/runs/{strategy_run_id}/claim-session", "release_session", mutates=True),
    _e("POST", "/worker/runs/{strategy_run_id}/claim-session", "claim_session", mutates=True),
    _e("POST", "/worker/runs/{strategy_run_id}/decision-events", "log_decision_event", mutates=True),
    _e("GET", "/worker/runs/{strategy_run_id}/execution-events", "list_execution_events"),
    _e("GET", "/worker/runs/{strategy_run_id}/execution-events/stream", "stream_execution_events", response_kind="sse"),
    _e("POST", "/worker/runs/{strategy_run_id}/exit", "exit_run", mutates=True),
    _e("GET", "/worker/runs/{strategy_run_id}/funds", "get_run_funds"),
    _e("POST", "/worker/runs/{strategy_run_id}/heartbeat", "run_heartbeat", mutates=True),
    _e("POST", "/worker/runs/{strategy_run_id}/intents", "place_order", mutates=True),
    _e("GET", "/worker/runs/{strategy_run_id}/pnl", "get_run_pnl"),
    _e("POST", "/worker/runs/{strategy_run_id}/progress", "run_progress", mutates=True),
    _e("POST", "/worker/runs/{strategy_run_id}/notify", "notify_run", mutates=True),
    _e("GET", "/worker/runs/{strategy_run_id}/pnl/stream", "stream_run_pnl", response_kind="sse"),
    _e("POST", "/worker/runs/{strategy_run_id}/preview/basket", "preview_basket"),
    _e("POST", "/worker/runs/{strategy_run_id}/preview/order", "preview_order"),
    _e("PATCH", "/worker/runs/{strategy_run_id}/protection", "update_backend_protection", mutates=True),
    _e("PATCH", "/worker/runs/{strategy_run_id}/risk", "patch_risk", mutates=True),
    _e("GET", "/worker/runs/{strategy_run_id}/safety-check", "safety_check"),
    _e("GET", "/worker/runs/{strategy_run_id}/timeline", "list_timeline"),
    _e("GET", "/worker/runs/{strategy_run_id}/timeline/stream", "stream_timeline", response_kind="sse"),
    _e("GET", "/worker/trades", "list_trades"),
)

WORKER_WEBSOCKET_PATHS = (
    "/worker/ws/market/ticks",
    "/worker/ws/market/candles",
    "/worker/ws/runs/{strategy_run_id}/pnl",
)

__all__ = ["EndpointContract", "WORKER_HTTP_ENDPOINTS", "WORKER_WEBSOCKET_PATHS"]


# ---------------------------------------------------------------------------
# Alerts-platform authoring surface (Phase 4 F6/SDK).
#
# A CURATED list, deliberately separate from WORKER_HTTP_ENDPOINTS: it covers
# the operations an operator or a Phase 4 example actually needs, so the SDK
# obligation is bounded and reviewable rather than "wrap every mounted route".
# Paths are relative to the platform mount (``AlgoWorkerConfig.platform_prefix``,
# default ``/api``), NOT to the worker prefix used above.
#
# Not wrapped here on purpose: internal/worker-only routes with no authoring
# story (evaluation-ownership internals, catalog publication, journal, paper
# runtime). Adding one means adding an entry and both client methods.
# ---------------------------------------------------------------------------

PLATFORM_OPERATIONS = (
    # capability discovery + dry runs (read-only, no persistence)
    _e("GET", "/worker/workflows/capabilities", "workflow_capabilities"),
    _e("POST", "/worker/workflows/validate", "validate_workflow"),
    _e("POST", "/worker/workflows/preview", "preview_workflow"),
    # workflow CRUD and lifecycle
    _e("POST", "/worker/workflows", "create_workflow", mutates=True),
    _e("POST", "/worker/workflows/import", "import_workflow", mutates=True),
    _e("GET", "/worker/workflows", "list_workflows"),
    _e("GET", "/worker/workflows/{workflow_id}", "get_workflow"),
    _e("PATCH", "/worker/workflows/{workflow_id}", "update_workflow", mutates=True),
    _e("POST", "/worker/workflows/{workflow_id}/activate", "activate_workflow", mutates=True),
    _e("POST", "/worker/workflows/{workflow_id}/pause", "pause_workflow", mutates=True),
    _e("POST", "/worker/workflows/{workflow_id}/resume", "resume_workflow", mutates=True),
    _e("POST", "/worker/workflows/{workflow_id}/archive", "archive_workflow", mutates=True),
    _e("GET", "/worker/workflows/{workflow_id}/events", "workflow_events"),
    _e("GET", "/worker/workflows/{workflow_id}/health", "workflow_health"),
    _e("GET", "/worker/workflows/{workflow_id}/export", "export_workflow"),
    # universes
    _e("POST", "/worker/universes", "create_universe", mutates=True),
    _e("GET", "/worker/universes", "list_universes"),
    _e("GET", "/worker/universes/{name}", "get_universe"),
    _e("POST", "/worker/universes/{name}/resolve", "resolve_universe", mutates=True),
    _e("GET", "/worker/universes/{name}/revisions", "universe_revisions"),
    _e("POST", "/worker/universes/preview", "preview_universe"),
    # screeners
    _e("GET", "/worker/screeners/{workflow_id}/runs", "screener_runs"),
    _e("GET", "/worker/screeners/runs/{run_id}", "screener_run"),
    _e("POST", "/worker/screeners/{workflow_id}/runs", "run_screener", mutates=True),
    _e("GET", "/worker/screeners/{workflow_id}/events", "screener_events"),
    _e("POST", "/worker/screeners/preview", "preview_screener"),
    # notification channels
    _e("GET", "/worker/notification-channels", "list_notification_channels"),
    _e("POST", "/worker/notification-channels", "upsert_notification_channel", mutates=True),
    _e("POST", "/worker/notification-channels/{channel_id}/test", "test_notification_channel", mutates=True),
    # external signal producers (Phase 4 F10)
    _e("GET", "/worker/signals/producers", "list_signal_producers"),
    _e("POST", "/worker/signals/producers", "create_signal_producer", mutates=True),
    _e("GET", "/worker/signals/producers/{name}", "get_signal_producer"),
    _e("POST", "/worker/signals/producers/{name}/revoke", "revoke_signal_producer", mutates=True),
    _e("POST", "/worker/signals/producers/{name}/credentials", "issue_signal_credential", mutates=True),
    _e(
        "POST",
        "/worker/signals/producers/{name}/credentials/{token_id}/revoke",
        "revoke_signal_credential",
        mutates=True,
    ),
    _e("POST", "/worker/signals/values", "submit_signal_value", mutates=True),
    _e("GET", "/worker/signals/values", "list_signal_values"),
    _e("GET", "/worker/signals/health", "signals_health"),
)
