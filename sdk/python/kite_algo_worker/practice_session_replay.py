"""Replay one observed paper session through the same hosted callback code."""

from copy import deepcopy
from dataclasses import asdict
from types import SimpleNamespace

from .cadence import Lookback, Trigger, _investment_proposal, _readonly
from .hosted import ChildContext
from .practice import CoverageError, _ACCEPTED, _NO_EXECUTION, _digest, _integer, _json, _proposal_digest, _time


class _Session:
    def __init__(self, simulation, start, frames):
        self.simulation = simulation
        self.start = start
        self.frames = iter(frames)
        self.next_frame = next(self.frames, None)
        self.state = {}
        self.revision = None
        self.bound = False
        self.driven = False
        self.plan = None
        self.proposal = None
        self._time(start)

    def _time(self, row):
        now = _time(row["available_at"])
        if self.simulation.now is not None and now < self.simulation.now:
            raise CoverageError("session observations are out of order")
        self.simulation.now = now
        return now

    def _pop(self):
        row = self.next_frame
        self.next_frame = next(self.frames, None)
        return row

    def _market(self):
        while self.next_frame is not None and self.next_frame["type"] in {"quote", "bar"}:
            self.simulation.apply(self._pop(), None)

    def cadence(self, trigger, *, day=None, lookbacks=()):
        if self.bound or (day is not None and day != self.start["session_date"]):
            raise CoverageError("unrecorded session cadence binding")
        spec = trigger if isinstance(trigger, Trigger) else Trigger(**trigger)
        recorded = {"catch_up_seconds": 0, **self.start["trigger"]}
        if _json(asdict(spec)) != _json(recorded):
            raise CoverageError("strategy cadence differs from the recorded trigger")
        series = [item if isinstance(item, Lookback) else Lookback(**item) for item in lookbacks]
        if _digest(_json([asdict(item) for item in series])) != self.start["lookbacks_sha256"]:
            raise CoverageError("strategy lookbacks differ from the recorded inputs")
        self.bound = True
        return self

    def stream(self, callback, *, mode="quote"):
        if mode != self.start.get("quote_mode", "quote"):
            raise CoverageError("strategy changed the recorded quote mode")
        return self._drive("stream", callback)

    def run_clock(self, callback, *, data_reader=None, stop=None, clock=None, sleep=None, intended_day=None):
        if data_reader is not None:
            raise CoverageError("custom clock inputs were not recorded")
        return self._drive("clock", callback, stop=stop, intended_day=intended_day)

    def _drive(self, driver, callback, *, stop=None, intended_day=None):
        if self.driven or self.start["driver"] != driver:
            raise CoverageError("strategy changed the recorded session driver")
        self.driven = True
        while stop is None or not stop():
            self._market()
            if self.next_frame is None:
                return
            row = self._pop()
            self._time(row)
            if row["type"] == "session_skip" and driver == "stream":
                yield {"status": "skipped"}
                continue
            if row["type"] != "session_decision":
                raise CoverageError("unexpected session observation or unrequested execution")
            if intended_day is not None and row["snapshot"]["session"]["intended_date"] != intended_day:
                raise CoverageError("strategy changed the intended session date")
            outcome = self._evaluate(row, callback)
            if driver == "clock":
                outcome["missed_slots"] = 0
                if row["watermark"].get("catch_up") is True:
                    outcome["catch_up"] = True
            yield outcome

    def _evaluate(self, row, callback):
        sim = self.simulation
        revision = _integer(row["revision"])
        when = _time(row["decision_time"])
        preview = row["snapshot"]["session"]
        window = self.start["bounds"]
        if not (max(_time(preview["first_at"]), _time(window["opens_at"]), _time(window["due_at"]))
                <= when < min(_time(preview["cutoff"]), _time(window["closes_at"]), _time(window["stop_at"]))
                and when <= sim.now):
            raise CoverageError("decision falls outside the recorded session")
        if self.start["trigger"].get("catch_up_seconds") and not (
            preview.get("catch_up_until") and when < _time(preview["catch_up_until"])
        ):
            raise CoverageError("decision falls outside the investment catch-up window")
        if self.revision is not None and revision != self.revision + 1:
            raise CoverageError("recorded session revisions are discontinuous")
        self.revision = revision
        if _digest(_json(self.state)) != row["state_before_sha256"]:
            raise CoverageError("recorded session state is not reproducible")
        evaluation_id = f"session:offline:{self.start['session_date']}:{revision}"
        inputs = {"trigger_key": row["trigger_key"], "evaluation_id": evaluation_id,
                  "decision_time": row["decision_time"], "revision": revision, "state": self.state,
                  "snapshot": row["snapshot"], "watermark": row["watermark"]}
        sim.current = {"evaluation_id": evaluation_id, "at": row["decision_time"],
                       "proposal": None, "notes": [], "outcome": "no_op"}
        sim.staged = None
        sim.evaluations.append(sim.current)
        sim.interrupt("worker")
        result = callback(_readonly(inputs))
        if not isinstance(result, dict) or set(result) != {"next_state", "proposal"}:
            raise CoverageError("invalid replay session decision")
        refused = row["watermark"].get("catch_up") is True and not _investment_proposal(result["proposal"])
        if refused:
            result = {"proposal": None, "next_state": self.state}
        proposal = result["proposal"]
        expected = None if proposal is None else _proposal_digest(proposal, full=True)
        if expected != row["proposal_sha256"]:
            sim.current.update(outcome="proposal_changed", proposal=proposal)
            raise CoverageError("session replay proposal differs from observed paper decision")
        if _digest(_json(result["next_state"])) != row["state_after_sha256"]:
            sim.current.update(outcome="state_changed", proposal=proposal)
            raise CoverageError("session replay state differs from observed paper decision")
        self.state = result["next_state"]
        self.plan = None
        self.proposal = None
        outcome = {"status": row["status"], "evaluation_id": evaluation_id,
                   "strategy_run_id": sim.run_id, "execution_environment": "paper", "next_state": self.state}
        if refused:
            outcome["reason"] = "catch_up_requires_investment"
        if proposal is not None:
            proposal = {**proposal, "evaluation_id": evaluation_id, "evaluation_kind": "session_occurrence"}
            sim.current["proposal"] = proposal
            sim.current["outcome"] = "observed_plan"
            plan_status = row["plan_status"]
            outcome["proposal_result"] = {"status": plan_status}
            if plan_status == "validated":
                self.plan = f"practice-plan-{revision}"
                self.proposal = proposal
                proposal_id = f"practice-proposal-{revision}"
                outcome["proposal_result"].update(proposal_id=proposal_id, plan={
                    "plan_id": self.plan, "proposal_id": proposal_id, "strategy_id": "offline",
                    "account_id": sim.config.account_scope,
                })
        return outcome

    def request_execution(self, plan_id, *, idempotency_key):
        sim = self.simulation
        self._market()
        row = self.next_frame
        if (not self.plan or plan_id != self.plan or row is None
                or row["type"] != "session_execution" or row["revision"] != self.revision):
            raise CoverageError("execution request has no matching paper observation")
        self._pop()
        self._time(row)
        sim.interrupt("reject", "network")
        sim.paper_observations.append({"evaluation_id": sim.current["evaluation_id"],
                                      "available_at": row["available_at"], "state": row["status"],
                                      "proposal_sha256": _proposal_digest(self.proposal, full=True)})
        if row["status"] in _ACCEPTED:
            # The decision already owns its displayed proposal. The local
            # simulator consumes the same proposal once for its own fill model.
            sim.current["proposal"] = None
            sim.submit_and_request_execution(self.proposal, idempotency_key=idempotency_key)
            sim._schedule()
        elif row["status"] not in _NO_EXECUTION:
            raise CoverageError("session execution acceptance unavailable")
        self.plan = None
        return {"status": row["status"]}


def replay_session(simulation, main, start, frames):
    if simulation.header.get("environment") != "paper" or simulation.evaluations:
        raise CoverageError("expected one bound paper session")
    playback = _Session(simulation, start, frames)
    simulation.config = SimpleNamespace(account_scope="offline:practice", hosted_occurrence={
        "evaluation_kind": "session_occurrence", "schedule_id": "offline", "session_date": start["session_date"],
        **start["bounds"],
    })
    simulation.session_nonce = "offline"
    simulation.request_execution = playback.request_execution
    ctx = ChildContext(params=deepcopy(simulation.header.get("params", {})), client=simulation, run=simulation,
                       scratch=simulation.scratch, template_id="hosted:offline", execution_mode="paper",
                       run_id=simulation.run_id)

    def cadence(trigger=None, *, day=None, lookbacks=()):
        return playback.cadence(ctx.params["trigger"] if trigger is None else trigger, day=day, lookbacks=lookbacks)

    ctx.cadence = cadence
    if main(ctx) not in (None, 0):
        raise CoverageError("strategy returned a failure status during replay")
    playback._market()
    if not playback.driven or playback.next_frame is not None:
        raise CoverageError("strategy did not consume the recorded session")
