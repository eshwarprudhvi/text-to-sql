import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

load_dotenv()


def _database_url() -> str:
    url = os.getenv("DATABASE_URL")
    if not url:
        raise RuntimeError("DATABASE_URL is not set. Add it to your .env file.")
    if not url.startswith("postgresql+psycopg://"):
        raise RuntimeError(
            "DATABASE_URL must use the psycopg driver: "
            "postgresql+psycopg://user:password@host:port/dbname"
        )
    return url


@lru_cache
def get_engine() -> Engine:
    """Return a shared PostgreSQL engine (created once per process)."""
    return create_engine(
        _database_url(),
        pool_size=5,
        max_overflow=10,
        pool_pre_ping=True,  # drop dead connections before use
        pool_recycle=1800,
    )


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


@contextmanager
def get_session() -> Iterator[Session]:
    """Yield a session that commits on success and rolls back on error."""
    session = _session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def test_connection() -> bool:
    """Return True if the database answers a simple query."""
    with get_engine().connect() as conn:
        return conn.execute(text("SELECT 1")).scalar() == 1
