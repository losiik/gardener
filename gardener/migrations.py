from sqlalchemy import Column, DateTime, Integer, MetaData, Table, inspect, select

from .models import House, Performer, Resident, WorkType

metadata = MetaData()
migrations = Table("schema_migrations", metadata, Column("version", Integer, primary_key=True))
DEFAULT_WORK_TYPES = ("Сантехника", "Электрика", "Уборка", "Благоустройство", "Ремонт", "Отопление")
DEFAULT_WORK_TYPES_VERSION = 1


def seed_work_types(connection):
    table = WorkType.__table__
    names = {name.strip().casefold() for name in connection.scalars(select(table.c.name))}
    for name in DEFAULT_WORK_TYPES:
        if name.casefold() not in names:
            connection.execute(table.insert().values(name=name, active=True))


def add_directory_deletion(connection):
    inspector = inspect(connection)
    column_type = DateTime(timezone=True).compile(dialect=connection.dialect)
    for model in (House, WorkType, Resident, Performer):
        table = model.__tablename__
        if not any(column["name"] == "deleted_at" for column in inspector.get_columns(table)):
            connection.exec_driver_sql(f"ALTER TABLE {table} ADD COLUMN deleted_at {column_type}")


def migrate(connection):
    metadata.create_all(connection)
    applied = set(connection.scalars(select(migrations.c.version)))
    for version, apply in ((DEFAULT_WORK_TYPES_VERSION, seed_work_types), (2, add_directory_deletion)):
        if version not in applied:
            apply(connection)
            connection.execute(migrations.insert().values(version=version))
