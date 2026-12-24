# Personal rollout · 23 December 2026 IST

**Deployed and checked pre-open.** Suitable for personal research and supervised Practice with the data limits below. No unattended live qualification, funded test, order or new schedule was part of this release. Existing live authority remains in force. A scheduled run with an autonomous grant can execute without a further prompt.

## Release and recovery

- API `code-87a921025436` and frontend `release-87a921025436` are running. The manifest SHA-256 is `87a921025436decc4659e4a279239e3912cc2e1732decaef8ef63ba92e766d22`. The deployment preceded the commit. 581 of 582 manifest files match source revision `fe6f71f` byte for byte. The sole difference is an unrelated local edit to `frontend-next/README.md` included in the build context. All application code matches. Private operator files and configuration remain separate.
- The gateway and runner restarted with the API. The runner retained the prior image `75013a3ba2c4` and SDK 0.15.1. Research stayed separate. Market runtime did not restart.
- A verified 82,867,770-byte PostgreSQL archive preceded the one approved migration from `20261220_learning` to `20261222_assistant_workspace`. Six additive tables. Lock timeout 5 seconds, statement timeout 20 seconds. Assistant, chat, Jev, watches and memory enabled. External delivery off. No permission, grant or schedule change.
- Rollback artifacts are under the private operator state directory, keyed by `rollback-20261223-053150-code-87a9210` and `rollback-20261223-053356-ui-87a9210`. Preserve the schema and use the compatible API image `compat-87a921025436` with the prior UI if rollback is separately authorized. Recheck idle state, writer ownership, grants, schedules, schema, health and exits. No production downgrade or restore was attempted. Archive catalog verification alone does not prove restore.
- Three existing Pi Opus 5.6 High sessions reviewed selected source for release risks, load interpretation and the neutral experiment. Operator checks used the actual deployment.

## Reconciliation with separate approval

A fresh coherent read-only Kite snapshot showed zero open NFO positions. All 30 broker fills across the seven affected contracts had one exact journal match apiece. All 15 owner/contract totals were zero. Four old setups accounted for 14 of the fills. Their seven stale rows matched the prior audit keys and quantities. No pending work or active protection owner was present.

A second verified archive of 82,880,108 bytes preceded the refresh. A read-only fold returned zero exposure, zero anomalies and zero unresolved identities. Using the existing attribution publisher and projection and fill locks, one transaction rebuilt only the four live summaries. Their versions advanced. Before commit the operator compared other summaries, bindings, fills, option records, reassignments, adjustment lines, writer claims, schedules and grants. All matched. The post-commit check found four refreshed states, zero nonzero NFO rows, one existing CNC projection and one writer. The watchdog still reports exposure because the CNC position remains. Two historical option exits still lack explicit links in the separate option ledger. No audit entries were rewritten.

## Production data check

The verified 22 December lists and post-close bars covered 50/50 NIFTY 50, 14/14 NIFTY Bank and 500/500 NIFTY 500. All three refresh states were complete without review flags. Check the new session's refresh again before relying on it.

Running the daily technicals engine directly with read-only production data returned 50 stocks, including four for the tech filter. All had a close, weight, EMA 8/16 and RSI 14. EMA 50 and the 30-session return were available for 49. TECHM has a discontinuity between 25 and 26 November. [NSE’s TECHM bonus notice](https://nsearchives.nseindia.com/content/circulars/FAOP77656.pdf) gives a 1:1 bonus effective 30 November. The stored break occurs earlier. Recheck the entire adjusted series against a consistent source before using it. Do not multiply selected rows blindly. Three current NIFTY 500 symbols showed an absolute daily jump above 35% since 1 October. This is a review flag, not proof of a data error.

Recorded NIFTY rosters begin on 21 December. Two of the last 30 completed sessions had full dated rosters and one had complete attribution inputs. The engine correctly withheld 30-session point contributions. Keep collecting dated observations or validate historical constituents and weights from a point-in-time source. Do not project today's basket backwards. No candle or membership edits were made.

## Verification record

These are historical commands for this rollout. The local operator files are private. **Do not replay the apply steps.**

- Candidate build, imports, schema checks and web smoke passed. The initial isolated import needed disposable JWT configuration. Only the local check harness changed.
- Final release checks passed before and after each switch. Each pass covered seven pages, five platform reads, eight AI reads and three access checks. Four routes rendered at 1366 px and 390 px on the candidate and production. No external notification or live model answer was tested by the browser.
- 78 focused options tests passed with three warnings. The first synthetic chain had impossible credit relative to wing width. It was rejected. Only the fixture prices changed for the passing run. No production builder change. The earlier 628 checks belong to master §5.66.
- The read-only journal, projection, daily technicals and gap checks completed. The scoped rebuild, idle and authority assertions passed.

```bash
D=_local/release-2312-ai
bash "$D/build.sh"
bash "$D/pre.sh"
bash "$D/candidate.sh"
bash "$D/web.sh"
# One-time production switches already completed
bash "$D/pre.sh" apply
bash "$D/web.sh" apply
bash -c 'source _local/practice-overview-20261221/ui3/auth.sh && python3 -B _local/release-2312-ai/read.py'
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=18000' kite-app python -B - < "$D/ownership.py"
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=18000' kite-app python -B - < "$D/fold.py"
python3 "$D/bound.py" | docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on' kite-app python -B -
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=18000' kite-app python -B - < "$D/daily.py"
docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on -c statement_timeout=18000' kite-app python -B - < "$D/gap.py"
export PYTHON_DOTENV_DISABLED=1 PYTHONPATH=sdk/python:. DATABASE_URL=postgresql://postgres:testonly@127.0.0.1:15433/kite_test
.venv/bin/python -m pytest "$D/test_structure.py" tests/options/test_ready_made_builder.py tests/options/test_options_protection_evaluator.py -q --tb=short --disable-warnings
```

## Next evidence, in order

1. Before the first due live schedule, check intent, grant, current holdings, login, independent Kite access, one writer and notifications. No extra execution is needed to read status. Outstanding authority is independent of the release verdict.
2. Check the session’s calendar, roster, spot, forwards and chain freshness after open. Five expiries were listed pre-open with no live spot or forward. Check coverage before interpreting a missing quote.
3. After a full hour of verified minutes, ask how many NIFTY 50 stocks rose in the last hour. Compare endpoints, membership and counts against an independent minute calculation. Reject day-to-date substitution. Check a volatile round trip separately.
4. Pin one candidate and collect the master §4.9 evidence. Verify watchdog delivery, protection across interruption, timing and exact decisions on real due sessions. The 20.079-second gap and failed strict mixed-load gate remain open. Automatic live restart remains off. A narrow one-setup test can establish only that scope. No new live proof without specific approval.
