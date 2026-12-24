"""Proposal envelopes, pinned catalog reads and plan compilation (G5).

The pinned-generation read exists because the current-only view
(``public.instrument_catalog_published_v``) resolves whatever the catalog says
*now*. A frozen plan must resolve against the generation that was published when
the decision was validated, so this suite pins the difference directly: two
generations re-mapping one broker token, and a read at each generation returning
that generation's instrument while the current view returns only the newer one.

SQLite runs with the established ``public.`` ATTACH fixture.
"""

from __future__ import annotations

import unittest

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend.strategies.compiler.base import member_hash
from backend.workflows.repository import Base
import backend.strategies.models  # noqa: F401  registers the hosted tables on Base
import backend.strategies.attribution_models  # noqa: F401  registers the proposal tables

G1 = "11111111-1111-1111-1111-111111111111"
G2 = "22222222-2222-2222-2222-222222222222"
G_STAGING = "33333333-3333-3333-3333-333333333333"
G3 = "44444444-4444-4444-4444-444444444444"
T3 = "2026-09-15T00:00:00+00:00"
INST_OLD = "aaaaaaaa-0000-0000-0000-000000000001"
INST_NEW = "bbbbbbbb-0000-0000-0000-000000000002"
INST_OTHER = "cccccccc-0000-0000-0000-000000000003"
T1 = "2026-09-01T00:00:00+00:00"
T2 = "2026-09-10T00:00:00+00:00"


class ProposalTestCase(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def _attach_public(dbapi_connection, connection_record):
            _ = connection_record
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("ATTACH DATABASE ':memory:' AS public")
            cursor.execute(
                """
                CREATE TABLE public.instrument_catalog_generations (
                    id TEXT PRIMARY KEY, status TEXT, published_at TEXT
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE public.instrument_catalog_records (
                    instrument_id TEXT PRIMARY KEY, exchange TEXT, tradingsymbol TEXT,
                    lifecycle_status TEXT NOT NULL DEFAULT 'active',
                    current_generation_id TEXT,
                    instrument_type TEXT, expiry TEXT, lot_size INTEGER, tick_size REAL,
                    underlying TEXT,
                    strike REAL, option_type TEXT
                )
                """
            )
            cursor.execute(
                """
                CREATE TABLE public.instrument_broker_mappings (
                    mapping_id TEXT PRIMARY KEY, instrument_id TEXT, broker TEXT,
                    broker_exchange TEXT, broker_symbol TEXT, broker_token INTEGER,
                    valid_from_generation TEXT, valid_to_generation TEXT, is_current INTEGER
                )
                """
            )
            # The current-only view: exactly the shape the production view has
            # (published/degraded generation + current mapping + non-retired).
            cursor.execute(
                """
                CREATE VIEW public.instrument_catalog_published_v AS
                SELECT r.instrument_id AS instrument_id,
                       r.exchange AS exchange,
                       r.tradingsymbol AS tradingsymbol,
                       r.lifecycle_status AS lifecycle_status,
                       m.broker AS broker,
                       m.broker_symbol AS broker_symbol,
                       m.broker_token AS broker_token,
                       r.current_generation_id AS catalog_generation
                FROM public.instrument_catalog_records r
                JOIN public.instrument_catalog_generations g
                  ON g.id = r.current_generation_id
                 AND g.status IN ('published', 'degraded')
                 AND r.lifecycle_status <> 'retired'
                JOIN public.instrument_broker_mappings m
                  ON m.instrument_id = r.instrument_id
                 AND m.is_current = 1
                """
            )
            cursor.execute(
                """
                CREATE TABLE public.universe_revisions (
                    id TEXT PRIMARY KEY, universe_id TEXT, revision INTEGER,
                    members TEXT NOT NULL DEFAULT '[]', member_count INTEGER NOT NULL DEFAULT 0,
                    source_generation TEXT, coverage TEXT NOT NULL DEFAULT '{}',
                    resolved_at TEXT, created_at TEXT
                )
                """
            )
            dbapi_connection.commit()

        self.factory = sessionmaker(bind=self.engine)
        self._register_orm_tables()

    def _register_orm_tables(self):
        from backend.strategies.attribution_models import (
            Strategy,
            StrategyIdea,
            StrategyAdmissionPolicy,
            StrategyPlan,
            StrategyProposalJournal,
        )
        from backend.workflows.repository import Base as _Base

        _Base.metadata.create_all(
            self.engine,
            tables=[
                StrategyIdea.__table__,
                Strategy.__table__,
                StrategyPlan.__table__,
                StrategyProposalJournal.__table__,
                # A weights plan freezes its capital basis from the recorded
                # admission policy, so the table is part of the fixture.
                StrategyAdmissionPolicy.__table__,
            ],
        )

    def tearDown(self):
        self.engine.dispose()

    # -- seeding ------------------------------------------------------------

    def seed_generation(self, gid, status, published_at):
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_generations (id, status, published_at) "
                    "VALUES (:id, :status, :published_at)"
                ),
                {"id": gid, "status": status, "published_at": published_at},
            )
            session.commit()

    def seed_record(self, instrument_id, *, symbol, lifecycle="active", generation=G2):
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_records "
                    "(instrument_id, exchange, tradingsymbol, lifecycle_status, current_generation_id) "
                    "VALUES (:id, 'NSE', :symbol, :lifecycle, :generation)"
                ),
                {
                    "id": instrument_id,
                    "symbol": symbol,
                    "lifecycle": lifecycle,
                    "generation": generation,
                },
            )
            session.commit()

    def seed_mapping(self, mapping_id, instrument_id, *, token, symbol, valid_from, valid_to=None,
                     is_current=1):
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.instrument_broker_mappings "
                    "(mapping_id, instrument_id, broker, broker_exchange, broker_symbol, "
                    " broker_token, valid_from_generation, valid_to_generation, is_current) "
                    "VALUES (:mid, :iid, 'kite', 'NSE', :symbol, :token, :vf, :vt, :cur)"
                ),
                {
                    "mid": mapping_id,
                    "iid": instrument_id,
                    "symbol": symbol,
                    "token": token,
                    "vf": valid_from,
                    "vt": valid_to,
                    "cur": is_current,
                },
            )
            session.commit()

    def seed_universe_revision(self, revision_id, members, *, universe_id="uni-1", revision=1,
                               source_generation=G1):
        import json as _json

        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.universe_revisions "
                    "(id, universe_id, revision, members, member_count, source_generation, coverage, "
                    " resolved_at, created_at) "
                    "VALUES (:id, :universe_id, :revision, :members, :count, :gen, '{}', "
                    " '2026-09-01T00:00:00+00:00', '2026-09-01T00:00:00+00:00')"
                ),
                {
                    "id": revision_id,
                    "universe_id": universe_id,
                    "revision": revision,
                    "members": _json.dumps(sorted(members)),
                    "count": len(members),
                    "gen": source_generation,
                },
            )
            session.commit()

    def seed_remapped_catalog(self):
        """One token, two generations: G1 mapped it to INST_OLD, G2 to INST_NEW."""
        self.seed_generation(G1, "published", T1)
        self.seed_generation(G2, "published", T2)
        self.seed_record(INST_OLD, symbol="RELIANCE", lifecycle="active", generation=G1)
        self.seed_record(INST_NEW, symbol="RELIANCE", lifecycle="active", generation=G2)
        self.seed_mapping("m-old", INST_OLD, token=100, symbol="RELIANCE", valid_from=G1,
                          valid_to=G2, is_current=0)
        self.seed_mapping("m-new", INST_NEW, token=100, symbol="RELIANCE", valid_from=G2,
                          is_current=1)


