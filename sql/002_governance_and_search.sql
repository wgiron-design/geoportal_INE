-- =============================================================================
-- 002_governance_and_search.sql: Búsqueda sin tildes, Historial de Configuración
-- y Registro de Capas Subidas - Geoportal INE
-- =============================================================================

-- 1. Extensiones para búsqueda ciudadana tolerante a tildes y similitud
CREATE EXTENSION IF NOT EXISTS unaccent SCHEMA public;
CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public;

CREATE OR REPLACE FUNCTION public.immutable_unaccent(text)
RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE STRICT AS
$func$
  SELECT public.unaccent('public.unaccent', $1)
$func$;

-- 2. Tabla de historial de configuraciones (Rollback en 1 clic)
CREATE TABLE IF NOT EXISTS auth.portal_config_history (
    history_id BIGSERIAL PRIMARY KEY,
    version INT NOT NULL,
    config JSONB NOT NULL,
    summary VARCHAR(255),
    created_by VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_config_history_version
    ON auth.portal_config_history(version DESC);

-- 3. Registro de capas subidas desde el CMS (protección de capas base institucionales)
CREATE TABLE IF NOT EXISTS auth.uploaded_layers (
    layer_id VARCHAR(64) PRIMARY KEY,
    table_name VARCHAR(64) NOT NULL,
    source_format VARCHAR(16) NOT NULL DEFAULT 'shapefile',
    record_count INT NOT NULL DEFAULT 0,
    uploaded_by VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 4. Limpieza de tabla residual de pruebas
DROP TABLE IF EXISTS public.test_puntos CASCADE;

-- 5. Permisos para el rol de aplicación (solo si existe)
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'geoportal_app') THEN
        GRANT USAGE ON SCHEMA auth TO geoportal_app;
        GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA auth TO geoportal_app;
        GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA auth TO geoportal_app;
        GRANT EXECUTE ON FUNCTION public.immutable_unaccent(text) TO geoportal_app;
    END IF;
END
$$;
