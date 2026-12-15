"""Cliente de integración con GeoServer REST API y WFS DescribeFeatureType.
Permite publicar y asignar estilos SLD, limpiar borradores, listar capas y descubrir atributos.
"""

import logging
import os
import urllib.parse
from typing import Any, Dict, List, Optional

import httpx
from dotenv import load_dotenv

import sld_builder

load_dotenv()

logger = logging.getLogger("geoportal.geoserver")

GEOSERVER_ENABLED = os.getenv("GEOSERVER_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off")
GEOSERVER_URL = os.getenv("GEOSERVER_URL", "http://localhost:8080/geoserver").rstrip("/")
GEOSERVER_USER = os.getenv("GEOSERVER_USER", "admin")
GEOSERVER_PASSWORD = os.getenv("GEOSERVER_PASSWORD") or ""
if GEOSERVER_ENABLED and not GEOSERVER_PASSWORD:
    raise RuntimeError("Variable de entorno GEOSERVER_PASSWORD requerida cuando GEOSERVER_ENABLED=true.")
GEOSERVER_WORKSPACE = os.getenv("GEOSERVER_WORKSPACE", "INE")


def get_auth_tuple() -> tuple:
    return (GEOSERVER_USER, GEOSERVER_PASSWORD)


def _q(val: str) -> str:
    return urllib.parse.quote((val or "").strip(), safe="")


def _is_trusted_geoserver_href(href: Optional[str]) -> bool:
    if not href:
        return False
    base = urllib.parse.urlsplit(GEOSERVER_URL)
    target = urllib.parse.urlsplit(href)
    return (
        target.scheme == base.scheme
        and target.netloc == base.netloc
        and target.path.startswith(base.path.rstrip("/") + "/")
    )


async def ensure_workspace(client: httpx.AsyncClient, workspace: str = GEOSERVER_WORKSPACE) -> bool:
    """Verifica si el workspace existe en GeoServer; si no, lo crea."""
    url = f"{GEOSERVER_URL}/rest/workspaces/{_q(workspace)}.json"
    resp = await client.get(url, auth=get_auth_tuple(), timeout=8.0)
    if resp.status_code == 200:
        return True

    create_url = f"{GEOSERVER_URL}/rest/workspaces"
    payload = {"workspace": {"name": workspace}}
    res = await client.post(create_url, json=payload, auth=get_auth_tuple(), timeout=8.0)
    return res.status_code in (200, 201)