# ---------------------------------------------------------------------------
# Task 2: pinned read, compiler registry, single_instrument, plan hash
# ---------------------------------------------------------------------------


class PinnedCatalogReadTests(ProposalTestCase):
    def _read(self, generation):
        from backend.strategies.compiler.base import PinnedCatalogRead

        return PinnedCatalogRead(session_factory=self.factory, generation=generation)

    def test_pinned_read_resolves_generation_content_not_current(self):
        self.seed_remapped_catalog()

        at_g1 = self._read(G1).resolve_token(100, exchange="NSE", symbol="RELIANCE")
        at_g2 = self._read(G2).resolve_token(100, exchange="NSE", symbol="RELIANCE")
        self.assertEqual(at_g1["instrument_id"], INST_OLD)
        self.assertEqual(at_g2["instrument_id"], INST_NEW)

        # The current-only view knows nothing about the older pin.
        with self.factory() as session:
            current = [
                str(row[0])
                for row in session.execute(
                    text(
                        "SELECT instrument_id FROM public.instrument_catalog_published_v "
                        "WHERE broker = 'kite' AND broker_token = 100"
                    )
                ).fetchall()
            ]
        self.assertEqual(current, [INST_NEW])

    def test_batch_pin_matches_single_lookup_and_refuses_ambiguous_symbols(self):
        self.seed_remapped_catalog()
        keys = [("NSE", "RELIANCE"), ("BSE", "RELIANCE"), ("NSE", "UNKNOWN")]
        for generation in (G1, G2):
            pinned = self._read(generation)
            self.assertEqual(pinned.resolve_symbols(keys), {
                keys[0]: pinned.resolve_symbol(*keys[0]),
            })
        self.seed_mapping("ambiguous", INST_OLD, token=999, symbol="reliance", valid_from=G2)
        self.assertEqual(self._read(G2).resolve_symbols(keys), {})

    def test_pinned_read_rejects_unpublished_generation(self):
        from backend.strategies.compiler.base import PinnedCatalogRead, ValidationRefusal

        self.seed_generation(G_STAGING, "staging", None)
        with self.assertRaises(ValidationRefusal) as ctx:
            PinnedCatalogRead(
                session_factory=self.factory, generation=G_STAGING
            ).pin()
        self.assertEqual(ctx.exception.reason_code, "CATALOG_GENERATION_NOT_PUBLISHED")

        # An unknown generation is refused the same way, never resolved as "current".
        with self.assertRaises(ValidationRefusal) as ctx:
            PinnedCatalogRead(
                session_factory=self.factory, generation="99999999-9999-9999-9999-999999999999"
            ).pin()
        self.assertEqual(ctx.exception.reason_code, "CATALOG_GENERATION_NOT_PUBLISHED")

    def test_current_published_generation_is_available_for_defaulting(self):
        self.seed_generation(G1, "published", T1)
        self.seed_generation(G2, "published", T2)
        from backend.strategies.compiler.base import PinnedCatalogRead

        read = PinnedCatalogRead(session_factory=self.factory)
        self.assertEqual(read.current_published_generation(), G2)
        self.assertEqual(read.pin(), G2)


class CompilerRegistryTests(ProposalTestCase):
    def test_compiler_registry_unknown_kind_refuses(self):
        from backend.strategies.compiler import compiler_for
        from backend.strategies.compiler.base import ValidationRefusal

        self.assertIsNotNone(compiler_for("single_instrument"))
        with self.assertRaises(ValidationRefusal) as ctx:
            compiler_for("iron_condor")
        self.assertEqual(ctx.exception.reason_code, "TARGET_KIND_UNKNOWN")


class SingleInstrumentTests(ProposalTestCase):
    def test_single_instrument_resolution(self):
        from backend.strategies.compiler import compile_plan
        from backend.strategies.compiler.base import PinnedCatalogRead, ValidationRefusal

        self.seed_remapped_catalog()
        pinned = PinnedCatalogRead(session_factory=self.factory, generation=G1)

        resolved = compile_plan(
            "single_instrument",
            {
                "instrument_token": 100,
                "exchange": "NSE",
                "tradingsymbol": "RELIANCE",
                "product": "CNC",
                "target_quantity": 25,
            },
            pinned,
        )
        self.assertEqual(resolved["target_kind"], "single_instrument")
        leg = resolved["legs"][0]
        self.assertEqual(leg["instrument_id"], INST_OLD)
        self.assertEqual(leg["signed_quantity"], 25)
        self.assertEqual(leg["exchange"], "NSE")
        self.assertEqual(leg["tradingsymbol"], "RELIANCE")

        # MIS still supports short targets.
        short = compile_plan(
            "single_instrument",
            {
                "instrument_token": 100,
                "exchange": "NSE",
                "tradingsymbol": "RELIANCE",
                "product": "MIS",
                "target_quantity": -25,
            },
            pinned,
        )
        self.assertEqual(short["legs"][0]["signed_quantity"], -25)

        # Zero is a real instruction (flatten), not "absent".
        flat = compile_plan(
            "single_instrument",
            {
                "instrument_token": 100,
                "exchange": "NSE",
                "tradingsymbol": "RELIANCE",
                "product": "CNC",
                "target_quantity": 0,
            },
            pinned,
        )
        self.assertEqual(flat["legs"][0]["signed_quantity"], 0)

        with self.assertRaises(ValidationRefusal) as ctx:
            compile_plan(
                "single_instrument",
                {
                    "instrument_token": 999,
                    "exchange": "NSE",
                    "tradingsymbol": "NOPE",
                    "product": "CNC",
                    "target_quantity": 1,
                },
                pinned,
            )
        self.assertEqual(ctx.exception.reason_code, "INSTRUMENT_UNRESOLVED")


class PlanHashTests(ProposalTestCase):
    def _resolved(self):
        from backend.strategies.compiler import compile_plan
        from backend.strategies.compiler.base import PinnedCatalogRead

        self.seed_remapped_catalog()
        pinned = PinnedCatalogRead(session_factory=self.factory, generation=G1)
        return compile_plan(
            "single_instrument",
            {
                "instrument_token": 100,
                "exchange": "NSE",
                "tradingsymbol": "RELIANCE",
                "product": "CNC",
                "target_quantity": 25,
            },
            pinned,
        )

    def test_plan_hash_stable_and_discriminating(self):
        from backend.strategies.compiler.base import (
            canonical_json,
            compute_plan_hash,
            plan_pin,
        )

        resolved = self._resolved()
        logical = {"target_kind": "single_instrument", "target_quantity": 25}
        pin = plan_pin(pinned_catalog_generation=G1)

        first = compute_plan_hash(logical=logical, resolved=resolved, pin=pin)
        second = compute_plan_hash(logical=logical, resolved=resolved, pin=plan_pin(
            pinned_catalog_generation=G1
        ))
        self.assertEqual(first, second)
        self.assertEqual(len(first), 64)

        # Identical content hashes identically regardless of dict insertion order.
        reordered = {"target_quantity": 25, "target_kind": "single_instrument"}
        self.assertEqual(
            compute_plan_hash(logical=reordered, resolved=resolved, pin=pin), first
        )
        self.assertEqual(canonical_json({"b": 1, "a": 2}), '{"a":2,"b":1}')

        # Any change to logical, resolved or the pin is discriminating.
        self.assertNotEqual(
            compute_plan_hash(logical={**logical, "target_quantity": 26}, resolved=resolved, pin=pin),
            first,
        )
        self.assertNotEqual(
            compute_plan_hash(
                logical=logical,
                resolved={**resolved, "legs": []},
                pin=pin,
            ),
            first,
        )
        self.assertNotEqual(
            compute_plan_hash(
                logical=logical, resolved=resolved, pin=plan_pin(pinned_catalog_generation=G2)
            ),
            first,
        )


