"""Módulo de conexión asíncrona a la base de datos PostgreSQL usando asyncpg.
Provee gestión del pool de conexiones, health checks, soporte para DATABASE_URL (Neon/SSL/Pooler)
y locks transaccionales.
"""

import os
import logging
import urllib.parse
from typing import Any, Dict, Optional, AsyncGenerator
from contextlib import asynccontextmanager
import asyncpg
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("geoportal.db")


def _is_truthy(val: Optional[str]) -> bool:
    return (val or "").strip().lower() in ("1", "true", "yes", "on")


def parse_db_settings(url_env: str = "DATABASE_URL", admin: bool = False) -> Dict[str, Any]:
    """Resuelve los parámetros de conexión desde DATABASE_URL/DATABASE_ADMIN_URL o variables DB_*."""
    raw_url = ""
    if admin:
        raw_url = (os.getenv("DATABASE_ADMIN_URL") or os.getenv(url_env) or "").strip()
    else:
        raw_url = (os.getenv(url_env) or "").strip()

    if raw_url:
        parsed = urllib.parse.urlsplit(raw_url)
        qparams = urllib.parse.parse_qs(parsed.query)
        host = parsed.hostname or "localhost"
        port = int(parsed.port or 5432)
        database = (parsed.path or "/geoportal").lstrip("/") or "geoportal"
        user = urllib.parse.unquote(parsed.username or "postgres")
        password = urllib.parse.unquote(parsed.password or "")
        sslmode = (qparams.get("sslmode", [os.getenv("DB_SSLMODE", "")])[0] or "").strip().lower()
        if not sslmode and "neon.tech" in host.lower():
            sslmode = "require"
        use_pooler = (
            "-pooler." in host.lower()
            or _is_truthy(os.getenv("DB_USE_POOLER"))
            or _is_truthy(qparams.get("pgbouncer", [""])[0])
        )
        return {
            "url": raw_url,
            "host": host,
            "port": port,
            "database": database,
            "user": user,
            "password": password,
            "sslmode": sslmode,
            "use_pooler": use_pooler,
            "from_url": True,
        }

    host = os.getenv("DB_HOST", "localhost").strip()
    port = int(os.getenv("DB_PORT", "5433"))
    database = os.getenv("DB_NAME", "geoportal").strip()
    if admin:
        user = os.getenv("DB_ADMIN_USER", "postgres").strip()
        password = os.getenv("DB_ADMIN_PASSWORD") or os.getenv("DB_PASSWORD") or ""
    else:
        user = os.getenv("DB_USER", "geoportal_app").strip()
        password = os.getenv("DB_PASSWORD") or ""

    sslmode = os.getenv("DB_SSLMODE", "").strip().lower()
    if not sslmode and "neon.tech" in host.lower():
        sslmode = "require"
    use_pooler = "-pooler." in host.lower() or _is_truthy(os.getenv("DB_USE_POOLER"))

    return {
        "url": "",
        "host": host,
        "port": port,
        "database": database,
        "user": user,
        "password": password,
        "sslmode": sslmode,
        "use_pooler": use_pooler,
        "from_url": False,
    }


def get_sync_conninfo(admin: bool = False) -> str:
    """Construye una cadena de conexión segura para psycopg (síncrono)."""
    cfg = parse_db_settings(admin=admin)
    if not cfg["password"] and not cfg["from_url"]:
        var_name = "DB_ADMIN_PASSWORD" if admin else "DB_PASSWORD"
        raise RuntimeError(f"Variable de entorno {var_name} o DATABASE_URL requerida.")

    parts = [
        f"host={cfg['host']}",
        f"port={cfg['port']}",
        f"dbname={cfg['database']}",
        f"user={cfg['user']}",
        f"password={cfg['password']}",
    ]
    if cfg["sslmode"]:
        parts.append(f"sslmode={cfg['sslmode']}")
    return " ".join(parts)


