"""Script de inicialización de la base de datos PostgreSQL para Geoportal INE.
Ejecuta en orden 001_init.sql, 002_governance_and_search.sql, 003_gin_trgm_indexes.sql y 004_external_services.sql.
Compatible con PostgreSQL local y Neon Serverless (vía DATABASE_URL).
"""

import os
import sys
from pathlib import Path
import psycopg
from psycopg import sql
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
env_path = BASE_DIR / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)
else:
    print(f"ADVERTENCIA: No se encontro .env en {env_path}, usando variables del sistema.")

import db


def run_init():
    admin_cfg = db.parse_db_settings(admin=True)
    conn_info = db.get_sync_conninfo(admin=True)
    print(
        f"==> Conectando a PostgreSQL como administrador "
        f"({admin_cfg['user']}@{admin_cfg['host']}:{admin_cfg['port']}/{admin_cfg['database']})..."
    )

    sql_files = [
        BASE_DIR / "sql" / "001_init.sql",
        BASE_DIR / "sql" / "002_governance_and_search.sql",
        BASE_DIR / "sql" / "003_gin_trgm_indexes.sql",
        BASE_DIR / "sql" / "004_external_services.sql",
    ]
    for sf in sql_files:
        if not sf.exists():
            print(f"ERROR: No se encontro el archivo SQL en {sf}")
            sys.exit(1)

    try:
        with psycopg.connect(conn_info, autocommit=True, prepare_threshold=None) as conn:
            with conn.cursor() as cur:
                for sf in sql_files:
                    sql_content = sf.read_text(encoding="utf-8")
                    print(f"==> Ejecutando {sf.name}...")
                    cur.execute(sql_content)
                    print(f"==> {sf.name} ejecutado exitosamente.")

                if not admin_cfg["from_url"]:
                    app_cfg = db.parse_db_settings(admin=False)
                    app_user = app_cfg["user"]
                    app_pwd = app_cfg["password"]
                    try:
                        cur.execute(
                            sql.SQL(
                                "DO $$ BEGIN IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = {u_lit}) "
                                "THEN CREATE ROLE {u_id} WITH LOGIN; END IF; END $$;"
                            ).format(
                                u_lit=sql.Literal(app_user),
                                u_id=sql.Identifier(app_user),
                            )
                        )
                        cur.execute(
                            sql.SQL("ALTER ROLE {u_id} WITH LOGIN PASSWORD {pwd}").format(
                                u_id=sql.Identifier(app_user),
                                pwd=sql.Literal(app_pwd),
                            )
                        )
                        if app_user != "geoportal_app":
                            cur.execute(
                                sql.SQL(
                                    "GRANT USAGE ON SCHEMA auth TO {u_id}; "
                                    "GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA auth TO {u_id}; "
                                    "GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA auth TO {u_id}; "
                                    "GRANT USAGE ON SCHEMA public TO {u_id}; "
                                    "GRANT SELECT ON ALL TABLES IN SCHEMA public TO {u_id};"
                                ).format(u_id=sql.Identifier(app_user))
                            )
                    except psycopg.errors.InsufficientPrivilege:
                        print("==> Sin privilegios CREATEROLE; se omite creación de rol secundario.")

        app_cfg = db.parse_db_settings(admin=False)
        app_conn_info = db.get_sync_conninfo(admin=False)
        print(f"==> Verificando conexion del rol de aplicacion ({app_cfg['user']})...")
        with psycopg.connect(app_conn_info, prepare_threshold=None) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT current_user, current_database(), current_schema(), PostGIS_Lib_Version();")
                res = cur.fetchone()
                print(f"==> Conexion exitosa (user, db, schema, postgis): {res}")
                cur.execute("SELECT count(*) FROM auth.portal_users;")
                users_count = cur.fetchone()[0]
                print(f"==> Tabla auth.portal_users accesible. Total usuarios: {users_count}")
                cur.execute("SELECT public.immutable_unaccent('Petén - Quiché');")
                print(f"==> Prueba unaccent: {cur.fetchone()[0]}")

        print("\n[OK] Base de datos inicializada correctamente.")
    except Exception as e:
        print(f"\n[ERROR] Fallo al inicializar la base de datos: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    run_init()
