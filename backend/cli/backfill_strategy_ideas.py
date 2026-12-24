"""Group existing setups without changing their identities or execution history."""

from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os

from sqlalchemy import create_engine, text

from backend.options.strategy.ready_made import READY_MADE_STRUCTURES
from backend.strategies.service import MAX_NAME_LENGTH


def structure_name(key):
    return key.replace("_", " ").title()


def idea_id(*identity):
    return "si_" + sha256(json.dumps(identity).encode()).hexdigest()[:32]


def _normalized_name(name):
    return " ".join(name.split()).casefold()


def group_setups(setups, existing=()):
    """Build a deterministic plan from setup and immutable version evidence."""
    used = {(row["owner_id"], row["name"]): row["id"] for row in existing}
    ideas = {row["id"]: row for row in existing}
    groups = {}
    for setup in sorted(setups, key=lambda row: (row["owner_id"], row["name"], row["id"])):
        owner, name, sid = setup["owner_id"], setup["name"], setup["id"]
        digest = setup["source_sha256"] or ""
        options = setup["builder_source"] or digest.startswith(("f5dbb5b711e5", "00dc4a3a2aa4", "4e019275543f"))
        structures = set(setup["structures"] or ())
        structure = next(iter(structures)) if options and len(structures) == 1 else None
        if structure not in READY_MADE_STRUCTURES:
            structure = None
        if structure:
            key = (owner, "options", structure)
            name = structure_name(structure)
        elif digest and not options:
            key = (owner, "code", digest, _normalized_name(name))
        else:
            key = (owner, "setup", sid)
        if key not in groups:
            ident = idea_id(*key)
            current = ideas.get(ident)
            if current and current["status"] == "active":
                label = current["name"]
            else:
                if current:
                    ident = idea_id(*key, "unlinked", sid)
                label = name
                number = 2
                while (owner, label) in used and used[(owner, label)] != ident:
                    suffix = f" ({number})"
                    label = name[:MAX_NAME_LENGTH - len(suffix)] + suffix
                    number += 1
            used[(owner, label)] = ident
            groups[key] = {
                "id": ident, "owner_id": owner, "name": label, "kind": "options" if options else "code",
                "structure": structure, "setup_ids": [], "setup_names": [],
            }
        groups[key]["setup_ids"].append(sid)
        groups[key]["setup_names"].append(setup["name"])
    return sorted(groups.values(), key=lambda group: (group["owner_id"], group["name"]))


def backfill_strategy_ideas(db, *, apply=False):
    """Read legacy and migrated schemas. The caller owns the transaction."""
    migrated = db.scalar(text("SELECT to_regclass('public.strategy_ideas') IS NOT NULL"))
    if apply and not migrated:
        raise ValueError("Upgrade to 20261217_strategy_ideas before applying the backfill")
    if apply:
        db.execute(text("SELECT pg_advisory_xact_lock(hashtext('backfill_strategy_ideas'))"))
    existing = db.execute(text("SELECT id, owner_id, name, status FROM public.strategy_ideas")).mappings().all() if migrated else []
    setups = db.execute(text("""
        SELECT s.id, s.owner_id, s.name, v.source_sha256,
               COALESCE(v.source LIKE '%[options-ready-made]%', false) AS builder_source,
               ARRAY(
                   SELECT DISTINCT structure FROM (
                       SELECT sch.params_snapshot ->> 'structure' AS structure
                       FROM public.hosted_strategy_schedules sch WHERE sch.strategy_id = s.id
                       UNION ALL
                       SELECT j.params_snapshot ->> 'structure'
                       FROM public.strategy_jobs j WHERE j.strategy_id = s.id
                   ) snapshots WHERE structure IS NOT NULL ORDER BY structure
               ) AS structures
        FROM public.strategies s
        LEFT JOIN LATERAL (
            SELECT source_sha256, source FROM public.hosted_strategy_versions
            WHERE strategy_id = s.id ORDER BY version DESC LIMIT 1
        ) v ON true
        WHERE to_jsonb(s) ->> 'idea_id' IS NULL
    """)).mappings().all()
    groups = group_setups(setups, existing)
    if apply:
        for group in groups:
            db.execute(text("""
                INSERT INTO public.strategy_ideas (id, owner_id, name, kind, structure)
                VALUES (:id, :owner_id, :name, :kind, :structure)
                ON CONFLICT (id) DO NOTHING
            """), group)
            db.execute(text("""
                UPDATE public.strategies SET idea_id = :id
                WHERE owner_id = :owner_id AND id = ANY(:setup_ids) AND idea_id IS NULL
            """), group)
    return groups


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    url = os.environ.get("DATABASE_URL")
    if not url:
        parser.error("Set DATABASE_URL explicitly")
    engine = create_engine(url)
    try:
        with engine.begin() as db:
            if args.dry_run:
                db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY"))
            groups = backfill_strategy_ideas(db, apply=args.apply)
    finally:
        engine.dispose()
    print(json.dumps(groups, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
