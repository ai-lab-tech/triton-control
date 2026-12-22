"""Reuse schema creation only. Each test still owns its engine, data and transactions."""

import sqlite3
from collections.abc import Callable

from sqlalchemy.engine import Engine
from sqlmodel import SQLModel

_schemas: dict[tuple[str, frozenset[str]], bytes] = {}


def initialize_sqlite(engine: Engine, fixture: str, initialize: Callable[[Engine], None]) -> None:
    if engine.url.drivername != "sqlite" or engine.url.database or not hasattr(sqlite3.Connection, "serialize"):
        initialize(engine)
        return
    key = fixture, frozenset(SQLModel.metadata.tables)
    if key not in _schemas:
        initialize(engine)
        with engine.connect() as connection:
            _schemas[key] = connection.connection.driver_connection.serialize()
    else:
        with engine.connect() as connection:
            connection.connection.driver_connection.deserialize(_schemas[key])
