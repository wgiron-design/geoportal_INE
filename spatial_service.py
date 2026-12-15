"""Motor Espacial Híbrido sobre PostGIS para el Geoportal INE.
Provee búsqueda ciudadana sin tildes, identificación instantánea multi-capa,
cálculo automático de extensiones (bbox), cortes estadísticos (cuantiles e intervalos)
y exportación ciudadana en CSV (BOM UTF-8), GeoJSON y Shapefile ZIP.
"""

import csv
import io
import json
import math
import re
import tempfile
import zipfile
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import asyncpg
import shapefile

from config_schema import LayerItem, PortalConfig

logger = logging.getLogger("geoportal.spatial")

IDENT_RE = re.compile(r"^[a-z0-9_]{1,63}$")
NUMERIC_PG_TYPES = frozenset({
    "smallint", "integer", "bigint", "double precision", "numeric", "real"
})
_TABLE_SRID_CACHE: Dict[str, int] = {}


async def _get_table_srid(conn: asyncpg.Connection, table_name: str) -> int:
    """Obtiene y cachea el SRID nativo de public.<table_name>.geom."""
    clean = validate_identifier(table_name)
    if clean in _TABLE_SRID_CACHE:
        return _TABLE_SRID_CACHE[clean]
    srid = await conn.fetchval(
        "SELECT COALESCE(NULLIF(Find_SRID('public', $1, 'geom'), 0), 32616)",
        clean,
    )
    val = int(srid or 32616)
    _TABLE_SRID_CACHE[clean] = val
    return val


