"""Database base, engine, and session management."""

from collections.abc import Generator

from sqlalchemy import MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


_engine = None
_SessionLocal = None


def get_engine(database_url: str):
    global _engine, _SessionLocal
    if _engine is None:
        _engine = create_engine(database_url)
        _SessionLocal = sessionmaker(bind=_engine, autocommit=False, autoflush=False)
    return _engine


def get_sessionmaker(database_url: str):
    get_engine(database_url)
    return _SessionLocal


def reset_db_state() -> None:
    global _engine, _SessionLocal
    if _engine is not None:
        _engine.dispose()
    _engine = None
    _SessionLocal = None


def get_db_session() -> Generator[Session, None, None]:
    from backend.core.config import get_settings

    settings = get_settings()
    session_local = get_sessionmaker(settings.database_url)
    db = session_local()
    try:
        yield db
    finally:
        db.close()
