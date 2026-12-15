"""Módulo de Autenticación, Sesiones, Seguridad y Gobernanza de Usuarios para Geoportal INE.
Implementa Argon2id en threadpool, tokens opacos con SHA-256, protección anti-timing,
lockout de cuentas tras 5 intentos fallidos, rate-limiting por IP y gestión de usuarios.
"""

import asyncio
import hashlib
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Any, Deque, Dict, List, Optional, Tuple

import asyncpg
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger("geoportal.auth")

ph = PasswordHasher(
    time_cost=2,
    memory_cost=65536,  # 64 MB
    parallelism=2,
    hash_len=32,
    salt_len=16,
)

DUMMY_HASH = ph.hash("timing_attack_protection_dummy_password_2026")

SESSION_COOKIE_NAME = "portal_session"
SESSION_DURATION_HOURS = 8
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_DURATION_MINUTES = 15

# Rate-limiting por IP para intentos fallidos de login
IP_RATE_LIMIT_MAX_FAILURES = 12
IP_RATE_LIMIT_WINDOW_SECONDS = 300
_ip_failures: Dict[str, Deque[float]] = defaultdict(deque)


def _prune_ip_window(ip_key: str, now_ts: float) -> Deque[float]:
    dq = _ip_failures.get(ip_key)
    if dq is None:
        return deque()
    cutoff = now_ts - IP_RATE_LIMIT_WINDOW_SECONDS
    while dq and dq[0] < cutoff:
        dq.popleft()
    if not dq:
        _ip_failures.pop(ip_key, None)
        return deque()
    return dq


def _cleanup_stale_ip_windows(now_ts: float) -> None:
    cutoff = now_ts - IP_RATE_LIMIT_WINDOW_SECONDS
    for k in list(_ip_failures.keys()):
        dq = _ip_failures.get(k)
        if not dq:
            _ip_failures.pop(k, None)
            continue
        while dq and dq[0] < cutoff:
            dq.popleft()
        if not dq:
            _ip_failures.pop(k, None)


def check_login_rate_limit(ip: Optional[str]) -> Tuple[bool, int]:
    """Retorna (allowed, retry_after_seconds) según intentos fallidos recientes por IP."""
    ip_key = (ip or "unknown").strip() or "unknown"
    now_ts = time.monotonic()
    dq = _prune_ip_window(ip_key, now_ts)
    if len(dq) >= IP_RATE_LIMIT_MAX_FAILURES:
        retry_after = max(1, int(IP_RATE_LIMIT_WINDOW_SECONDS - (now_ts - dq[0])))
        return False, retry_after
    return True, 0


def record_ip_failure(ip: Optional[str]) -> None:
    """Registra un intento fallido de login para la IP dada."""
    ip_key = (ip or "unknown").strip() or "unknown"
    now_ts = time.monotonic()
    if len(_ip_failures) > 1000:
        _cleanup_stale_ip_windows(now_ts)
    dq = _ip_failures[ip_key]
    cutoff = now_ts - IP_RATE_LIMIT_WINDOW_SECONDS
    while dq and dq[0] < cutoff:
        dq.popleft()
    dq.append(now_ts)


def reset_rate_limits() -> None:
    """Limpia el estado en memoria de rate-limiting por IP (útil en pruebas)."""
    _ip_failures.clear()


