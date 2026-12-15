"""Servicio de validación, procesamiento asíncrono y publicación de capas vectoriales
(Shapefile .zip y GeoJSON .geojson/.json).
Implementa defensas estrictas contra Zip Slip, bombas de descompresión,
preservación de tipos reales en PostgreSQL/PostGIS, inserción por lotes sin bloquear
el event loop y limpieza controlada de capas subidas.
"""

import asyncio
import json
import logging
import os
import re
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx
import psycopg
import shapefile
from dotenv import load_dotenv
from shapely.geometry import shape

import db
import geoserver_client
import sld_builder
import spatial_service
from config_schema import LayerItem, SmartPointLabelsConfig, StyleRule

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

logger = logging.getLogger("geoportal.shapefile_service")

GEOSERVER_ENABLED = geoserver_client.GEOSERVER_ENABLED
GEOSERVER_URL = geoserver_client.GEOSERVER_URL
GEOSERVER_USER = geoserver_client.GEOSERVER_USER
GEOSERVER_PASSWORD = geoserver_client.GEOSERVER_PASSWORD
WORKSPACE = geoserver_client.GEOSERVER_WORKSPACE
DATASTORE = "geoportal_pg"

MAX_UNCOMPRESSED_SIZE_BYTES = 100 * 1024 * 1024  # 100 MB
BATCH_SIZE = 1000


def sanitize_identifier(name: str) -> str:
    """Sanitiza nombres de capas y columnas para PostgreSQL y GeoServer."""
    clean = re.sub(r"[^a-zA-Z0-9_]", "_", name.strip().lower())
    clean = re.sub(r"_+", "_", clean).strip("_")
    if not clean or clean[0].isdigit():
        clean = "layer_" + clean
    return clean[:63]


def safe_extract_zip(zip_bytes: bytes, target_dir: Path) -> List[Path]:
    """Descomprime un archivo ZIP con protección estricta contra Zip Slip y Zip Bomb."""
    total_uncompressed = 0
    extracted_files = []
    target_root = target_dir.resolve()

    with tempfile.NamedTemporaryFile(suffix=".zip", delete=False) as tmp_zip:
        tmp_zip.write(zip_bytes)
        tmp_zip_path = Path(tmp_zip.name)

    try:
        with zipfile.ZipFile(tmp_zip_path, "r") as zf:
            for member in zf.infolist():
                member_path = (target_root / member.filename).resolve()
                if not member_path.is_relative_to(target_root):
                    raise ValueError(f"Intento de Zip Slip detectado en '{member.filename}'.")

                if not member.is_dir():
                    member_path.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as source, open(member_path, "wb") as target:
                        while True:
                            chunk = source.read(65536)
                            if not chunk:
                                break
                            total_uncompressed += len(chunk)
                            if total_uncompressed > MAX_UNCOMPRESSED_SIZE_BYTES:
                                raise ValueError(
                                    f"El contenido del ZIP excede el límite permitido de {MAX_UNCOMPRESSED_SIZE_BYTES // (1024 * 1024)} MB."
                                )
                            target.write(chunk)
                    extracted_files.append(member_path)
    finally:
        if tmp_zip_path.exists():
            tmp_zip_path.unlink()

    return extracted_files


def _map_dbf_field_to_pg(field_tuple: tuple) -> str:
    """Mapea un descriptor de campo DBF (name, type, length, decimal) a tipo PostgreSQL real."""
    ftype = str(field_tuple[1]).upper()
    decimal = int(field_tuple[3]) if len(field_tuple) > 3 else 0
    if ftype in ("N", "F"):
        return "BIGINT" if decimal == 0 else "DOUBLE PRECISION"
    if ftype == "L":
        return "BOOLEAN"
    return "TEXT"


