"""A schema for the saved steps of questions still being answered (ADR-0030).

LangGraph creates its own tables in the schema ``graph``: ``migrate`` runs its setup after the
migrations. A chat is one LangGraph thread, and a trigger deletes its steps with the chat.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-20
"""

from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE SCHEMA graph")
    op.execute(
        """
        CREATE FUNCTION app.delete_chat_checkpoints() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            DELETE FROM graph.checkpoints WHERE thread_id = OLD.id::text;
            DELETE FROM graph.checkpoint_blobs WHERE thread_id = OLD.id::text;
            DELETE FROM graph.checkpoint_writes WHERE thread_id = OLD.id::text;
            RETURN OLD;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER chats_checkpoints AFTER DELETE ON app.chats"
        " FOR EACH ROW EXECUTE FUNCTION app.delete_chat_checkpoints()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER chats_checkpoints ON app.chats")
    op.execute("DROP FUNCTION app.delete_chat_checkpoints()")
    op.execute("DROP SCHEMA graph CASCADE")
