"""Servicio de exploración, validación, proxy y persistencia de servicios externos OGC (WMS / WFS).

Permite conectar servicios WMS (1.1.1 / 1.3.0) y WFS (1.0.0 / 1.1.0 / 2.0.0), tanto en
internet como en servidores locales/LAN de la institución, protegiendo contra XXE y
endpoints de metadatos cloud.
"""

import ipaddress
import json
import logging
import math
import os
import re
import socket
import urllib.parse
from typing import Any, Dict, List, Optional, Set, Tuple

import asyncpg
import httpx
from lxml import etree

from config_schema import ExternalLayerConfig, LayerItem

logger = logging.getLogger("geoportal.external_ogc")

_METADATA_HOSTS = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "metadata.goog",
    "100.100.100.200",
})

_SAFE_XML_PARSER = etree.XMLParser(resolve_entities=False, no_network=True, recover=True)


def _strip_ns(tag: str) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.split("}", 1)[-1]


def _validate_ip_address(ip_obj: ipaddress._BaseAddress, allow_private: bool, host_label: str) -> None:
    """Valida una IP (incluyendo IPv4 mapeada en IPv6) contra políticas anti-SSRF."""
    ip = getattr(ip_obj, "ipv4_mapped", None) or ip_obj
    if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
        raise ValueError(f"Dirección IP bloqueada por política de seguridad: {host_label}")
    if not allow_private and (ip.is_private or ip.is_loopback):
        raise ValueError(f"Dirección IP privada/local no permitida: {host_label}")


