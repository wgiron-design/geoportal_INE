"""Script CLI para gestionar usuarios supervisores y administradores en Geoportal INE.
Permite crear cuentas, restablecer contraseñas y desbloquear usuarios.
"""

import sys
import os
import argparse
import getpass
from pathlib import Path
import psycopg
from argon2 import PasswordHasher
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

import db

ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)


def main():
    parser = argparse.ArgumentParser(description="Gestion de usuarios supervisores del Geoportal INE")
    parser.add_argument("--username", "-u", required=True, help="Nombre de usuario")
    parser.add_argument("--password", "-p", help="Contraseña (si se omite, se pedira interactivamente)")
    parser.add_argument("--role", "-r", choices=["supervisor", "admin"], default="supervisor", help="Rol asignado")
    parser.add_argument("--fullname", help="Nombre completo del usuario")
    parser.add_argument("--email", help="Correo electronico")
    parser.add_argument("--reset-password", action="store_true", help="Restablecer contraseña si ya existe")
    parser.add_argument("--unlock", action="store_true", help="Desbloquear usuario si estaba bloqueado")

    args = parser.parse_args()
    username = args.username.strip()

    conn_info = db.get_sync_conninfo(admin=False)

    try:
        with psycopg.connect(conn_info, autocommit=True, prepare_threshold=None) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, username, role, failed_login_attempts, locked_until, token_version FROM auth.portal_users WHERE username = %s",
                    (username,)
                )
                user = cur.fetchone()

                if args.unlock:
                    if not user:
                        print(f"[ERROR] Usuario '{username}' no existe.")
                        sys.exit(1)
                    cur.execute(
                        "UPDATE auth.portal_users SET failed_login_attempts = 0, locked_until = NULL, updated_at = NOW() WHERE id = %s",
                        (user[0],)
                    )
                    print(f"[OK] Usuario '{username}' desbloqueado exitosamente.")
                    if not args.reset_password and not args.password:
                        return

                if user and not args.reset_password:
                    print(f"[AVISO] El usuario '{username}' ya existe. Usa --reset-password para cambiar su clave.")
                    sys.exit(0)

                # Obtener password si no se paso en argumentos
                pwd = args.password
                if not pwd:
                    pwd = getpass.getpass(f"Ingrese contraseña para '{username}': ")
                    pwd_confirm = getpass.getpass("Confirme la contraseña: ")
                    if pwd != pwd_confirm:
                        print("[ERROR] Las contraseñas no coinciden.")
                        sys.exit(1)

                if len(pwd) < 8:
                    print("[ERROR] La contraseña debe tener al menos 8 caracteres.")
                    sys.exit(1)

                print("==> Generando hash Argon2id...")
                pwd_hash = ph.hash(pwd)

                if user and args.reset_password:
                    new_token_version = user[5] + 1
                    cur.execute(
                        """
                        UPDATE auth.portal_users
                        SET password_hash = %s, token_version = %s, failed_login_attempts = 0,
                            locked_until = NULL, updated_at = NOW()
                        WHERE id = %s
                        """,
                        (pwd_hash, new_token_version, user[0])
                    )
                    # Revocar todas las sesiones anteriores
                    cur.execute(
                        "UPDATE auth.portal_sessions SET is_revoked = TRUE WHERE user_id = %s",
                        (user[0],)
                    )
                    cur.execute(
                        "INSERT INTO auth.portal_audit_log (user_id, username, action, details, created_at) VALUES (%s, %s, 'CLI_PASSWORD_RESET', '{\"source\":\"create_supervisor.py\"}'::jsonb, NOW())",
                        (user[0], username)
                    )
                    print(f"[OK] Contraseña actualizada para '{username}'. Todas las sesiones previas fueron invalidadas.")
                else:
                    cur.execute(
                        """
                        INSERT INTO auth.portal_users (username, password_hash, role, full_name, email, created_at, updated_at)
                        VALUES (%s, %s, %s, %s, %s, NOW(), NOW())
                        RETURNING id
                        """,
                        (username, pwd_hash, args.role, args.fullname or username, args.email)
                    )
                    new_uid = cur.fetchone()[0]
                    cur.execute(
                        "INSERT INTO auth.portal_audit_log (user_id, username, action, details, created_at) VALUES (%s, %s, 'CLI_USER_CREATE', '{\"source\":\"create_supervisor.py\"}'::jsonb, NOW())",
                        (new_uid, username)
                    )
                    print(f"[OK] Usuario '{username}' con rol '{args.role}' creado exitosamente.")

    except Exception as e:
        print(f"[ERROR] Error al procesar operacion: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
