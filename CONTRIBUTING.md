# Contributing to Kite Algo

[Documentation](documents/README.md) · [Development setup](documents/development.md) · [Codebase map](documents/codebase-map.md) · [Security](SECURITY.md)

You can make a useful contribution without a broker account. Pick one user-visible behaviour, follow the request from the screen to the code that owns it, and write down what success looks like.

## Your first change

1. Start from the repository's `development` branch. Use a separate topic branch for your change.
2. Pick a small task below. Read the relevant test before changing the implementation.
3. Follow the [development setup](documents/development.md) for just that part of the system.
4. Reproduce the problem on synthetic data. Add a focused regression test where behaviour changes.
5. Run the affected checks, inspect your diff and update the user guide when the workflow changes.

| First task | Implementation | Closest check |
| --- | --- | --- |
| Improve an SDK validation message | [CLI](sdk/python/kite_algo_worker/cli.py) | [CLI tests](tests/sdk/test_cli.py) |
| Clarify a Practice import | [Import panel](frontend-next/features/strategies/components/sdk-import-panel.tsx) | [Import tests](frontend-next/features/strategies/components/sdk-import.test.tsx) |
| Explain a portfolio hold | [Portfolio example](examples/hosted_platform/nifty500_dual_engine.py) | [Allocation tests](tests/strategies/test_nifty500_dual_engine.py) |
| Handle a special market session | [Daily candles](backend/broker_api/market/daily_candle_finalization.py) | [Calendar cases](tests/broker_api/test_daily_candle_finalization.py) |
| Improve subscription allocation | [Go service](market-runtime/internal/service/) | [Allocator tests](market-runtime/internal/service/allocator_test.go) |

## Boundaries that matter

- A hosted strategy proposes a target. The backend validates, authorizes, executes and attributes it. Preserve approval checks and worker permissions.
- Practice and live books have different effects. Scope reads and actions to the same setup, account and execution mode. Use synthetic data in tests.
- Keep order identity and recovery evidence intact. A timeout can leave an unknown outcome. A retry needs proof that it cannot duplicate an order.
- Keep reductions, protective exits and reconciliation available when new entries are blocked.
- Keep the Go market runtime responsible for broker tick connections. Reuse its feeds.
- Preserve existing evidence and migrations. Discuss changes to execution, accounting, credentials or data ownership before a large implementation.

## Running checks

Run only the relevant test files. Use the [commands by subsystem](documents/development.md#run-focused-checks). A change to live execution, funds, attribution, authorization or worker credentials needs coverage across the affected area. PostgreSQL tests use a dedicated disposable server on `127.0.0.1:15433`. Never point tests at your app database.

## What reviewers need

Include the user-visible problem, the previous and expected behaviour, affected modes, commands and results. Mention skipped checks, migration requirements, rollback steps and unresolved risks. For UI changes, show a narrow and a wide layout using synthetic data. For SDK changes, check the [published package guide](sdk/python/README.md) and the [release workflow](.github/workflows/publish-kite-algo-worker.yml).

Keep fixes separate from unrelated formatting. Never include credentials, account identifiers, raw broker payloads or session cookies in examples, screenshots or issue reports. Report vulnerabilities privately under the [security policy](SECURITY.md).

## Keep the guides current

Update the guide a reader would use for the changed behavior in the same pull request. Show one safe example, its expected result and any limitations. For example, when a scan gains a new candle interval, update the [screener guide](documents/guides/screeners.md), its supported intervals and any limits on historical results.

Follow the [documentation skill](.agents/skills/kite-algo-docs/SKILL.md). Stage new pages before running `python3 scripts/check_public_docs.py` so the check can catch links to files missing from Git. Pull requests and pushes to `development` and `main` run the same check. It checks local files and Markdown headings in the public guides and suggests areas for review. Verify screen names, rendered links and behavior by hand.
