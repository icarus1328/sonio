from alembic import context
from sqlalchemy import create_engine

from aep.config import get_settings
from aep.database.models import Base

url = context.config.get_main_option("sqlalchemy.url") or get_settings().database_url


def include_object(obj, name, type_, reflected, compare_to):
    # LangGraph creates and migrates its own checkpoint tables.
    return not (type_ == "table" and name.startswith("checkpoint"))


engine = create_engine(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata, include_object=include_object)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
