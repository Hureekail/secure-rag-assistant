"""Question metrics for the admin page, and roles on sessions.

``question_metrics`` keeps one row per question: outcome, the time of each workflow step and
token counts. ``model_calls`` keeps every model call of a question, failed and skipped ones
included. Neither holds any text of a question, an answer or a user, and neither refers to a
chat, so deleting a chat keeps its metrics (ADR-0020). Sessions get the roles of their SSO
groups; ``admin`` opens the metrics.

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13
"""

from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

_STEPS = ("clean", "search", "tool_choice", "lookup", "answer", "check", "store")


def upgrade() -> None:
    op.execute("ALTER TABLE app.sessions ADD COLUMN roles text[] NOT NULL DEFAULT '{}'")
    steps = ",\n".join(f"            {step}_ms integer CHECK ({step}_ms >= 0)" for step in _STEPS)
    op.execute(
        f"""
        CREATE TABLE app.question_metrics (
            id              uuid PRIMARY KEY,
            created_at      timestamptz NOT NULL,
            venues          text[] NOT NULL,
            outcome         text NOT NULL
                            CHECK (outcome IN ('answered', 'no_answer', 'blocked', 'failed')),
            reason          text CHECK (reason ~ '^[a-z_]{{1,40}}$'),
            passages        smallint NOT NULL CHECK (passages >= 0),
            tool            text,
            prompt_version  text NOT NULL,
{steps},
            total_ms        integer NOT NULL CHECK (total_ms >= 0),
            input_tokens    integer NOT NULL CHECK (input_tokens >= 0),
            output_tokens   integer NOT NULL CHECK (output_tokens >= 0)
        )
        """
    )
    op.execute("CREATE INDEX question_metrics_created_idx ON app.question_metrics (created_at)")
    op.execute(
        """
        CREATE TABLE app.model_calls (
            question_id    uuid NOT NULL REFERENCES app.question_metrics (id) ON DELETE CASCADE,
            ordinal        smallint NOT NULL CHECK (ordinal >= 1),
            purpose        text NOT NULL CHECK (purpose IN ('tool_choice', 'answer')),
            model          text NOT NULL,
            outcome        text NOT NULL CHECK (outcome IN ('ok', 'rate_limited', 'unavailable',
                           'refused', 'invalid_response', 'cancelled', 'skipped')),
            status         smallint,
            fallback       boolean NOT NULL,
            attempts       smallint NOT NULL CHECK (attempts >= 0),
            duration_ms    integer NOT NULL CHECK (duration_ms >= 0),
            input_tokens   integer NOT NULL CHECK (input_tokens >= 0),
            output_tokens  integer NOT NULL CHECK (output_tokens >= 0),
            created_at     timestamptz NOT NULL,
            PRIMARY KEY (question_id, ordinal)
        )
        """
    )
    op.execute("CREATE INDEX model_calls_created_idx ON app.model_calls (created_at)")


def downgrade() -> None:
    op.execute("DROP TABLE app.model_calls")
    op.execute("DROP TABLE app.question_metrics")
    op.execute("ALTER TABLE app.sessions DROP COLUMN roles")
