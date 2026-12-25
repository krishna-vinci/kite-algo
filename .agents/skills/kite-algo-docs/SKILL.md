---
name: kite-algo-docs
description: Use in Kite Algo when adding, changing, removing or reviewing a feature, user flow, strategy example, SDK or API contract, permission, data source, deployment requirement or runtime limit. Update affected public guides alongside the implementation. Skip internal-only changes with no reader impact.
---

# Maintain Kite Algo documentation

Do this in the same change as the feature. Use the project's contributor and testing rules. This skill never authorizes a commit, deployment, broker call, notification or live operation.

1. Inspect the actual diff, including newly created files. For a PR, compare with its merge base. Identify the reader, the old and new behavior, permission boundary, defaults, required data and observable result. Check source and a targeted test for each material claim. Use the implementation reference as a map. Never rely on a plan or a release report as proof.
2. Follow the reader's path from [the docs index](../../../documents/README.md). Update the existing guide in place. Pick the smallest useful set of pages.

| Change | Update |
| --- | --- |
| New task or changed first run | Root README for the entry point, documents/README.md for navigation, documents/getting-started.md for installation |
| Market, AI, alerts, screeners, trading or investing | Relevant task guide in documents/guides/ and the corresponding section in documents/kite-algo-platform-reference.md |
| Strategy, dashboard, research, SDK or CLI | documents/code-strategies.md, documents/algo-worker-sdk-guide.md or sdk/python/README.md. Check the shipped SDK skills and example as applicable |
| API, MCP, data, runtime or service | Nearest package README or operator runbook, implementation reference, and the contributor map if ownership changed |
| Installation, migration or recovery | Relevant setup and runbook pages. Include prerequisites, failure signs, verification and safe rollback |

3. Open with a concrete user goal. Give the exact screen labels or command, a small safe example, what success looks like and what to do when data or permissions are missing. Distinguish Practice from real orders and a draft from an active schedule. For time-sensitive data state the window, timezone, coverage and freshness. Label local, optional and unverified behavior accurately. Never promise profitability, safety or delivery times.
4. Search for the previous label, path, default or limit. Correct active instructions and inbound links. Keep historical reports intact. Link to one canonical explanation instead of copying it. Use relative repository links and synthetic values. Exclude private hostnames, personal paths, accounts, keys, logs, broker payloads and real trades.
5. Verify safe examples against their source or a synthetic fixture. Run only affected tests and `python3 scripts/check_public_docs.py` at the repository root. For new files check the final staged or committed tree too. Check GitHub rendering of navigation and tables. A link check cannot establish feature accuracy.
6. Report which reader-facing pages changed, what was verified, and what still needs a market session or operator approval. If the change is internal only, explain why no guide changed. Never add a placeholder paragraph just to satisfy a check.
