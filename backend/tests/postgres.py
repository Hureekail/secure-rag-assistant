"""A throwaway Postgres for integration tests, started with ``docker run``.

It runs the image Compose runs, on a random local port, with its data on a tmpfs. Without
Docker the tests that need it are skipped on a developer machine and fail in CI.
"""

import os
import secrets
import shutil
import subprocess
import time
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import AsyncConnectionPool

from exhibition_assistant import migrate
from exhibition_assistant.config import Settings
from exhibition_assistant.db import connection_string

# Keep in step with the db service in compose.yaml (a test checks it).
POSTGRES_IMAGE = "pgvector/pgvector:0.8.7-pg18-trixie"
STARTUP_TIMEOUT_SECONDS = 90.0
COLLECTIONS_INIT = Path(__file__).resolve().parents[2] / "mock-systems" / "exhibits-db" / "init"


@asynccontextmanager
async def opened(pool: AsyncConnectionPool) -> AsyncIterator[AsyncConnectionPool]:
    """A closed pool, opened with its connections made; closed again afterwards."""
    async with pool:
        await pool.wait(timeout=10)
        yield pool


def _docker() -> str:
    docker = shutil.which("docker")
    if docker is not None:
        info = subprocess.run([docker, "info"], capture_output=True, check=False)  # noqa: S603
        if info.returncode == 0:
            return docker
    message = "Docker is not available for the Postgres tests"
    if os.environ.get("CI"):
        pytest.fail(message)
    pytest.skip(message)


def _published_port(docker: str, container: str) -> int:
    mapping = subprocess.run(  # noqa: S603
        [docker, "port", container, "5432/tcp"], capture_output=True, check=True, text=True
    )
    return int(mapping.stdout.splitlines()[0].rsplit(":", 1)[1])


def _wait_until_ready(settings: Settings) -> None:
    # The image's init scripts run a server that listens on a Unix socket only, so the first
    # TCP connection that succeeds reaches the final server.
    deadline = time.monotonic() + STARTUP_TIMEOUT_SECONDS
    while True:
        try:
            with psycopg.connect(connection_string(settings)) as connection:
                connection.execute("SELECT 1")
        except psycopg.OperationalError:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.5)
        else:
            return


def _execute_autocommit(settings: Settings, statement: sql.Composed) -> None:
    with psycopg.connect(connection_string(settings), autocommit=True) as connection:
        connection.execute(statement)


@contextmanager
def _postgres_container(
    docker: str, environment: Mapping[str, str], arguments: Sequence[str] = ()
) -> Iterator[int]:
    """Run the Postgres image; yields its port on 127.0.0.1 and removes it afterwards."""
    container = f"assistant-test-db-{secrets.token_hex(4)}"
    subprocess.run(  # noqa: S603
        [
            docker,
            "run",
            "--detach",
            "--rm",
            "--name",
            container,
            # The values come from the environment below, so they are not on the command line.
            *(argument for name in environment for argument in ("--env", name)),
            "--publish",
            "127.0.0.1::5432",
            "--tmpfs",
            "/var/lib/postgresql",
            *arguments,
            POSTGRES_IMAGE,
        ],
        env={**os.environ, **environment},
        capture_output=True,
        check=True,
    )
    try:
        yield _published_port(docker, container)
    finally:
        subprocess.run(  # noqa: S603
            [docker, "rm", "--force", container], capture_output=True, check=False
        )


@pytest.fixture(scope="session")
def postgres_server() -> Iterator[Settings]:
    """Settings for the superuser of a fresh Postgres container."""
    password = secrets.token_urlsafe(24)
    with _postgres_container(_docker(), {"POSTGRES_PASSWORD": password}) as port:
        settings = Settings.model_validate(
            {
                "environment": "test",
                "database_host": "127.0.0.1",
                "database_port": port,
                "database_name": "postgres",
                "database_user": "postgres",
                "database_password": password,
            }
        )
        _wait_until_ready(settings)
        yield settings


@pytest.fixture(scope="session")
def collections_database(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Settings]:
    """The stand-in collections database, set up by the init scripts Compose runs.

    ``collections_db_*`` reach it as the assistant's read-only role, with the grants of the
    real init scripts; ``database_*`` reach it as its administrator, for checks only.
    """
    docker = _docker()
    reader_password = secrets.token_urlsafe(24)
    admin_password = secrets.token_urlsafe(24)
    secret = tmp_path_factory.mktemp("collections-secrets") / "existing_sql_reader_password"
    secret.write_text(reader_password)
    secret.chmod(0o644)  # read by the image's postgres user
    environment = {
        "POSTGRES_DB": "collections",
        "POSTGRES_USER": "collections_admin",
        "POSTGRES_PASSWORD": admin_password,
    }
    mounts = [
        "--volume",
        f"{COLLECTIONS_INIT}:/docker-entrypoint-initdb.d:ro",
        "--volume",
        f"{secret}:/run/secrets/existing_sql_reader_password:ro",
    ]
    with _postgres_container(docker, environment, mounts) as port:
        settings = Settings.model_validate(
            {
                "environment": "test",
                "database_host": "127.0.0.1",
                "database_port": port,
                "database_name": "collections",
                "database_user": "collections_admin",
                "database_password": admin_password,
                "collections_db_host": "127.0.0.1",
                "collections_db_port": port,
                "collections_db_password": reader_password,
            }
        )
        _wait_until_ready(settings)
        yield settings


@pytest.fixture
def fresh_database(postgres_server: Settings) -> Iterator[Settings]:
    """An empty database of its own, dropped afterwards."""
    name = f"test_{secrets.token_hex(6)}"
    _execute_autocommit(postgres_server, sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield postgres_server.model_copy(update={"database_name": name})
    finally:
        _execute_autocommit(
            postgres_server,
            sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)),
        )


def create_migrated_database(server: Settings, name: str) -> Settings:
    """A new database on ``server`` at the newest migration."""
    _execute_autocommit(server, sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    settings = server.model_copy(update={"database_name": name})
    migrate.upgrade(settings)
    return settings


@pytest.fixture(scope="session")
def migrated_database(postgres_server: Settings) -> Settings:
    """A database at the newest migration, shared by tests that clean up after themselves."""
    return create_migrated_database(postgres_server, "migrated")
