from alembic import context
from sqlalchemy import create_engine

from sidis.config import DatabaseSettings
from sidis.db.models import Base


def run_migrations() -> None:
    engine = create_engine(DatabaseSettings().database_url)
    with engine.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=Base.metadata,
            include_schemas=True,
        )
        with context.begin_transaction():
            context.run_migrations()
    engine.dispose()


run_migrations()
