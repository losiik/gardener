from contextlib import contextmanager
from datetime import UTC, datetime

from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from .config import settings

engine = create_engine(settings.database_url, pool_pre_ping=True)
IS_SQLITE = engine.dialect.name == "sqlite"

if IS_SQLITE:
    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=10000")
        connection.create_function("unicode_casefold", 1, lambda value: value.casefold() if value else "",
                                   deterministic=True)

Session = sessionmaker(engine, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def initialize():
    from .migrations import migrate

    with engine.begin() as connection:
        if connection.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(771086315)"))
        elif IS_SQLITE:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
        Base.metadata.create_all(connection)
        migrate(connection)


@contextmanager
def write_session():
    with Session.begin() as session:
        if IS_SQLITE:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
        yield session


def utcnow():
    return datetime.now(UTC)


def iso(value):
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.isoformat()
