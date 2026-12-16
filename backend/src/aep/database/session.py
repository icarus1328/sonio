"""Database access: one engine, short transactions."""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker


class Database:
    def __init__(self, url: str, pool_size: int = 10) -> None:
        self.url = url
        self.engine = create_engine(url, pool_size=pool_size, max_overflow=10, pool_pre_ping=True)
        self._factory = sessionmaker(self.engine, expire_on_commit=False)

    @property
    def psycopg_url(self) -> str:
        """The same URL in libpq form, for libraries that use psycopg directly."""
        return self.url.replace("postgresql+psycopg://", "postgresql://", 1)

    @contextmanager
    def session(self) -> Iterator[Session]:
        """A transaction: commits on success, rolls back on any exception."""
        with self._factory() as session, session.begin():
            yield session

    def ping(self) -> str:
        with self.engine.connect() as conn:
            return str(conn.execute(text("SHOW server_version")).scalar_one())

    def dispose(self) -> None:
        self.engine.dispose()
