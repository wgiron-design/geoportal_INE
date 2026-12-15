-- =============================================================================
-- 001_init.sql: Inicialización de PostGIS, Esquema Auth y Control de Configuración
-- Geoportal INE (Compatible con PostgreSQL local y Neon Serverless)
-- =============================================================================

-- 0. Extensión espacial PostGIS
CREATE EXTENSION IF NOT EXISTS postgis;

-- 1. Creación del rol de mínimo privilegio si no existe y el usuario actual tiene permiso
DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'geoportal_app') THEN
        IF EXISTS (
            SELECT 1 FROM pg_catalog.pg_roles
            WHERE rolname = current_user AND (rolsuper OR rolcreaterole)
        ) THEN
            CREATE ROLE geoportal_app WITH LOGIN PASSWORD 'geoportal_secure_pass_2026';
        END IF;
    END IF;
EXCEPTION
    WHEN insufficient_privilege THEN
        RAISE NOTICE 'Sin privilegios para crear rol geoportal_app; continuando con el rol actual.';
END
$$;

-- 2. Esquema dedicado auth
CREATE SCHEMA IF NOT EXISTS auth;

-- 3. Tabla de usuarios administradores/supervisores
CREATE TABLE IF NOT EXISTS auth.portal_users (
    id SERIAL PRIMARY KEY,
    username VARCHAR(64) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(32) NOT NULL DEFAULT 'supervisor' CHECK (role IN ('supervisor', 'admin')), -- 'supervisor' o 'admin'
    full_name VARCHAR(128),
    email VARCHAR(128),
    failed_login_attempts INT NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ,
    token_version INT NOT NULL DEFAULT 1,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Tabla de sesiones activas (tokens opacos hasheados con SHA-256)
CREATE TABLE IF NOT EXISTS auth.portal_sessions (
    session_id VARCHAR(64) PRIMARY KEY, -- SHA-256 hash del token opaco del cookie
    user_id INT NOT NULL REFERENCES auth.portal_users(id) ON DELETE CASCADE,
    token_version INT NOT NULL,
    csrf_token VARCHAR(64) NOT NULL,
    ip_address VARCHAR(45),
    user_agent TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at TIMESTAMPTZ NOT NULL,
    last_activity TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    is_revoked BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_sessions_user_id ON auth.portal_sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires_at ON auth.portal_sessions(expires_at);

-- 5. Tabla de auditoría de acciones administrativas
CREATE TABLE IF NOT EXISTS auth.portal_audit_log (
    id BIGSERIAL PRIMARY KEY,
    user_id INT REFERENCES auth.portal_users(id) ON DELETE SET NULL,
    username VARCHAR(64),
    action VARCHAR(64) NOT NULL,
    details JSONB,
    ip_address VARCHAR(45),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_created_at ON auth.portal_audit_log(created_at);
CREATE INDEX IF NOT EXISTS idx_audit_action ON auth.portal_audit_log(action);

-- 6. Tabla singleton de configuración del geoportal (Fuente Única de Verdad)
CREATE TABLE IF NOT EXISTS auth.portal_config (
    id INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    version INT NOT NULL DEFAULT 1,
    config JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_by VARCHAR(64)
);

-- 7. Asignación de permisos al rol de aplicación (solo si existe)
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'geoportal_app') THEN
        GRANT USAGE ON SCHEMA auth TO geoportal_app;
        GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA auth TO geoportal_app;
        GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA auth TO geoportal_app;
        ALTER DEFAULT PRIVILEGES IN SCHEMA auth GRANT ALL PRIVILEGES ON TABLES TO geoportal_app;
        ALTER DEFAULT PRIVILEGES IN SCHEMA auth GRANT ALL PRIVILEGES ON SEQUENCES TO geoportal_app;

        -- Permisos de lectura en esquema public para consultas espaciales
        GRANT USAGE ON SCHEMA public TO geoportal_app;
        GRANT SELECT ON ALL TABLES IN SCHEMA public TO geoportal_app;
        ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO geoportal_app;
    END IF;
END
$$;