def validate_external_url(raw_url: str) -> str:
    """Valida esquema http/https y bloquea endpoints de metadatos cloud, IPv6 mapeada e IPs prohibidas."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        raise ValueError("La URL del servicio no puede estar vacía.")

    parsed = urllib.parse.urlsplit(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Solo se permiten URLs con protocolo http:// o https://.")

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname:
        raise ValueError("La URL no contiene un nombre de host válido.")

    if hostname in _METADATA_HOSTS:
        raise ValueError(f"Host bloqueado por política de seguridad: {hostname}")

    allow_private = os.getenv("EXTERNAL_OGC_ALLOW_PRIVATE", "true").strip().lower() in ("1", "true", "yes")
    is_literal_ip = False
    try:
        ip_obj = ipaddress.ip_address(hostname)
        is_literal_ip = True
    except ValueError:
        ip_obj = None

    if is_literal_ip and ip_obj is not None:
        _validate_ip_address(ip_obj, allow_private, hostname)
    else:
        if not allow_private and hostname in ("localhost", "localhost.localdomain"):
            raise ValueError("Host local no permitido por configuración.")
        try:
            addr_info = socket.getaddrinfo(hostname, None)
            for _fam, _type, _proto, _canon, sockaddr in addr_info:
                resolved_ip = sockaddr[0].split("%")[0]
                try:
                    _validate_ip_address(ipaddress.ip_address(resolved_ip), allow_private, f"{hostname} ({resolved_ip})")
                except ValueError as ip_exc:
                    if "bloqueada" in str(ip_exc) or "privada" in str(ip_exc):
                        raise
        except socket.gaierror:
            pass

    return cleaned


async def safe_http_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    timeout: float = 15.0,
    max_redirects: int = 5,
    headers: Optional[Dict[str, str]] = None,
) -> httpx.Response:
    """Ejecuta GET validando el destino inicial y cada redirección HTTP contra SSRF."""
    current_url = validate_external_url(url)
    for _ in range(max_redirects + 1):
        resp = await client.get(
            current_url,
            timeout=timeout,
            follow_redirects=False,
            headers=headers,
        )
        if resp.status_code in (301, 302, 303, 307, 308):
            location = resp.headers.get("location") or resp.headers.get("Location")
            if not location:
                return resp
            next_url = urllib.parse.urljoin(current_url, location)
            current_url = validate_external_url(next_url)
            continue
        return resp
    raise ValueError("Demasiadas redirecciones HTTP en servicio externo.")


def normalize_service_base_url(raw_url: str) -> str:
    """Valida URL y elimina parámetros OGC transitorios (service, request, version)."""
    valid = validate_external_url(raw_url)
    parsed = urllib.parse.urlsplit(valid)
    drop_keys = {"service", "request", "version"}
    kept_pairs = [
        (k, v)
        for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if k.lower() not in drop_keys
    ]
    new_query = urllib.parse.urlencode(kept_pairs)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, ""))


def build_ogc_url(base_url: str, params: Dict[str, Any]) -> str:
    """Combina una URL base (con posibles query params propios) con parámetros OGC."""
    parsed = urllib.parse.urlsplit(base_url)
    existing = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    incoming_keys = {str(k).lower() for k in params.keys()}
    merged = [(k, v) for k, v in existing if k.lower() not in incoming_keys]
    for k, v in params.items():
        if v is not None:
            merged.append((str(k), str(v)))
    new_query = urllib.parse.urlencode(merged)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, new_query, ""))


def _parse_float_safe(val: Any) -> Optional[float]:
    try:
        num = float(str(val).strip())
        return num if math.isfinite(num) else None
    except Exception:
        return None


def _child_by_local(el: etree.Element, local_name: str) -> Optional[etree.Element]:
    for child in el:
        if _strip_ns(child.tag) == local_name:
            return child
    return None


def _children_by_local(el: etree.Element, local_name: str) -> List[etree.Element]:
    return [child for child in el if _strip_ns(child.tag) == local_name]


def _child_text(el: etree.Element, local_name: str) -> str:
    c = _child_by_local(el, local_name)
    return (c.text or "").strip() if c is not None and c.text else ""


def parse_wms_capabilities(xml_bytes: bytes, base_url: str) -> Dict[str, Any]:
    """Parsea XML WMS GetCapabilities (1.1.1 o 1.3.0) de forma segura contra XXE."""
    root = etree.fromstring(xml_bytes, parser=_SAFE_XML_PARSER)
    if root is None:
        raise ValueError("Respuesta WMS GetCapabilities vacía o inválida.")

    root_name = _strip_ns(root.tag)
    if root_name == "ServiceExceptionReport":
        msg = " ".join(t.strip() for t in root.itertext() if t and t.strip())
        raise ValueError(f"El servidor WMS devolvió un error: {msg[:300]}")
    if root_name not in ("WMS_Capabilities", "WMT_MS_Capabilities"):
        raise ValueError(f"El documento recibido no es un GetCapabilities WMS válido ({root_name}).")

    version = (root.get("version") or "1.3.0").strip()
    svc_el = _child_by_local(root, "Service")
    service_title = _child_text(svc_el, "Title") if svc_el is not None else ""
    service_abstract = _child_text(svc_el, "Abstract") if svc_el is not None else ""

    cap_el = _child_by_local(root, "Capability")
    root_layer = _child_by_local(cap_el, "Layer") if cap_el is not None else None
    layers: List[Dict[str, Any]] = []

    def _extract_bbox(layer_el: etree.Element) -> Optional[List[float]]:
        ex = _child_by_local(layer_el, "EX_GeographicBoundingBox")
        if ex is not None:
            west = _parse_float_safe(_child_text(ex, "westBoundLongitude"))
            south = _parse_float_safe(_child_text(ex, "southBoundLatitude"))
            east = _parse_float_safe(_child_text(ex, "eastBoundLongitude"))
            north = _parse_float_safe(_child_text(ex, "northBoundLatitude"))
            if None not in (west, south, east, north):
                return [round(west, 5), round(south, 5), round(east, 5), round(north, 5)]
        ll = _child_by_local(layer_el, "LatLonBoundingBox")
        if ll is not None:
            west = _parse_float_safe(ll.get("minx"))
            south = _parse_float_safe(ll.get("miny"))
            east = _parse_float_safe(ll.get("maxx"))
            north = _parse_float_safe(ll.get("maxy"))
            if None not in (west, south, east, north):
                return [round(west, 5), round(south, 5), round(east, 5), round(north, 5)]
        return None

    def _walk_layer(layer_el: etree.Element, inherited_crs: List[str], inherited_queryable: bool) -> None:
        own_crs = [
            (c.text or "").strip()
            for c in (_children_by_local(layer_el, "CRS") + _children_by_local(layer_el, "SRS"))
            if c.text and c.text.strip()
        ]
        crs_list = own_crs or inherited_crs
        q_attr = layer_el.get("queryable")
        queryable = inherited_queryable if q_attr is None else (q_attr in ("1", "true", "True"))

        name = _child_text(layer_el, "Name")
        title = _child_text(layer_el, "Title") or name
        abstract = _child_text(layer_el, "Abstract")
        bbox = _extract_bbox(layer_el)

        styles: List[Dict[str, str]] = []
        legend_url: Optional[str] = None
        for st_el in _children_by_local(layer_el, "Style"):
            st_name = _child_text(st_el, "Name")
            st_title = _child_text(st_el, "Title") or st_name
            st_legend = None
            leg_el = _child_by_local(st_el, "LegendURL")
            if leg_el is not None:
                or_el = _child_by_local(leg_el, "OnlineResource")
                if or_el is not None:
                    st_legend = or_el.get("{http://www.w3.org/1999/xlink}href") or or_el.get("href")
            if st_legend and not legend_url:
                legend_url = st_legend
            if st_name:
                styles.append({"name": st_name, "title": st_title})

        if name:
            layers.append({
                "name": name,
                "title": title,
                "abstract": abstract,
                "queryable": queryable,
                "crs": crs_list[:10],
                "bbox": bbox,
                "styles": styles,
                "legend_url": legend_url,
            })

        for sub in _children_by_local(layer_el, "Layer"):
            _walk_layer(sub, crs_list, queryable)

    if root_layer is not None:
        _walk_layer(root_layer, [], False)

    return {
        "service_type": "wms",
        "url": base_url,
        "version": version,
        "service_title": service_title,
        "service_abstract": service_abstract,
        "layers": layers,
    }


def _pick_best_wfs_json_format(formats: List[str]) -> Optional[str]:
    for fmt in formats:
        low = fmt.lower()
        if "application/json" == low:
            return fmt
    for fmt in formats:
        low = fmt.lower()
        if "geojson" in low or "json" in low:
            return fmt
    return None


def parse_wfs_capabilities(xml_bytes: bytes, base_url: str) -> Dict[str, Any]:
    """Parsea XML WFS GetCapabilities (1.0.0, 1.1.0 o 2.0.0) de forma segura contra XXE."""
    root = etree.fromstring(xml_bytes, parser=_SAFE_XML_PARSER)
    if root is None:
        raise ValueError("Respuesta WFS GetCapabilities vacía o inválida.")

    root_name = _strip_ns(root.tag)
    if root_name in ("ExceptionReport", "ServiceExceptionReport"):
        msg = " ".join(t.strip() for t in root.itertext() if t and t.strip())
        raise ValueError(f"El servidor WFS devolvió un error: {msg[:300]}")
    if root_name != "WFS_Capabilities":
        raise ValueError(f"El documento recibido no es un GetCapabilities WFS válido ({root_name}).")

    version = (root.get("version") or "2.0.0").strip()
    service_title = ""
    service_abstract = ""

    for tag_name in ("ServiceIdentification", "Service"):
        si = _child_by_local(root, tag_name)
        if si is not None:
            service_title = _child_text(si, "Title")
            service_abstract = _child_text(si, "Abstract")
            break

    all_formats: List[str] = []
    for el in root.iter():
        lname = _strip_ns(el.tag)
        if lname in ("Value", "Format") and el.text and el.text.strip():
            txt = el.text.strip()
            if "/" in txt or "json" in txt.lower() or "gml" in txt.lower():
                if txt not in all_formats:
                    all_formats.append(txt)
    for op_el in root.iter():
        if _strip_ns(op_el.tag) == "Operation" and op_el.get("name") == "GetFeature":
            for sub in op_el.iter():
                if _strip_ns(sub.tag) == "Value" and sub.text and sub.text.strip():
                    val = sub.text.strip()
                    if val not in all_formats:
                        all_formats.append(val)

    best_json_fmt = _pick_best_wfs_json_format(all_formats)
    ft_list_el = _child_by_local(root, "FeatureTypeList")
    layers: List[Dict[str, Any]] = []

    if ft_list_el is not None:
        for ft in _children_by_local(ft_list_el, "FeatureType"):
            name = _child_text(ft, "Name")
            if not name:
                continue
            title = _child_text(ft, "Title") or name
            abstract = _child_text(ft, "Abstract")
            default_srs = _child_text(ft, "DefaultCRS") or _child_text(ft, "DefaultSRS") or _child_text(ft, "SRS")

            ft_formats: List[str] = []
            of_el = _child_by_local(ft, "OutputFormats")
            if of_el is not None:
                for ch in of_el:
                    if ch.text and ch.text.strip():
                        ft_formats.append(ch.text.strip())
            chosen_fmt = _pick_best_wfs_json_format(ft_formats) or best_json_fmt

            bbox = None
            wgs_box = _child_by_local(ft, "WGS84BoundingBox")
            if wgs_box is not None:
                lc = _child_text(wgs_box, "LowerCorner").split()
                uc = _child_text(wgs_box, "UpperCorner").split()
                if len(lc) >= 2 and len(uc) >= 2:
                    vals = [_parse_float_safe(lc[0]), _parse_float_safe(lc[1]), _parse_float_safe(uc[0]), _parse_float_safe(uc[1])]
                    if all(v is not None for v in vals):
                        bbox = [round(v, 5) for v in vals]
            if bbox is None:
                ll = _child_by_local(ft, "LatLongBoundingBox")
                if ll is not None:
                    vals = [
                        _parse_float_safe(ll.get("minx")),
                        _parse_float_safe(ll.get("miny")),
                        _parse_float_safe(ll.get("maxx")),
                        _parse_float_safe(ll.get("maxy")),
                    ]
                    if all(v is not None for v in vals):
                        bbox = [round(v, 5) for v in vals]

            layers.append({
                "name": name,
                "title": title,
                "abstract": abstract,
                "default_srs": default_srs,
                "bbox": bbox,
                "output_format": chosen_fmt,
            })

    return {
        "service_type": "wfs",
        "url": base_url,
        "version": version,
        "service_title": service_title,
        "service_abstract": service_abstract,
        "layers": layers,
    }


async def explore_external_service(
    client: httpx.AsyncClient,
    url: str,
    service_type: str,
) -> Dict[str, Any]:
    """Consulta GetCapabilities de un servicio externo WMS o WFS y retorna su catálogo."""
    stype = (service_type or "").strip().lower()
    if stype not in ("wms", "wfs"):
        raise ValueError("service_type debe ser 'wms' o 'wfs'.")

    base_url = normalize_service_base_url(url)
    versions_to_try = ("1.3.0", "1.1.1") if stype == "wms" else ("2.0.0", "1.1.0")

    last_err: Optional[Exception] = None
    for ver in versions_to_try:
        cap_url = build_ogc_url(
            base_url,
            {"service": stype.upper(), "request": "GetCapabilities", "version": ver},
        )
        try:
            resp = await safe_http_get(client, cap_url, timeout=15.0)
            if resp.status_code != 200 or not resp.content:
                last_err = ValueError(f"El servidor respondió HTTP {resp.status_code}")
                continue
            if stype == "wms":
                return parse_wms_capabilities(resp.content, base_url)
            return parse_wfs_capabilities(resp.content, base_url)
        except Exception as exc:
            last_err = exc

    raise ValueError(f"No se pudo explorar el servicio {stype.upper()}: {last_err}")


def _parse_gml_pos_list(text: str, swap_xy: bool = False) -> List[List[float]]:
    nums = [float(x) for x in re.split(r"[\s,]+", (text or "").strip()) if x]
    coords: List[List[float]] = []
    for i in range(0, len(nums) - 1, 2):
        x, y = nums[i], nums[i + 1]
        coords.append([y, x] if swap_xy else [x, y])
    return coords


def _gml_geom_to_geojson(geom_el: etree.Element) -> Optional[Dict[str, Any]]:
    gname = _strip_ns(geom_el.tag)
    srs_name = (geom_el.get("srsName") or "").lower()
    # Si viene en URN EPSG:4326 (urn:ogc:def:crs:EPSG::4326) las coordenadas suelen ser lat lon
    swap_xy = "urn:ogc:def:crs:epsg" in srs_name and "4326" in srs_name

    if gname == "Point":
        pos_el = _child_by_local(geom_el, "pos") or _child_by_local(geom_el, "coordinates")
        if pos_el is not None and pos_el.text:
            pts = _parse_gml_pos_list(pos_el.text, swap_xy=swap_xy)
            if pts:
                return {"type": "Point", "coordinates": pts[0]}
    elif gname in ("LineString", "Curve"):
        pos_el = _child_by_local(geom_el, "posList") or _child_by_local(geom_el, "coordinates")
        if pos_el is not None and pos_el.text:
            pts = _parse_gml_pos_list(pos_el.text, swap_xy=swap_xy)
            if pts:
                return {"type": "LineString", "coordinates": pts}
    elif gname == "Polygon":
        rings: List[List[List[float]]] = []
        ext = _child_by_local(geom_el, "exterior") or _child_by_local(geom_el, "outerBoundaryIs")
        if ext is not None:
            lr = _child_by_local(ext, "LinearRing")
            if lr is not None:
                p_el = _child_by_local(lr, "posList") or _child_by_local(lr, "coordinates")
                if p_el is not None and p_el.text:
                    pts = _parse_gml_pos_list(p_el.text, swap_xy=swap_xy)
                    if pts:
                        rings.append(pts)
        for intr in _children_by_local(geom_el, "interior") + _children_by_local(geom_el, "innerBoundaryIs"):
            lr = _child_by_local(intr, "LinearRing")
            if lr is not None:
                p_el = _child_by_local(lr, "posList") or _child_by_local(lr, "coordinates")
                if p_el is not None and p_el.text:
                    pts = _parse_gml_pos_list(p_el.text, swap_xy=swap_xy)
                    if pts:
                        rings.append(pts)
        if rings:
            return {"type": "Polygon", "coordinates": rings}
    elif gname in ("MultiPolygon", "MultiSurface"):
        polys = []
        for sub in geom_el.iter():
            if _strip_ns(sub.tag) == "Polygon":
                g = _gml_geom_to_geojson(sub)
                if g:
                    polys.append(g["coordinates"])
        if polys:
            return {"type": "MultiPolygon", "coordinates": polys}
    elif gname in ("MultiLineString", "MultiCurve"):
        lines = []
        for sub in geom_el.iter():
            if _strip_ns(sub.tag) == "LineString":
                g = _gml_geom_to_geojson(sub)
                if g:
                    lines.append(g["coordinates"])
        if lines:
            return {"type": "MultiLineString", "coordinates": lines}
    elif gname == "MultiPoint":
        pts = []
        for sub in geom_el.iter():
            if _strip_ns(sub.tag) == "Point":
                g = _gml_geom_to_geojson(sub)
                if g:
                    pts.append(g["coordinates"])
        if pts:
            return {"type": "MultiPoint", "coordinates": pts}
    return None


def _parse_gml_feature_collection(xml_bytes: bytes) -> Dict[str, Any]:
    root = etree.fromstring(xml_bytes, parser=_SAFE_XML_PARSER)
    if root is None:
        return {"type": "FeatureCollection", "features": []}

    geom_tags = {"Point", "LineString", "Curve", "Polygon", "MultiPolygon", "MultiSurface", "MultiLineString", "MultiCurve", "MultiPoint"}
    features: List[Dict[str, Any]] = []

    members = [el for el in root.iter() if _strip_ns(el.tag) in ("member", "featureMember")]
    for m in members:
        feat_el = next((c for c in m if isinstance(c.tag, str)), None)
        if feat_el is None:
            continue
        props: Dict[str, Any] = {}
        geom_obj: Optional[Dict[str, Any]] = None
        for prop_el in feat_el:
            if not isinstance(prop_el.tag, str):
                continue
            pname = _strip_ns(prop_el.tag)
            child_geom = next((c for c in prop_el if _strip_ns(c.tag) in geom_tags), None)
            if child_geom is not None and geom_obj is None:
                geom_obj = _gml_geom_to_geojson(child_geom)
            elif len(prop_el) == 0:
                props[pname] = (prop_el.text or "").strip() if prop_el.text else None
        if geom_obj is not None:
            features.append({"type": "Feature", "geometry": geom_obj, "properties": props})

    return {"type": "FeatureCollection", "features": features}


async def fetch_external_wfs_geojson(
    client: httpx.AsyncClient,
    ext: ExternalLayerConfig,
    bbox: Optional[str] = None,
    max_features: int = 2000,
) -> Dict[str, Any]:
    """Consulta GetFeature a un WFS externo en EPSG:4326 y retorna GeoJSON FeatureCollection."""
    base_url = validate_external_url(ext.service_url)
    ver = (ext.version or "2.0.0").strip()
    is_v2 = ver.startswith("2.")

    params: Dict[str, Any] = {
        "service": "WFS",
        "version": ver,
        "request": "GetFeature",
        "outputFormat": ext.output_format or "application/json",
        "srsName": "EPSG:4326",
    }
    if is_v2:
        params["typeNames"] = ext.remote_layer
        params["count"] = str(max_features)
    else:
        params["typeName"] = ext.remote_layer
        params["maxFeatures"] = str(max_features)

    if bbox:
        params["bbox"] = f"{bbox},EPSG:4326" if "," in bbox else bbox

    target_url = build_ogc_url(base_url, params)
    resp = await safe_http_get(client, target_url, timeout=20.0)

    # Reintento sin outputFormat explícito si el servidor rechazó application/json
    if resp.status_code >= 400 and ext.output_format != "geojson":
        fallback_params = dict(params)
        fallback_params.pop("outputFormat", None)
        resp = await safe_http_get(client, build_ogc_url(base_url, fallback_params), timeout=20.0)

    if resp.status_code != 200:
        raise ValueError(f"WFS externo respondió HTTP {resp.status_code}")

    ct = (resp.headers.get("Content-Type") or "").lower()
    if "json" in ct or resp.text.lstrip().startswith("{"):
        data = resp.json()
        if isinstance(data, dict) and "features" in data:
            return data

    if resp.text.lstrip().startswith("<"):
        return _parse_gml_feature_collection(resp.content)

    raise ValueError("El servicio WFS externo no devolvió GeoJSON ni GML interpretable.")


async def query_external_wms_feature_info(
    client: httpx.AsyncClient,
    layer: LayerItem,
    lat: float,
    lng: float,
    zoom: int,
) -> Optional[Dict[str, Any]]:
    """Ejecuta WMS GetFeatureInfo sobre una capa externa queryable para clic en el mapa."""
    ext = layer.external_config
    if not ext or ext.service_type != "wms" or not ext.queryable:
        return None

    base_url = validate_external_url(ext.service_url)
    ver = (ext.version or "1.3.0").strip()
    delta = max(0.0005, 0.45 / (2 ** max(1, min(18, int(zoom)) - 4)))
    min_lng, max_lng = lng - delta, lng + delta
    min_lat, max_lat = lat - delta, lat + delta

    is_130 = ver.startswith("1.3")
    bbox_str = f"{min_lat},{min_lng},{max_lat},{max_lng}" if is_130 else f"{min_lng},{min_lat},{max_lng},{max_lat}"

    params: Dict[str, Any] = {
        "SERVICE": "WMS",
        "VERSION": ver,
        "REQUEST": "GetFeatureInfo",
        "LAYERS": ext.remote_layer,
        "QUERY_LAYERS": ext.remote_layer,
        "STYLES": "",
        "BBOX": bbox_str,
        "WIDTH": "101",
        "HEIGHT": "101",
        "FORMAT": "image/png",
        "INFO_FORMAT": "application/json",
        "FEATURE_COUNT": "5",
    }
    if is_130:
        params["CRS"] = "EPSG:4326"
        params["I"] = "50"
        params["J"] = "50"
    else:
        params["SRS"] = "EPSG:4326"
        params["X"] = "50"
        params["Y"] = "50"

    try:
        resp = await safe_http_get(client, build_ogc_url(base_url, params), timeout=5.0)
        if resp.status_code != 200 or not resp.content:
            return None

        features_out: List[Dict[str, Any]] = []
        ct = (resp.headers.get("Content-Type") or "").lower()
        if "json" in ct or resp.text.lstrip().startswith("{"):
            data = resp.json()
            for feat in (data.get("features") or [])[:5]:
                props = feat.get("properties") or {}
                attrs = [{"field": k, "label": k, "value": v} for k, v in props.items() if v is not None]
                if attrs:
                    features_out.append({"attributes": attrs, "geometry": feat.get("geometry")})
        else:
            txt = resp.text.strip()
            low_txt = txt.lower()
            is_ogc_exception = (
                "<serviceexceptionreport" in low_txt
                or "<exceptionreport" in low_txt
                or "<ows:exceptionreport" in low_txt
            )
            if txt and not is_ogc_exception and "no features" not in low_txt and len(txt) < 2000:
                features_out.append({
                    "attributes": [{"field": "detalle", "label": "Información WMS", "value": txt[:400]}],
                    "geometry": None,
                })

        if not features_out:
            return None

        return {
            "layer_id": layer.id,
            "layer_title": layer.title,
            "group": layer.group,
            "source": layer.institution or layer.source,
            "updated_year": layer.updated_year,
            "features": features_out,
        }
    except Exception as exc:
        logger.debug("GetFeatureInfo externo falló para %s: %s", layer.id, exc)
        return None


def make_external_layer_id(service_id: int, remote_layer: str, existing_ids: Set[str]) -> str:
    """Genera un identificador único válido [a-z0-9_]{1,63} para una capa externa."""
    simple = (remote_layer or "capa").split(":")[-1].strip().lower()
    clean = re.sub(r"[^a-z0-9_]", "_", simple)
    clean = re.sub(r"_+", "_", clean).strip("_") or "capa"
    base_id = f"ext_{service_id}_{clean}"[:58]
    candidate = base_id
    idx = 2
    while candidate in existing_ids:
        suffix = f"_{idx}"
        candidate = f"{base_id[:63 - len(suffix)]}{suffix}"
        idx += 1
    existing_ids.add(candidate)
    return candidate


# ------------------------------------------------------------------------------
# Persistencia en auth.external_services
# ------------------------------------------------------------------------------

async def list_external_services(conn: asyncpg.Connection) -> List[Dict[str, Any]]:
    rows = await conn.fetch(
        """
        SELECT id, name, institution, service_type, url, version, description, active, created_by, created_at, updated_at
        FROM auth.external_services
        WHERE active = TRUE
        ORDER BY id DESC
        """
    )
    return [
        {
            "id": int(r["id"]),
            "name": r["name"],
            "institution": r["institution"],
            "service_type": r["service_type"],
            "url": r["url"],
            "version": r["version"] or "",
            "description": r["description"] or "",
            "active": bool(r["active"]),
            "created_by": r["created_by"],
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
        }
        for r in rows
    ]


async def get_external_service(conn: asyncpg.Connection, service_id: int) -> Optional[Dict[str, Any]]:
    r = await conn.fetchrow(
        """
        SELECT id, name, institution, service_type, url, version, description, active, created_by, created_at
        FROM auth.external_services
        WHERE id = $1 AND active = TRUE
        LIMIT 1
        """,
        service_id,
    )
    if not r:
        return None
    return {
        "id": int(r["id"]),
        "name": r["name"],
        "institution": r["institution"],
        "service_type": r["service_type"],
        "url": r["url"],
        "version": r["version"] or "",
        "description": r["description"] or "",
        "active": bool(r["active"]),
        "created_by": r["created_by"],
    }


async def create_or_update_external_service(
    conn: asyncpg.Connection,
    *,
    name: str,
    institution: str,
    service_type: str,
    url: str,
    version: str = "",
    description: str = "",
    created_by: str = "supervisor",
) -> Dict[str, Any]:
    stype = (service_type or "").strip().lower()
    if stype not in ("wms", "wfs"):
        raise ValueError("service_type debe ser 'wms' o 'wfs'.")

    inst_clean = (institution or "").strip()
    if not inst_clean:
        raise ValueError("La institución a la que pertenece el servicio es obligatoria.")

    norm_url = normalize_service_base_url(url)
    name_clean = (name or "").strip() or f"{stype.upper()} {inst_clean}"[:160]

    existing = await conn.fetchrow(
        """
        SELECT id FROM auth.external_services
        WHERE active = TRUE AND service_type = $1 AND LOWER(url) = LOWER($2)
        LIMIT 1
        """,
        stype,
        norm_url,
    )
    if existing:
        row = await conn.fetchrow(
            """
            UPDATE auth.external_services
            SET name = $1, institution = $2, version = $3, description = $4, updated_at = NOW()
            WHERE id = $5
            RETURNING id, name, institution, service_type, url, version, description, active, created_by, created_at
            """,
            name_clean[:160],
            inst_clean[:200],
            (version or "")[:20],
            description or "",
            existing["id"],
        )
    else:
        row = await conn.fetchrow(
            """
            INSERT INTO auth.external_services (name, institution, service_type, url, version, description, created_by)
            VALUES ($1, $2, $3, $4, $5, $6, $7)
            RETURNING id, name, institution, service_type, url, version, description, active, created_by, created_at
            """,
            name_clean[:160],
            inst_clean[:200],
            stype,
            norm_url,
            (version or "")[:20],
            description or "",
            created_by,
        )

    return {
        "id": int(row["id"]),
        "name": row["name"],
        "institution": row["institution"],
        "service_type": row["service_type"],
        "url": row["url"],
        "version": row["version"] or "",
        "description": row["description"] or "",
        "active": bool(row["active"]),
        "created_by": row["created_by"],
        "created_at": row["created_at"].isoformat() if row["created_at"] else None,
    }


async def deactivate_external_service(conn: asyncpg.Connection, service_id: int) -> bool:
    res = await conn.execute(
        "UPDATE auth.external_services SET active = FALSE, updated_at = NOW() WHERE id = $1 AND active = TRUE",
        service_id,
    )
    return res.endswith("1")