async def publish_or_update_style(
    client: httpx.AsyncClient,
    style_name: str,
    sld_xml: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> bool:
    """Publica o actualiza un estilo SLD en el workspace de GeoServer previa validación estructural."""
    sld_builder.validate_sld_xml(sld_xml, raise_on_error=True)
    ws_q = _q(workspace)
    st_q = _q(style_name)
    base_url = f"{GEOSERVER_URL}/rest/workspaces/{ws_q}/styles"
    check_url = f"{base_url}/{st_q}.json"

    headers = {"Content-Type": "application/vnd.ogc.sld+xml"}
    check_resp = await client.get(check_url, auth=get_auth_tuple(), timeout=8.0)

    if check_resp.status_code == 200:
        put_url = f"{base_url}/{st_q}"
        put_resp = await client.put(put_url, content=sld_xml.encode("utf-8"), headers=headers, auth=get_auth_tuple(), timeout=8.0)
        if put_resp.status_code not in (200, 201):
            logger.error("Error actualizando estilo %s: %s", style_name, put_resp.text)
            return False
        return True

    post_url = f"{base_url}?name={st_q}"
    post_resp = await client.post(post_url, content=sld_xml.encode("utf-8"), headers=headers, auth=get_auth_tuple(), timeout=8.0)
    if post_resp.status_code not in (200, 201):
        logger.error("Error creando estilo %s: %s", style_name, post_resp.text)
        return False
    return True


async def delete_style(
    client: httpx.AsyncClient,
    style_name: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> bool:
    """Elimina un estilo SLD de GeoServer."""
    try:
        url = f"{GEOSERVER_URL}/rest/workspaces/{_q(workspace)}/styles/{_q(style_name)}?purge=true"
        resp = await client.delete(url, auth=get_auth_tuple(), timeout=8.0)
        return resp.status_code in (200, 204, 404)
    except Exception as exc:
        logger.warning("No se pudo eliminar estilo %s: %s", style_name, exc)
        return False


async def cleanup_draft_styles(
    client: httpx.AsyncClient,
    user_id: Optional[int] = None,
    workspace: str = GEOSERVER_WORKSPACE,
) -> int:
    """Limpia estilos temporales __draft_* en GeoServer (todos o los de un user_id específico)."""
    removed = 0
    try:
        url = f"{GEOSERVER_URL}/rest/workspaces/{_q(workspace)}/styles.json"
        resp = await client.get(url, auth=get_auth_tuple(), timeout=8.0)
        if resp.status_code != 200:
            return 0
        raw_styles = resp.json().get("styles", {}).get("style", [])
        if isinstance(raw_styles, dict):
            raw_styles = [raw_styles]
        suffix = f"_{user_id}" if user_id is not None else None
        for st in raw_styles:
            name = st.get("name", "")
            if not name.startswith("__draft_"):
                continue
            if suffix and not name.endswith(suffix):
                continue
            if await delete_style(client, name, workspace=workspace):
                removed += 1
    except Exception as exc:
        logger.warning("Limpieza de estilos draft omitida: %s", exc)
    return removed


async def assign_style_to_layer(
    client: httpx.AsyncClient,
    layer_name: str,
    style_name: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> bool:
    """Asigna un estilo como predeterminado para una capa en GeoServer."""
    if ":" in (layer_name or ""):
        target_ws, simple_layer_name = layer_name.split(":", 1)
    else:
        target_ws, simple_layer_name = workspace, layer_name
    url = f"{GEOSERVER_URL}/rest/layers/{_q(target_ws)}:{_q(simple_layer_name)}"

    payload = {
        "layer": {
            "defaultStyle": {
                "name": style_name,
                "workspace": workspace,
            }
        }
    }

    resp = await client.put(url, json=payload, auth=get_auth_tuple(), timeout=8.0)
    if resp.status_code not in (200, 201):
        logger.error("Error asignando estilo %s a capa %s: %s", style_name, layer_name, resp.text)
        return False
    return True


async def get_geoserver_layers(client: httpx.AsyncClient, workspace: str = GEOSERVER_WORKSPACE) -> List[Dict[str, Any]]:
    """Obtiene la lista de capas disponibles en el workspace de GeoServer."""
    url = f"{GEOSERVER_URL}/rest/workspaces/{_q(workspace)}/layers.json"
    resp = await client.get(url, auth=get_auth_tuple(), timeout=8.0)
    if resp.status_code != 200:
        logger.error("Error consultando capas de GeoServer: %s", resp.text)
        return []

    data = resp.json()
    layers = data.get("layers", {}).get("layer", [])
    if isinstance(layers, dict):
        layers = [layers]
    return layers


async def describe_layer_feature_type(
    client: httpx.AsyncClient,
    layer_name: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> List[Dict[str, str]]:
    """Consulta WFS DescribeFeatureType para extraer los campos y tipos de datos."""
    meta = await get_layer_metadata(client, layer_name, workspace)
    return meta.get("fields", [])


async def style_exists(
    client: httpx.AsyncClient,
    style_name: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> bool:
    """Verifica si un estilo ya existe en el workspace de GeoServer."""
    url = f"{GEOSERVER_URL}/rest/workspaces/{_q(workspace)}/styles/{_q(style_name)}.json"
    resp = await client.get(url, auth=get_auth_tuple(), timeout=8.0)
    return resp.status_code == 200


async def get_style_sld(
    client: httpx.AsyncClient,
    style_name: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> Optional[str]:
    """Obtiene el XML SLD publicado en GeoServer para un estilo, o None si no existe."""
    try:
        url = f"{GEOSERVER_URL}/rest/workspaces/{_q(workspace)}/styles/{_q(style_name)}.sld"
        resp = await client.get(url, auth=get_auth_tuple(), timeout=8.0)
        if resp.status_code == 200 and resp.text.lstrip().startswith("<"):
            return resp.text
    except Exception as exc:
        logger.debug("No se pudo leer SLD %s desde GeoServer: %s", style_name, exc)
    return None


async def reset_catalog(client: httpx.AsyncClient) -> bool:
    """Ejecuta POST /rest/reset en GeoServer para limpiar caché de estilos/catálogo."""
    try:
        resp = await client.post(f"{GEOSERVER_URL}/rest/reset", auth=get_auth_tuple(), timeout=8.0)
        return resp.status_code in (200, 204)
    except Exception as exc:
        logger.warning("Error ejecutando /rest/reset en GeoServer: %s", exc)
        return False


async def get_layer_metadata(
    client: httpx.AsyncClient,
    layer_name: str,
    workspace: str = GEOSERVER_WORKSPACE,
) -> Dict[str, Any]:
    """Obtiene metadatos completos de una capa en GeoServer."""
    simple_layer = layer_name.split(":")[-1]
    geometry_type = "Polygon"
    fields: List[Dict[str, str]] = []
    bbox: Optional[List[float]] = None
    title = simple_layer.replace("_", " ").title()
    default_style = None

    try:
        layer_url = f"{GEOSERVER_URL}/rest/workspaces/{workspace}/layers/{simple_layer}.json"
        l_resp = await client.get(layer_url, auth=get_auth_tuple(), timeout=10.0)
        if l_resp.status_code == 200:
            layer_json = l_resp.json().get("layer", {})
            ds_style = layer_json.get("defaultStyle", {})
            if isinstance(ds_style, dict):
                default_style = ds_style.get("name")
            res_href = layer_json.get("resource", {}).get("href")
            if _is_trusted_geoserver_href(res_href):
                ft_resp = await client.get(res_href, auth=get_auth_tuple(), timeout=10.0)
                if ft_resp.status_code == 200:
                    ft = ft_resp.json().get("featureType", {})
                    if ft.get("title"):
                        title = ft["title"]
                    ll_box = ft.get("latLonBoundingBox", {})
                    if all(k in ll_box for k in ("minx", "miny", "maxx", "maxy")):
                        bbox = [
                            float(ll_box["minx"]),
                            float(ll_box["miny"]),
                            float(ll_box["maxx"]),
                            float(ll_box["maxy"]),
                        ]
    except Exception as e:
        logger.warning("Error consultando REST metadata para %s: %s", layer_name, e)

    wfs_url = (
        f"{GEOSERVER_URL}/{workspace}/wfs?service=WFS&version=1.1.0&request=DescribeFeatureType"
        f"&typeName={workspace}:{simple_layer}&outputFormat=application/json"
    )
    try:
        resp = await client.get(wfs_url, auth=get_auth_tuple(), timeout=10.0)
        if resp.status_code == 200:
            data = resp.json()
            ft = data.get("featureTypes", [{}])[0]
            props = ft.get("properties", [])
            for p in props:
                name = p.get("name")
                raw_type = p.get("type", "")
                ptype = raw_type.split(":")[-1]
                if "gml:" in raw_type or "Geometry" in ptype:
                    low = ptype.lower()
                    if "point" in low:
                        geometry_type = "Point"
                    elif "line" in low or "curve" in low:
                        geometry_type = "LineString"
                    elif "polygon" in low or "surface" in low:
                        geometry_type = "Polygon"
                else:
                    fields.append({"name": name, "type": ptype})
    except Exception as e:
        logger.warning("Error describiendo campos WFS para %s: %s", layer_name, e)

    return {
        "id": simple_layer.lower(),
        "title": title,
        "geoserver_layer": f"{workspace}:{simple_layer}",
        "geometry_type": geometry_type,
        "bbox": bbox,
        "fields": fields,
        "default_style": default_style,
    }


_SENSITIVE_PARAM_TOKENS = ("pass", "pwd", "secret", "token", "credential")


def _sanitize_connection_params(entries: Any) -> Dict[str, str]:
    """Convierte connectionParameters.entry de GeoServer a dict omitiendo secretos."""
    if not entries:
        return {}
    if isinstance(entries, dict):
        entries = [entries]
    if not isinstance(entries, list):
        return {}

    sanitized: Dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("@key") or "").strip()
        if not key:
            continue
        low_key = key.lower()
        if any(tok in low_key for tok in _SENSITIVE_PARAM_TOKENS):
            continue
        val = entry.get("$")
        if val is not None:
            sanitized[key] = str(val)
    return sanitized


def classify_geoserver_store(
    *,
    layer_type: Optional[str],
    resource_class: Optional[str],
    store_class: Optional[str],
    store_name: Optional[str],
    store_type: Optional[str],
    native_name: Optional[str],
    params: Optional[Dict[str, str]] = None,
    store_url: Optional[str] = None,
    capabilities_url: Optional[str] = None,
    srs: Optional[str] = None,
) -> Dict[str, Any]:
    """Clasifica la naturaleza y fuente técnica de una capa a partir del almacén GeoServer."""
    params = params or {}
    native = native_name or ""
    connection: Optional[Dict[str, str]] = None

    if store_class == "wmsStore" or resource_class == "wmsLayer":
        nature = "WMS externo (Cascada)"
        protocol = "WMS (GeoServer)"
        base_url = capabilities_url or store_url or store_name or ""
        source_detail = f"{base_url} · capa remota: {native}" if native and base_url else (base_url or native)
    elif store_class == "wmtsStore" or resource_class == "wmtsLayer":
        nature = "WMTS externo (Cascada)"
        protocol = "WMTS (GeoServer)"
        base_url = capabilities_url or store_url or store_name or ""
        source_detail = f"{base_url} · capa remota: {native}" if native and base_url else (base_url or native)
    elif store_class == "coverageStore" or resource_class == "coverage":
        nature = f"Ráster ({store_type or 'Coverage'})"
        protocol = "WMS / WCS (GeoServer)"
        base = store_url or store_name or ""
        source_detail = f"{base} · {native}" if native and base else (base or native)
    else:
        dbtype = (params.get("dbtype") or "").lower()
        stype = (store_type or "").lower()
        url_param = params.get("url") or params.get("WFSDataStoreFactory:GET_CAPABILITIES_URL") or store_url or ""

        if "wfs" in stype or "WFSDataStoreFactory:GET_CAPABILITIES_URL" in params:
            nature = "WFS externo (Cascada)"
            protocol = "WFS → WMS/WFS (GeoServer)"
            source_detail = f"{url_param} · featureType: {native}" if native and url_param else (url_param or native)
        elif "postgis" in dbtype or "postgis" in stype or "postgres" in stype:
            host = params.get("host", "localhost")
            port = str(params.get("port", "5432"))
            database = params.get("database", "")
            schema = params.get("schema", "public")
            nature = "PostgreSQL / PostGIS"
            protocol = "WMS / WFS (GeoServer) + PostGIS"
            source_detail = f"{host}:{port} / BD: {database} · tabla: {schema}.{native}"
            connection = {
                "host": host,
                "port": port,
                "database": database,
                "schema": schema,
                "table": native,
            }
        elif "shapefile" in stype or url_param.lower().endswith(".shp") or (url_param.startswith("file:") and not dbtype):
            nature = "Shapefile (.shp)"
            protocol = "WMS / WFS (GeoServer)"
            source_detail = f"{url_param} · capa: {native}" if native and url_param else (url_param or native)
        elif "geopkg" in dbtype or "geopackage" in stype:
            nature = "GeoPackage (.gpkg)"
            protocol = "WMS / WFS (GeoServer)"
            db_path = params.get("database") or url_param
            source_detail = f"{db_path} · capa: {native}" if native and db_path else (db_path or native)
        elif "geojson" in stype or "geojson" in dbtype or url_param.lower().endswith((".geojson", ".json")):
            nature = "GeoJSON"
            protocol = "WMS / WFS (GeoServer)"
            base = url_param or store_name or ""
            source_detail = f"{base} · capa: {native}" if native and base else (base or native)
        else:
            nature = store_type or dbtype or "Almacén Vectorial"
            protocol = "WMS / WFS (GeoServer)"
            base = url_param or params.get("database") or store_name or ""
            source_detail = f"{base} · {native}" if native and base else (base or native)

    return {
        "nature": nature,
        "protocol": protocol,
        "source_detail": source_detail,
        "store_name": store_name,
        "store_class": store_class,
        "store_type": store_type,
        "layer_type": layer_type,
        "native_name": native,
        "srs": srs,
        "connection": connection,
    }


async def get_layer_source_details(
    client: httpx.AsyncClient,
    layer_name: str,
    default_workspace: str = GEOSERVER_WORKSPACE,
) -> Optional[Dict[str, Any]]:
    """Inspecciona en GeoServer REST el recurso y almacén de datos real de una capa."""
    if client is None or not layer_name:
        return None

    if ":" in layer_name:
        workspace, simple_layer = layer_name.split(":", 1)
    else:
        workspace, simple_layer = default_workspace, layer_name

    try:
        layer_url = f"{GEOSERVER_URL}/rest/workspaces/{workspace}/layers/{simple_layer}.json"
        l_resp = await client.get(layer_url, auth=get_auth_tuple(), timeout=8.0)
        if l_resp.status_code != 200 or not l_resp.content:
            return None

        layer_json = l_resp.json().get("layer", {})
        layer_type = layer_json.get("type")
        res_ref = layer_json.get("resource", {})
        res_href = res_ref.get("href")
        resource_class = res_ref.get("@class")
        if not _is_trusted_geoserver_href(res_href):
            return None

        r_resp = await client.get(res_href, auth=get_auth_tuple(), timeout=8.0)
        if r_resp.status_code != 200 or not r_resp.content:
            return None

        rj = r_resp.json()
        res_body = None
        for key in ("featureType", "coverage", "wmsLayer", "wmtsLayer"):
            if key in rj and isinstance(rj[key], dict):
                res_body = rj[key]
                resource_class = resource_class or key
                break
        if not res_body:
            return None

        native_name = res_body.get("nativeName") or res_body.get("name") or simple_layer
        srs = res_body.get("srs")
        store_ref = res_body.get("store", {})
        store_name = store_ref.get("name")
        store_class = store_ref.get("@class")
        store_href = store_ref.get("href")

        store_type = None
        params: Dict[str, str] = {}
        store_url = None
        capabilities_url = None

        if _is_trusted_geoserver_href(store_href):
            s_resp = await client.get(store_href, auth=get_auth_tuple(), timeout=8.0)
            if s_resp.status_code == 200 and s_resp.content:
                sj = s_resp.json()
                store_body = None
                for skey in ("dataStore", "coverageStore", "wmsStore", "wmtsStore"):
                    if skey in sj and isinstance(sj[skey], dict):
                        store_body = sj[skey]
                        store_class = store_class or skey
                        break
                if store_body:
                    store_type = store_body.get("type")
                    store_url = store_body.get("url")
                    capabilities_url = store_body.get("capabilitiesURL")
                    conn_params = store_body.get("connectionParameters", {})
                    if isinstance(conn_params, dict):
                        params = _sanitize_connection_params(conn_params.get("entry"))

        classified = classify_geoserver_store(
            layer_type=layer_type,
            resource_class=resource_class,
            store_class=store_class,
            store_name=store_name,
            store_type=store_type,
            native_name=native_name,
            params=params,
            store_url=store_url,
            capabilities_url=capabilities_url,
            srs=srs,
        )
        classified["workspace"] = workspace
        classified["geoserver_layer"] = f"{workspace}:{simple_layer}"
        classified["found_in_geoserver"] = True
        return classified
    except Exception as exc:
        logger.warning("Error inspeccionando origen técnico en GeoServer para %s: %s", layer_name, exc)
        return None
