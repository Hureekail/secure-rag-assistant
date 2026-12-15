"""Document values: what indexing removed from a document, sealed, to show its readers later.

Indexing replaces each person name, phone number, e-mail address and amount with a numbered tag
such as ``[PERSON_1]``, per document version, and keeps the value sealed with AES-256-GCM under
its own key (ADR-0019). The model only ever sees tags; a value is put back only in what a user
who may read the document reads in their own chat. Values go with their document: deleting a
document from an index version deletes them.

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-13
"""

from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        r"""
        CREATE TABLE app.document_values (
            index_version  text NOT NULL,
            document_id    text NOT NULL,
            tag            text NOT NULL
                           CHECK (tag ~ '^\[(PERSON|PHONE|EMAIL|AMOUNT)_[1-9][0-9]{0,3}\]$'),
            entity         text NOT NULL,
            sealed_value   bytea NOT NULL,
            PRIMARY KEY (index_version, document_id, tag),
            FOREIGN KEY (index_version, document_id)
                REFERENCES app.indexed_documents (index_version, document_id) ON DELETE CASCADE
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE app.document_values")