_APP_DB = parse_db_settings(admin=False)
DB_HOST = _APP_DB["host"]
DB_PORT = _APP_DB["port"]
DB_NAME = _APP_DB["database"]
DB_USER = _APP_DB["user"]
DB_PASSWORD = _APP_DB["password"]
DB_SSLMODE = _APP_DB["sslmode"]
DB_USE_POOLER = _APP_DB["use_pooler"]
DB_FROM_URL = _APP_DB["from_url"]

if not DB_PASSWORD and not DB_FROM_URL:
    raise RuntimeError("Variable de entorno DB_PASSWORD o DATABASE_URL requerida.")

_pool: Optional[asyncpg.Pool] = None

# ID único de advisory lock para operaciones críticas de configuración
CONFIG_ADVISORY_LOCK_ID = 894729104


class DatabaseUnavailableError(Exception):
    """Lanzada cuando PostgreSQL no está accesible o el pool no está inicializado."""
    pass


async def init_db_pool(min_size: Optional[int] = None, max_size: Optional[int] = None) -> asyncpg.Pool:
    """Inicializa el pool de conexiones asyncpg (compatible con Neon SSL y PgBouncer)."""
    global _pool
    if _pool is not None and not _pool.is_closing():
        return _pool

    env_name = os.getenv("ENVIRONMENT", "development").strip().lower()
    if min_size is None:
        default_min = 0 if (DB_FROM_URL or env_name == "production") else 2
        min_size = int(os.getenv("DB_POOL_MIN_SIZE", str(default_min)))
    if max_size is None:
        max_size = int(os.getenv("DB_POOL_MAX_SIZE", "10"))

    pool_kwargs: Dict[str, Any] = {
        "host": DB_HOST,
        "port": DB_PORT,
        "database": DB_NAME,
        "user": DB_USER,
        "password": DB_PASSWORD,
        "min_size": min_size,
        "max_size": max_size,
        "command_timeout": 15.0,
        "max_inactive_connection_lifetime": 60.0 if min_size == 0 else 300.0,
    }
    if DB_SSLMODE in ("require", "verify-ca", "verify-full"):
        pool_kwargs["ssl"] = "require"
    if DB_USE_POOLER:
        pool_kwargs["statement_cache_size"] = 0

    try:
        logger.info(
            "Conectando pool asyncpg a %s@%s:%s/%s (ssl=%s, pooler=%s, min=%s, max=%s)...",
            DB_USER, DB_HOST, DB_PORT, DB_NAME, DB_SSLMODE or "off", DB_USE_POOLER, min_size, max_size,
        )
        _pool = await asyncpg.create_pool(**pool_kwargs)
        # Test rapido de conexion
        async with _pool.acquire() as conn:
            val = await conn.fetchval("SELECT 1;")
            if val != 1:
                raise RuntimeError("Prueba SELECT 1 no devolvio 1")
        logger.info("Pool asyncpg inicializado con exito.")
        return _pool
    except Exception as e:
        logger.error(f"Fallo al inicializar pool de base de datos: {e}")
        raise DatabaseUnavailableError(f"Base de datos no disponible: {e}") from e


async def close_db_pool():
    """Cierra el pool de conexiones."""
    global _pool
    if _pool is not None:
        logger.info("Cerrando pool asyncpg...")
        await _pool.close()
        _pool = None
        logger.info("Pool asyncpg cerrado.")


def get_pool() -> asyncpg.Pool:
    """Retorna el pool activo o lanza DatabaseUnavailableError si no está listo."""
    if _pool is None or _pool.is_closing():
        raise DatabaseUnavailableError("El pool de base de datos no está inicializado.")
    return _pool


@asynccontextmanager
async def get_connection() -> AsyncGenerator[asyncpg.Connection, None]:
    """Context manager para adquirir y liberar una conexión del pool de manera segura."""
    pool = get_pool()
    async with pool.acquire() as conn:
        yield conn


async def get_db_dep() -> AsyncGenerator[asyncpg.Connection, None]:
    """Dependencia para FastAPI endpoints."""
    pool = get_pool()
    async with pool.acquire() as conn:
        yield conn
