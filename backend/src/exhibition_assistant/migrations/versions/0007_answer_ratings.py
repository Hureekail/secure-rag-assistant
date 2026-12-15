"""Answer ratings: a user's thumbs up or down on an answer (ADR-0024).

Only answers can be rated, never "I don't know" or a blocked reply, and the database checks it.
The rating stays with its message, so the user sees it again when the chat opens, and it goes
with the chat. The admin page counts ratings from here: counts only, never who or what.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-14
"""

from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE app.chat_messages
            ADD COLUMN rating smallint CHECK (rating IN (-1, 1)),
            ADD CONSTRAINT chat_messages_rating_answers
                CHECK (rating IS NULL OR outcome = 'answered')
        """
    )
    # The admin page counts the answers of a time window and how they were rated.
    op.execute(
        "CREATE INDEX chat_messages_answers_idx ON app.chat_messages (created_at)"
        " WHERE outcome = 'answered'"
    )


def downgrade() -> None:
    op.execute("DROP INDEX app.chat_messages_answers_idx")
    op.execute(
        "ALTER TABLE app.chat_messages DROP CONSTRAINT chat_messages_rating_answers,"
        " DROP COLUMN rating"
    )