class TargetWeightsTests(ProposalTestCase):
    """D-6: the scope is the pinned revision, so omission means zero."""

    REV = "dddddddd-0000-0000-0000-0000000000aa"

    def _seed_members(self, members=("RELIANCE", "INFY", "TCS")):
        for index, member in enumerate(members):
            self.seed_record(f"inst-{member}", symbol=member, generation=G2)
            self.seed_mapping(f"map-{member}", f"inst-{member}", token=100 + index, symbol=member,
                              valid_from=G2, is_current=1)

    def _pinned(self, generation=G2):
        from backend.strategies.compiler.base import PinnedCatalogRead

        return PinnedCatalogRead(session_factory=self.factory, generation=generation)

    def _compile(self, payload, generation=G2):
        from backend.strategies.compiler import compile_resolved_plan

        # A weights plan must carry the capital basis it was frozen with (the
        # platform resolves it from the recorded admission policy at submission
        # time); these tests are about resolution, so they supply it directly.
        payload = {"capital_basis_inr": 100000.0, **payload}
        return compile_resolved_plan("target_weights", payload, self._pinned(generation))

    def test_full_snapshot_omission_means_zero(self):
        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])

        plan = self._compile(
            {
                "universe_revision_id": self.REV,
                "target_weights": {"RELIANCE": 0.5, "INFY": 0.25},
            }
        )
        # All three members are present; the omitted one is an explicit zero.
        weights = {leg["tradingsymbol"]: leg["target_weight"] for leg in plan.resolved["legs"]}
        self.assertEqual(weights, {"RELIANCE": 0.5, "INFY": 0.25, "TCS": 0.0})
        tcs = next(leg for leg in plan.resolved["legs"] if leg["tradingsymbol"] == "TCS")
        self.assertTrue(tcs["explicit_zero"])
        self.assertEqual(plan.universe_revision_id, self.REV)
        self.assertEqual(plan.member_hash, member_hash(["RELIANCE", "INFY", "TCS"]))

    def test_screen_rank_exclusions_and_reserve_are_frozen_with_the_weights(self):
        from backend.strategies.compiler.base import ValidationRefusal

        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])
        payload = {
            "universe_revision_id": self.REV,
            "target_weights": {"RELIANCE": 0.5, "INFY": 0},
            "screen_snapshot": {"as_of": "2026-10-30", "source_sha256": "f" * 64,
                                "ranked": ["NSE:RELIANCE", "INFY"], "exclusions": {"TCS": "ineligible"}},
            "cash_buffer_pct": 0.2, "max_turnover_inr": 20_000,
        }
        frozen = self._compile(payload).resolved
        self.assertEqual(frozen["cash_target_inr"], 60_000)
        self.assertEqual(frozen["max_turnover_inr"], 20_000)
        self.assertEqual(frozen["screen_snapshot"]["ranked"], ["RELIANCE", "INFY"])
        self.assertEqual([leg["tradingsymbol"] for leg in frozen["legs"] if leg["omitted"]], ["TCS"])
        for weights in ({"TCS": 0.2}, {"RELIANCE": 0.6, "INFY": 0.5}, {"RELIANCE": float("nan")}):
            with self.assertRaises(ValidationRefusal):
                self._compile({**payload, "target_weights": weights})

    def test_out_of_scope_instrument_untouched(self):
        self.seed_generation(G2, "published", T2)
        self._seed_members()
        # A mapped instrument that is NOT a member of the pinned revision.
        self.seed_record("inst-OTHER", symbol="WIPRO", generation=G2)
        self.seed_mapping("map-OTHER", "inst-OTHER", token=900, symbol="WIPRO", valid_from=G2,
                          is_current=1)
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])

        plan = self._compile(
            {"universe_revision_id": self.REV, "target_weights": {"RELIANCE": 1.0}}
        )
        symbols = [leg["tradingsymbol"] for leg in plan.resolved["legs"]]
        self.assertEqual(sorted(symbols), ["INFY", "RELIANCE", "TCS"])
        # No zero row is invented for an instrument outside the scope.
        self.assertNotIn("WIPRO", symbols)

        # And a weight FOR an out-of-scope instrument is a malformed payload: the
        # scope is the snapshot, so there is no defined meaning for it.
        from backend.strategies.compiler.base import ValidationRefusal

        with self.assertRaises(ValidationRefusal) as ctx:
            self._compile(
                {"universe_revision_id": self.REV, "target_weights": {"WIPRO": 0.5}}
            )
        self.assertEqual(ctx.exception.reason_code, "UNIVERSE_MEMBER_UNRESOLVED")
        self.assertEqual(ctx.exception.detail["outside_scope"], ["WIPRO"])

    def test_universe_revision_and_member_hash_pinned(self):
        from backend.strategies.compiler.base import ValidationRefusal

        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])

        plan = self._compile(
            {"universe_revision_id": self.REV, "target_weights": {"INFY": 1.0}}
        )
        self.assertEqual(plan.resolved["universe_revision_id"], self.REV)
        self.assertEqual(plan.resolved["member_hash"], member_hash(["RELIANCE", "INFY", "TCS"]))
        self.assertEqual(plan.resolved["catalog_generation"], G2)

        # A payload built against different membership must not resolve against
        # this revision's scope.
        with self.assertRaises(ValidationRefusal) as ctx:
            self._compile(
                {
                    "universe_revision_id": self.REV,
                    "member_hash": member_hash(["RELIANCE", "INFY"]),
                    "target_weights": {"RELIANCE": 1.0},
                }
            )
        self.assertEqual(ctx.exception.reason_code, "UNIVERSE_MEMBER_UNRESOLVED")

        with self.assertRaises(ValidationRefusal) as ctx:
            self._compile(
                {
                    "universe_revision_id": self.REV,
                    "members": ["RELIANCE", "INFY"],
                    "target_weights": {"RELIANCE": 1.0},
                }
            )
        self.assertEqual(ctx.exception.reason_code, "UNIVERSE_MEMBER_UNRESOLVED")

        # An unknown revision is refused, never silently treated as empty.
        with self.assertRaises(ValidationRefusal) as ctx:
            self._compile(
                {"universe_revision_id": "no-such-revision", "target_weights": {}}
            )
        self.assertEqual(ctx.exception.reason_code, "UNIVERSE_REVISION_UNKNOWN")

    def test_qualified_weight_alias_sizes_the_bare_member(self):
        """A weight written with the exchange-qualified public key must size the
        bare persisted member instead of resolving to a zero target."""
        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])

        plan = self._compile(
            {
                "universe_revision_id": self.REV,
                "target_weights": {"NSE:RELIANCE": 0.5},
                "reference_prices": {"NSE:RELIANCE": 1500.0},
            }
        )
        by_symbol = {leg["tradingsymbol"]: leg for leg in plan.resolved["legs"]}
        self.assertEqual(by_symbol["RELIANCE"]["target_weight"], 0.5)
        self.assertFalse(by_symbol["RELIANCE"]["explicit_zero"])
        self.assertEqual(by_symbol["RELIANCE"]["reference_price"], 1500.0)
        # The omitted members are still explicit zeros, not absences.
        self.assertEqual(by_symbol["INFY"]["target_weight"], 0.0)
        self.assertTrue(by_symbol["INFY"]["explicit_zero"])
        self.assertEqual(
            plan.resolved["member_hash"], member_hash(["RELIANCE", "INFY", "TCS"])
        )

    def test_bare_weight_alias_sizes_the_qualified_member(self):
        """The reverse spelling (bare key, qualified revision member) resolves to
        the same member and keeps the member's own exchange."""
        from backend.strategies.compiler import compile_resolved_plan

        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["NSE:RELIANCE", "NSE:INFY"])

        plan = compile_resolved_plan(
            "target_weights",
            {
                "capital_basis_inr": 100000.0,
                "universe_revision_id": self.REV,
                "target_weights": {"RELIANCE": 1.0},
                "reference_prices": {"RELIANCE": 1450.0},
            },
            self._pinned(G2),
        )
        by_symbol = {leg["tradingsymbol"]: leg for leg in plan.resolved["legs"]}
        self.assertEqual(by_symbol["RELIANCE"]["target_weight"], 1.0)
        self.assertEqual(by_symbol["RELIANCE"]["exchange"], "NSE")
        self.assertEqual(by_symbol["RELIANCE"]["reference_price"], 1450.0)
        self.assertEqual(by_symbol["INFY"]["target_weight"], 0.0)

    def test_conflicting_weight_aliases_are_refused(self):
        """Two spellings of one member describing different targets is an
        ambiguous payload: refuse by name rather than pick one."""
        from backend.strategies.compiler.base import ValidationRefusal

        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])

        with self.assertRaises(ValidationRefusal) as ctx:
            self._compile(
                {
                    "universe_revision_id": self.REV,
                    "target_weights": {"RELIANCE": 1.0, "NSE:RELIANCE": 0.25},
                }
            )
        self.assertEqual(ctx.exception.reason_code, "TARGET_WEIGHTS_ALIAS_CONFLICT")
        self.assertEqual(ctx.exception.detail["member"], "RELIANCE")

        # The same instruction spelled twice is not a conflict.
        plan = self._compile(
            {
                "universe_revision_id": self.REV,
                "target_weights": {"RELIANCE": 0.5, "NSE:RELIANCE": 0.5},
            }
        )
        by_symbol = {leg["tradingsymbol"]: leg for leg in plan.resolved["legs"]}
        self.assertEqual(by_symbol["RELIANCE"]["target_weight"], 0.5)

    def test_out_of_scope_reference_price_is_refused(self):
        """An unknown reference price cannot be silently dropped: admission would
        size the leg against no price at all."""
        from backend.strategies.compiler.base import ValidationRefusal

        self.seed_generation(G2, "published", T2)
        self._seed_members()
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])

        with self.assertRaises(ValidationRefusal) as ctx:
            self._compile(
                {
                    "universe_revision_id": self.REV,
                    "target_weights": {"RELIANCE": 1.0},
                    "reference_prices": {"WIPRO": 400.0},
                }
            )
        self.assertEqual(ctx.exception.reason_code, "UNIVERSE_MEMBER_UNRESOLVED")
        self.assertEqual(ctx.exception.detail["outside_scope"], ["WIPRO"])

    def test_weights_resolution_uses_pinned_generation(self):
        self.seed_remapped_catalog()
        self.seed_universe_revision(self.REV, ["RELIANCE"], source_generation=G1)

        at_g1 = self._compile(
            {"universe_revision_id": self.REV, "target_weights": {"RELIANCE": 1.0}},
            generation=G1,
        )
        at_g2 = self._compile(
            {"universe_revision_id": self.REV, "target_weights": {"RELIANCE": 1.0}},
            generation=G2,
        )
        # The SAME revision resolves differently per pin — which is exactly why the
        # generation is part of the scope and of the plan hash.
        self.assertEqual(at_g1.resolved["legs"][0]["instrument_id"], INST_OLD)
        self.assertEqual(at_g2.resolved["legs"][0]["instrument_id"], INST_NEW)
        self.assertEqual(at_g1.resolved["catalog_generation"], G1)


