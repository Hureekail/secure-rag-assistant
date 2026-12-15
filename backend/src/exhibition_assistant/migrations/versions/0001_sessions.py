"""Server-side login sessions.

The browser holds only a random session ID in a cookie. The database stores its SHA-256 hash,
so a copy of this table cannot be replayed as a cookie, and the SSO tokens sealed with
AES-GCM, so it cannot be used to call other systems either.

Revision ID: 0001
Revises:
Create Date: 2026-12-03
"""

from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA app")
    op.execute(
        """
        CREATE TABLE app.sessions (
            id_hash           bytea PRIMARY KEY CHECK (octet_length(id_hash) = 32),
            subject           text NOT NULL,
            username          text NOT NULL,
            venues            text[] NOT NULL,
            tools             text[] NOT NULL,
            csrf_token        text NOT NULL,
            sealed_tokens     bytea NOT NULL,
            tokens_expire_at  timestamptz NOT NULL,
            created_at        timestamptz NOT NULL,
            last_seen_at      timestamptz NOT NULL,
            expires_at        timestamptz NOT NULL,
            CHECK (created_at <= last_seen_at AND last_seen_at <= expires_at)
        )
        """
    )
    op.execute("CREATE INDEX sessions_expires_at_idx ON app.sessions (expires_at)")
    op.execute("CREATE INDEX sessions_subject_idx ON app.sessions (subject)")


def downgrade() -> None:
    op.execute("DROP TABLE app.sessions")
    op.execute("DROP SCHEMA app")
