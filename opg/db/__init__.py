"""Достъп до Postgres — модели и сесии."""

from opg.db.base import Base, SessionLocal, get_engine, init_db, session_scope

__all__ = ['Base', 'SessionLocal', 'get_engine', 'init_db', 'session_scope']