class ProposalStoreTests(ProposalTestCase):
    """D-1: evaluation identity, idempotency, conflict, refusal, frozen plan."""

    def setUp(self):
        super().setUp()
        self.seed_generation(G2, "published", T2)
        self.seed_record("inst-REL", symbol="RELIANCE", generation=G2)
        self.seed_mapping("map-REL", "inst-REL", token=100, symbol="RELIANCE", valid_from=G2,
                          is_current=1)
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                    "VALUES ('stg-A', 'app:o', 'Strategy A', 'kite:A', 'active')"
                )
            )
            session.commit()

    def _store(self):
        from backend.strategies.proposals import ProposalStore

        return ProposalStore(session_factory=self.factory)

    def _submission(self, **overrides):
        from backend.strategies.proposals import ProposalSubmission

        values = {
            "strategy_id": "stg-A",
            "account_id": "kite:A",
            "evaluation_id": "eval-1",
            "evaluation_kind": "run_now",
            "job_id": None,
            "strategy_run_id": "run-1",
            "target_kind": "single_instrument",
            "payload": {
                "instrument_token": 100,
                "exchange": "NSE",
                "tradingsymbol": "RELIANCE",
                "product": "CNC",
                "target_quantity": 10,
            },
        }
        values.update(overrides)
        return ProposalSubmission(**values)

    def _journal(self):
        with self.factory() as session:
            return [
                (str(row[0]), str(row[1] or ""))
                for row in session.execute(
                    text(
                        "SELECT event, reason_code FROM strategy_proposal_journal "
                        "WHERE strategy_id = 'stg-A' ORDER BY created_at, event"
                    )
                ).fetchall()
            ]

    def test_restart_after_commit_before_response_replays_frozen_decision(self):
        from tests.strategies.faults import Faults, ProcessStopped

        faults = Faults("after_commit")
        event.listen(self.factory, "after_commit", lambda _: faults.checkpoint("after_commit"), once=True)
        with self.assertRaisesRegex(ProcessStopped, "after_commit"):
            self._store().submit(self._submission())

        with self.factory() as session:
            original = session.execute(text(
                "SELECT proposal_id, plan_id, plan_hash FROM strategy_plans"
            )).one()
        # A new generation appears before the worker learns the outcome.
        self.seed_generation(G3, "published", T3)
        replay = self._store().submit(self._submission())
        self.assertTrue(replay["idempotent"])
        self.assertEqual((replay["proposal_id"], replay["plan"]["plan_id"], replay["plan"]["plan_hash"]),
                         tuple(original))
        self.assertEqual(replay["plan"]["pinned_catalog_generation"], G2)
        self.assertEqual([event for event, _ in self._journal()], ["received", "plan_created", "idempotent_retry"])

    def test_exact_retry_is_idempotent(self):
        store = self._store()
        first = store.submit(self._submission())
        self.assertFalse(first["idempotent"])
        self.assertEqual(first["status"], "validated")
        self.assertIsNotNone(first["plan"])

        second = store.submit(self._submission())
        self.assertTrue(second["idempotent"])
        self.assertEqual(second["proposal_id"], first["proposal_id"])
        # The envelope is not re-inserted and the plan is not re-created.
        with self.factory() as session:
            envelopes = session.execute(
                text("SELECT COUNT(*) FROM strategy_plans")
            ).scalar()
            plans = session.execute(text("SELECT COUNT(plan_id) FROM strategy_plans")).scalar()
        self.assertEqual((envelopes, plans), (1, 1))
        self.assertEqual(second["plan"]["plan_id"], first["plan"]["plan_id"])
        self.assertEqual([event for event, _ in self._journal()], ["received", "plan_created", "idempotent_retry"])

    def test_different_payload_same_evaluation_conflicts(self):
        from backend.strategies.proposals import ProposalConflict

        store = self._store()
        first = store.submit(self._submission())
        with self.assertRaises(ProposalConflict) as ctx:
            store.submit(
                self._submission(
                    payload={
                        "instrument_token": 100,
                        "exchange": "NSE",
                        "tradingsymbol": "RELIANCE",
                        "product": "CNC",
                        "target_quantity": 999,
                    }
                )
            )
        self.assertEqual(ctx.exception.reason_code, "PROPOSAL_EVALUATION_CONFLICT")

        # The original envelope is untouched, and nothing new was created.
        with self.factory() as session:
            count = session.execute(text("SELECT COUNT(*) FROM strategy_plans")).scalar()
        self.assertEqual(count, 1)
        events = [event for event, _ in self._journal()]
        self.assertIn("conflict", events)
        # The conflict is journalled with a reason.
        conflicts = [row for row in self._journal() if row[0] == "conflict"]
        self.assertEqual(conflicts[0][1], "PROPOSAL_EVALUATION_CONFLICT")
        self.assertIsNotNone(first["proposal_id"])

    def test_continuous_job_many_evaluations(self):
        store = self._store()
        created = [
            store.submit(
                self._submission(
                    evaluation_id=f"eval-{index}",
                    evaluation_kind="scheduled_occurrence",
                    job_id="job-1",
                )
            )
            for index in range(3)
        ]
        self.assertEqual(len({item["proposal_id"] for item in created}), 3)
        with self.factory() as session:
            count = session.execute(text("SELECT COUNT(*) FROM strategy_plans")).scalar()
        self.assertEqual(count, 3)
        # Nothing in the contract limits evaluations per job — that is what makes
        # a continuous intraday strategy possible.
        self.assertTrue(all(item["status"] == "validated" for item in created))

    def test_scheduled_occurrence_requires_a_job(self):
        from backend.strategies.proposals import ProposalStoreError

        with self.assertRaises(ProposalStoreError):
            self._store().submit(
                self._submission(evaluation_id="eval-nojob", evaluation_kind="scheduled_occurrence")
            )

    def test_validation_refusal_ends_evaluation(self):
        from backend.strategies.proposals import ProposalConflict

        store = self._store()
        refused = store.submit(
            self._submission(
                payload={
                    "instrument_token": 424242,
                    "exchange": "NSE",
                    "tradingsymbol": "MISSING",
                    "product": "CNC",
                    "target_quantity": 5,
                }
            )
        )
        self.assertEqual(refused["status"], "refused")
        self.assertIsNone(refused["plan"])
        refusals = [row for row in self._journal() if row[0] == "validation_refused"]
        self.assertEqual(refusals, [("validation_refused", "INSTRUMENT_UNRESOLVED")])

        # The identity is spent: a corrected payload under the SAME evaluation_id
        # conflicts, because the evaluation already ended.
        with self.assertRaises(ProposalConflict):
            store.submit(self._submission())
        # A new evaluation_id is the only way forward — the platform never invents one.
        retried = store.submit(self._submission(evaluation_id="eval-2"))
        self.assertEqual(retried["status"], "validated")

    def test_plan_creation_sets_validated_and_journals(self):
        store = self._store()
        result = store.submit(self._submission())
        self.assertEqual(result["status"], "validated")
        plan = result["plan"]
        self.assertEqual(plan["plan_kind"], "single_instrument")
        self.assertEqual(len(plan["plan_hash"]), 64)
        self.assertEqual(plan["pinned_catalog_generation"], G2)
        self.assertEqual(plan["resolved_plan"]["legs"][0]["instrument_id"], "inst-REL")
        self.assertEqual(
            [event for event, _ in self._journal()], ["received", "plan_created"]
        )

        # Exactly one record per proposal: the primary key refuses a second.
        with self.assertRaises(Exception):
            with self.factory() as session:
                session.execute(
                    text(
                        "INSERT INTO strategy_plans (plan_id, proposal_id, strategy_id, account_id, "
                        " evaluation_id, evaluation_kind, strategy_run_id, target_kind, payload, "
                        " payload_sha256, proposal_status, plan_kind, plan_hash, logical_plan, "
                        " resolved_plan, pinned_catalog_generation) "
                        "VALUES ('dup', :pid, 'stg-A', 'kite:A', 'eval-dup', 'run_now', 'run-1', "
                        " 'single_instrument', '{}', 'sha', 'validated', 'single_instrument', 'h', "
                        " '{}', '{}', :gen)"
                    ),
                    {"pid": plan["proposal_id"], "gen": G2},
                )
                session.commit()

    def test_unpublished_generation_refusal(self):
        self.seed_generation(G_STAGING, "staging", None)
        result = self._store().submit(
            self._submission(
                payload={
                    "instrument_token": 100,
                    "exchange": "NSE",
                    "tradingsymbol": "RELIANCE",
                    "product": "CNC",
                    "target_quantity": 10,
                    "catalog_generation": G_STAGING,
                }
            )
        )
        self.assertEqual(result["status"], "refused")
        self.assertIsNone(result["plan"])
        refusals = [row for row in self._journal() if row[0] == "validation_refused"]
        self.assertEqual(refusals, [("validation_refused", "CATALOG_GENERATION_NOT_PUBLISHED")])

    def test_generation_defaults_to_current_published(self):
        store = self._store()
        result = store.submit(self._submission())
        # No catalog_generation in the payload: validation pins what is published now
        # and RECORDS it, so the plan is never resolved against a moving target.
        self.assertEqual(result["plan"]["pinned_catalog_generation"], G2)
        self.assertEqual(result["plan"]["resolved_plan"]["catalog_generation"], G2)

    def test_store_transaction_atomic(self):
        from backend.strategies.compiler.base import ValidationRefusal
        from backend.strategies.proposals import ProposalStore

        class _Exploding:
            def compile(self, payload, pinned):
                raise ValidationRefusal("PAYLOAD_INVALID", {"reason": "boom"})

        store = ProposalStore(session_factory=self.factory, compiler=_Exploding())
        result = store.submit(self._submission())
        self.assertEqual(result["status"], "refused")
        with self.factory() as session:
            plans = session.execute(text("SELECT COUNT(plan_id) FROM strategy_plans")).scalar()
            status = session.execute(text("SELECT proposal_status FROM strategy_plans")).scalar()
        # A failed compile leaves the refusal and NO plan.
        self.assertEqual((plans, status), (0, "refused"))
        self.assertEqual(
            [event for event, _ in self._journal()], ["received", "validation_refused"]
        )


