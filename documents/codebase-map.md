# Codebase map

[Documentation](README.md) / [Development](development.md) / Source locations

Start from the behaviour you want to change. Links point to the implementation in this repository.

| Task | Start with | Follow through |
| --- | --- | --- |
| Add a page or improve its copy | [Next.js routes](../frontend-next/app/) | [Features](../frontend-next/features/), [shared controls](../frontend-next/components/) |
| Change API startup or authentication | [FastAPI entry point](../backend/main.py) | [Bootstrap](../backend/app/bootstrap.py), [authentication](../backend/app/auth.py), [middleware](../backend/app/middleware.py) |
| Add or adjust a request | [Router registration](../backend/api/routers/__init__.py) | [Route handlers](../backend/api/routers/), [schemas](../backend/api/schemas/), [services](../backend/api/services/) |
| Work on hosted code | [Strategy routes](../backend/api/routers/strategies.py) | [Scheduling](../backend/strategies/scheduling.py), [supervisor](../backend/strategies/supervisor.py), [isolation](../backend/strategies/supervisor_isolation.py) |
| Trace a proposed change | [Worker proposals](../backend/api/routers/worker_proposals.py) | [Compilers](../backend/strategies/compiler/), [risk policy](../backend/strategies/risk_policy.py), [reservations](../backend/strategies/reservations.py), [approval](../backend/strategies/approvals.py) |
| Trace a simulated fill | [Paper executor](../backend/strategies/execution.py) | [Runtime](../backend/paper_runtime/), [accounting](../backend/execution_accounting/), [journal](../backend/journaling/) |
| Trace a live request | [Execution requests](../backend/strategies/execution_requests.py) | [Live service](../backend/strategies/live_service.py), [order services](../backend/broker_api/orders/) |
| Investigate an options exit | [Protection scheduler](../backend/api/services/protection_scheduler.py) | [Protection runtime](../backend/api/services/protection_runtime.py), [options](../backend/options/) |
| Change quotes or history | [Go runtime](../market-runtime/cmd/market-runtime/main.go) | [Subscriptions](../market-runtime/internal/service/), [market history](../backend/broker_api/market/), [catalog](../backend/broker_api/instruments/) |
| Work on alerts or screening | [Alerts](../backend/alerts/) | [Workflows](../backend/workflows/), [screeners](../backend/screeners/) |
| Improve the research assistant | [Assistant router](../backend/assistant/router.py) | [Backend tools](../backend/assistant/), [assistant UI](../frontend-next/features/assistant/) |
| Extend the Python SDK | [Worker package](../sdk/python/kite_algo_worker/) | [CLI](../sdk/python/kite_algo_worker/cli.py), [templates](../sdk/python/kite_algo_worker/templates/), [tests](../tests/sdk/) |
| Change storage | [Database setup](../backend/app/database.py) | [Alembic migrations](../backend/alembic/versions/), [integration tests](../tests/integration/) |

## Choosing a home for a change

A strategy-specific calculation belongs in the strategy. A rule that must apply even when the worker is stopped belongs on the server. A UI component may format an amount, but the backend owns the accounting result. If you add a worker capability, check the matching worker endpoint and permission checks before exposing a client helper.

For a worked trace, see [importing a strategy](development.md#trace-a-request). For tests, use [the focused commands](development.md#run-focused-checks).