def _coerce_value(val: Any, pg_type: str) -> Any:
    """Convierte un valor al tipo PostgreSQL destino de forma segura."""
    if val is None:
        return None
    if pg_type == "BIGINT":
        if isinstance(val, bool):
            return int(val)
        if isinstance(val, int):
            return val
        if isinstance(val, float):
            return int(round(val))
        s = str(val).strip()
        if not s:
            return None
        try:
            return int(float(s))
        except ValueError:
            return None
    if pg_type == "DOUBLE PRECISION":
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            return float(val)
        s = str(val).strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    if pg_type == "BOOLEAN":
        if isinstance(val, bool):
            return val
        s = str(val).strip().lower()
        if s in ("true", "t", "1", "yes", "si", "sí"):
            return True
        if s in ("false", "f", "0", "no"):
            return False
        return None
    return str(val)


def inspect_shapefile_folder(folder_path: Path) -> Tuple[Path, Dict[str, Any]]:
    """Localiza los archivos del shapefile (.shp, .shx, .dbf, .prj) e inspecciona metadatos y tipos."""
    shp_files = [
        p for p in folder_path.glob("**/*.shp")
        if "__MACOSX" not in p.parts and not p.name.startswith("._")
    ]
    if not shp_files:
        raise ValueError("No se encontró ningún archivo .shp válido en el paquete.")

    main_shp = shp_files[0]
    base = main_shp.with_suffix("")

    missing = [ext for ext in (".shx", ".dbf") if not base.with_suffix(ext).exists()]
    if missing:
        raise ValueError(f"Archivos auxiliares faltantes para {main_shp.name}: {', '.join(missing)}")

    encoding = "utf-8"
    cpg_path = base.with_suffix(".cpg")
    if cpg_path.exists():
        try:
            cpg_enc = cpg_path.read_text(encoding="utf-8", errors="ignore").strip().lower()
            if cpg_enc:
                encoding = cpg_enc
        except Exception:
            pass

    src_srid = 32616
    prj_path = base.with_suffix(".prj")
    if prj_path.exists():
        try:
            prj_text = prj_path.read_text(encoding="utf-8", errors="ignore").upper()
            if "GEOGCS" in prj_text and "PROJECTION" not in prj_text:
                src_srid = 4326
            elif "3857" in prj_text or "MERCATOR_AUXILIARY_SPHERE" in prj_text or "PSEUDO_MERCATOR" in prj_text:
                src_srid = 3857
            elif "ZONE_15N" in prj_text or "ZONE 15N" in prj_text or "32615" in prj_text:
                src_srid = 32615
            elif "ZONE_16N" in prj_text or "ZONE 16N" in prj_text or "32616" in prj_text:
                src_srid = 32616
            elif "NAD27" in prj_text and "15" in prj_text:
                src_srid = 26715
            elif "NAD27" in prj_text and "16" in prj_text:
                src_srid = 26716
            else:
                logger.warning("PRJ no reconocido exactamente para %s; aplicando fallback EPSG:32616.", main_shp.name)
        except Exception:
            pass

    def _read_with_encoding(enc: str):
        with shapefile.Reader(str(main_shp), encoding=enc) as sf:
            _ = sf.records()
            raw_field_defs = list(sf.fields[1:])
            return (
                sf.shapeTypeName,
                sf.bbox,
                [f[0].lower() for f in raw_field_defs],
                [_map_dbf_field_to_pg(f) for f in raw_field_defs],
                len(sf),
            )

    candidates = [encoding]
    for fallback_enc in ("cp1252", "latin1"):
        if fallback_enc not in candidates:
            candidates.append(fallback_enc)

    last_err = None
    for enc in candidates:
        try:
            geom_type_str, bbox, fields, field_types, record_count = _read_with_encoding(enc)
            encoding = enc
            break
        except (UnicodeDecodeError, LookupError) as e:
            last_err = e
        except shapefile.ShapefileException as e:
            msg = str(e).lower()
            if "decode" in msg or "encoding" in msg:
                last_err = e
            else:
                raise
    else:
        if last_err:
            raise last_err

    metadata = {
        "name": sanitize_identifier(main_shp.stem),
        "geometry_type": geom_type_str,
        "record_count": record_count,
        "bbox": bbox,
        "fields": fields,
        "field_types": field_types,
        "encoding": encoding,
        "src_srid": src_srid,
    }
    return main_shp, metadata


