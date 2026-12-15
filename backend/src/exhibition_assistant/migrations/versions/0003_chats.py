"""Chats: masked messages, sealed placeholders and documents flagged for review.

Messages hold the masked question and the masked answer, never the user's personal data: those
values live in ``chat_placeholders``, sealed with AES-GCM and bound to their chat. Deleting a
chat deletes its messages and placeholders. A chat remembers the venues it started with, so its
history is never shown to a user who has since lost one of them. ``busy_until`` lets one
question at a time be answered per chat, across API instances.

``document_reviews`` marks documents whose text may have steered a model: a refused tool request
or a blocked answer. The flag outlives the chat that raised it.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12
"""

from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE app.chats (
            id          uuid PRIMARY KEY,
            subject     text NOT NULL CHECK (length(subject) BETWEEN 1 AND 255),
            venues      text[] NOT NULL CHECK (cardinality(venues) > 0),
            created_at  timestamptz NOT NULL,
            updated_at  timestamptz NOT NULL CHECK (updated_at >= created_at),
            busy_until  timestamptz
        )
        """
    )
    op.execute("CREATE INDEX chats_subject_idx ON app.chats (subject, updated_at DESC)")
    op.execute("CREATE INDEX chats_updated_at_idx ON app.chats (updated_at)")
    op.execute(
        """
        CREATE TABLE app.chat_messages (
            id               uuid PRIMARY KEY,
            chat_id          uuid NOT NULL REFERENCES app.chats (id) ON DELETE CASCADE,
            question         text NOT NULL CHECK (length(question) BETWEEN 1 AND 8000),
            answer           text CHECK (length(answer) BETWEEN 1 AND 8000),
            outcome          text NOT NULL CHECK (outcome IN ('answered', 'no_answer', 'blocked')),
            blocked_reason   text CHECK (blocked_reason ~ '^[a-z_]{1,40}$'),
            sources          jsonb NOT NULL CHECK (jsonb_typeof(sources) = 'array'),
            tool             text,
            tool_outcome     text,
            tool_requests    integer NOT NULL CHECK (tool_requests >= 0),
            tool_rejections  integer NOT NULL CHECK (tool_rejections BETWEEN 0 AND tool_requests),
            provider         text NOT NULL,
            models           jsonb NOT NULL,
            prompt_version   text NOT NULL,
            input_tokens     integer NOT NULL CHECK (input_tokens >= 0),
            output_tokens    integer NOT NULL CHECK (output_tokens >= 0),
            duration_ms      integer NOT NULL CHECK (duration_ms >= 0),
            created_at       timestamptz NOT NULL,
            CHECK ((outcome = 'answered') = (answer IS NOT NULL)),
            CHECK ((outcome = 'blocked') = (blocked_reason IS NOT NULL))
        )
        """
    )
    op.execute("CREATE INDEX chat_messages_chat_idx ON app.chat_messages (chat_id, created_at)")
    op.execute(
        r"""
        CREATE TABLE app.chat_placeholders (
            chat_id       uuid NOT NULL REFERENCES app.chats (id) ON DELETE CASCADE,
            tag           text NOT NULL
                          CHECK (tag ~ '^\[(PERSON|PHONE|EMAIL|AMOUNT)_[1-9][0-9]{0,3}\]$'),
            entity        text NOT NULL,
            sealed_value  bytea NOT NULL,
            created_at    timestamptz NOT NULL,
            PRIMARY KEY (chat_id, tag)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE app.document_reviews (
            id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            document_id  text NOT NULL CHECK (length(document_id) BETWEEN 1 AND 100),
            version      integer NOT NULL CHECK (version > 0),
            reason       text NOT NULL
                         CHECK (reason IN ('rejected_tool_request', 'blocked_answer')),
            message_id   uuid REFERENCES app.chat_messages (id) ON DELETE SET NULL,
            created_at   timestamptz NOT NULL,
            reviewed_at  timestamptz CHECK (reviewed_at >= created_at)
        )
        """
    )
    op.execute(
        "CREATE INDEX document_reviews_open_idx ON app.document_reviews (document_id, version)"
        " WHERE reviewed_at IS NULL"
    )


def downgrade() -> None:
    op.execute("DROP TABLE app.document_reviews")
    op.execute("DROP TABLE app.chat_placeholders")
    op.execute("DROP TABLE app.chat_messages")
    op.execute("DROP TABLE app.chats")
