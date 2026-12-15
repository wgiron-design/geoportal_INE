-- ==============================================================================
-- Geoportal INE — 003: Índices GIN pg_trgm para búsqueda ciudadana instantánea
-- ==============================================================================
-- Requiere extensiones pg_trgm y unaccent + función public.immutable_unaccent
-- creadas en 002_governance_and_search.sql.

CREATE EXTENSION IF NOT EXISTS pg_trgm;

DO $$
DECLARE
    idx_defs TEXT[][] := ARRAY[
        ARRAY['departamentos', 'departamen'],
        ARRAY['municipios', 'municipio'],
        ARRAY['lagos', 'nom_muni'],
        ARRAY['rios', 'nombre'],
        ARRAY['caminos', 'tipo'],
        ARRAY['cabeceras_departamentales', 'nombre'],
        ARRAY['cabeceras_municipales', 'nombre'],
        ARRAY['cabeceras_municipales', 'municipio'],
        ARRAY['poblados', 'lugar_pobl'],
        ARRAY['escuelas', 'nombre'],
        ARRAY['servicios_salud', 'servicio']
    ];
    pair TEXT[];
    tbl TEXT;
    col TEXT;
    idx_name TEXT;
BEGIN
    FOREACH pair SLICE 1 IN ARRAY idx_defs LOOP
        tbl := pair[1];
        col := pair[2];
        idx_name := 'idx_' || tbl || '_' || col || '_trgm';
        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = tbl AND column_name = col
        ) THEN
            EXECUTE format(
                'CREATE INDEX IF NOT EXISTS %I ON public.%I USING GIN (public.immutable_unaccent(LOWER(CAST(%I AS TEXT))) gin_trgm_ops);',
                idx_name, tbl, col
            );
        END IF;
    END LOOP;
END $$;
