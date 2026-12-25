# Platform overview

[Documentation](README.md) / Architecture

Kite Algo is a self-hosted system for turning a strategy decision into a position you can account for. You can also use it to inspect charts, watch a set of stocks or review the journal without running a strategy.

## Follow one decision

Suppose the **Practice** book for a strategy contains three ETF units. Your code wants five units total.

| Stage | What happens | Where to look |
| --- | --- | --- |
| Setup | You choose a version, execution mode, permissions and inputs. A schedule can launch a job. | [Strategies](../frontend-next/features/strategies/) |
| Decision | Python reads the inputs and returns a target of five. A session decision can record a hold instead. | [Session decisions](../backend/strategies/session_decisions.py) |
| Plan | The server resolves the instrument and freezes the proposed change. | [Proposals](../backend/strategies/proposals.py) |
| Checks | The server checks the book, allocation and applicable policy. A manual approval or a valid standing grant may be required. | [Admission](../backend/strategies/admission.py) and [requests](../backend/strategies/execution_requests.py) |
| Execution | With a settled book of three units, the required change is a buy of two. Practice sends this to the simulator. | [Paper executor](../backend/strategies/execution.py) |
| Fill | If one unit fills, four units are held. The other unit may still be outstanding. Reconcile the outstanding work before making a new request. | [Attribution](../backend/strategies/attribution.py) |
| Review | The owner can inspect the job, approval, actual holdings and recorded fills separately. | [Owner views](../backend/platform/owner_views.py) and [journal](../backend/journaling/strategy_journal.py) |

A **setup** keeps the strategy identity and settings. A **version** freezes the source and requested capabilities. A **job** is one launch. A **run** identifies the work and fills that belong together. A strategy can hold a position after its worker stops.

## How the services fit

```mermaid
flowchart TD
    Web[Next.js browser UI] -->|HTTP| API[FastAPI]
    Web -->|WebSocket| Feed[Go market runtime]
    Feed --> Redis[(Redis)]
    Redis --> API
    API <--> PG[(PostgreSQL)]
    Runner[Hosted supervisor] -->|Launch and progress| API
    Runner --> Child[Strategy process]
    Child -->|Scoped calls| Gateway[Worker gateway]
    Gateway --> API
    External[External Python worker] -->|Worker API| API
    API --> Paper[Practice simulator]
    API -->|Authorized live work| Broker[Kite]
    Broker -->|Market data| Feed
```

- **Next.js** displays state and collects explicit actions. It forwards API and streaming requests to the appropriate services.
- **FastAPI** controls identity, permissions, scheduling, risk checks and the order lifecycle. The supervisor starts hosted code in separate processes.
- **PostgreSQL** records durable decisions, requests, attribution and journal evidence. **Redis** carries transient data and coordination signals.
- **The Go runtime** maintains market subscriptions. A recent HTTP response can still contain an old exchange price. Check the timestamp and stale flag.
- **The optional assistant** can summarize information through scoped tools. Interpret explanations alongside the underlying market data, saved decision and actual fills.

## What can go wrong

| Observation | Check before acting |
| --- | --- |
| A schedule fired without a trade | Did the trigger become due? Did the strategy record a hold, refuse stale data or request approval? |
| The job finished while options are open | Look for a server protection owner, its heartbeat, exit rules and any unresolved stage. |
| A holding looks wrong | Compare the setup's attributed fills with open work and broker evidence. A net account quantity cannot prove ownership by itself. |
| A result changed after data refresh | Compare the frozen decision inputs, membership date, price timestamps and charges. Historical closes can be revised. |
| The app server is down | Server-managed protection depends on that process and its connections. Follow the [operator runbook](runbooks/README.md). Verify exposure before any retry. |

Use [the codebase map](codebase-map.md) for source locations and the [platform reference](kite-algo-platform-reference.md) for deeper implementation notes. The reference records different development milestones. Check the running release before relying on an older feature description.