def _import_shapefile_sync(
    zip_bytes: bytes,
    title_override: Optional[str],
    uploaded_by: Optional[str],
) -> Dict[str, Any]:
    """Ejecuta descompresión, lectura DBF tipada e inserción masiva en PostGIS (thread-safe)."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
        tmp_path = Path(tmp_dir)
        safe_extract_zip(zip_bytes, tmp_path)
        shp_file, meta = inspect_shapefile_folder(tmp_path)

        table_name = meta["name"]
        title = title_override or table_name.replace("_", " ").title()
        src_srid = meta.get("src_srid", 32616)

        with shapefile.Reader(str(shp_file), encoding=meta["encoding"]) as sf:
            shape_records = sf.shapeRecords()

        gt = meta["geometry_type"].upper()
        if "POLYGON" in gt:
            pg_geom = "MultiPolygon"
            wrap_multi = True
        elif "MULTIPOINT" in gt:
            pg_geom = "MultiPoint"
            wrap_multi = True
        elif "POINT" in gt:
            pg_geom = "Point"
            wrap_multi = False
        else:
            pg_geom = "MultiLineString"
            wrap_multi = True

        raw_fields = meta["fields"]
        raw_types = meta["field_types"]
        insert_indices = [i for i, f in enumerate(raw_fields) if f != "gid"]
        insert_fields = [sanitize_identifier(raw_fields[i]) for i in insert_indices]
        insert_types = [raw_types[i] for i in insert_indices]

        # Evitar colisiones tras sanitizar
        seen = set()
        unique_indices, unique_fields, unique_types = [], [], []
        for idx, fn, ft in zip(insert_indices, insert_fields, insert_types):
            if fn in seen or fn == "geom":
                continue
            seen.add(fn)
            unique_indices.append(idx)
            unique_fields.append(fn)
            unique_types.append(ft)

        batch_rows = []
        for rec in shape_records:
            if rec.shape is None or rec.shape.shapeType == 0:
                continue
            geom_obj = shape(rec.shape.__geo_interface__)
            if geom_obj.is_empty:
                continue
            wkt = geom_obj.wkt
            vals = [
                _coerce_value(rec.record[i], pg_type)
                for i, pg_type in zip(unique_indices, unique_types)
            ]
            batch_rows.append((wkt, *vals))
        if not batch_rows:
            raise ValueError("El Shapefile no contiene geometrías válidas.")

        conn_info = db.get_sync_conninfo(admin=True)
        bbox_wgs84 = None
        with psycopg.connect(conn_info) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = %s;",
                    (table_name,),
                )
                table_exists = cur.fetchone() is not None
                if table_exists:
                    cur.execute(
                        "SELECT 1 FROM auth.uploaded_layers WHERE layer_id = %s;",
                        (table_name,),
                    )
                    if cur.fetchone() is None:
                        raise ValueError(
                            f"Por seguridad, no se permite sobrescribir la tabla base institucional '{table_name}'. "
                            "Renombre el archivo antes de subirlo."
                        )
                cur.execute(f'DROP TABLE IF EXISTS public."{table_name}" CASCADE;')
                cols_sql = ", ".join([f'"{f}" {t}' for f, t in zip(unique_fields, unique_types)])
                cols_def = f", {cols_sql}" if cols_sql else ""
                idx_name = f"idx_{table_name}_geom"[:63]
                cur.execute(
                    f"""
                    CREATE TABLE public."{table_name}" (
                        gid SERIAL PRIMARY KEY,
                        geom geometry({pg_geom}, 32616){cols_def}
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

                geom_expr = f"ST_Force2D(ST_MakeValid(ST_SetSRID(ST_GeomFromText(%s), {src_srid})))"
                if src_srid != 32616:
                    geom_expr = f"ST_Transform({geom_expr}, 32616)"
                if wrap_multi:
                    geom_expr = f"ST_Multi({geom_expr})"

                if unique_fields:
                    cols_str = ", ".join([f'"{f}"' for f in unique_fields])
                    placeholders = ", ".join(["%s"] * len(unique_fields))
                    insert_sql = (
                        f'INSERT INTO public."{table_name}" (geom, {cols_str}) '
                        f"VALUES ({geom_expr}, {placeholders});"
                    )
                else:
                    insert_sql = f'INSERT INTO public."{table_name}" (geom) VALUES ({geom_expr});'

                for start in range(0, len(batch_rows), BATCH_SIZE):
                    cur.executemany(insert_sql, batch_rows[start : start + BATCH_SIZE])

                cur.execute(
                    f"""
                    SELECT ST_XMin(ext), ST_YMin(ext), ST_XMax(ext), ST_YMax(ext)
                    FROM (
                        SELECT ST_Extent(ST_Transform(geom, 4326)) AS ext
                        FROM public."{table_name}"
                    ) t;
                    """
                )
                ext_row = cur.fetchone()
                if ext_row and all(v is not None for v in ext_row):
                    bbox_wgs84 = [round(float(v), 5) for v in ext_row]

                cur.execute(
                    """
                    INSERT INTO auth.uploaded_layers (layer_id, table_name, source_format, record_count, uploaded_by, created_at)
                    VALUES (%s, %s, 'shapefile', %s, %s, NOW())
                    ON CONFLICT (layer_id) DO UPDATE
                    SET table_name = EXCLUDED.table_name,
                        source_format = EXCLUDED.source_format,
                        record_count = EXCLUDED.record_count,
                        uploaded_by = EXCLUDED.uploaded_by,
                        created_at = NOW();
                    """,
                    (table_name, table_name, len(batch_rows), uploaded_by or "supervisor"),
                )
            conn.commit()

        return {
            "layer_id": table_name,
            "title": title,
            "pg_geom": pg_geom,
            "bbox": bbox_wgs84,
            "record_count": len(batch_rows),
            "fields": unique_fields,
            "field_types": dict(zip(unique_fields, unique_types)),
        }


def _infer_pg_type_from_values(values: List[Any]) -> str:
    """Infiere BIGINT, DOUBLE PRECISION, BOOLEAN o TEXT a partir de muestras GeoJSON."""
    non_null = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_null:
        return "TEXT"
    if all(isinstance(v, bool) for v in non_null):
        return "BOOLEAN"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
        return "BIGINT"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null):
        return "DOUBLE PRECISION"
    return "TEXT"


