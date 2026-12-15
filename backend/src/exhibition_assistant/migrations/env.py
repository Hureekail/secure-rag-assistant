"""Alembic environment. Migrations run on a connection handed over by ``migrate.upgrade``."""

from alembic import context

connection = context.config.attributes.get("connection")
if connection is None:
    msg = "Run migrations with: python -m exhibition_assistant.migrate"
    raise RuntimeError(msg)

context.configure(connection=connection, target_metadata=None, transaction_per_migration=True)
with context.begin_transaction():
    context.run_migrations()
