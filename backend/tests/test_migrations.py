from pathlib import Path
from uuid import uuid4

import psycopg
from alembic.config import Config
from alembic.script import ScriptDirectory

from exhibition_assistant import migrate
from exhibition_assistant.config import Settings
from exhibition_assistant.db import connection_string
from tests.postgres import POSTGRES_IMAGE

SESSION_COLUMNS = [
    ("id_hash", "bytea"),
    ("subject", "text"),
    ("username", "text"),
    ("venues", "ARRAY"),
    ("tools", "ARRAY"),
    ("csrf_token", "text"),
    ("sealed_tokens", "bytea"),
    ("tokens_expire_at", "timestamp with time zone"),
    ("created_at", "timestamp with time zone"),
    ("last_seen_at", "timestamp with time zone"),
    ("expires_at", "timestamp with time zone"),
    ("roles", "ARRAY"),
]
SESSION_COLUMNS_BEFORE_ROLES = SESSION_COLUMNS[:-1]  # roles came with 0005


def _query(settings: Settings, statement: str) -> list[tuple[object, ...]]:
    with psycopg.connect(connection_string(settings)) as connection:
        return connection.execute(statement).fetchall()


def _session_columns(settings: Settings) -> list[tuple[object, ...]]:
    return _query(
        settings,
        "SELECT column_name, data_type FROM information_schema.columns"
        " WHERE table_schema = 'app' AND table_name = 'sessions' ORDER BY ordinal_position",
    )


def _revision(settings: Settings) -> list[tuple[object, ...]]:
    return _query(settings, "SELECT version_num FROM alembic_version")


def test_migrations_upgrade_downgrade_and_upgrade_again(fresh_database: Settings) -> None:
    head = ScriptDirectory.from_config(_alembic_config()).get_current_head()

    migrate.upgrade(fresh_database)
    assert _session_columns(fresh_database) == SESSION_COLUMNS
    assert _revision(fresh_database) == [(head,)]

    migrate.downgrade(fresh_database, "base")
    assert _query(fresh_database, "SELECT 1 FROM pg_namespace WHERE nspname = 'app'") == []

    migrate.upgrade(fresh_database)
    assert _session_columns(fresh_database) == SESSION_COLUMNS


def _tables(settings: Settings) -> list[tuple[object, ...]]:
    return _query(
        settings,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'app'"
        " ORDER BY table_name",
    )


def test_the_search_index_migration_adds_and_removes_only_its_own_tables(
    fresh_database: Settings,
) -> None:
    migrate.upgrade(fresh_database, "0002")
    assert _tables(fresh_database) == [
        ("chunks",),
        ("index_versions",),
        ("indexed_documents",),
        ("sessions",),
    ]
    assert _query(
        fresh_database,
        "SELECT indexdef FROM pg_indexes WHERE indexname = 'chunks_embedding_idx'",
    ) == [
        (
            "CREATE INDEX chunks_embedding_idx ON app.chunks"
            " USING hnsw (embedding vector_cosine_ops)",
        )
    ]

    migrate.downgrade(fresh_database, "0001")

    assert _tables(fresh_database) == [("sessions",)]
    assert _session_columns(fresh_database) == SESSION_COLUMNS_BEFORE_ROLES


def test_the_chat_migration_adds_and_removes_only_its_own_tables(
    fresh_database: Settings,
) -> None:
    migrate.upgrade(fresh_database, "0003")
    assert _tables(fresh_database) == [
        ("chat_messages",),
        ("chat_placeholders",),
        ("chats",),
        ("chunks",),
        ("document_reviews",),
        ("index_versions",),
        ("indexed_documents",),
        ("sessions",),
    ]

    migrate.downgrade(fresh_database, "0002")

    assert _tables(fresh_database) == [
        ("chunks",),
        ("index_versions",),
        ("indexed_documents",),
        ("sessions",),
    ]


def test_the_document_values_migration_adds_and_removes_only_its_own_table(
    fresh_database: Settings,
) -> None:
    migrate.upgrade(fresh_database, "0004")
    assert ("document_values",) in _tables(fresh_database)

    migrate.downgrade(fresh_database, "0003")

    tables = _tables(fresh_database)
    assert ("document_values",) not in tables
    assert ("chat_placeholders",) in tables


def test_the_metrics_migration_adds_its_tables_and_session_roles_and_removes_them(
    fresh_database: Settings,
) -> None:
    migrate.upgrade(fresh_database, "0005")
    tables = _tables(fresh_database)
    assert ("question_metrics",) in tables
    assert ("model_calls",) in tables
    assert _session_columns(fresh_database) == SESSION_COLUMNS

    migrate.downgrade(fresh_database, "0004")

    tables = _tables(fresh_database)
    assert ("question_metrics",) not in tables
    assert ("model_calls",) not in tables
    assert ("document_values",) in tables
    assert _session_columns(fresh_database) == SESSION_COLUMNS_BEFORE_ROLES