def _import_geojson_sync(
    raw_bytes: bytes,
    filename: str,
    title_override: Optional[str],
    uploaded_by: Optional[str],
) -> Dict[str, Any]:
    """Valida e importa un archivo GeoJSON (EPSG:4326) a PostGIS EPSG:32616."""
    if len(raw_bytes) > MAX_UNCOMPRESSED_SIZE_BYTES:
        raise ValueError("El archivo GeoJSON excede el límite máximo de 100 MB.")

    data = json.loads(raw_bytes.decode("utf-8"))
    if data.get("type") == "Feature":
        features = [data]
    elif data.get("type") == "FeatureCollection":
        features = data.get("features") or []
    else:
        raise ValueError("El JSON debe ser un GeoJSON FeatureCollection o Feature válido.")

    valid_features = [f for f in features if isinstance(f, dict) and f.get("geometry")]
    if not valid_features:
        raise ValueError("El archivo GeoJSON no contiene geometrías válidas.")

    stem = Path(filename).stem if filename else "capa_geojson"
    table_name = sanitize_identifier(stem)
    title = title_override or table_name.replace("_", " ").title()

    geom_types = {str(f["geometry"].get("type", "Polygon")).lower() for f in valid_features}
    first_geom_type = str(valid_features[0]["geometry"].get("type", "Polygon")).lower()
    if any("polygon" in g for g in geom_types) or "polygon" in first_geom_type:
        pg_geom = "MultiPolygon"
        wrap_multi = True
    elif "multipoint" in geom_types:
        pg_geom = "MultiPoint"
        wrap_multi = True
    elif "point" in first_geom_type:
        pg_geom = "Point"
        wrap_multi = False
    else:
        pg_geom = "MultiLineString"
        wrap_multi = True

    # Descubrir todas las propiedades y sus tipos
    prop_samples: Dict[str, List[Any]] = {}
    for feat in valid_features:
        for k, v in (feat.get("properties") or {}).items():
            if k.lower() in ("gid", "geom"):
                continue
            prop_samples.setdefault(k, []).append(v)

    orig_keys = list(prop_samples.keys())
    unique_fields: List[str] = []
    unique_types: List[str] = []
    selected_orig_keys: List[str] = []
    seen = set()
    for ok in orig_keys:
        sf = sanitize_identifier(ok)
        if sf in seen or sf in ("gid", "geom"):
            continue
        seen.add(sf)
        selected_orig_keys.append(ok)
        unique_fields.append(sf)
        unique_types.append(_infer_pg_type_from_values(prop_samples[ok]))

    batch_rows = []
    for feat in valid_features:
        geom_json = json.dumps(feat["geometry"])
        props = feat.get("properties") or {}
        vals = [
            _coerce_value(props.get(ok), pg_type)
            for ok, pg_type in zip(selected_orig_keys, unique_types)
        ]
        batch_rows.append((geom_json, *vals))

    conn_info = db.get_sync_conninfo(admin=True)
    bbox_wgs84 = None
    with psycopg.connect(conn_info) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = %s;",
                (table_name,),
            )
            table_exists = cur.fetchone() is not None
            if table_exists:
                cur.execute(
                    "SELECT 1 FROM auth.uploaded_layers WHERE layer_id = %s;",
                    (table_name,),
                )
                if cur.fetchone() is None:
                    raise ValueError(
                        f"Por seguridad, no se permite sobrescribir la tabla base institucional '{table_name}'. "
                        "Renombre el archivo antes de subirlo."
                    )
            cur.execute(f'DROP TABLE IF EXISTS public."{table_name}" CASCADE;')
            cols_sql = ", ".join([f'"{f}" {t}' for f, t in zip(unique_fields, unique_types)])
            cols_def = f", {cols_sql}" if cols_sql else ""
            idx_name = f"idx_{table_name}_geom"[:63]
            cur.execute(
                f"""
                CREATE TABLE public."{table_name}" (
                    gid SERIAL PRIMARY KEY,
                    geom geometry({pg_geom}, 32616){cols_def}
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

            geom_expr = "ST_Transform(ST_Force2D(ST_MakeValid(ST_SetSRID(ST_GeomFromGeoJSON(%s), 4326))), 32616)"
            if wrap_multi:
                geom_expr = f"ST_Multi({geom_expr})"

            if unique_fields:
                cols_str = ", ".join([f'"{f}"' for f in unique_fields])
                placeholders = ", ".join(["%s"] * len(unique_fields))
                insert_sql = (
                    f'INSERT INTO public."{table_name}" (geom, {cols_str}) '
                    f"VALUES ({geom_expr}, {placeholders});"
                )
            else:
                insert_sql = f'INSERT INTO public."{table_name}" (geom) VALUES ({geom_expr});'

            for start in range(0, len(batch_rows), BATCH_SIZE):
                cur.executemany(insert_sql, batch_rows[start : start + BATCH_SIZE])

            cur.execute(
                f"""
                SELECT ST_XMin(ext), ST_YMin(ext), ST_XMax(ext), ST_YMax(ext)
                FROM (
                    SELECT ST_Extent(ST_Transform(geom, 4326)) AS ext
                    FROM public."{table_name}"
                ) t;
                """
            )
            ext_row = cur.fetchone()
            if ext_row and all(v is not None for v in ext_row):
                bbox_wgs84 = [round(float(v), 5) for v in ext_row]

            cur.execute(
                """
                INSERT INTO auth.uploaded_layers (layer_id, table_name, source_format, record_count, uploaded_by, created_at)
                VALUES (%s, %s, 'geojson', %s, %s, NOW())
                ON CONFLICT (layer_id) DO UPDATE
                SET table_name = EXCLUDED.table_name,
                    source_format = EXCLUDED.source_format,
                    record_count = EXCLUDED.record_count,
                    uploaded_by = EXCLUDED.uploaded_by,
                    created_at = NOW();
                """,
                (table_name, table_name, len(batch_rows), uploaded_by or "supervisor"),
            )
        conn.commit()

    return {
        "layer_id": table_name,
        "title": title,
        "pg_geom": pg_geom,
        "bbox": bbox_wgs84,
        "record_count": len(batch_rows),
        "fields": unique_fields,
        "field_types": dict(zip(unique_fields, unique_types)),
    }


async def _publish_to_geoserver(
    table_name: str,
    title: str,
    pg_geom: str,
    http_client: Optional[httpx.AsyncClient] = None,
    fields: Optional[List[str]] = None,
    field_types: Optional[Dict[str, str]] = None,
) -> bool:
    """Publica la tabla PostGIS en GeoServer y asigna su estilo SLD inicial."""
    if not GEOSERVER_ENABLED:
        return False
    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=20.0, trust_env=False)
    auth = (GEOSERVER_USER, GEOSERVER_PASSWORD)
    try:
        await client.delete(f"{GEOSERVER_URL}/rest/layers/{WORKSPACE}:{table_name}", auth=auth)
        await client.delete(
            f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/datastores/{DATASTORE}/featuretypes/{table_name}",
            auth=auth,
        )

        ft_url = (
            f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/datastores/{DATASTORE}"
            "/featuretypes.json?recalculate=nativebbox,latlonbbox"
        )
        payload = {
            "featureType": {
                "name": table_name,
                "nativeName": table_name,
                "title": title,
                "srs": "EPSG:32616",
                "enabled": True,
            }
        }
        res = await client.post(ft_url, json=payload, auth=auth)
        if res.status_code not in (200, 201):
            logger.warning("GeoServer devolvió %s al publicar %s: %s", res.status_code, table_name, res.text)
            return False

        await client.post(f"{GEOSERVER_URL}/rest/reset", auth=auth)

        default_style = StyleRule(
            type="simple",
            stroke_color="#FFFFFF" if pg_geom == "Point" else "#0D47A1",
            stroke_width=1.5,
            stroke_opacity=1.0,
            fill_color="#E65100" if pg_geom == "Point" else "#1976D2",
            fill_opacity=1.0 if pg_geom == "Point" else (0.0 if pg_geom == "MultiLineString" else 0.4),
            point_radius=6.0,
            point_shape="circle",
        )
        layer_stub = LayerItem(
            id=table_name,
            title=title,
            geoserver_layer=f"{WORKSPACE}:{table_name}",
            geometry_type=pg_geom,
            style=default_style,
        )
        style_name = f"style_{table_name}"
        smart_cfg = SmartPointLabelsConfig()
        smart_attr = None
        if "point" in pg_geom.lower() and fields:
            cols_dict = {f: (field_types or {}).get(f, "character varying") for f in fields}
            smart_attr = spatial_service.resolve_smart_label_attribute(layer_stub, cols_dict)
        sld_xml = sld_builder.build_sld_for_layer(
            layer_stub,
            style_name,
            smart_point_labels=smart_cfg,
            resolved_label_attr=smart_attr,
        )
        ok_pub = await geoserver_client.publish_or_update_style(client, style_name, sld_xml)
        ok_assign = await geoserver_client.assign_style_to_layer(client, table_name, style_name) if ok_pub else False
        return bool(ok_pub and ok_assign)
    except Exception as exc:
        logger.warning("No se pudo sincronizar %s con GeoServer (PostGIS sí fue actualizado): %s", table_name, exc)
        return False
    finally:
        if own_client:
            await client.aclose()


async def process_and_publish_shapefile(
    zip_bytes: bytes,
    title_override: Optional[str] = None,
    uploaded_by: Optional[str] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """Flujo completo no bloqueante para Shapefile (.zip)."""
    info = await asyncio.to_thread(_import_shapefile_sync, zip_bytes, title_override, uploaded_by)
    gs_ok = await _publish_to_geoserver(
        info["layer_id"],
        info["title"],
        info["pg_geom"],
        http_client=http_client,
        fields=info.get("fields"),
        field_types=info.get("field_types"),
    )
    return {
        "success": True,
        "layer_id": info["layer_id"],
        "title": info["title"],
        "geoserver_layer": f"{WORKSPACE}:{info['layer_id']}",
        "geometry_type": info["pg_geom"],
        "bbox": info["bbox"],
        "record_count": info["record_count"],
        "fields": info["fields"],
        "field_types": info["field_types"],
        "geoserver_synced": gs_ok,
    }


async def process_and_publish_geojson(
    raw_bytes: bytes,
    filename: str = "capa.geojson",
    title_override: Optional[str] = None,
    uploaded_by: Optional[str] = None,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """Flujo completo no bloqueante para GeoJSON (.geojson / .json)."""
    info = await asyncio.to_thread(_import_geojson_sync, raw_bytes, filename, title_override, uploaded_by)
    gs_ok = await _publish_to_geoserver(
        info["layer_id"],
        info["title"],
        info["pg_geom"],
        http_client=http_client,
        fields=info.get("fields"),
        field_types=info.get("field_types"),
    )
    return {
        "success": True,
        "layer_id": info["layer_id"],
        "title": info["title"],
        "geoserver_layer": f"{WORKSPACE}:{info['layer_id']}",
        "geometry_type": info["pg_geom"],
        "bbox": info["bbox"],
        "record_count": info["record_count"],
        "fields": info["fields"],
        "field_types": info["field_types"],
        "geoserver_synced": gs_ok,
    }


def _drop_uploaded_layer_sync(layer_id: str) -> str:
    """Elimina la tabla de una capa subida verificando antes que esté en auth.uploaded_layers."""
    clean_id = sanitize_identifier(layer_id)
    conn_info = db.get_sync_conninfo(admin=True)
    with psycopg.connect(conn_info) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT table_name FROM auth.uploaded_layers WHERE layer_id = %s;",
                (clean_id,),
            )
            row = cur.fetchone()
            if not row:
                raise ValueError(
                    "Por seguridad, las capas base institucionales no pueden eliminarse de PostGIS; "
                    "solo pueden ocultarse o quitarse del visor."
                )
            table_name = sanitize_identifier(row[0])
            cur.execute(f'DROP TABLE IF EXISTS public."{table_name}" CASCADE;')
            cur.execute("DELETE FROM auth.uploaded_layers WHERE layer_id = %s;", (clean_id,))
        conn.commit()
    return table_name


async def delete_uploaded_layer(
    layer_id: str,
    http_client: Optional[httpx.AsyncClient] = None,
) -> Dict[str, Any]:
    """Elimina de forma segura una capa previamente subida por el administrador."""
    table_name = await asyncio.to_thread(_drop_uploaded_layer_sync, layer_id)

    if not GEOSERVER_ENABLED:
        return {"success": True, "deleted_layer_id": table_name}

    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=15.0, trust_env=False)
    auth = (GEOSERVER_USER, GEOSERVER_PASSWORD)
    try:
        await client.delete(f"{GEOSERVER_URL}/rest/layers/{WORKSPACE}:{table_name}?recurse=true", auth=auth)
        await client.delete(
            f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/datastores/{DATASTORE}/featuretypes/{table_name}?recurse=true",
            auth=auth,
        )
        await client.delete(
            f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/styles/style_{table_name}?purge=true",
            auth=auth,
        )
    except Exception as exc:
        logger.warning("Limpieza best-effort en GeoServer para %s falló: %s", table_name, exc)
    finally:
        if own_client:
            await client.aclose()

    return {"success": True, "deleted_layer_id": table_name}
