"""Carga idempotente de las 10 capas base institucionales desde shapes/capas_base/ a PostGIS.
Diseñado para ejecutarse tanto contra Neon PostgreSQL/PostGIS (vía DATABASE_URL) como contra
PostgreSQL local sin requerir herramientas externas (ni shp2pgsql ni psql).
"""

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Tuple

import psycopg
import shapefile
from dotenv import load_dotenv
from shapely.geometry import shape

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE_DIR))
env_path = BASE_DIR / ".env"
if env_path.exists():
    load_dotenv(dotenv_path=env_path)
if not os.getenv("GEOSERVER_PASSWORD"):
    os.environ.setdefault("GEOSERVER_ENABLED", "false")

import config_store
import db
import shapefile_service

BATCH_SIZE = 300


def _detect_srid(prj_path: Path) -> int:
    if not prj_path.exists():
        return 32616
    try:
        prj_text = prj_path.read_text(encoding="utf-8", errors="ignore").upper()
        if "GEOGCS" in prj_text and "PROJECTION" not in prj_text:
            return 4326
        if "3857" in prj_text or "MERCATOR_AUXILIARY_SPHERE" in prj_text or "PSEUDO_MERCATOR" in prj_text:
            return 3857
        if "ZONE_15N" in prj_text or "ZONE 15N" in prj_text or "32615" in prj_text:
            return 32615
        if "ZONE_16N" in prj_text or "ZONE 16N" in prj_text or "32616" in prj_text:
            return 32616
        if "NAD27" in prj_text and "15" in prj_text:
            return 26715
        if "NAD27" in prj_text and "16" in prj_text:
            return 26716
    except Exception:
        pass
    return 32616


def _read_shapefile(shp_path: Path) -> Tuple[Dict[str, Any], List[Tuple[Any, ...]]]:
    base = shp_path.with_suffix("")
    encoding = "utf-8"
    cpg_path = base.with_suffix(".cpg")
    if cpg_path.exists():
        try:
            cpg_enc = cpg_path.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if cpg_enc:
                encoding = cpg_enc
        except Exception:
            pass

    src_srid = _detect_srid(base.with_suffix(".prj"))
    candidates = [encoding]
    for fallback in ("utf-8", "cp1252", "latin1"):
        if fallback not in candidates:
            candidates.append(fallback)

    shape_records = None
    raw_field_defs = None
    shape_type_name = ""
    last_err = None

    for enc in candidates:
        try:
            with shapefile.Reader(str(shp_path), encoding=enc) as sf:
                shape_records = sf.shapeRecords()
                raw_field_defs = list(sf.fields[1:])
                shape_type_name = sf.shapeTypeName.upper()
                encoding = enc
                break
        except (UnicodeDecodeError, LookupError) as exc:
            last_err = exc
        except shapefile.ShapefileException as exc:
            if "decode" in str(exc).lower() or "encoding" in str(exc).lower():
                last_err = exc
            else:
                raise

    if shape_records is None or raw_field_defs is None:
        raise last_err or RuntimeError(f"No se pudo leer {shp_path}")

    if "POLYGON" in shape_type_name:
        pg_geom, wrap_multi = "MultiPolygon", True
    elif "MULTIPOINT" in shape_type_name:
        pg_geom, wrap_multi = "MultiPoint", True
    elif "POINT" in shape_type_name:
        pg_geom, wrap_multi = "Point", False
    else:
        pg_geom, wrap_multi = "MultiLineString", True

    raw_fields = [f[0].lower() for f in raw_field_defs]
    raw_types = [shapefile_service._map_dbf_field_to_pg(f) for f in raw_field_defs]

    seen = set()
    unique_indices: List[int] = []
    unique_fields: List[str] = []
    unique_types: List[str] = []
    for idx, (rf, rt) in enumerate(zip(raw_fields, raw_types)):
        if rf in ("gid", "geom"):
            continue
        sf_name = shapefile_service.sanitize_identifier(rf)
        if sf_name in seen or sf_name in ("gid", "geom"):
            continue
        seen.add(sf_name)
        unique_indices.append(idx)
        unique_fields.append(sf_name)
        unique_types.append(rt)

    rows: List[Tuple[Any, ...]] = []
    for rec in shape_records:
        if rec.shape is None or rec.shape.shapeType == 0:
            continue
        geom_obj = shape(rec.shape.__geo_interface__)
        if geom_obj.is_empty:
            continue
        vals = [
            shapefile_service._coerce_value(rec.record[i], pg_type)
            for i, pg_type in zip(unique_indices, unique_types)
        ]
        rows.append((geom_obj.wkt, *vals))

    meta = {
        "table_name": shapefile_service.sanitize_identifier(shp_path.stem),
        "pg_geom": pg_geom,
        "wrap_multi": wrap_multi,
        "src_srid": src_srid,
        "encoding": encoding,
        "fields": unique_fields,
        "field_types": unique_types,
    }
    return meta, rows


