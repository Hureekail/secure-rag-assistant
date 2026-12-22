"""Where a question's state is kept between steps: sealed checkpoints in Postgres (ADR-0030).

LangGraph writes them to the schema ``graph`` (migration 0008). Every value is sealed with
AES-256-GCM under a key of its own, derived from the session key, and only the record types
listed in ``state`` can be read back.
"""

from typing import Final

from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.checkpoint.serde.encrypted import EncryptedSerializer
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from psycopg import AsyncConnection, Connection
from psycopg.rows import DictRow, dict_row
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant.auth.crypto import Sealer, SealError
from exhibition_assistant.config import Settings
from exhibition_assistant.db import connection_string
from exhibition_assistant.workflow.graph.state import RECORDS

SEAL_PURPOSE: Final = "graph-checkpoints"
CIPHER_NAME: Final = "a256gcm"
_IN_GRAPH_SCHEMA: Final = "-c search_path=graph"

CheckpointPool = AsyncConnectionPool[AsyncConnection[DictRow]]


class _SealingCipher:
    """LangGraph's cipher interface over the app's own sealer."""

    def __init__(self, master_key: bytes) -> None:
        self._sealer = Sealer(master_key, SEAL_PURPOSE)

    def encrypt(self, plaintext: bytes) -> tuple[str, bytes]:
        return CIPHER_NAME, self._sealer.seal(plaintext)

    def decrypt(self, ciphername: str, ciphertext: bytes) -> bytes:
        if ciphername != CIPHER_NAME:
            raise SealError
        return self._sealer.open(ciphertext)


def state_serializer(master_key: bytes) -> EncryptedSerializer:
    return EncryptedSerializer(
        _SealingCipher(master_key), JsonPlusSerializer(allowed_msgpack_modules=RECORDS)
    )


def create_checkpoint_pool(settings: Settings) -> CheckpointPool:
    """A closed pool with the connection settings LangGraph's saver needs."""
    return AsyncConnectionPool(
        connection_string(settings),
        connection_class=AsyncConnection[DictRow],
        kwargs={
            "autocommit": True,
            "prepare_threshold": 0,
            "row_factory": dict_row,
            "options": _IN_GRAPH_SCHEMA,
        },
        min_size=1,
        max_size=5,
        timeout=5.0,
        open=False,
        name="checkpoints",
    )


def create_checkpointer(pool: CheckpointPool, master_key: bytes) -> AsyncPostgresSaver:
    return AsyncPostgresSaver(pool, serde=state_serializer(master_key))


def set_up_checkpoint_tables(settings: Settings) -> None:
    """Create or update LangGraph's own tables; it builds indexes outside a transaction."""
    with Connection.connect(
        connection_string(settings),
        autocommit=True,
        row_factory=dict_row,
        options=_IN_GRAPH_SCHEMA,
    ) as connection:
        PostgresSaver(connection).setup()
