"""Search index: index versions, indexed documents and their chunks.

Only masked text is stored. An index version names the extractor, masking, chunking and
embedding settings that built it; every chunk belongs to one, so a new embedding model is
indexed next to the old one and the switch can be rolled back (ADR-0013). Each document appears
at most once per index version, in its newest approved version; its venues are the access tags
that search filters on.

The vector column has a fixed size (384, multilingual-e5-small). A model with another size needs a
migration that adds a column.

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-03
"""

from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute(
        """
        CREATE TABLE app.index_versions (
            name        text PRIMARY KEY CHECK (name ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
            components  jsonb NOT NULL,
            dimensions  integer NOT NULL CHECK (dimensions = 384),
            created_at  timestamptz NOT NULL,
            ready_at    timestamptz CHECK (ready_at >= created_at)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE app.indexed_documents (
            index_version  text NOT NULL REFERENCES app.index_versions (name) ON DELETE CASCADE,
            document_id    text NOT NULL CHECK (length(document_id) BETWEEN 1 AND 100),
            version        integer NOT NULL CHECK (version > 0),
            title          text NOT NULL,
            doc_type       text NOT NULL,
            language       text NOT NULL CHECK (language IN ('en', 'uk', 'de', 'fr')),
            venues         text[] NOT NULL CHECK (cardinality(venues) > 0),
            approved_at    timestamptz NOT NULL,
            file_sha256    text NOT NULL CHECK (file_sha256 ~ '^[0-9a-f]{64}$'),
            pages          integer NOT NULL CHECK (pages >= 0),
            flags          text[] NOT NULL,
            masked         jsonb NOT NULL,
            hidden         jsonb NOT NULL,
            indexed_at     timestamptz NOT NULL,
            PRIMARY KEY (index_version, document_id)
        )
        """
    )
    op.execute("CREATE INDEX indexed_documents_document_idx ON app.indexed_documents (document_id)")
    op.execute(
        """
        CREATE TABLE app.chunks (
            index_version  text NOT NULL,
            document_id    text NOT NULL,
            ordinal        integer NOT NULL CHECK (ordinal >= 0),
            heading_path   text[] NOT NULL,
            page_start     integer NOT NULL CHECK (page_start >= 1),
            page_end       integer NOT NULL,
            text           text NOT NULL CHECK (text <> ''),
            flags          text[] NOT NULL,
            embedding      vector(384) NOT NULL,
            PRIMARY KEY (index_version, document_id, ordinal),
            FOREIGN KEY (index_version, document_id)
                REFERENCES app.indexed_documents (index_version, document_id) ON DELETE CASCADE,
            CHECK (page_end >= page_start)
        )
        """
    )
    op.execute(
        "CREATE INDEX chunks_embedding_idx ON app.chunks USING hnsw (embedding vector_cosine_ops)"
    )


def downgrade() -> None:
    op.execute("DROP TABLE app.chunks")
    op.execute("DROP TABLE app.indexed_documents")
    op.execute("DROP TABLE app.index_versions")