class _FakeRelativeOptionMarket:
    """A minimal ``OptionsMarketService`` double for RELATIVE-leg resolution.

    Supports exactly the calls the production chain resolver makes:
    ``get_session`` (expiry selector resolution), ``resolve_selection`` (per-leg
    strike/delta resolution), and ``get_chain``/``get_greeks`` (the existing
    freeze-evidence check, unchanged by this feature).
    """

    def __init__(self, *, expiry, expiries, updated_at, contracts):
        self.expiry = expiry
        self.expiries = expiries
        self.updated_at = updated_at
        # contracts: {"CE_OTM2": {...}, "PE_DELTA": {...}}
        self.contracts = contracts

    def get_session(self, _underlying):
        return {"expiries": self.expiries}

    def resolve_selection(self, underlying, payload):
        assert payload["expiry"] == self.expiry, "expiry must already be a concrete date"
        leg = payload["legs"][0]
        option_type = leg["option_type"]
        if "delta_target" in leg:
            meta = self.contracts[f"{option_type}_DELTA"]
        else:
            meta = self.contracts[f"{option_type}_{leg['offset']}"]
        return {
            "underlying": underlying,
            "expiry": self.expiry,
            "resolved": [
                {
                    "underlying": underlying,
                    "expiry": self.expiry,
                    "strike": meta["strike"],
                    "option_type": option_type,
                    "tradingsymbol": meta["tsym"],
                    "instrument_token": meta["token"],
                    "lot_size": meta["lot_size"],
                    "tick_size": 0.05,
                    "ltp": meta["ltp"],
                    "resolver": "test",
                    "resolution_meta": {},
                }
            ],
            "count": 1,
        }

    def _packet(self, meta):
        return {
            "token": meta["token"], "tsym": meta["tsym"], "ltp": meta["ltp"],
            "iv": 0.15, "delta": meta.get("delta", 0.0), "updated_at": self.updated_at,
        }

    def get_chain(self, _underlying, _expiry):
        chain = []
        for key, meta in self.contracts.items():
            option_type = key.split("_", 1)[0]
            row = {"strike": meta["strike"], "ce": None, "pe": None}
            row[option_type.lower()] = self._packet(meta)
            chain.append(row)
        return {"underlying": "NIFTY", "expiry": self.expiry, "chain": chain,
                "updated_at": self.updated_at}

    def get_greeks(self, _underlying, _expiry):
        return {
            "contracts": [self._packet(meta) for meta in self.contracts.values()],
            "updated_at": self.updated_at,
        }


