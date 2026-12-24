"""Local strategy research preferences and explicitly enabled delivery."""

from alembic import op

revision = "20261222_assistant_workspace"
down_revision = "20261220_learning"
branch_labels = depends_on = None

STRATEGY_SQL = """
-- Display preferences only. Nothing in execution, approval or scheduling may read these.
-- A row belongs to one strategy version. A new version starts with none.
CREATE TABLE IF NOT EXISTS assistant_strategy_duties (
    owner TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live', 'dry_run')),
    version_id TEXT NOT NULL,
    duties JSONB NOT NULL CHECK (jsonb_typeof(duties) = 'array'),
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner, strategy_id, mode, version_id),
    FOREIGN KEY (strategy_id, owner)
        REFERENCES hosted_strategies (id, owner_id) ON DELETE CASCADE,
    FOREIGN KEY (version_id, strategy_id)
        REFERENCES hosted_strategy_versions (id, strategy_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS assistant_strategy_duty_previews (
    owner TEXT NOT NULL,
    id TEXT NOT NULL,
    strategy_id TEXT NOT NULL,
    mode TEXT NOT NULL CHECK (mode IN ('paper', 'live', 'dry_run')),
    version_id TEXT NOT NULL,
    duties JSONB NOT NULL CHECK (jsonb_typeof(duties) = 'array'),
    base_updated_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner, id),
    FOREIGN KEY (strategy_id, owner)
        REFERENCES hosted_strategies (id, owner_id) ON DELETE CASCADE,
    FOREIGN KEY (version_id, strategy_id)
        REFERENCES hosted_strategy_versions (id, strategy_id) ON DELETE CASCADE
);
"""
DELIVERY_SQL = """
-- Opt-in assistant delivery. Outgoing messages use the existing notification outbox.
CREATE TABLE IF NOT EXISTS assistant_delivery_settings (
    owner TEXT PRIMARY KEY,
    version INTEGER NOT NULL DEFAULT 1,
    settings JSONB NOT NULL,
    expires_on DATE NOT NULL,
    confirmed_at TIMESTAMPTZ NOT NULL,
    status TEXT NOT NULL DEFAULT 'Ready'
);

CREATE TABLE IF NOT EXISTS assistant_delivery_previews (
    owner TEXT NOT NULL,
    id TEXT NOT NULL,
    settings JSONB NOT NULL,
    version INTEGER NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner, id)
);

CREATE TABLE IF NOT EXISTS assistant_delivery_events (
    owner TEXT NOT NULL REFERENCES assistant_delivery_settings(owner) ON DELETE CASCADE,
    id TEXT NOT NULL,
    kind TEXT NOT NULL,
    summary TEXT NOT NULL,
    public_summary TEXT,
    material TEXT NOT NULL,
    links JSONB NOT NULL,
    explicit BOOLEAN NOT NULL,
    revision INTEGER NOT NULL DEFAULT 1,
    pushed_revision INTEGER NOT NULL DEFAULT 0,
    digested_revision INTEGER NOT NULL DEFAULT 0,
    read_revision INTEGER NOT NULL DEFAULT 0,
    observed_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (owner, id)
);
CREATE INDEX IF NOT EXISTS idx_assistant_delivery_events_recent
    ON assistant_delivery_events (owner, updated_at DESC);

CREATE TABLE IF NOT EXISTS assistant_delivery_digests (
    owner TEXT NOT NULL REFERENCES assistant_delivery_settings(owner) ON DELETE CASCADE,
    id TEXT NOT NULL,
    slot TEXT NOT NULL CHECK (slot IN ('morning', 'intraday', 'evening')),
    day DATE NOT NULL,
    logical_at TIMESTAMPTZ NOT NULL,
    total INTEGER NOT NULL,
    items JSONB NOT NULL,
    PRIMARY KEY (owner, id),
    UNIQUE (owner, slot, day)
);
"""


def upgrade():
    op.execute(STRATEGY_SQL)
    op.execute(DELIVERY_SQL)


def downgrade():
    op.execute("""
        LOCK TABLE assistant_strategy_duties, assistant_strategy_duty_previews,
            assistant_delivery_previews, assistant_delivery_settings IN ACCESS EXCLUSIVE MODE;
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM assistant_strategy_duties)
                OR EXISTS (SELECT 1 FROM assistant_strategy_duty_previews)
                OR EXISTS (SELECT 1 FROM assistant_delivery_previews)
                OR EXISTS (SELECT 1 FROM assistant_delivery_settings)
            THEN RAISE EXCEPTION 'Cannot discard assistant preferences or delivery data'; END IF;
        END $$;
        DROP TABLE assistant_delivery_digests, assistant_delivery_events,
            assistant_delivery_previews, assistant_delivery_settings,
            assistant_strategy_duty_previews, assistant_strategy_duties;
    """)
