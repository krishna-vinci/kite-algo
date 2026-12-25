# Development setup

[Documentation](README.md) / [Contributing](../CONTRIBUTING.md) / Development

Work in a dedicated checkout with no production configuration. The examples assume a POSIX shell and the repository root. Install only the tools for your change.

## A first pull request without a broker

Suppose a new user runs `kite-algo init etf` twice. Their edits must survive. Start with [the CLI tests](../tests/sdk/test_cli.py), then find `init_project` in [cli.py](../sdk/python/kite_algo_worker/cli.py). It checks for existing paths before writing. To improve the error, test the message and confirm the original file is untouched.

```sh
python3.11 -m venv .venv
. .venv/bin/activate
python -m pip install -e sdk/python pytest
python -m pytest tests/sdk/test_cli.py -q -k init
```

An editable install uses the source in this checkout. The [user quick start](../README.md#quick-start) uses the released package. Keep the environments separate when comparing them.

## Trace a request

For **Strategies → New code strategy → Import from your computer**, follow the source in order.

1. [The composer](../frontend-next/features/strategies/components/hosted-strategy-composer.tsx) hosts the [import panel](../frontend-next/features/strategies/components/sdk-import-panel.tsx). The [parser](../frontend-next/features/strategies/components/sdk-import.ts) reads the exported document.
2. [The frontend API client](../frontend-next/lib/hosted-strategies/api.ts) asks the server to check readiness. The [FastAPI router](../backend/api/routers/strategies.py) checks ownership and inputs.
3. [The repository](../backend/strategies/repository.py) stores strategy and version records. A saved version can exist without a job.
4. A later launch goes through the [supervisor](../backend/strategies/supervisor.py). Follow a decision through [proposal validation](../backend/strategies/proposals.py), [admission](../backend/strategies/admission.py) and [execution requests](../backend/strategies/execution_requests.py).
5. [Owner views](../backend/platform/owner_views.py) assemble what the user sees. The [journal](../backend/journaling/strategy_journal.py) reconstructs trades from evidence.

A useful first debugging question is whether the missing item is a saved version, a job, a decision, an execution request or a fill. Each has a different owner.

## Run focused checks

### Python and FastAPI

The backend needs additional packages. On Debian-like systems, building the PostgreSQL driver may require a compiler, Python headers and `libpq-dev`. Use Python 3.11 for parity with SDK CI.

```sh
. .venv/bin/activate
python -m pip install -r backend/requirements.txt -e sdk/python
export PYTHON_DOTENV_DISABLED=1
export DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
python -m pytest tests/strategies/test_nifty500_dual_engine.py -q -x
```

Use `-k` or `path::test_name` to narrow the test. Some suites install import stubs, so run PostgreSQL integration files in their own process.

### Disposable PostgreSQL

Use a free loopback port 15433. If anything already owns it, check that it is your disposable test instance. The app's 15432 port is outside the test environment. The following example uses memory-backed storage and the test-only password expected by the fixtures.

```sh
docker run --rm -d --name kite-contributor-tests \
  --tmpfs /var/lib/postgresql/data \
  -e POSTGRES_PASSWORD=testonly -e POSTGRES_DB=kite_test \
  -p 127.0.0.1:15433:5432 postgres:16-alpine
docker exec kite-contributor-tests pg_isready -U postgres -d kite_test
```

Wait for `accepting connections`. Read the test module header for its opt-in variable. The example below creates its own scratch databases.

```sh
export PYTHON_DOTENV_DISABLED=1 PGTZ=UTC
export DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
PROPOSALS_PG_URL="$DATABASE_URL" python -m pytest \
  tests/integration/test_proposals_plans_postgres.py -k TestInvalidation -q
```

When you are finished, stop **only** the disposable instance you created. Its temporary data disappears when it stops.

```sh
docker stop kite-contributor-tests
```

### Frontend

Use Node.js 22 and the committed npm lockfile. See [frontend development](../frontend-next/README.md) for the local proxy and route structure.

```sh
cd frontend-next
npm ci
npx vitest run features/strategies/components/sdk-import.test.tsx
npx eslint features/strategies/components/sdk-import-panel.tsx
npx tsc --noEmit
```

Run the type check when changing types or component signatures. For visual changes, inspect keyboard focus, small screens, long values and both colour schemes.

### Go market data

From the repository root, use the Go version in the [runtime Dockerfile](../market-runtime/Dockerfile) or a compatible toolchain.

```sh
cd market-runtime
go test ./internal/service/... -run Allocator
```

## Run a local stack

Most changes above can be tested without starting the app. For full integration use a separate machine or VM. Development and production Compose publish overlapping ports. The development file exposes database and Redis ports, mounts source and enables reload. Keep it on a private network.

Follow [authentication setup](getting-started.md#configure-authentication) in the new checkout. Use dedicated development credentials and keep live trading disabled. Startup applies migrations to the selected database. The development API and UI use the [development Compose file](../compose.dev.yml).

```sh
docker compose -f compose.dev.yml up --build
```

Open `http://localhost:13000`. The API is on port 18777 and the market runtime on 18780. The base development stack lacks the hosted supervisor. Use [the self-hosting guide](getting-started.md#start-and-verify) on a separate test installation for the complete hosted flow.

## When a check fails

- **Wrong SDK imported** — run `python -c 'import kite_algo_worker as sdk; print(sdk.__file__)'` and confirm it points into this checkout.
- **Skipped database tests** — read the module header and opt in explicitly. A skip provides no qualification evidence.
- **No orders from an imported file** — saving a version leaves it idle. Check the run, session trigger, market data, decision and approval in that order.
- **Production-only behaviour** — collect redacted timestamps and identifiers first. Reproduce with synthetic data in isolation. Never retry an uncertain order as a debugging step.

Return to [the contribution checklist](../CONTRIBUTING.md#what-reviewers-need).
