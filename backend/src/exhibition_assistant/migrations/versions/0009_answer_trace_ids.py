"""The trace of each turn, so a rating can reach it in Langfuse (ADR-0032).

A turn keeps the OpenTelemetry trace ID of the request that answered it, when traces are
exported. A rating of the answer then becomes a score on that trace. Turns answered while
nothing was exported keep none.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-21
"""

from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app.chat_messages ADD COLUMN trace_id text CHECK (trace_id ~ '^[0-9a-f]{32}$')"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE app.chat_messages DROP COLUMN trace_id")
