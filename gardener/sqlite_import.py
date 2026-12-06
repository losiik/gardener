import argparse
from datetime import UTC
from pathlib import Path

from sqlalchemy import DateTime, MetaData, Table, create_engine, inspect, select, text
from sqlalchemy.engine import URL
from sqlalchemy.exc import SQLAlchemyError

from .db import Base, engine, initialize
from .migrations import DEFAULT_WORK_TYPES, DEFAULT_WORK_TYPES_VERSION, seed_work_types
from .models import WorkType


def check_destination(connection, tables):
    names = ", ".join(connection.dialect.identifier_preparer.quote(table.name) for table in tables)
    connection.exec_driver_sql(f"LOCK TABLE {names} IN SHARE ROW EXCLUSIVE MODE")
    for table in tables:
        if table is WorkType.__table__:
            rows = connection.execute(select(table.c.name, table.c.active, table.c.deleted_at))
            if all(name in DEFAULT_WORK_TYPES and active and deleted_at is None for name, active, deleted_at in rows):
                continue
        elif connection.scalar(select(1).select_from(table).limit(1)) is None:
            continue
        raise ValueError("В PostgreSQL уже есть данные приложения. Перенос выполняется в новую базу.")


def copy_rows(source, destination, original, target):
    columns = [column for column in target.c if column.name in original.c]
    timestamps = [column.name for column in columns if isinstance(column.type, DateTime) and column.type.timezone]
    if set(original.c.keys()) - {column.name for column in columns}:
        raise ValueError(f"В таблице {original.name} есть поля, которых нет в этой версии приложения.")

    total = 0
    for batch in source.execute(select(*(original.c[column.name] for column in columns))).mappings().partitions(500):
        rows = [dict(row) for row in batch]
        for row in rows:
            for name in timestamps:
                value = row[name]
                if value is not None and value.tzinfo is None:
                    row[name] = value.replace(tzinfo=UTC)
        destination.execute(target.insert(), rows)
        total += len(rows)
    return total


def restart_sequences(connection, tables):
    for table in tables:
        primary_key = list(table.primary_key)
        if len(primary_key) != 1:
            continue
        column = primary_key[0]
        sequence = connection.scalar(text("SELECT pg_get_serial_sequence(:table, :column)"),
                                     {"table": table.name, "column": column.name})
        if sequence:
            last_id = connection.scalar(select(column).order_by(column.desc()).limit(1))
            if last_id is not None:
                connection.exec_driver_sql(f"ALTER SEQUENCE {sequence} RESTART WITH {last_id + 1}")


def import_sqlite(path: Path):
    if engine.dialect.name != "postgresql":
        raise ValueError("Для переноса укажите PostgreSQL в качестве базы назначения.")
    if not path.is_file():
        raise ValueError(f"Файл SQLite не найден: {path}")
    source_url = URL.create("sqlite+pysqlite", database=path.resolve().as_uri(),
                            query={"mode": "ro", "uri": "true"})
    source_engine = create_engine(source_url)
    try:
        with source_engine.connect() as source:
            source.exec_driver_sql("BEGIN")
            names = set(inspect(source).get_table_names())
            if not {"houses", "residents", "performers", "work_types", "tickets"} <= names:
                raise ValueError("Указанный файл не является базой проекта Gardener.")
            tables = list(Base.metadata.sorted_tables)
            if names - {table.name for table in tables} - {"schema_migrations"}:
                raise ValueError("В SQLite есть таблицы, которых нет в этой версии приложения.")
            seeded = "schema_migrations" in names and source.scalar(
                text("SELECT 1 FROM schema_migrations WHERE version = :version"),
                {"version": DEFAULT_WORK_TYPES_VERSION},
            ) is not None
            initialize()
            with engine.begin() as destination:
                check_destination(destination, tables)
                destination.execute(WorkType.__table__.delete())
                source_metadata = MetaData()
                total = 0
                for table in tables:
                    if table.name in names:
                        original = Table(table.name, source_metadata, autoload_with=source)
                        total += copy_rows(source, destination, original, table)
                restart_sequences(destination, tables)
                if not seeded:
                    seed_work_types(destination)
                return total
    finally:
        source_engine.dispose()


def main():
    parser = argparse.ArgumentParser(description="Перенести SQLite проекта в новую базу PostgreSQL")
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    try:
        total = import_sqlite(args.source)
    except ValueError as exc:
        raise SystemExit(str(exc)) from None
    except SQLAlchemyError as exc:
        raise SystemExit(f"Перенос SQLite прерван ({type(exc).__name__}). Проверьте доступность и схему баз.") from None
    print(f"Перенесено записей: {total}.")


if __name__ == "__main__":
    main()