class OptionStructureRelativeLegsTests(ProposalTestCase):
    """RELATIVE legs (offset/delta_target) resolve against the live chain and
    freeze exactly like concrete legs; a stale or missing chain refuses."""

    def setUp(self):
        super().setUp()
        from datetime import date, timedelta

        self.seed_generation(G2, "published", T2)
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                    "VALUES ('stg-A', 'app:o', 'Strategy A', 'kite:A', 'active')"
                )
            )
            session.commit()

        today = date.today()
        week_end = today + timedelta(days=6 - today.weekday())
        self.current_week_expiry = today.isoformat()
        self.contracts = {
            "CE_OTM2": {"strike": 25200, "token": 601, "tsym": "NIFTY-25200-CE",
                        "lot_size": 75, "ltp": 40.0, "delta": 0.3},
            "PE_DELTA": {"strike": 24800, "token": 602, "tsym": "NIFTY-24800-PE",
                         "lot_size": 75, "ltp": 35.0, "delta": -0.2},
        }
        for key, meta in self.contracts.items():
            option_type = key.split("_", 1)[0]
            instrument_id = f"opt-{meta['strike']}-{option_type}"
            self._seed_option(
                instrument_id, symbol=meta["tsym"], token=meta["token"],
                option_type=option_type, strike=meta["strike"],
                lot_size=meta["lot_size"], expiry=self.current_week_expiry,
            )

    def _seed_option(self, instrument_id, *, symbol, token, option_type, strike, lot_size, expiry):
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO public.instrument_catalog_records "
                    "(instrument_id, exchange, tradingsymbol, lifecycle_status, "
                    " current_generation_id, instrument_type, expiry, lot_size, tick_size, "
                    " underlying, strike, option_type) "
                    "VALUES (:id, 'NFO', :symbol, 'active', :gen, :option_type, :expiry, "
                    " :lot_size, 0.05, 'NIFTY', :strike, :option_type)"
                ),
                {"id": instrument_id, "symbol": symbol, "gen": G2, "option_type": option_type,
                 "expiry": expiry, "lot_size": lot_size, "strike": strike},
            )
            session.execute(
                text(
                    "INSERT INTO public.instrument_broker_mappings "
                    "(mapping_id, instrument_id, broker, broker_exchange, broker_symbol, "
                    " broker_token, valid_from_generation, is_current) "
                    "VALUES (:mid, :id, 'kite', 'NFO', :symbol, :token, :gen, 1)"
                ),
                {"mid": f"map-{instrument_id}", "id": instrument_id, "symbol": symbol,
                 "token": token, "gen": G2},
            )
            session.commit()

    def _store(self, market):
        from backend.strategies.proposals import ProposalStore

        return ProposalStore(session_factory=self.factory, option_market_reader=lambda: market)

    def _journal(self):
        with self.factory() as session:
            return [
                (str(row[0]), str(row[1] or ""))
                for row in session.execute(
                    text(
                        "SELECT event, reason_code FROM strategy_proposal_journal "
                        "WHERE strategy_id = 'stg-A' ORDER BY created_at, event"
                    )
                ).fetchall()
            ]

    def _submission(self, **overrides):
        from backend.strategies.proposals import ProposalSubmission

        values = {
            "strategy_id": "stg-A",
            "account_id": "kite:A",
            "evaluation_id": "eval-opt-1",
            "evaluation_kind": "run_now",
            "job_id": None,
            "strategy_run_id": "run-1",
            "target_kind": "option_structure",
            "payload": {
                "underlying": "NIFTY",
                "expiry": "current_week",
                "product": "NRML",
                "legs": [
                    {"selection": {"option_type": "CE", "moneyness": "OTM", "offset": 2},
                     "side": "SELL", "ratio": 1, "reference_price": 40.0},
                    {"selection": {"option_type": "PE", "delta_target": 0.2},
                     "side": "SELL", "ratio": 1, "reference_price": 35.0},
                ],
            },
        }
        values.update(overrides)
        return ProposalSubmission(**values)

    def _fresh_market(self):
        from datetime import datetime, timezone

        return _FakeRelativeOptionMarket(
            expiry=self.current_week_expiry,
            expiries=[self.current_week_expiry],
            updated_at=datetime.now(timezone.utc),
            contracts=self.contracts,
        )

    def test_relative_legs_resolve_and_freeze(self):
        market = self._fresh_market()
        result = self._store(market).submit(self._submission())
        self.assertEqual(result["status"], "validated", result)
        legs = result["plan"]["resolved_plan"]["legs"]
        self.assertEqual({leg["strike"] for leg in legs}, {25200.0, 24800.0})
        self.assertEqual({leg["lot_size"] for leg in legs}, {75})
        # The selector resolved to a concrete date, not the selector text.
        self.assertEqual(result["plan"]["resolved_plan"]["expiry"], self.current_week_expiry)
        # The selection policy is frozen for audit, alongside the resolved leg.
        selections = {leg["option_type"]: leg["selection"] for leg in legs}
        self.assertEqual(selections["CE"], {"option_type": "CE", "moneyness": "OTM", "offset": 2})
        self.assertEqual(selections["PE"], {"option_type": "PE", "delta_target": 0.2})
        self.assertIn("option_chain_evidence", result["plan"]["resolved_plan"])

    def test_a_stale_chain_refuses(self):
        from datetime import datetime, timedelta, timezone

        market = self._fresh_market()
        market.updated_at = datetime.now(timezone.utc) - timedelta(seconds=30)
        result = self._store(market).submit(self._submission())
        self.assertEqual(result["status"], "refused")
        self.assertIsNone(result["plan"])
        refusals = [row for row in self._journal() if row[0] == "validation_refused"]
        self.assertEqual(refusals, [("validation_refused", "OPTION_CHAIN_SNAPSHOT_STALE")])

    def test_no_active_session_refuses_by_name(self):
        class _NoSession:
            def get_session(self, _underlying):
                raise RuntimeError("no active option session")

        result = self._store(_NoSession()).submit(self._submission())
        self.assertEqual(result["status"], "refused")
        refusals = [row for row in self._journal() if row[0] == "validation_refused"]
        self.assertEqual(refusals, [("validation_refused", "OPTION_CHAIN_SNAPSHOT_UNAVAILABLE")])

    def test_concrete_legs_unchanged(self):
        """A structure with only concrete legs never touches the chain resolver,
        and freezes exactly as it did before RELATIVE legs existed."""
        market = self._fresh_market()
        submission = self._submission(
            evaluation_id="eval-opt-concrete",
            payload={
                "underlying": "NIFTY",
                "expiry": self.current_week_expiry,
                "product": "NRML",
                "legs": [
                    {"instrument_token": 601, "exchange": "NFO", "tradingsymbol": "NIFTY-25200-CE",
                     "side": "SELL", "ratio": 1, "reference_price": 40.0},
                    {"instrument_token": 602, "exchange": "NFO", "tradingsymbol": "NIFTY-24800-PE",
                     "side": "SELL", "ratio": 1, "reference_price": 35.0},
                ],
            },
        )
        result = self._store(market).submit(submission)
        self.assertEqual(result["status"], "validated", result)
        legs = result["plan"]["resolved_plan"]["legs"]
        self.assertEqual({leg["strike"] for leg in legs}, {25200.0, 24800.0})
        self.assertTrue(all(leg["selection"] is None for leg in legs))
        self.assertIn("option_chain_evidence", result["plan"]["resolved_plan"])


