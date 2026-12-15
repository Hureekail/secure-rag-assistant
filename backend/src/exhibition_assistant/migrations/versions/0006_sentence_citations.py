"""Sentence citations: where each sentence of a chunk starts, and how well answers are supported.

An answer cites single sentences, list items and table rows (ADR-0021), so every chunk keeps
the offset of each of its pieces in its text and the page each one is on. A chunk indexed before
this revision has no offsets and counts as one piece; the new chunker version builds a new index
version anyway.

Each question's metrics also keep the lowest support score of its answer's parts (cosine
similarity between a part and the sentences it cites, in any language) and whether it fell
below the threshold. Still no text.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-14
"""

from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE app.chunks
            ADD COLUMN sentence_starts integer[] NOT NULL DEFAULT '{}',
            ADD COLUMN sentence_pages  integer[] NOT NULL DEFAULT '{}',
            ADD CONSTRAINT chunks_sentences_match
                CHECK (cardinality(sentence_starts) = cardinality(sentence_pages))
        """
    )
    op.execute(
        """
        ALTER TABLE app.question_metrics
            ADD COLUMN support      real CHECK (support BETWEEN -1 AND 1),
            ADD COLUMN weak_support boolean NOT NULL DEFAULT false
        """
    )


def downgrade() -> None:
    op.execute("ALTER TABLE app.question_metrics DROP COLUMN weak_support, DROP COLUMN support")
    op.execute(
        "ALTER TABLE app.chunks DROP CONSTRAINT chunks_sentences_match,"
        " DROP COLUMN sentence_pages, DROP COLUMN sentence_starts"
    )
