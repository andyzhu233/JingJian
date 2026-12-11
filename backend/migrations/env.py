from alembic import context
from app.config import Settings
from app.db import open_engine
from app.models import metadata


def migrate(conn):
    context.configure(connection=conn, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is None:
    engine = open_engine(Settings.load().data)
    with engine.begin() as conn:
        migrate(conn)
    engine.dispose()
else:
    migrate(connection)