class TargetWeightsPlanTests(ProposalTestCase):
    """D-6 end to end: a weights plan persists its scope and stays valid."""

    REV = "eeeeeeee-0000-0000-0000-0000000000bb"

    def setUp(self):
        super().setUp()
        self.seed_generation(G1, "published", T1)
        self.seed_generation(G2, "published", T2)
        for index, member in enumerate(("RELIANCE", "INFY", "TCS")):
            self.seed_record(f"inst-{member}", symbol=member, generation=G1)
            self.seed_mapping(f"map-{member}", f"inst-{member}", token=100 + index,
                              symbol=member, valid_from=G1, is_current=1)
        self.seed_universe_revision(self.REV, ["RELIANCE", "INFY", "TCS"])
        with self.factory() as session:
            session.execute(
                text(
                    "INSERT INTO strategies (id, owner_id, name, account_scope, status) "
                    "VALUES ('stg-W', 'app:o', 'Weights', 'kite:A', 'active')"
                )
            )
            session.execute(
                text(
                    "INSERT INTO strategy_admission_policies "
                    "(strategy_id, account_id, allocation_inr, updated_by) "
                    "VALUES ('stg-W', 'kite:A', 100000.0, 'test')"
                )
            )
            session.commit()

    def _submit(self, generation=G1):
        from backend.strategies.proposals import ProposalStore, ProposalSubmission

        payload = {
            "universe_revision_id": self.REV,
            "target_weights": {"RELIANCE": 0.5, "INFY": 0.25},
        }
        if generation is not None:
            payload["catalog_generation"] = generation
        return ProposalStore(session_factory=self.factory).submit(
            ProposalSubmission(
                strategy_id="stg-W", account_id="kite:A", evaluation_id="eval-w",
                evaluation_kind="run_now", strategy_run_id="run-1",
                target_kind="target_weights", payload=payload,
            )
        )

    def _submit_with_basis(self, basis, *, evaluation_id="eval-basis"):
        """Submit the same weights proposal with an explicitly stated basis."""
        from backend.strategies.proposals import ProposalStore, ProposalSubmission

        return ProposalStore(session_factory=self.factory).submit(
            ProposalSubmission(
                strategy_id="stg-W", account_id="kite:A", evaluation_id=evaluation_id,
                evaluation_kind="run_now", strategy_run_id="run-1",
                target_kind="target_weights",
                payload={
                    "universe_revision_id": self.REV,
                    "target_weights": {"RELIANCE": 0.5},
                    "catalog_generation": G1,
                    "capital_basis_inr": basis,
                },
            )
        )

    def _plan_ids(self):
        from sqlalchemy import text

        with self.factory() as session:
            return list(
                session.execute(text("SELECT plan_id FROM strategy_plans WHERE plan_id IS NOT NULL")).scalars().all()
            )

    def test_the_platform_freezes_the_capital_basis_when_it_matches(self):
        """A stated basis is accepted only when it IS the platform's basis, and
        the FROZEN value is the platform's, not the caller's number."""
        result = self._submit_with_basis(100000.0, evaluation_id="eval-match")
        self.assertEqual(result["status"], "validated", result)
        self.assertEqual(result["plan"]["resolved_plan"]["capital_basis_inr"], 100000.0)
        self.assertEqual(result["plan"]["logical_plan"]["capital_basis_inr"], 100000.0)

    def test_an_omitted_capital_basis_uses_the_recorded_policy(self):
        from backend.strategies.proposals import ProposalStore, ProposalSubmission

        result = ProposalStore(session_factory=self.factory).submit(
            ProposalSubmission(
                strategy_id="stg-W", account_id="kite:A", evaluation_id="eval-omitted",
                evaluation_kind="run_now", strategy_run_id="run-1",
                target_kind="target_weights",
                payload={
                    "universe_revision_id": self.REV,
                    "target_weights": {"RELIANCE": 0.5},
                    "catalog_generation": G1,
                },
            )
        )
        self.assertEqual(result["status"], "validated", result)
        self.assertEqual(result["plan"]["resolved_plan"]["capital_basis_inr"], 100000.0)

    def test_a_smaller_stated_budget_is_refused_not_overwritten(self):
        """The financial blocker: a stated 40000 budget against a 100000
        allocation must REFUSE. Silently sizing to the allocation would spend
        2.5x the budget the caller declared."""
        from sqlalchemy import text

        before = self._plan_ids()
        result = self._submit_with_basis(40000.0, evaluation_id="eval-small")

        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(result["refusal"]["rejection_reason"], "CAPITAL_BASIS_MISMATCH")
        self.assertEqual(
            result["refusal"]["stated_capital_basis_inr"], 40000.0
        )
        self.assertEqual(
            result["refusal"]["authoritative_allocation_inr"], 100000.0
        )
        # No plan is written, so nothing can be reserved, approved or ordered.
        self.assertEqual(self._plan_ids(), before)

    def test_a_larger_stated_budget_is_refused_too(self):
        """The opposite direction: a caller cannot narrate a LARGER size into
        existence either."""
        from sqlalchemy import text

        before = self._plan_ids()
        result = self._submit_with_basis(500000.0, evaluation_id="eval-large")

        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(result["refusal"]["rejection_reason"], "CAPITAL_BASIS_MISMATCH")
        self.assertEqual(self._plan_ids(), before)

    def test_a_non_positive_or_non_finite_stated_basis_is_invalid(self):
        for index, basis in enumerate((0.0, -100.0, float("nan"), float("inf"), "not-a-number")):
            with self.subTest(basis=basis):
                result = self._submit_with_basis(basis, evaluation_id=f"eval-invalid-{index}")
                self.assertEqual(result["status"], "refused", result)
                self.assertEqual(
                    result["refusal"]["rejection_reason"], "CAPITAL_BASIS_INVALID"
                )

    def test_a_weights_plan_without_a_recorded_policy_is_refused(self):
        """No recorded basis means no approved size: refuse, never guess."""
        from backend.strategies.proposals import ProposalStore, ProposalSubmission

        with self.factory() as session:
            session.execute(
                text("DELETE FROM strategy_admission_policies WHERE strategy_id = 'stg-W'")
            )
            session.commit()
        result = ProposalStore(session_factory=self.factory).submit(
            ProposalSubmission(
                strategy_id="stg-W", account_id="kite:A", evaluation_id="eval-nobasis",
                evaluation_kind="run_now", strategy_run_id="run-1",
                target_kind="target_weights",
                payload={
                    "universe_revision_id": self.REV,
                    "target_weights": {"RELIANCE": 0.5},
                    "catalog_generation": G1,
                },
            )
        )
        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(
            result["refusal"]["rejection_reason"], "CAPITAL_BASIS_UNAVAILABLE"
        )

    def test_weights_plan_persists_its_scope(self):
        result = self._submit()
        self.assertEqual(result["status"], "validated", result)
        plan = result["plan"]
        # The DB CHECK requires both scope columns for this kind, so a validated
        # plan proves they were written.
        self.assertEqual(plan["pinned_universe_revision_id"], self.REV)
        self.assertEqual(plan["pinned_member_hash"], member_hash(["RELIANCE", "INFY", "TCS"]))
        self.assertEqual(plan["pinned_catalog_generation"], G1)
        # Every member, with the omission an explicit zero.
        weights = {leg["tradingsymbol"]: leg["target_weight"] for leg in plan["resolved_plan"]["legs"]}
        self.assertEqual(weights, {"RELIANCE": 0.5, "INFY": 0.25, "TCS": 0.0})

    def test_weights_plan_records_the_coordinate_invalidation_needs(self):
        from backend.strategies.proposals import plan_invalidation_state

        plan = self._submit()["plan"]
        leg = plan["resolved_plan"]["legs"][0]
        # Invalidation resolves each leg's broker coordinate; a leg without its
        # exchange cannot be compared at all.
        self.assertTrue(leg.get("broker_exchange"), leg)

        # An unrelated newer generation must leave a weights plan VALID.
        self.seed_generation(G3, "published", T3)
        self.seed_record("inst-OTHER", symbol="WIPRO", generation=G3)
        self.seed_mapping("map-OTHER", "inst-OTHER", token=900, symbol="WIPRO", valid_from=G3,
                          is_current=1)
        state = plan_invalidation_state(plan, session_factory=self.factory)
        self.assertEqual(state["state"], "valid", state)
        self.assertEqual(state["reason"], "CATALOG_GENERATION_UNRELATED")