def hash_session_token(token: str) -> str:
    """Calcula SHA-256 de un token opaco para guardarlo de forma segura en BD."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def hash_password_async(password: str) -> str:
    """Genera hash Argon2id en un thread separado para no bloquear el event loop."""
    return await asyncio.to_thread(ph.hash, password)


async def verify_password_async(password_hash: str, password: str) -> bool:
    """Verifica hash Argon2id en un thread separado."""
    try:
        return await asyncio.to_thread(ph.verify, password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


async def record_audit_log(
    conn: asyncpg.Connection,
    action: str,
    user_id: Optional[int] = None,
    username: Optional[str] = None,
    details: Optional[Dict[str, Any]] = None,
    ip_address: Optional[str] = None,
):
    """Registra una acción en auth.portal_audit_log."""
    try:
        await conn.execute(
            """
            INSERT INTO auth.portal_audit_log (user_id, username, action, details, ip_address, created_at)
            VALUES ($1, $2, $3, $4::jsonb, $5, NOW())
            """,
            user_id,
            username,
            action,
            None if details is None else json.dumps(details, default=str),
            ip_address,
        )
    except Exception as e:
        logger.error("Error escribiendo audit_log: %s", e)


async def authenticate_user(
    conn: asyncpg.Connection,
    username: str,
    password: str,
    ip_address: Optional[str] = None,
) -> Tuple[bool, Optional[Dict[str, Any]], str]:
    """Autentica un usuario verificando credenciales, bloqueo y mitigando timing attacks."""
    now = datetime.now(timezone.utc)
    username_clean = username.strip()

    row = await conn.fetchrow(
        """
        SELECT id, username, password_hash, role, full_name, email,
               failed_login_attempts, locked_until, token_version, is_active
        FROM auth.portal_users
        WHERE username = $1
        """,
        username_clean,
    )

    if not row:
        await verify_password_async(DUMMY_HASH, password)
        await record_audit_log(
            conn, "LOGIN_FAILED_UNKNOWN_USER", username=username_clean, ip_address=ip_address
        )
        return False, None, "Credenciales inválidas."

    locked_until = row["locked_until"]
    if locked_until is not None:
        if locked_until > now:
            await verify_password_async(DUMMY_HASH, password)
            await record_audit_log(
                conn,
                "LOGIN_REJECTED_LOCKED",
                user_id=row["id"],
                username=row["username"],
                details={"locked_until": locked_until.isoformat()},
                ip_address=ip_address,
            )
            return False, None, "Credenciales inválidas."
        await conn.execute(
            "UPDATE auth.portal_users SET failed_login_attempts = 0, locked_until = NULL WHERE id = $1",
            row["id"],
        )

    if not row["is_active"]:
        await verify_password_async(DUMMY_HASH, password)
        await record_audit_log(
            conn, "LOGIN_FAILED_INACTIVE", user_id=row["id"], username=row["username"], ip_address=ip_address
        )
        return False, None, "Credenciales inválidas."

    is_valid = await verify_password_async(row["password_hash"], password)

    if not is_valid:
        lock_target = now + timedelta(minutes=LOCKOUT_DURATION_MINUTES)
        new_attempts = await conn.fetchval(
            """
            UPDATE auth.portal_users
            SET failed_login_attempts = failed_login_attempts + 1,
                locked_until = CASE
                    WHEN failed_login_attempts + 1 >= $1 THEN $2
                    ELSE locked_until
                END,
                updated_at = NOW()
            WHERE id = $3
            RETURNING failed_login_attempts
            """,
            MAX_FAILED_ATTEMPTS,
            lock_target,
            row["id"],
        )
        action = "LOGIN_LOCKED" if (new_attempts or 0) >= MAX_FAILED_ATTEMPTS else "LOGIN_FAILED_PASSWORD"
        await record_audit_log(
            conn,
            action,
            user_id=row["id"],
            username=row["username"],
            details={"attempts": int(new_attempts or 0)},
            ip_address=ip_address,
        )
        return False, None, "Credenciales inválidas."

    await conn.execute(
        """
        UPDATE auth.portal_users
        SET failed_login_attempts = 0, locked_until = NULL, updated_at = NOW()
        WHERE id = $1
        """,
        row["id"],
    )

    user_data = {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "full_name": row["full_name"],
        "email": row["email"],
        "token_version": row["token_version"],
    }

    await record_audit_log(
        conn, "LOGIN_SUCCESS", user_id=row["id"], username=row["username"], ip_address=ip_address
    )
    return True, user_data, "Autenticación exitosa."


async def create_session(
    conn: asyncpg.Connection,
    user: Dict[str, Any],
    ip_address: Optional[str] = None,
    user_agent: Optional[str] = None,
) -> Tuple[str, str, datetime]:
    """Crea una sesión opaca en BD."""
    raw_token = secrets.token_urlsafe(32)
    session_id = hash_session_token(raw_token)
    csrf_token = secrets.token_hex(32)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=SESSION_DURATION_HOURS)

    await conn.execute(
        """
        INSERT INTO auth.portal_sessions (
            session_id, user_id, token_version, csrf_token, ip_address, user_agent,
            created_at, expires_at, last_activity, is_revoked
        ) VALUES ($1, $2, $3, $4, $5, $6, NOW(), $7, NOW(), FALSE)
        """,
        session_id,
        user["id"],
        user["token_version"],
        csrf_token,
        ip_address,
        user_agent,
        expires_at,
    )

    return raw_token, csrf_token, expires_at


async def get_active_session(
    conn: asyncpg.Connection,
    raw_session_token: Optional[str],
) -> Optional[Dict[str, Any]]:
    """Valida un token opaco contra auth.portal_sessions y auth.portal_users."""
    if not raw_session_token:
        return None

    session_id = hash_session_token(raw_session_token)
    now = datetime.now(timezone.utc)

    row = await conn.fetchrow(
        """
        SELECT s.session_id, s.user_id, s.token_version, s.csrf_token, s.expires_at, s.is_revoked,
               u.username, u.role, u.full_name, u.email, u.token_version AS user_token_version,
               u.is_active
        FROM auth.portal_sessions s
        JOIN auth.portal_users u ON s.user_id = u.id
        WHERE s.session_id = $1
        """,
        session_id,
    )

    if not row:
        return None

    if row["is_revoked"] or not row["is_active"] or row["expires_at"] < now:
        return None

    if row["token_version"] != row["user_token_version"]:
        return None

    try:
        await conn.execute(
            "UPDATE auth.portal_sessions SET last_activity = NOW() WHERE session_id = $1",
            session_id,
        )
    except Exception:
        pass

    return {
        "session_id": row["session_id"],
        "user_id": row["user_id"],
        "username": row["username"],
        "role": row["role"],
        "full_name": row["full_name"],
        "email": row["email"],
        "csrf_token": row["csrf_token"],
        "expires_at": row["expires_at"],
    }


async def revoke_session(conn: asyncpg.Connection, raw_session_token: str):
    """Revoca una sesión activa por logout."""
    if not raw_session_token:
        return
    session_id = hash_session_token(raw_session_token)
    await conn.execute(
        "UPDATE auth.portal_sessions SET is_revoked = TRUE WHERE session_id = $1",
        session_id,
    )


async def purge_expired_sessions(conn: asyncpg.Connection) -> int:
    """Elimina sesiones expiradas o revocadas con más de 24 horas de antigüedad."""
    try:
        res = await conn.execute(
            "DELETE FROM auth.portal_sessions WHERE expires_at < NOW() OR (is_revoked = TRUE AND last_activity < NOW() - INTERVAL '24 hours')"
        )
        parts = str(res).split()
        return int(parts[-1]) if parts and parts[-1].isdigit() else 0
    except Exception as exc:
        logger.warning("No se pudo purgar auth.portal_sessions: %s", exc)
        return 0


# ==============================================================================
# GOBERNANZA: GESTION DE USUARIOS Y BITACORA DE AUDITORIA
# ==============================================================================

async def list_users(conn: asyncpg.Connection) -> List[Dict[str, Any]]:
    """Lista los usuarios administrativos del geoportal."""
    now = datetime.now(timezone.utc)
    rows = await conn.fetch(
        """
        SELECT id, username, role, full_name, email, failed_login_attempts,
               locked_until, is_active, created_at, updated_at
        FROM auth.portal_users
        ORDER BY id ASC
        """
    )
    return [
        {
            "id": r["id"],
            "username": r["username"],
            "role": r["role"],
            "full_name": r["full_name"] or "",
            "email": r["email"] or "",
            "failed_login_attempts": r["failed_login_attempts"],
            "is_locked": bool(r["locked_until"] and r["locked_until"] > now),
            "locked_until": r["locked_until"].isoformat() if r["locked_until"] else None,
            "is_active": r["is_active"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]


async def create_user(
    conn: asyncpg.Connection,
    username: str,
    password: str,
    role: str = "supervisor",
    full_name: Optional[str] = None,
    email: Optional[str] = None,
) -> Dict[str, Any]:
    """Crea un nuevo usuario supervisor o administrador."""
    uname = (username or "").strip()
    if len(uname) < 3 or len(uname) > 64:
        raise ValueError("El nombre de usuario debe tener entre 3 y 64 caracteres.")
    if not password or len(password) < 8:
        raise ValueError("La contraseña debe tener al menos 8 caracteres.")
    if role not in ("supervisor", "admin"):
        raise ValueError("Rol inválido. Debe ser 'supervisor' o 'admin'.")

    clean_full_name = (full_name or uname).strip()
    clean_email = (email or "").strip() or None
    if len(clean_full_name) > 128:
        raise ValueError("El nombre completo no puede superar los 128 caracteres.")
    if clean_email and len(clean_email) > 128:
        raise ValueError("El correo electrónico no puede superar los 128 caracteres.")

    exists = await conn.fetchval("SELECT id FROM auth.portal_users WHERE username = $1", uname)
    if exists:
        raise ValueError(f"El usuario '{uname}' ya existe.")

    pwd_hash = await hash_password_async(password)
    row = await conn.fetchrow(
        """
        INSERT INTO auth.portal_users (username, password_hash, role, full_name, email, created_at, updated_at)
        VALUES ($1, $2, $3, $4, $5, NOW(), NOW())
        RETURNING id, username, role, full_name, email, is_active, created_at
        """,
        uname,
        pwd_hash,
        role,
        clean_full_name,
        clean_email,
    )
    return {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "full_name": row["full_name"] or "",
        "email": row["email"] or "",
        "is_active": row["is_active"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


async def update_user(
    conn: asyncpg.Connection,
    target_user_id: int,
    actor_user_id: int,
    is_active: Optional[bool] = None,
    role: Optional[str] = None,
    full_name: Optional[str] = None,
    email: Optional[str] = None,
    unlock: bool = False,
    new_password: Optional[str] = None,
) -> Dict[str, Any]:
    """Actualiza estado, rol, desbloqueo o contraseña de un usuario."""
    row = await conn.fetchrow(
        "SELECT id, username, role, full_name, email, is_active, token_version FROM auth.portal_users WHERE id = $1",
        target_user_id,
    )
    if not row:
        raise LookupError("Usuario no encontrado.")

    if target_user_id == actor_user_id:
        if is_active is False:
            raise ValueError("No puedes desactivar tu propia cuenta.")
        if role is not None and role != "admin":
            raise ValueError("No puedes quitarte el rol de administrador a ti mismo.")

    next_role = row["role"]
    if role is not None:
        if role not in ("supervisor", "admin"):
            raise ValueError("Rol inválido.")
        next_role = role

    next_active = row["is_active"] if is_active is None else bool(is_active)
    next_full_name = row["full_name"] if full_name is None else full_name.strip()
    next_email = row["email"] if email is None else (email.strip() or None)
    if next_full_name is not None and len(next_full_name) > 128:
        raise ValueError("El nombre completo no puede superar los 128 caracteres.")
    if next_email and len(next_email) > 128:
        raise ValueError("El correo electrónico no puede superar los 128 caracteres.")
    next_token_ver = row["token_version"]
    next_hash = None

    if new_password is not None and new_password != "":
        if len(new_password) < 8:
            raise ValueError("La nueva contraseña debe tener al menos 8 caracteres.")
        next_hash = await hash_password_async(new_password)
        next_token_ver += 1

    if next_hash:
        await conn.execute(
            """
            UPDATE auth.portal_users
            SET role = $1, full_name = $2, email = $3, is_active = $4,
                password_hash = $5, token_version = $6,
                failed_login_attempts = CASE WHEN $7 THEN 0 ELSE failed_login_attempts END,
                locked_until = CASE WHEN $7 THEN NULL ELSE locked_until END,
                updated_at = NOW()
            WHERE id = $8
            """,
            next_role,
            next_full_name,
            next_email,
            next_active,
            next_hash,
            next_token_ver,
            unlock,
            target_user_id,
        )
        await conn.execute(
            "UPDATE auth.portal_sessions SET is_revoked = TRUE WHERE user_id = $1",
            target_user_id,
        )
    else:
        await conn.execute(
            """
            UPDATE auth.portal_users
            SET role = $1, full_name = $2, email = $3, is_active = $4,
                failed_login_attempts = CASE WHEN $5 THEN 0 ELSE failed_login_attempts END,
                locked_until = CASE WHEN $5 THEN NULL ELSE locked_until END,
                updated_at = NOW()
            WHERE id = $6
            """,
            next_role,
            next_full_name,
            next_email,
            next_active,
            unlock,
            target_user_id,
        )
        if not next_active:
            await conn.execute(
                "UPDATE auth.portal_sessions SET is_revoked = TRUE WHERE user_id = $1",
                target_user_id,
            )

    updated = await conn.fetchrow(
        """
        SELECT id, username, role, full_name, email, failed_login_attempts,
               locked_until, is_active, created_at
        FROM auth.portal_users WHERE id = $1
        """,
        target_user_id,
    )
    now = datetime.now(timezone.utc)
    return {
        "id": updated["id"],
        "username": updated["username"],
        "role": updated["role"],
        "full_name": updated["full_name"] or "",
        "email": updated["email"] or "",
        "failed_login_attempts": updated["failed_login_attempts"],
        "is_locked": bool(updated["locked_until"] and updated["locked_until"] > now),
        "is_active": updated["is_active"],
    }


async def list_audit_logs(
    conn: asyncpg.Connection,
    limit: int = 100,
    action_filter: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Lista los eventos recientes de auth.portal_audit_log."""
    safe_limit = max(1, min(300, int(limit)))
    if action_filter and action_filter.strip():
        rows = await conn.fetch(
            """
            SELECT id, user_id, username, action, details, ip_address, created_at
            FROM auth.portal_audit_log
            WHERE action ILIKE $1
            ORDER BY id DESC
            LIMIT $2
            """,
            f"%{action_filter.strip()}%",
            safe_limit,
        )
    else:
        rows = await conn.fetch(
            """
            SELECT id, user_id, username, action, details, ip_address, created_at
            FROM auth.portal_audit_log
            ORDER BY id DESC
            LIMIT $1
            """,
            safe_limit,
        )
    results = []
    for r in rows:
        det = r["details"]
        if isinstance(det, str):
            try:
                det = json.loads(det)
            except Exception:
                pass
        results.append({
            "id": r["id"],
            "username": r["username"] or "—",
            "action": r["action"],
            "details": det,
            "ip_address": r["ip_address"] or "—",
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        })
    return results