def _escape_like(val: str) -> str:
    return (val or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")

UTM16N_PRJ = (
    'PROJCS["WGS_1984_UTM_Zone_16N",GEOGCS["GCS_WGS_1984",'
    'DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],'
    'PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],'
    'PROJECTION["Transverse_Mercator"],PARAMETER["latitude_of_origin",0],'
    'PARAMETER["central_meridian",-87],PARAMETER["scale_factor",0.9996],'
    'PARAMETER["false_easting",500000],PARAMETER["false_northing",0],UNIT["Meter",1]]'
)


def validate_identifier(name: str) -> str:
    """Valida que un identificador SQL contenga solo [a-z0-9_]."""
    clean = (name or "").split(":")[-1].strip().lower()
    if not IDENT_RE.match(clean):
        raise ValueError(f"Identificador SQL inválido: '{name}'")
    return clean


async def get_table_columns(conn: asyncpg.Connection, table_name: str) -> Dict[str, str]:
    """Retorna {column_name: data_type} de public.<table_name> desde information_schema."""
    clean_table = validate_identifier(table_name)
    rows = await conn.fetch(
        """
        SELECT column_name, data_type
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name = $1
        ORDER BY ordinal_position
        """,
        clean_table,
    )
    return {r["column_name"]: r["data_type"] for r in rows}


_SMART_LABEL_CANDIDATES = (
    "nombre", "name", "lugar_pobl", "lugar", "servicio", "establecimiento",
    "titulo", "title", "label", "etiqueta", "municipio", "departamen",
    "comunidad", "aldea", "descripcion", "tipo_serv", "categoria",
)
_SMART_LABEL_SKIP = frozenset({"geom", "id", "gid", "objectid", "fid"})
_SMART_LABEL_TEXT_TYPES = frozenset({"text", "character varying", "varchar", "character"})


def resolve_smart_label_attribute(layer: LayerItem, cols: Dict[str, str]) -> Optional[str]:
    """Resuelve automáticamente el mejor atributo textual para etiquetar una capa de puntos."""
    if not cols:
        return None
    lower_map = {k.lower(): k for k in cols.keys()}

    if layer.labels and (layer.labels.attribute or "").strip():
        cand = layer.labels.attribute.strip().lower()
        if cand in lower_map:
            return lower_map[cand]

    for sf in (layer.search_fields or []):
        cand = (sf or "").strip().lower()
        if cand in lower_map and cand not in _SMART_LABEL_SKIP:
            return lower_map[cand]

    for cand in _SMART_LABEL_CANDIDATES:
        if cand in lower_map and cand not in _SMART_LABEL_SKIP:
            return lower_map[cand]

    for col_name, dtype in cols.items():
        if col_name.lower() in _SMART_LABEL_SKIP:
            continue
        if (dtype or "").lower() in _SMART_LABEL_TEXT_TYPES:
            return col_name

    return None


async def ensure_layers_bbox(conn: asyncpg.Connection, cfg: PortalConfig) -> bool:
    """Calcula en PostGIS el bbox EPSG:4326 de las capas que no tengan uno válido."""
    changed = False
    for layer in cfg.layers:
        if getattr(layer, "source_type", "geoserver") != "geoserver":
            continue
        if isinstance(layer.bbox, list) and len(layer.bbox) == 4 and all(
            isinstance(v, (int, float)) for v in layer.bbox
        ):
            continue
        try:
            table_name = validate_identifier(layer.geoserver_layer)
            cols = await get_table_columns(conn, table_name)
            if "geom" not in cols:
                continue
            row = await conn.fetchrow(
                f"""
                SELECT ST_XMin(ext) AS xmin, ST_YMin(ext) AS ymin,
                       ST_XMax(ext) AS xmax, ST_YMax(ext) AS ymax
                FROM (
                    SELECT ST_Extent(ST_Transform(geom, 4326)) AS ext
                    FROM public."{table_name}"
                    WHERE geom IS NOT NULL
                ) t
                """
            )
            if row and all(row[k] is not None for k in ("xmin", "ymin", "xmax", "ymax")):
                layer.bbox = [
                    round(float(row["xmin"]), 5),
                    round(float(row["ymin"]), 5),
                    round(float(row["xmax"]), 5),
                    round(float(row["ymax"]), 5),
                ]
                changed = True
        except Exception as exc:
            logger.warning("No se pudo calcular bbox para capa %s: %s", layer.id, exc)
    return changed


def parse_coordinate_query(query: str) -> Optional[Dict[str, Any]]:
    """Detecta si el texto ingresado representa una coordenada WGS84 o UTM 16N."""
    q = (query or "").strip()
    if not q:
        return None

    # Formato UTM explícito o numérico grande: ej "552000, 1618000" o "552000 E, 1618000 N"
    utm_match = re.match(
        r"^\s*([0-9]{5,7}(?:\.[0-9]+)?)\s*[eE]?\s*[,;\s]+\s*([0-9]{6,8}(?:\.[0-9]+)?)\s*[nN]?\s*$",
        q,
    )
    if utm_match:
        east = float(utm_match.group(1))
        north = float(utm_match.group(2))
        if 100000 <= east <= 900000 and 0 <= north <= 10000000:
            return {"type": "utm16n", "easting": east, "northing": north}

    # Formato WGS84 lat, lng: ej "14.6349, -90.5069"
    wgs_match = re.match(
        r"^\s*([-+]?[0-9]{1,2}(?:\.[0-9]+)?)\s*[,;\s]+\s*([-+]?[0-9]{1,3}(?:\.[0-9]+)?)\s*$",
        q,
    )
    if wgs_match:
        lat = float(wgs_match.group(1))
        lng = float(wgs_match.group(2))
        if -85.0 <= lat <= 85.0 and -180.0 <= lng <= 180.0:
            return {"type": "wgs84", "lat": lat, "lng": lng}

    return None


async def resolve_coordinate_query(conn: asyncpg.Connection, query: str) -> Optional[Dict[str, Any]]:
    """Convierte una consulta de coordenadas (WGS84 o UTM 16N) a WGS84 + UTM 16N."""
    parsed = parse_coordinate_query(query)
    if not parsed:
        return None

    if parsed["type"] == "wgs84":
        lat = parsed["lat"]
        lng = parsed["lng"]
        row = await conn.fetchrow(
            """
            SELECT ST_X(g) AS east, ST_Y(g) AS north
            FROM (SELECT ST_Transform(ST_SetSRID(ST_MakePoint($1, $2), 4326), 32616) AS g) s
            """,
            lng,
            lat,
        )
        east = round(float(row["east"]), 1) if row else None
        north = round(float(row["north"]), 1) if row else None
        return {
            "type": "coordinate",
            "crs": "WGS84",
            "lat": round(lat, 6),
            "lng": round(lng, 6),
            "easting": east,
            "northing": north,
            "label": f"Coordenada ({lat:.5f}, {lng:.5f})",
            "subtitle": f"UTM 16N: {int(round(east)):,} E, {int(round(north)):,} N" if east and north else "WGS84",
            "bbox": [lng - 0.015, lat - 0.015, lng + 0.015, lat + 0.015],
            "geometry": {"type": "Point", "coordinates": [lng, lat]},
        }

    east = parsed["easting"]
    north = parsed["northing"]
    row = await conn.fetchrow(
        """
        SELECT ST_Y(g) AS lat, ST_X(g) AS lng
        FROM (SELECT ST_Transform(ST_SetSRID(ST_MakePoint($1, $2), 32616), 4326) AS g) s
        """,
        east,
        north,
    )
    lat = round(float(row["lat"]), 6)
    lng = round(float(row["lng"]), 6)
    return {
        "type": "coordinate",
        "crs": "UTM16N",
        "lat": lat,
        "lng": lng,
        "easting": east,
        "northing": north,
        "label": f"UTM 16N ({int(round(east)):,} E, {int(round(north)):,} N)",
        "subtitle": f"WGS84: {lat:.5f}, {lng:.5f}",
        "bbox": [lng - 0.015, lat - 0.015, lng + 0.015, lat + 0.015],
        "geometry": {"type": "Point", "coordinates": [lng, lat]},
    }


def _extract_subtitle(props: Dict[str, Any], primary_field: str) -> str:
    """Construye un subtítulo contextual amigable para resultados del buscador."""
    candidates = ("departamento", "departamen", "municipio", "categoria", "tipo", "clase", "tipo_serv")
    parts = []
    for k in candidates:
        if k == primary_field:
            continue
        val = props.get(k)
        if val is not None and str(val).strip():
            parts.append(str(val).strip())
            if len(parts) >= 2:
                break
    return " · ".join(parts)


async def search_portal_entities(
    conn: asyncpg.Connection,
    cfg: PortalConfig,
    query: str,
    layer_filter: Optional[str] = None,
    limit: int = 20,
) -> Dict[str, Any]:
    """Búsqueda federada tolerante a tildes en PostGIS sobre capas configuradas."""
    q = (query or "").strip()
    coord_match = await resolve_coordinate_query(conn, q)

    if len(q) < 2 and not coord_match:
        return {"query": q, "coordinate_match": None, "results": []}

    target_layers = [
        l for l in cfg.layers
        if getattr(l, "source_type", "geoserver") == "geoserver" and l.search_fields
    ]
    if layer_filter:
        lf = layer_filter.strip().lower()
        target_layers = [l for l in target_layers if l.id.lower() == lf]

    # Priorizar capas visibles primero, pero buscar en todas las buscables si no se filtró
    target_layers.sort(key=lambda l: (0 if l.visible else 1, l.order))

    results: List[Dict[str, Any]] = []
    per_layer_limit = min(8, max(3, limit // max(1, min(len(target_layers), 4))))

    if len(q) >= 2:
        escaped_q = _escape_like(q)
        seen_keys = set()
        for layer in target_layers:
            try:
                table_name = validate_identifier(layer.geoserver_layer)
                cols = await get_table_columns(conn, table_name)
                valid_search_cols = [c for c in layer.search_fields if c in cols]
                if not valid_search_cols or "geom" not in cols:
                    continue

                attr_cols = [c for c in cols.keys() if c != "geom"]
                select_attrs = ", ".join([f'"{c}"' for c in attr_cols])
                where_parts = [
                    f'public.immutable_unaccent(LOWER(CAST("{c}" AS TEXT))) LIKE \'%\' || public.immutable_unaccent(LOWER($1)) || \'%\' ESCAPE \'\\\''
                    for c in valid_search_cols
                ]
                prefix_expr = " OR ".join([
                    f'public.immutable_unaccent(LOWER(CAST("{c}" AS TEXT))) LIKE public.immutable_unaccent(LOWER($1)) || \'%\' ESCAPE \'\\\''
                    for c in valid_search_cols
                ])

                sql = f"""
                    SELECT {select_attrs},
                           ST_AsGeoJSON(
                               CASE
                                   WHEN GeometryType(geom) IN ('POINT', 'MULTIPOINT')
                                   THEN ST_Transform(geom, 4326)
                                   ELSE ST_SimplifyPreserveTopology(ST_Transform(geom, 4326), 0.00015)
                               END
                           ) AS _geojson,
                           ST_XMin(ST_Transform(geom, 4326)) AS _xmin,
                           ST_YMin(ST_Transform(geom, 4326)) AS _ymin,
                           ST_XMax(ST_Transform(geom, 4326)) AS _xmax,
                           ST_YMax(ST_Transform(geom, 4326)) AS _ymax,
                           CASE WHEN ({prefix_expr}) THEN 0 ELSE 1 END AS _rank
                    FROM public."{table_name}"
                    WHERE geom IS NOT NULL AND ({" OR ".join(where_parts)})
                    ORDER BY _rank ASC, "{valid_search_cols[0]}" ASC
                    LIMIT $2
                """
                rows = await conn.fetch(sql, escaped_q, per_layer_limit)
                for r in rows:
                    row_dict = dict(r)
                    geojson_str = row_dict.pop("_geojson", None)
                    xmin = row_dict.pop("_xmin", None)
                    ymin = row_dict.pop("_ymin", None)
                    xmax = row_dict.pop("_xmax", None)
                    ymax = row_dict.pop("_ymax", None)
                    rank = row_dict.pop("_rank", 1)

                    primary_field = valid_search_cols[0]
                    label = ""
                    for sf in valid_search_cols:
                        if row_dict.get(sf) is not None and str(row_dict.get(sf)).strip():
                            label = str(row_dict[sf]).strip()
                            primary_field = sf
                            break
                    if not label:
                        label = layer.title

                    dedup_key = (layer.id, label.lower(), round(float(xmin or 0), 4), round(float(ymin or 0), 4))
                    if dedup_key in seen_keys:
                        continue
                    seen_keys.add(dedup_key)

                    geom_obj = json.loads(geojson_str) if (geojson_str and layer.allow_download) else None
                    bbox = (
                        [float(xmin), float(ymin), float(xmax), float(ymax)]
                        if None not in (xmin, ymin, xmax, ymax)
                        else None
                    )
                    results.append({
                        "layer_id": layer.id,
                        "layer_title": layer.title,
                        "group": layer.group,
                        "geometry_type": layer.geometry_type,
                        "label": label,
                        "subtitle": _extract_subtitle(row_dict, primary_field),
                        "rank": rank,
                        "_layer_order": layer.order,
                        "bbox": bbox,
                        "geometry": geom_obj,
                        "properties": _format_popup_attributes(row_dict, layer),
                    })
            except Exception as exc:
                logger.warning("Error buscando en capa %s: %s", layer.id, exc)

        # Búsqueda difusa complementaria con pg_trgm si faltan resultados y hay >= 3 caracteres
        if len(results) < limit and len(q) >= 3:
            for layer in target_layers:
                if len(results) >= limit:
                    break
                try:
                    table_name = validate_identifier(layer.geoserver_layer)
                    cols = await get_table_columns(conn, table_name)
                    valid_search_cols = [c for c in layer.search_fields if c in cols]
                    if not valid_search_cols or "geom" not in cols:
                        continue
                    attr_cols = [c for c in cols.keys() if c != "geom"]
                    select_attrs = ", ".join([f'"{c}"' for c in attr_cols])
                    sim_expr = "GREATEST(" + ", ".join([
                        f'similarity(public.immutable_unaccent(LOWER(CAST("{c}" AS TEXT))), public.immutable_unaccent(LOWER($1)))'
                        for c in valid_search_cols
                    ]) + ")" if len(valid_search_cols) > 1 else (
                        f'similarity(public.immutable_unaccent(LOWER(CAST("{valid_search_cols[0]}" AS TEXT))), public.immutable_unaccent(LOWER($1)))'
                    )
                    sql_trgm = f"""
                        SELECT {select_attrs},
                               ST_AsGeoJSON(
                                   CASE
                                       WHEN GeometryType(geom) IN ('POINT', 'MULTIPOINT')
                                       THEN ST_Transform(geom, 4326)
                                       ELSE ST_SimplifyPreserveTopology(ST_Transform(geom, 4326), 0.00015)
                                   END
                               ) AS _geojson,
                               ST_XMin(ST_Transform(geom, 4326)) AS _xmin,
                               ST_YMin(ST_Transform(geom, 4326)) AS _ymin,
                               ST_XMax(ST_Transform(geom, 4326)) AS _xmax,
                               ST_YMax(ST_Transform(geom, 4326)) AS _ymax,
                               ({sim_expr}) AS _sim
                        FROM public."{table_name}"
                        WHERE geom IS NOT NULL AND ({sim_expr}) > 0.35
                        ORDER BY _sim DESC
                        LIMIT $2
                    """
                    trgm_rows = await conn.fetch(sql_trgm, q, min(4, limit - len(results)))
                    for r in trgm_rows:
                        row_dict = dict(r)
                        geojson_str = row_dict.pop("_geojson", None)
                        xmin = row_dict.pop("_xmin", None)
                        ymin = row_dict.pop("_ymin", None)
                        xmax = row_dict.pop("_xmax", None)
                        ymax = row_dict.pop("_ymax", None)
                        row_dict.pop("_sim", None)
                        primary_field = valid_search_cols[0]
                        label = str(row_dict.get(primary_field) or layer.title).strip()
                        dedup_key = (layer.id, label.lower(), round(float(xmin or 0), 4), round(float(ymin or 0), 4))
                        if dedup_key in seen_keys:
                            continue
                        seen_keys.add(dedup_key)
                        geom_obj = json.loads(geojson_str) if (geojson_str and layer.allow_download) else None
                        bbox = (
                            [float(xmin), float(ymin), float(xmax), float(ymax)]
                            if None not in (xmin, ymin, xmax, ymax)
                            else None
                        )
                        results.append({
                            "layer_id": layer.id,
                            "layer_title": layer.title,
                            "group": layer.group,
                            "geometry_type": layer.geometry_type,
                            "label": label,
                            "subtitle": _extract_subtitle(row_dict, primary_field),
                            "rank": 2,
                            "_layer_order": layer.order,
                            "bbox": bbox,
                            "geometry": geom_obj,
                            "properties": _format_popup_attributes(row_dict, layer),
                        })
                except Exception:
                    pass

    results.sort(key=lambda item: (item.get("rank", 1), item.get("_layer_order", 0), item.get("label", "")))
    trimmed = results[:limit]
    for item in trimmed:
        item.pop("_layer_order", None)
    return {
        "query": q,
        "coordinate_match": coord_match,
        "results": trimmed,
    }


def _format_popup_attributes(raw_props: Dict[str, Any], layer: LayerItem) -> List[Dict[str, Any]]:
    """Filtra, ordena y asigna alias amigables a los atributos de un elemento."""
    aliases = layer.popup_fields or {}
    hidden = set(h.lower() for h in (layer.hidden_popup_fields or []))
    # Siempre ocultar id/gid técnicos a menos que tengan alias explícito
    default_tech = {"id", "gid"}
    order_list = list(layer.popup_field_order or [])

    keys = [k for k in raw_props.keys() if k != "geom"]
    ordered_keys = [k for k in order_list if k in raw_props]
    for k in keys:
        if k not in ordered_keys:
            ordered_keys.append(k)

    formatted: List[Dict[str, Any]] = []
    for k in ordered_keys:
        kl = k.lower()
        if kl in hidden and k not in aliases:
            continue
        if kl in default_tech and k not in aliases:
            continue
        val = raw_props[k]
        if val is None or str(val).strip() == "":
            continue
        label = aliases.get(k) or k.replace("_", " ").capitalize()
        formatted.append({
            "field": k,
            "label": label,
            "value": val,
        })
    return formatted


async def identify_at_point(
    conn: asyncpg.Connection,
    cfg: PortalConfig,
    lat: float,
    lng: float,
    zoom: int = 10,
    active_layer_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """Identifica elementos en todas las capas visibles bajo (lat, lng) usando PostGIS."""
    if active_layer_ids is not None:
        active_set = {lid.strip().lower() for lid in active_layer_ids if lid.strip()}
        target_layers = [
            l for l in cfg.layers
            if getattr(l, "source_type", "geoserver") == "geoserver" and l.id.lower() in active_set
        ]
    else:
        target_layers = [
            l for l in cfg.layers
            if getattr(l, "source_type", "geoserver") == "geoserver" and l.visible
        ]

    target_layers.sort(key=lambda l: l.order)
    if not target_layers:
        return []

    # Tolerancia adaptativa en metros según nivel de zoom
    clamped_zoom = max(1, min(22, int(zoom)))
    cos_lat = max(0.2, math.cos(math.radians(lat)))
    meters_per_px = 156543.03392 * cos_lat / (2 ** clamped_zoom)
    tolerance_m = max(12.0, min(4500.0, meters_per_px * 12.0))

    findings: List[Dict[str, Any]] = []
    for layer in target_layers:
        # Respetar rango de zoom de la capa si fue configurado
        if layer.min_zoom is not None and clamped_zoom < layer.min_zoom:
            continue
        if layer.max_zoom is not None and clamped_zoom > layer.max_zoom:
            continue

        try:
            table_name = validate_identifier(layer.geoserver_layer)
            cols = await get_table_columns(conn, table_name)
            if "geom" not in cols:
                continue

            table_srid = await _get_table_srid(conn, table_name)
            attr_cols = [c for c in cols.keys() if c != "geom"]
            select_attrs = ", ".join([f'"{c}"' for c in attr_cols])
            geom_lower = layer.geometry_type.lower()

            if "polygon" in geom_lower:
                where_clause = "ST_Intersects(geom, pt.g)"
                order_clause = "ST_Area(geom) ASC"
            elif table_srid == 4326:
                where_clause = "ST_DWithin(geom::geography, ST_SetSRID(ST_MakePoint($1, $2), 4326)::geography, $3)"
                order_clause = "ST_Distance(geom::geography, ST_SetSRID(ST_MakePoint($1, $2), 4326)::geography) ASC"
            else:
                where_clause = "ST_DWithin(geom, pt.g, $3)"
                order_clause = "ST_Distance(geom, pt.g) ASC"

            sql = f"""
                WITH pt AS (
                    SELECT ST_Transform(ST_SetSRID(ST_MakePoint($1, $2), 4326), {int(table_srid)}) AS g
                )
                SELECT {select_attrs},
                       ST_AsGeoJSON(
                           CASE
                               WHEN GeometryType(geom) IN ('POINT', 'MULTIPOINT')
                               THEN ST_Transform(geom, 4326)
                               ELSE ST_SimplifyPreserveTopology(ST_Transform(geom, 4326), 0.0001)
                           END
                       ) AS _geojson,
                       ST_XMin(ST_Transform(geom, 4326)) AS _xmin,
                       ST_YMin(ST_Transform(geom, 4326)) AS _ymin,
                       ST_XMax(ST_Transform(geom, 4326)) AS _xmax,
                       ST_YMax(ST_Transform(geom, 4326)) AS _ymax
                FROM public."{table_name}", pt
                WHERE geom IS NOT NULL AND {where_clause}
                ORDER BY {order_clause}
                LIMIT 5
            """
            if "polygon" in geom_lower:
                rows = await conn.fetch(sql, lng, lat)
            else:
                rows = await conn.fetch(sql, lng, lat, tolerance_m)

            if not rows:
                continue

            features = []
            for r in rows:
                row_dict = dict(r)
                geojson_str = row_dict.pop("_geojson", None)
                xmin = row_dict.pop("_xmin", None)
                ymin = row_dict.pop("_ymin", None)
                xmax = row_dict.pop("_xmax", None)
                ymax = row_dict.pop("_ymax", None)
                features.append({
                    "attributes": _format_popup_attributes(row_dict, layer),
                    "geometry": json.loads(geojson_str) if (geojson_str and layer.allow_download) else None,
                    "bbox": (
                        [float(xmin), float(ymin), float(xmax), float(ymax)]
                        if None not in (xmin, ymin, xmax, ymax)
                        else None
                    ),
                })

            findings.append({
                "layer_id": layer.id,
                "layer_title": layer.title,
                "group": layer.group,
                "geometry_type": layer.geometry_type,
                "source": layer.source,
                "updated_year": layer.updated_year,
                "features": features,
            })
        except Exception as exc:
            logger.warning("Error en identify para capa %s: %s", layer.id, exc)

    return findings


async def compute_field_stats_and_breaks(
    conn: asyncpg.Connection,
    table_name: str,
    field_name: str,
    method: str = "equal_interval",
    num_classes: int = 5,
) -> Dict[str, Any]:
    """Calcula estadísticas y cortes (cuantiles o intervalos iguales) en PostGIS."""
    clean_layer = validate_identifier(table_name)
    clean_field = validate_identifier(field_name)
    classes = max(2, min(9, int(num_classes)))

    cols = await get_table_columns(conn, clean_layer)
    if clean_field not in cols:
        return {"type": "unknown", "error": f"Campo '{clean_field}' no existe en '{clean_layer}'."}

    pg_type = cols[clean_field]
    is_numeric = pg_type in NUMERIC_PG_TYPES

    if is_numeric:
        stats = await conn.fetchrow(
            f"""
            SELECT MIN("{clean_field}")::double precision AS min_val,
                   MAX("{clean_field}")::double precision AS max_val,
                   COUNT(DISTINCT "{clean_field}") AS distinct_count
            FROM public."{clean_layer}"
            WHERE "{clean_field}" IS NOT NULL
            """
        )
        min_val = float(stats["min_val"]) if stats["min_val"] is not None else 0.0
        max_val = float(stats["max_val"]) if stats["max_val"] is not None else 0.0
        distinct_count = int(stats["distinct_count"] or 0)

        breaks: List[float] = []
        if max_val <= min_val or distinct_count <= 1:
            breaks = [min_val, max_val]
        elif method == "quantile":
            probs = [i / classes for i in range(classes + 1)]
            q_row = await conn.fetchrow(
                f"""
                SELECT percentile_cont($1::double precision[])
                       WITHIN GROUP (ORDER BY "{clean_field}"::double precision) AS qs
                FROM public."{clean_layer}"
                WHERE "{clean_field}" IS NOT NULL
                """,
                probs,
            )
            raw_breaks = [round(float(x), 2) for x in (q_row["qs"] or [])]
            # Eliminar cortes duplicados consecutivos por empates de valores
            for b in raw_breaks:
                if not breaks or b > breaks[-1]:
                    breaks.append(b)
            if len(breaks) < 2:
                breaks = [min_val, max_val]
        else:
            step = (max_val - min_val) / classes
            breaks = [round(min_val + i * step, 2) for i in range(classes + 1)]
            breaks[0] = round(min_val, 2)
            breaks[-1] = round(max_val, 2)

        ranges = []
        for idx in range(len(breaks) - 1):
            r_min = breaks[idx]
            r_max = breaks[idx + 1]
            ranges.append({
                "min": r_min,
                "max": r_max,
                "label": f"{r_min:,.2f} – {r_max:,.2f}" if (r_min % 1 or r_max % 1) else f"{int(r_min):,} – {int(r_max):,}",
            })

        distinct_rows = await conn.fetch(
            f"""
            SELECT CAST("{clean_field}" AS TEXT) AS val, COUNT(*) AS count
            FROM public."{clean_layer}"
            WHERE "{clean_field}" IS NOT NULL
            GROUP BY CAST("{clean_field}" AS TEXT)
            ORDER BY count DESC, val ASC
            LIMIT 50
            """
        )

        return {
            "type": "numeric",
            "method": method,
            "min": min_val,
            "max": max_val,
            "distinct_count": distinct_count,
            "ranges": ranges,
            "values": [{"value": r["val"], "count": int(r["count"])} for r in distinct_rows],
        }

    rows = await conn.fetch(
        f"""
        SELECT CAST("{clean_field}" AS TEXT) AS val, COUNT(*) AS count
        FROM public."{clean_layer}"
        WHERE "{clean_field}" IS NOT NULL AND TRIM(CAST("{clean_field}" AS TEXT)) <> ''
        GROUP BY CAST("{clean_field}" AS TEXT)
        ORDER BY count DESC, val ASC
        LIMIT 50
        """
    )
    return {
        "type": "string",
        "values": [{"value": r["val"], "count": int(r["count"])} for r in rows],
    }


def _make_unique_dbf_names(field_names: List[str]) -> List[str]:
    used = set()
    out: List[str] = []
    for raw in field_names:
        cand = raw[:10]
        if cand.lower() in used:
            idx = 1
            while True:
                suffix = f"_{idx}"
                alt = f"{raw[:10 - len(suffix)]}{suffix}"
                if alt.lower() not in used:
                    cand = alt
                    break
                idx += 1
        used.add(cand.lower())
        out.append(cand)
    return out


def _build_shapefile_zip_sync(
    table_name: str,
    geom_type: str,
    field_names: List[str],
    rows: List[Tuple[Any, ...]],
) -> bytes:
    """Genera un archivo Shapefile ZIP válido en memoria a partir de GeoJSONs extraídos de PostGIS."""
    from shapely.geometry import shape

    with tempfile.TemporaryDirectory() as tmp_dir:
        base = Path(tmp_dir) / table_name
        w = shapefile.Writer(str(base), encoding="utf-8")
        dbf_names = _make_unique_dbf_names(field_names)
        col_specs: List[Tuple[str, int, int]] = []
        for idx, dbf_name in enumerate(dbf_names):
            samples = [r[idx + 1] for r in rows if r[idx + 1] is not None][:200]
            if samples and all(isinstance(v, bool) for v in samples):
                w.field(dbf_name, "L", size=1)
                col_specs.append(("L", 1, 0))
            elif samples and all(isinstance(v, int) and not isinstance(v, bool) for v in samples):
                w.field(dbf_name, "N", size=18, decimal=0)
                col_specs.append(("N", 18, 0))
            elif samples and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in samples):
                w.field(dbf_name, "F", size=18, decimal=4)
                col_specs.append(("F", 18, 4))
            else:
                w.field(dbf_name, "C", size=120)
                col_specs.append(("C", 120, 0))

        for row in rows:
            geojson_str = row[0]
            if not geojson_str:
                continue
            attrs = []
            for v, (ftype, _, _) in zip(row[1:], col_specs):
                if v is None:
                    attrs.append(None if ftype in ("N", "F", "L") else "")
                elif ftype == "L":
                    attrs.append(bool(v))
                elif ftype == "N":
                    attrs.append(int(v))
                elif ftype == "F":
                    attrs.append(float(v))
                else:
                    attrs.append(str(v)[:120])

            geom = shape(json.loads(geojson_str))
            gtype = geom.geom_type.lower()
            if gtype == "multipoint":
                w.multipoint([[pt.x, pt.y] for pt in geom.geoms])
            elif "point" in gtype:
                w.point(geom.x, geom.y)
            elif "line" in gtype:
                parts = [list(g.coords) for g in geom.geoms] if gtype == "multilinestring" else [list(geom.coords)]
                w.line(parts)
            else:
                polys = list(geom.geoms) if gtype == "multipolygon" else [geom]
                rings = []
                for p in polys:
                    rings.append(list(p.exterior.coords))
                    for interior in p.interiors:
                        rings.append(list(interior.coords))
                w.poly(rings)
            w.record(*attrs)
        w.close()

        (Path(tmp_dir) / f"{table_name}.prj").write_text(UTM16N_PRJ, encoding="utf-8")

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for ext in (".shp", ".shx", ".dbf", ".prj", ".cpg"):
                fpath = Path(tmp_dir) / f"{table_name}{ext}"
                if fpath.exists():
                    zf.write(fpath, arcname=fpath.name)
        return buf.getvalue()


async def export_layer_data(
    conn: asyncpg.Connection,
    layer: LayerItem,
    fmt: str,
) -> Tuple[bytes, str, str]:
    """Exporta una capa desde PostGIS en CSV (BOM UTF-8), GeoJSON (4326) o Shapefile ZIP."""
    table_name = validate_identifier(layer.geoserver_layer)
    cols = await get_table_columns(conn, table_name)
    if not cols:
        raise ValueError(f"La tabla '{table_name}' no existe en PostGIS.")

    aliases = layer.popup_fields or {}
    hidden = {h.lower() for h in (layer.hidden_popup_fields or [])}
    attr_cols = [
        c for c in cols.keys()
        if c != "geom" and ((c.lower() not in hidden and c.lower() not in ("id", "gid")) or c in aliases)
    ]
    if not attr_cols:
        attr_cols = [c for c in cols.keys() if c != "geom"]

    select_attrs = ", ".join([f'"{c}"' for c in attr_cols])
    fmt_clean = fmt.strip().lower()

    if fmt_clean == "csv":
        is_point = "point" in layer.geometry_type.lower() and "geom" in cols
        extra_coords = (
            ", ROUND(ST_Y(ST_Transform(geom, 4326))::numeric, 6) AS _lat"
            ", ROUND(ST_X(ST_Transform(geom, 4326))::numeric, 6) AS _lng"
            if is_point
            else ""
        )
        rows = await conn.fetch(
            f'SELECT {select_attrs}{extra_coords} FROM public."{table_name}"'
        )
        sio = io.StringIO()
        writer = csv.writer(sio)
        headers = [aliases.get(c, c) for c in attr_cols]
        if is_point:
            headers.extend(["Latitud (WGS84)", "Longitud (WGS84)"])
        writer.writerow(headers)
        for r in rows:
            line = [r[c] if r[c] is not None else "" for c in attr_cols]
            if is_point:
                line.extend([r["_lat"], r["_lng"]])
            writer.writerow(line)
        payload = b"\xef\xbb\xbf" + sio.getvalue().encode("utf-8")
        return payload, "text/csv; charset=utf-8", f"{layer.id}.csv"

    if fmt_clean == "geojson":
        rows = await conn.fetch(
            f"""
            SELECT ST_AsGeoJSON(ST_Transform(geom, 4326)) AS _geom, {select_attrs}
            FROM public."{table_name}"
            WHERE geom IS NOT NULL
            """
        )
        features = []
        for r in rows:
            props = {c: r[c] for c in attr_cols}
            features.append({
                "type": "Feature",
                "geometry": json.loads(r["_geom"]),
                "properties": props,
            })
        fc = {
            "type": "FeatureCollection",
            "name": layer.id,
            "features": features,
        }
        payload = json.dumps(fc, ensure_ascii=False, default=str).encode("utf-8")
        return payload, "application/geo+json; charset=utf-8", f"{layer.id}.geojson"

    if fmt_clean == "shp":
        rows = await conn.fetch(
            f"""
            SELECT ST_AsGeoJSON(ST_Transform(geom, 32616)) AS _geom, {select_attrs}
            FROM public."{table_name}"
            WHERE geom IS NOT NULL
            """
        )
        raw_rows = [tuple([r["_geom"]] + [r[c] for c in attr_cols]) for r in rows]
        import asyncio
        payload = await asyncio.to_thread(
            _build_shapefile_zip_sync, table_name, layer.geometry_type, attr_cols, raw_rows
        )
        return payload, "application/zip", f"{layer.id}.zip"

    raise ValueError(f"Formato de exportación no soportado: {fmt}")


async def list_postgis_layers(conn: asyncpg.Connection) -> List[Dict[str, Any]]:
    """Lista las capas espaciales disponibles en el esquema public de PostGIS."""
    rows = await conn.fetch(
        """
        SELECT f_table_name AS name, type AS geometry_type, srid
        FROM geometry_columns
        WHERE f_table_schema = 'public'
        ORDER BY f_table_name ASC
        """
    )
    return [
        {
            "name": r["name"],
            "geometry_type": r["geometry_type"],
            "srid": r["srid"],
        }
        for r in rows
    ]


async def get_postgis_layer_metadata(conn: asyncpg.Connection, layer_name: str) -> Dict[str, Any]:
    """Obtiene metadatos reales (geometría, bbox en 4326 y campos) directamente desde PostGIS."""
    simple = validate_identifier(layer_name)
    geom_row = await conn.fetchrow(
        """
        SELECT type
        FROM geometry_columns
        WHERE f_table_schema = 'public' AND f_table_name = $1
        LIMIT 1
        """,
        simple,
    )
    raw_type = (geom_row["type"] if geom_row else "POLYGON").lower()
    if "point" in raw_type:
        geometry_type = "Point"
    elif "line" in raw_type:
        geometry_type = "LineString"
    else:
        geometry_type = "Polygon"

    cols = await get_table_columns(conn, simple)
    fields = [
        {"name": col, "type": dtype}
        for col, dtype in cols.items()
        if col not in ("gid", "geom")
    ]

    bbox = None
    if "geom" in cols:
        ext = await conn.fetchrow(
            f"""
            SELECT ST_XMin(e) AS xmin, ST_YMin(e) AS ymin,
                   ST_XMax(e) AS xmax, ST_YMax(e) AS ymax
            FROM (
                SELECT ST_Extent(ST_Transform(geom, 4326)) AS e
                FROM public."{simple}"
                WHERE geom IS NOT NULL
            ) t
            """
        )
        if ext and all(ext[k] is not None for k in ("xmin", "ymin", "xmax", "ymax")):
            bbox = [round(float(ext["xmin"]), 5), round(float(ext["ymin"]), 5), round(float(ext["xmax"]), 5), round(float(ext["ymax"]), 5)]

    return {
        "id": simple,
        "title": simple.replace("_", " ").title(),
        "geoserver_layer": f"INE:{simple}",
        "geometry_type": geometry_type,
        "bbox": bbox,
        "fields": fields,
        "default_style": f"style_{simple}",
    }