class ExactQuantityBasisTests(TargetWeightsPlanTests):
    """An exact-quantity plan may STATE its basis; it must match the owner's.

    The weights lane has always been guarded this way. An ``intent_bundle`` of
    whole shares carries no weight to size from, but a child can still *state* a
    budget it was sized against — and that statement is not allowed to exceed the
    owner's recorded allocation. Omitting the field keeps the existing governed
    behaviour.
    """

    def setUp(self):
        super().setUp()
        from sqlalchemy import text

        with self.factory() as session:
            session.execute(
                text(
                    "UPDATE public.instrument_catalog_records "
                    "SET instrument_type = 'EQ' WHERE instrument_id LIKE 'inst-%'"
                )
            )
            session.commit()

    def _submit_bundle(self, *, basis="__omitted__", evaluation_id="eval-bundle"):
        from backend.strategies.proposals import ProposalStore, ProposalSubmission

        payload = {
            "catalog_generation": G1,
            "legs": [
                {
                    "instrument_token": 100,
                    "exchange": "NSE",
                    "tradingsymbol": "RELIANCE",
                    "product": "CNC",
                    "target_quantity": 10,
                }
            ],
        }
        if basis != "__omitted__":
            payload["capital_basis_inr"] = basis
        return ProposalStore(session_factory=self.factory).submit(
            ProposalSubmission(
                strategy_id="stg-W",
                account_id="kite:A",
                evaluation_id=evaluation_id,
                evaluation_kind="run_now",
                strategy_run_id="run-1",
                target_kind="intent_bundle",
                payload=payload,
            )
        )

    def test_an_omitted_basis_keeps_the_existing_behaviour(self):
        result = self._submit_bundle(evaluation_id="bundle-omitted")
        self.assertEqual(result["status"], "validated", result)
        # Nothing is frozen: the exact quantities are the instruction.
        self.assertNotIn("capital_basis_inr", result["plan"]["resolved_plan"])

    def test_a_matching_stated_basis_is_accepted(self):
        # A bundle of exact quantities is sized by its legs, so there is nothing
        # to freeze: the stated basis must simply agree with the owner's
        # allocation. (The weights lane DOES freeze it, because a weight is a
        # fraction that must be sized against the platform's number.)
        result = self._submit_bundle(basis=100000.0, evaluation_id="bundle-match")
        self.assertEqual(result["status"], "validated", result)
        self.assertNotIn("capital_basis_inr", result["plan"]["resolved_plan"])

    def test_a_conflicting_stated_basis_is_refused_and_writes_no_plan(self):
        before = self._plan_ids()
        result = self._submit_bundle(basis=40000.0, evaluation_id="bundle-small")
        self.assertEqual(result["status"], "refused", result)
        self.assertEqual(result["refusal"]["rejection_reason"], "CAPITAL_BASIS_MISMATCH")
        self.assertEqual(result["refusal"]["stated_capital_basis_inr"], 40000.0)
        self.assertEqual(result["refusal"]["authoritative_allocation_inr"], 100000.0)
        self.assertEqual(self._plan_ids(), before)

        larger = self._submit_bundle(basis=500000.0, evaluation_id="bundle-large")
        self.assertEqual(larger["status"], "refused", larger)
        self.assertEqual(larger["refusal"]["rejection_reason"], "CAPITAL_BASIS_MISMATCH")
        self.assertEqual(self._plan_ids(), before)

    def test_a_non_positive_stated_basis_is_still_invalid(self):
        for index, basis in enumerate((0.0, -100.0, float("nan"), "not-a-number")):
            with self.subTest(basis=basis):
                result = self._submit_bundle(basis=basis, evaluation_id=f"bundle-invalid-{index}")
                self.assertEqual(result["status"], "refused", result)
                self.assertEqual(
                    result["refusal"]["rejection_reason"], "CAPITAL_BASIS_INVALID"
                )


class MisOvernightProposalTests(ProposalStoreTests):
    """A MIS overnight refusal is a validation refusal, so it ends the evaluation."""

    def _mis_submission(self, **overrides):
        values = {
            "strategy_id": "stg-A",
            "account_id": "kite:A",
            "evaluation_id": "eval-mis",
            "evaluation_kind": "run_now",
            "job_id": None,
            "strategy_run_id": "run-1",
            "target_kind": "single_instrument",
            "payload": {
                "instrument_token": 100,
                "exchange": "NSE",
                "tradingsymbol": "RELIANCE",
                "product": "MIS",
                "target_quantity": 10,
                "reference_price": 100.0,
                "hold_days": 3,
            },
        }
        values.update(overrides)
        from backend.strategies.proposals import ProposalSubmission

        return ProposalSubmission(**values)

    def test_a_multi_day_mis_proposal_is_refused_and_spends_the_evaluation(self):
        from backend.strategies.proposals import ProposalConflict

        store = self._store()
        result = store.submit(self._mis_submission())
        self.assertEqual(result["status"], "refused")
        self.assertIsNone(result["plan"])
        refusals = [row for row in self._journal() if row[0] == "validation_refused"]
        self.assertEqual(refusals, [("validation_refused", "MIS_OVERNIGHT_REFUSED")])

        # The identity is spent: a corrected retry needs a NEW evaluation_id,
        # because the platform never invents one and never retries a refusal.
        with self.assertRaises(ProposalConflict):
            store.submit(self._mis_submission(payload={"instrument_token": 100,
                "exchange": "NSE", "tradingsymbol": "RELIANCE", "product": "CNC",
                "target_quantity": 10, "reference_price": 100.0, "hold_days": 3}))
        corrected = store.submit(
            self._mis_submission(
                evaluation_id="eval-mis-2",
                payload={"instrument_token": 100, "exchange": "NSE",
                         "tradingsymbol": "RELIANCE", "product": "CNC",
                         "target_quantity": 10, "reference_price": 100.0, "hold_days": 3},
            )
        )
        self.assertEqual(corrected["status"], "validated")


if __name__ == "__main__":
    unittest.main()