def test_the_ratings_migration_adds_a_checked_rating_to_answers_and_removes_it(
    fresh_database: Settings,
) -> None:
    migrate.upgrade(fresh_database, "0007")
    chat, answer, unknown = uuid4(), uuid4(), uuid4()
    insert_message = (
        "INSERT INTO app.chat_messages (id, chat_id, question, answer, outcome, sources,"
        " tool_requests, tool_rejections, provider, models, prompt_version, input_tokens,"
        " output_tokens, duration_ms, created_at) VALUES"
        " (%s, %s, 'q', %s, %s, '[]', 0, 0, 'simulated', '{}', 'v1', 0, 0, 0, now())"
    )
    with psycopg.connect(connection_string(fresh_database), autocommit=True) as connection:
        connection.execute(
            "INSERT INTO app.chats (id, subject, venues, created_at, updated_at)"
            " VALUES (%s, 's', '{A}', now(), now())",
            (chat,),
        )
        connection.execute(insert_message, (answer, chat, "text [S1]", "answered"))
        connection.execute(insert_message, (unknown, chat, None, "no_answer"))
        for message, rating, valid in [
            (answer, 1, True),
            (answer, -1, True),
            (answer, None, True),
            (answer, 0, False),
            (answer, 2, False),
            (unknown, 1, False),
            (unknown, None, True),
        ]:
            try:
                connection.execute(
                    "UPDATE app.chat_messages SET rating = %s WHERE id = %s", (rating, message)
                )
            except psycopg.errors.CheckViolation:
                assert not valid, (message, rating)
            else:
                assert valid, (message, rating)

    migrate.downgrade(fresh_database, "0006")

    columns = _query(
        fresh_database,
        "SELECT column_name FROM information_schema.columns"
        " WHERE table_schema = 'app' AND table_name = 'chat_messages'",
    )
    assert ("rating",) not in columns
    assert ("created_at",) in columns


def _graph_tables(settings: Settings) -> set[object]:
    rows = _query(
        settings, "SELECT table_name FROM information_schema.tables WHERE table_schema = 'graph'"
    )
    return {name for (name,) in rows}


def test_the_checkpoints_migration_adds_and_removes_its_schema(
    fresh_database: Settings,
) -> None:
    migrate.upgrade(fresh_database)
    assert _graph_tables(fresh_database) == {
        "checkpoints",
        "checkpoint_blobs",
        "checkpoint_writes",
        "checkpoint_migrations",
    }

    migrate.downgrade(fresh_database, "0007")

    assert _graph_tables(fresh_database) == set()
    assert (
        _query(
            fresh_database,
            "SELECT proname FROM pg_proc WHERE proname = 'delete_chat_checkpoints'",
        )
        == []
    )


def test_stored_chat_rows_are_checked_by_the_database(fresh_database: Settings) -> None:
    migrate.upgrade(fresh_database, "0003")
    chat = uuid4()
    insert_message = (
        "INSERT INTO app.chat_messages (id, chat_id, question, answer, outcome, blocked_reason,"
        " sources, tool_requests, tool_rejections, provider, models, prompt_version,"
        " input_tokens, output_tokens, duration_ms, created_at) VALUES"
        " (gen_random_uuid(), %s, 'q', %s, %s, %s, '[]', 0, 0, 'simulated', '{}', 'v1',"
        " 0, 0, 0, now())"
    )
    insert_placeholder = (
        "INSERT INTO app.chat_placeholders (chat_id, tag, entity, sealed_value, created_at)"
        " VALUES (%s, %s, 'PHONE_NUMBER', '\\x00', now())"
    )
    with psycopg.connect(connection_string(fresh_database), autocommit=True) as connection:
        connection.execute(
            "INSERT INTO app.chats (id, subject, venues, created_at, updated_at)"
            " VALUES (%s, 's', '{A}', now(), now())",
            (chat,),
        )
        for answer, outcome, reason, valid in [
            ("text [S1]", "answered", None, True),
            (None, "no_answer", None, True),
            (None, "blocked", "link", True),
            (None, "answered", None, False),
            ("text", "no_answer", None, False),
            ("text", "blocked", "link", False),
            (None, "blocked", None, False),
            (None, "maybe", None, False),
        ]:
            try:
                connection.execute(insert_message, (chat, answer, outcome, reason))
            except psycopg.errors.CheckViolation:
                assert not valid, (answer, outcome, reason)
            else:
                assert valid, (answer, outcome, reason)
        for tag, valid in [("[PHONE_1]", True), ("[PHONE_0]", False), ("[IBAN_1]", False)]:
            try:
                connection.execute(insert_placeholder, (chat, tag))
            except psycopg.errors.CheckViolation:
                assert not valid, tag
            else:
                assert valid, tag
        connection.execute("DELETE FROM app.chats WHERE id = %s", (chat,))
        remaining = connection.execute(
            "SELECT (SELECT count(*) FROM app.chat_messages)"
            " + (SELECT count(*) FROM app.chat_placeholders)"
        ).fetchone()
    assert remaining == (0,)  # a chat's messages and placeholders go with it


def test_upgrading_an_up_to_date_database_changes_nothing(fresh_database: Settings) -> None:
    migrate.upgrade(fresh_database)

    migrate.upgrade(fresh_database)

    assert len(_revision(fresh_database)) == 1


def test_migration_history_is_linear() -> None:
    assert len(ScriptDirectory.from_config(_alembic_config()).get_heads()) == 1


def test_the_test_database_runs_the_image_compose_runs() -> None:
    compose = Path(__file__).resolve().parents[2] / "compose.yaml"

    assert f"image: {POSTGRES_IMAGE}" in compose.read_text()


def _alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", migrate.SCRIPT_LOCATION)
    return config