def _insert_table_batched(cur: psycopg.Cursor, meta: Dict[str, Any], rows: List[Tuple[Any, ...]]) -> None:
    table_name = meta["table_name"]
    fields = meta["fields"]
    src_srid = meta["src_srid"]
    wrap_multi = meta["wrap_multi"]

    geom_expr = f"ST_Force2D(ST_MakeValid(ST_SetSRID(ST_GeomFromText(%s), {src_srid})))"
    if src_srid != 32616:
        geom_expr = f"ST_Transform({geom_expr}, 32616)"
    if wrap_multi:
        geom_expr = f"ST_Multi({geom_expr})"

    if fields:
        cols_str = ", ".join([f'"{f}"' for f in fields])
        row_tpl = f"({geom_expr}, " + ", ".join(["%s"] * len(fields)) + ")"
        prefix = f'INSERT INTO public."{table_name}" (geom, {cols_str}) VALUES '
    else:
        row_tpl = f"({geom_expr})"
        prefix = f'INSERT INTO public."{table_name}" (geom) VALUES '

    for start in range(0, len(rows), BATCH_SIZE):
        chunk = rows[start : start + BATCH_SIZE]
        values_sql = ", ".join([row_tpl] * len(chunk))
        flat_params: List[Any] = []
        for row in chunk:
            flat_params.extend(row)
        cur.execute(prefix + values_sql + ";", flat_params)


def load_all_base_layers(force: bool = False) -> None:
    shapes_dir = BASE_DIR / "shapes" / "capas_base"
    shp_files = sorted(shapes_dir.glob("*.shp"))
    if not shp_files:
        raise FileNotFoundError(f"No se encontraron archivos .shp en {shapes_dir}")

    conn_info = db.get_sync_conninfo(admin=True)
    admin_cfg = db.parse_db_settings(admin=True)
    print(f"==> Conectando a PostGIS ({admin_cfg['user']}@{admin_cfg['host']}:{admin_cfg['port']}/{admin_cfg['database']})...")

    with psycopg.connect(conn_info, autocommit=False, prepare_threshold=None) as conn:
        with conn.cursor() as cur:
            cur.execute("CREATE EXTENSION IF NOT EXISTS postgis;")
            conn.commit()

            for shp_path in shp_files:
                table_name = shapefile_service.sanitize_identifier(shp_path.stem)
                cur.execute(
                    "SELECT to_regclass(%s);",
                    (f"public.{table_name}",),
                )
                exists = cur.fetchone()[0] is not None
                if exists and not force:
                    cur.execute(f'SELECT count(*) FROM public."{table_name}";')
                    existing_count = cur.fetchone()[0]
                    if existing_count > 0:
                        print(f"  [SKIP] public.{table_name} ya contiene {existing_count} filas (usa --force para recargar).")
                        continue

                meta, rows = _read_shapefile(shp_path)
                if not rows:
                    print(f"  [WARN] {shp_path.name} no contiene geometrías válidas.")
                    continue

                print(
                    f"==> Cargando {shp_path.name} -> public.{table_name} "
                    f"({len(rows)} filas, {meta['pg_geom']}, SRID={meta['src_srid']}, enc={meta['encoding']})..."
                )
                cur.execute(f'DROP TABLE IF EXISTS public."{table_name}" CASCADE;')
                cols_sql = ", ".join([f'"{f}" {t}' for f, t in zip(meta["fields"], meta["field_types"])])
                cols_def = f", {cols_sql}" if cols_sql else ""
                idx_name = f"idx_{table_name}_geom"[:63]
                cur.execute(
                    f"""
                    CREATE TABLE public."{table_name}" (
                        gid SERIAL PRIMARY KEY,
                        geom geometry({meta['pg_geom']}, 32616){cols_def}
                    );
                    CREATE INDEX {idx_name} ON public."{table_name}" USING GIST (geom);
                    """
                )
                cur.execute(
                    f"""
                    DO $$
                    BEGIN
                        IF EXISTS (SELECT FROM pg_catalog.pg_roles WHERE rolname = 'geoportal_app') THEN
                            GRANT SELECT ON public."{table_name}" TO geoportal_app;
                        END IF;
                    END
                    $$;
                    """
                )
                _insert_table_batched(cur, meta, rows)
                cur.execute(f'ANALYZE public."{table_name}";')
                conn.commit()
                print(f"    [OK] public.{table_name}: {len(rows)} filas cargadas.")

            idx_sql_path = BASE_DIR / "sql" / "003_gin_trgm_indexes.sql"
            if idx_sql_path.exists():
                print("==> Aplicando índices GIN trigram (003_gin_trgm_indexes.sql)...")
                cur.execute(idx_sql_path.read_text(encoding="utf-8"))
                conn.commit()

            cur.execute("SELECT count(*) FROM auth.portal_config WHERE id = 1;")
            has_cfg = cur.fetchone()[0] > 0
            if not has_cfg:
                print("==> Sembrando configuración inicial en auth.portal_config...")
                default_cfg = config_store.get_default_config()
                cur.execute(
                    """
                    INSERT INTO auth.portal_config (id, version, config, updated_at, updated_by)
                    VALUES (1, 1, %s::jsonb, NOW(), 'load_base_layers')
                    ON CONFLICT (id) DO NOTHING;
                    """,
                    (json.dumps(default_cfg.model_dump()),),
                )
                conn.commit()
                print("    [OK] Configuración predeterminada sembrada.")

    print("\n[OK] Todas las capas base están listas en PostGIS.")


def main():
    parser = argparse.ArgumentParser(description="Carga las 10 capas base institucionales a PostgreSQL/PostGIS.")
    parser.add_argument("--force", action="store_true", help="Reemplaza las tablas base aunque ya tengan datos.")
    args = parser.parse_args()
    try:
        load_all_base_layers(force=args.force)
    except Exception as exc:
        print(f"\n[ERROR] Fallo cargando capas base: {exc}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
