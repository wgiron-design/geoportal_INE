-- =============================================================================
-- 004_external_services.sql: Registro persistente de servicios externos WMS/WFS
-- =============================================================================

CREATE TABLE IF NOT EXISTS auth.external_services (
    id BIGSERIAL PRIMARY KEY,
    name VARCHAR(160) NOT NULL,
    institution VARCHAR(200) NOT NULL,
    service_type VARCHAR(10) NOT NULL CHECK (service_type IN ('wms', 'wfs')),
    url TEXT NOT NULL,
    version VARCHAR(20) NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    active BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(64),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_external_services_active
    ON auth.external_services(active, id DESC);

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'geoportal_app') THEN
        GRANT USAGE ON SCHEMA auth TO geoportal_app;
        GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA auth TO geoportal_app;
        GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA auth TO geoportal_app;
    END IF;
END
$$;
