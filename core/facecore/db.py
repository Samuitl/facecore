"""Datenbankzugriff (psycopg 3 + pgvector)."""
from contextlib import contextmanager

from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from .config import settings

_pool: ConnectionPool | None = None


def _configure(conn):
    register_vector(conn)
    conn.row_factory = dict_row


def pool() -> ConnectionPool:
    global _pool
    if _pool is None:
        _pool = ConnectionPool(settings.database_url, min_size=1, max_size=10,
                               configure=_configure, open=True)
    return _pool


@contextmanager
def tx():
    """Verbindung mit Transaktion: commit bei Erfolg, rollback bei Fehler."""
    with pool().connection() as conn:
        with conn.transaction():
            yield conn


def audit(conn, actor: str, action: str, entity: str, entity_id: int | None, **details):
    conn.execute(
        "INSERT INTO audit_log (actor, action, entity, entity_id, details) VALUES (%s, %s, %s, %s, %s)",
        (actor, action, entity, entity_id, Jsonb(details)))


__all__ = ["pool", "tx", "audit", "Jsonb"]
