"""Servidor Principal Geoportal INE (FastAPI).
Gestiona el ciclo de vida de la aplicación, autenticación, gobernanza, Fuente Única de Verdad
(PortalConfig), motor espacial PostGIS (búsqueda, identificación, exportación CSV/GeoJSON/SHP),
proxies WMS/WFS hacia GeoServer y entrega de interfaces unificadas (Visor y Supervisor).
"""

import asyncio
import html as html_lib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import secrets
import sys
import urllib.parse
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import asyncpg
import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response as RawResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

BASE_DIR = Path(__file__).resolve().parent
sys.path.append(str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

import auth
import config_schema
import config_store
import db
import external_ogc_service
import geoserver_client
import shapefile_service
import sld_builder
import spatial_service
import wms_renderer

LOG_TO_FILE = os.getenv("LOG_TO_FILE", "true").strip().lower() in ("1", "true", "yes")
_log_handlers: List[logging.Handler] = [logging.StreamHandler()]
if LOG_TO_FILE:
    logs_dir = BASE_DIR / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    _log_handlers.append(
        RotatingFileHandler(
            logs_dir / "geoportal.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=5,
            encoding="utf-8",
        )
    )
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=_log_handlers,
)
logger = logging.getLogger("geoportal.server")

PORT = int(os.getenv("PORT", "3000"))
HOST = os.getenv("HOST", "127.0.0.1")
ENVIRONMENT = os.getenv("ENVIRONMENT", "development").strip().lower()
IS_PRODUCTION = ENVIRONMENT == "production"
COOKIE_SECURE_EXPLICIT = os.getenv("COOKIE_SECURE") is not None
COOKIE_SECURE = os.getenv("COOKIE_SECURE", "true" if IS_PRODUCTION else "false").strip().lower() in ("1", "true", "yes")
CORS_ORIGINS = [
    o.strip()
    for o in os.getenv("CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")
    if o.strip()
]
TRUSTED_PROXIES = [
    p.strip()
    for p in os.getenv("TRUSTED_PROXIES", "127.0.0.1").split(",")
    if p.strip()
]
SESSION_PURGE_INTERVAL_SECONDS = int(os.getenv("SESSION_PURGE_INTERVAL_SECONDS", "3600"))

GEOSERVER_ENABLED = geoserver_client.GEOSERVER_ENABLED
GEOSERVER_URL = geoserver_client.GEOSERVER_URL
GEOSERVER_USER = geoserver_client.GEOSERVER_USER
GEOSERVER_PASSWORD = geoserver_client.GEOSERVER_PASSWORD
GEOSERVER_WORKSPACE = geoserver_client.GEOSERVER_WORKSPACE
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
_OGC_SEGMENT_RE = re.compile(r"^[a-zA-Z0-9_.-]{1,120}$")

ALLOWED_WMS_PARAMS = frozenset({
    "service", "version", "request", "layers", "layer", "styles", "style",
    "crs", "srs", "bbox", "width", "height", "format", "transparent",
    "bgcolor", "exceptions", "dpi", "format_options", "legend_options",
    "query_layers", "info_format", "i", "j", "x", "y", "feature_count", "_v",
    "tiled", "tilesorigin", "buffer",
})

CSP_HEADER = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://unpkg.com https://cdnjs.cloudflare.com; "
    "style-src 'self' 'unsafe-inline' https://unpkg.com https://cdnjs.cloudflare.com https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob: https://*.tile.openstreetmap.org https://server.arcgisonline.com https://*.basemaps.cartocdn.com https://unpkg.com https://cdnjs.cloudflare.com; "
    "connect-src 'self'; "
    "frame-ancestors 'none'; "
    "base-uri 'self'"
)

http_client: Optional[httpx.AsyncClient] = None
_draft_styles_cache: Dict[str, config_schema.LayerItem] = {}


def _is_cookie_secure(request: Request) -> bool:
    if COOKIE_SECURE_EXPLICIT:
        return COOKIE_SECURE
    return IS_PRODUCTION and request.url.scheme == "https"


def _get_client_ip(request: Request) -> str:
    """Obtiene la IP real del cliente respetando CF-Connecting-IP si proviene de un proxy confiable."""
    direct_ip = request.client.host if request.client else "unknown"
    if "*" in TRUSTED_PROXIES or direct_ip in TRUSTED_PROXIES:
        cf_ip = (request.headers.get("CF-Connecting-IP") or "").strip()
        if cf_ip:
            return cf_ip
    return direct_ip


def _parse_unique_query_params(request: Request) -> Dict[str, str]:
    """Extrae query params rechazando claves duplicadas case-insensitive (anti-HPP)."""
    out: Dict[str, str] = {}
    seen_lower: Dict[str, str] = {}
    for k, v in request.query_params.multi_items():
        k_low = k.lower()
        if k_low in seen_lower:
            raise HTTPException(
                status_code=400,
                detail=f"Parámetro de consulta duplicado no permitido: {k_low}",
            )
        seen_lower[k_low] = k
        out[k] = v
    return out


def _get_public_base_url(request: Request) -> str:
    """Obtiene la URL base pública del Geoportal (compatible con ProxyHeadersMiddleware)."""
    if PUBLIC_BASE_URL:
        return PUBLIC_BASE_URL
    return str(request.base_url).rstrip("/")


def _rewrite_ogc_capabilities_xml(content: bytes, public_service_url: str) -> bytes:
    """Reescribe OnlineResource y esquemas internos de GeoServer hacia la URL pública del Geoportal."""
    if not content:
        return content
    text = content.decode("utf-8", errors="replace")
    clean_pub = public_service_url.rstrip("?&/")
    gs_escaped = re.escape(GEOSERVER_URL)
    internal_gs_pattern = rf"(?:{gs_escaped}|https?://(?:localhost|127\.0\.0\.1)(?::\d+)?/geoserver)"

    # Reemplazar URLs internas de esquemas antes de endpoints OWS/WMS/WFS
    text = re.sub(
        rf"{internal_gs_pattern}/schemas/",
        "https://schemas.opengis.net/",
        text,
        flags=re.IGNORECASE,
    )
    # Reemplazar endpoints OWS/WMS/WFS (con o sin workspace/capa) por la URL pública del servicio
    text = re.sub(
        rf"{internal_gs_pattern}(?:/[^/\"'\s<>?]+)*/(?:ows|wms|wfs)(?:\?SERVICE=(?:WMS|WFS)(?:&amp;|&)?)?",
        clean_pub,
        text,
        flags=re.IGNORECASE,
    )
    # Reemplazar cualquier referencia residual a la URL base interna de GeoServer
    text = re.sub(
        internal_gs_pattern,
        clean_pub,
        text,
        flags=re.IGNORECASE,
    )
    return text.encode("utf-8")


def _resolve_geoserver_ws_and_layer(geoserver_layer: str) -> tuple[str, str]:
    """Separa workspace y nombre corto de capa validando caracteres seguros para ruta URL."""
    raw = (geoserver_layer or "").strip()
    if ":" in raw:
        ws, short_name = raw.split(":", 1)
    else:
        ws, short_name = GEOSERVER_WORKSPACE, raw
    ws = ws.strip() or GEOSERVER_WORKSPACE
    short_name = short_name.strip()
    if not _OGC_SEGMENT_RE.match(ws) or not _OGC_SEGMENT_RE.match(short_name):
        raise HTTPException(status_code=400, detail="Identificador de capa GeoServer inválido.")
    return ws, short_name


def _build_layer_service_links(request: Request, layer_cfg: config_schema.LayerItem) -> Dict[str, Any]:
    """Construye los enlaces públicos WMS y WFS por capa publicada."""
    public_base = _get_public_base_url(request)
    layer_id_q = urllib.parse.quote(layer_cfg.id, safe="")

    if layer_cfg.source_type == "external_wms":
        ext = layer_cfg.external_config
        ver = (ext.version if ext else "") or "1.3.0"
        return {
            "wms_url": f"{public_base}/ogc/wms/{layer_id_q}?service=WMS&version={urllib.parse.quote(ver, safe='')}&request=GetCapabilities",
            "wfs_url": None,
            "layer_name": ext.remote_layer if ext else layer_cfg.geoserver_layer,
            "wfs_restricted": False,
        }

    if layer_cfg.source_type == "external_wfs":
        ext = layer_cfg.external_config
        ver = (ext.version if ext else "") or "2.0.0"
        return {
            "wms_url": None,
            "wfs_url": f"{public_base}/ogc/wfs/{layer_id_q}?service=WFS&version={urllib.parse.quote(ver, safe='')}&request=GetCapabilities",
            "layer_name": ext.remote_layer if ext else layer_cfg.geoserver_layer,
            "wfs_restricted": layer_cfg.allow_download is False,
        }

    return {
        "wms_url": f"{public_base}/ogc/wms/{layer_id_q}?service=WMS&version=1.3.0&request=GetCapabilities",
        "wfs_url": f"{public_base}/ogc/wfs/{layer_id_q}?service=WFS&version=2.0.0&request=GetCapabilities",
        "layer_name": layer_cfg.geoserver_layer,
        "wfs_restricted": layer_cfg.allow_download is False,
    }


def _drop_param_case_insensitive(params: Dict[str, str], *keys_lower: str) -> None:
    targets = {k.lower() for k in keys_lower}
    for k in [key for key in params if key.lower() in targets]:
        del params[k]


async def _session_purge_loop():
    """Tarea periódica en background para purgar sesiones expiradas."""
    interval = max(60, SESSION_PURGE_INTERVAL_SECONDS)
    while True:
        try:
            await asyncio.sleep(interval)
            async with db.get_connection() as conn:
                purged = await auth.purge_expired_sessions(conn)
                if purged:
                    logger.info("Purga periódica de sesiones expiradas: %d", purged)
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Error en purga periódica de sesiones: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Inicialización y limpieza asíncrona de recursos."""
    global http_client
    logger.info("Iniciando Geoportal INE (entorno=%s, geoserver=%s)...", ENVIRONMENT, GEOSERVER_ENABLED)
    if IS_PRODUCTION and not COOKIE_SECURE_EXPLICIT:
        logger.warning("COOKIE_SECURE no está definido explícitamente en producción; se aplicará solo bajo HTTPS.")

    await db.init_db_pool()
    http_client = httpx.AsyncClient(timeout=30.0, trust_env=False)

    async with db.get_connection() as conn:
        cfg = await config_store.get_current_config(conn)
        purged = await auth.purge_expired_sessions(conn)
        if purged:
            logger.info("Sesiones expiradas purgadas al inicio: %d", purged)

        if GEOSERVER_ENABLED:
            try:
                audit_res = await _audit_and_repair_geoserver_styles(cfg, conn)
                if audit_res.get("repaired"):
                    logger.warning("Estilos SLD auto-reparados en GeoServer al iniciar: %s", audit_res["repaired"])
            except Exception as exc:
                logger.warning("Auditoría inicial de estilos SLD omitida: %s", exc)

    purge_task = asyncio.create_task(_session_purge_loop()) if SESSION_PURGE_INTERVAL_SECONDS > 0 else None
    logger.info("Geoportal INE listo y escuchando en http://%s:%d", HOST, PORT)
    yield

    logger.info("Cerrando recursos...")
    if purge_task is not None:
        purge_task.cancel()
        try:
            await purge_task
        except asyncio.CancelledError:
            pass
    if http_client:
        await http_client.aclose()
    await db.close_db_pool()
    logger.info("Servidor detenido correctamente.")


app = FastAPI(
    title="Geoportal INE",
    lifespan=lifespan,
    docs_url=None if IS_PRODUCTION else "/docs",
    redoc_url=None if IS_PRODUCTION else "/redoc",
    openapi_url=None if IS_PRODUCTION else "/openapi.json",
)


@app.exception_handler(db.DatabaseUnavailableError)
async def handle_db_unavailable(_request: Request, exc: db.DatabaseUnavailableError):
    logger.error("Base de datos no disponible: %s", exc)
    return JSONResponse(
        status_code=503,
        content={"detail": "Servicio temporalmente no disponible por conexión con base de datos."},
    )


app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "X-CSRF-Token", "X-Config-Summary", "X-Layer-Title", "X-File-Name", "Accept"],
)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(), microphone=()")
    response.headers.setdefault("Content-Security-Policy", CSP_HEADER)
    return response


_trusted_hosts: Any = "*" if "*" in TRUSTED_PROXIES else TRUSTED_PROXIES
app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=_trusted_hosts)


# ==============================================================================
# DEPENDENCIAS DE SEGURIDAD Y SESION
# ==============================================================================

async def get_current_session(
    request: Request,
    conn: asyncpg.Connection = Depends(db.get_db_dep),
) -> Optional[Dict[str, Any]]:
    """Extrae y valida la sesión activa desde la cookie."""
    token = request.cookies.get(auth.SESSION_COOKIE_NAME)
    if not token:
        return None
    return await auth.get_active_session(conn, token)


async def require_supervisor(
    request: Request,
    session: Optional[Dict[str, Any]] = Depends(get_current_session),
) -> Dict[str, Any]:
    """Exige sesión activa de rol supervisor o admin y valida CSRF en mutaciones."""
    if not session:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Autenticación requerida.")

    if session.get("role") not in ("supervisor", "admin"):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Rol sin permisos administrativos.")

    if request.method in ("POST", "PUT", "DELETE", "PATCH"):
        csrf_header = request.headers.get("X-CSRF-Token")
        if not csrf_header or not secrets.compare_digest(csrf_header, session["csrf_token"]):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Token CSRF inválido o ausente.")

    return session


async def require_admin(
    session: Dict[str, Any] = Depends(require_supervisor),
) -> Dict[str, Any]:
    """Exige rol 'admin' para operaciones de gobernanza y usuarios."""
    if session.get("role") != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Esta acción requiere permisos de Administrador.",
        )
    return session


# ==============================================================================
# SALUD DEL SISTEMA
# ==============================================================================

@app.get("/api/health")
async def api_health(conn: asyncpg.Connection = Depends(db.get_db_dep)):
    """Reporta estado de PostGIS y conectividad con GeoServer (si está habilitado)."""
    pg_ok = False
    postgis_ver = None
    try:
        postgis_ver = await conn.fetchval("SELECT PostGIS_Lib_Version();")
        pg_ok = True
    except Exception as exc:
        logger.warning("Health check PostGIS falló: %s", exc)

    if not GEOSERVER_ENABLED:
        return JSONResponse(
            status_code=200 if pg_ok else 503,
            content={
                "status": "ok" if pg_ok else "degraded",
                "postgis": {"ok": pg_ok, "version": None if IS_PRODUCTION else postgis_ver},
                "geoserver": {"enabled": False, "ok": True, "mode": "postgis-native"},
            },
        )

    gs_ok = False
    gs_status = None
    if http_client is not None:
        try:
            resp = await http_client.get(
                f"{GEOSERVER_URL}/rest/about/version.json",
                auth=(GEOSERVER_USER, GEOSERVER_PASSWORD),
                timeout=2.5,
            )
            gs_status = resp.status_code
            gs_ok = resp.status_code == 200
        except Exception:
            gs_ok = False

    all_ok = pg_ok and gs_ok
    return JSONResponse(
        status_code=200 if all_ok else 503,
        content={
            "status": "ok" if all_ok else "degraded",
            "postgis": {"ok": pg_ok, "version": None if IS_PRODUCTION else postgis_ver},
            "geoserver": {"enabled": True, "ok": gs_ok, "status_code": gs_status},
        },
    )


# ==============================================================================
# RUTAS DE AUTENTICACION
# ==============================================================================

@app.post("/api/auth/login")
async def api_login(
    payload: Dict[str, str],
    request: Request,
    response: Response,
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Endpoint de inicio de sesión con protección anti-fuerza bruta por IP y lockout."""
    ip = _get_client_ip(request)
    allowed, retry_after = auth.check_login_rate_limit(ip)
    if not allowed:
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            headers={"Retry-After": str(retry_after)},
            content={
                "success": False,
                "message": f"Demasiados intentos desde esta dirección IP. Espere {retry_after} segundos.",
            },
        )

    username = payload.get("username", "")
    password = payload.get("password", "")

    if not username or not password:
        return JSONResponse(
            status_code=status.HTTP_400_BAD_REQUEST,
            content={"success": False, "message": "Debe ingresar usuario y contraseña."},
        )

    ok, user, msg = await auth.authenticate_user(conn, username, password, ip_address=ip)
    if not ok:
        auth.record_ip_failure(ip)
        return JSONResponse(
            status_code=status.HTTP_401_UNAUTHORIZED,
            content={"success": False, "message": msg},
        )

    raw_token, csrf_token, _expires_at = await auth.create_session(
        conn, user, ip_address=ip, user_agent=request.headers.get("user-agent")
    )

    response.set_cookie(
        key=auth.SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(request),
        path="/",
        max_age=auth.SESSION_DURATION_HOURS * 3600,
    )

    return {
        "success": True,
        "message": "Bienvenido al Geoportal INE",
        "user": {
            "username": user["username"],
            "role": user["role"],
            "full_name": user["full_name"],
        },
        "csrf_token": csrf_token,
    }


@app.post("/api/auth/logout")
async def api_logout(
    request: Request,
    response: Response,
    session: Optional[Dict[str, Any]] = Depends(get_current_session),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Cierra la sesión validando CSRF cuando hay sesión activa y revoca el token en BD."""
    if session:
        csrf_header = request.headers.get("X-CSRF-Token")
        if not csrf_header or not secrets.compare_digest(csrf_header, session["csrf_token"]):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Token CSRF inválido o ausente.")

    token = request.cookies.get(auth.SESSION_COOKIE_NAME)
    if token:
        await auth.revoke_session(conn, token)
    if session:
        await auth.record_audit_log(
            conn,
            "LOGOUT",
            user_id=session["user_id"],
            username=session["username"],
            ip_address=_get_client_ip(request),
        )
    response.delete_cookie(
        auth.SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="lax",
        secure=_is_cookie_secure(request),
    )
    return {"success": True, "message": "Sesión finalizada."}


@app.get("/api/auth/me")
async def api_me(
    response: Response,
    session: Optional[Dict[str, Any]] = Depends(get_current_session),
):
    """Informa el estado de autenticación y token CSRF del cliente."""
    response.headers["Cache-Control"] = "no-store, private"
    if not session:
        return {"authenticated": False}
    return {
        "authenticated": True,
        "user": {
            "username": session["username"],
            "role": session["role"],
            "full_name": session["full_name"],
        },
        "csrf_token": session["csrf_token"],
    }


# ==============================================================================
# CONFIGURACION Y BOOTSTRAP
# ==============================================================================

@app.get("/api/bootstrap.js")
async def api_bootstrap(
    session: Optional[Dict[str, Any]] = Depends(get_current_session),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Inyecta el estado de arranque síncrono para el frontend."""
    mode = "supervisor" if session else "public"
    cfg = await config_store.get_current_config(conn)
    csrf = session["csrf_token"] if session else ""
    user_info = (
        json.dumps({
            "username": session["username"],
            "role": session["role"],
            "full_name": session.get("full_name") or session["username"],
        })
        if session
        else "null"
    )
    uploaded_ids = await config_store.list_uploaded_layers(conn) if session else []

    js_content = f"""// Geoportal INE - Runtime Bootstrap
window.__PORTAL_MODE__ = {json.dumps(mode)};
window.__PORTAL_CONFIG__ = {json.dumps(cfg.model_dump())};
window.__CSRF_TOKEN__ = {json.dumps(csrf)};
window.__PORTAL_USER__ = {user_info};
window.__UPLOADED_LAYERS__ = {json.dumps(uploaded_ids)};
"""
    return Response(
        content=js_content,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-store, private",
            "Cross-Origin-Resource-Policy": "same-origin",
        },
    )


@app.get("/api/config")
async def api_get_config(conn: asyncpg.Connection = Depends(db.get_db_dep)):
    """Retorna la configuración completa del geoportal."""
    cfg = await config_store.get_current_config(conn)
    return cfg.model_dump()


# ==============================================================================
# MOTOR ESPACIAL CIUDADANO (BUSQUEDA, IDENTIFY Y DESCARGAS ABIERTAS)
# ==============================================================================

@app.get("/api/search")
async def api_search(
    q: str = Query(default="", max_length=120),
    layer: Optional[str] = Query(default=None),
    limit: int = Query(default=20, ge=1, le=50),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Buscador ciudadano tolerante a tildes y coordenadas directas sobre PostGIS."""
    cfg = await config_store.get_current_config(conn)
    return await spatial_service.search_portal_entities(conn, cfg, q, layer_filter=layer, limit=limit)


@app.get("/api/identify")
async def api_identify(
    lat: float = Query(..., ge=-85.0, le=85.0),
    lng: float = Query(..., ge=-180.0, le=180.0),
    z: int = Query(default=10, ge=1, le=22),
    layers: Optional[str] = Query(default=None),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Identificación instantánea multi-capa en PostGIS y WMS externos queryables."""
    cfg = await config_store.get_current_config(conn)
    active_ids: Optional[List[str]] = None
    if layers is not None and layers.strip():
        active_ids = [item.strip() for item in layers.split(",") if item.strip()]
    results = await spatial_service.identify_at_point(conn, cfg, lat, lng, zoom=z, active_layer_ids=active_ids)

    if http_client is not None:
        if active_ids is not None:
            active_set = {lid.lower() for lid in active_ids}
            ext_wms_layers = [
                l for l in cfg.layers
                if l.source_type == "external_wms" and l.id.lower() in active_set
            ]
        else:
            ext_wms_layers = [
                l for l in cfg.layers
                if l.source_type == "external_wms" and l.visible
            ]
        if ext_wms_layers:
            ext_results = await asyncio.gather(
                *[
                    external_ogc_service.query_external_wms_feature_info(http_client, l, lat, lng, z)
                    for l in ext_wms_layers
                ],
                return_exceptions=True,
            )
            for item in ext_results:
                if isinstance(item, dict) and item.get("features"):
                    results.append(item)

    return {"lat": lat, "lng": lng, "zoom": z, "layers": results}


@app.get("/api/layers/{layer_id}/download")
async def api_download_layer(
    layer_id: str,
    format: str = Query(default="csv", pattern="^(csv|geojson|shp)$"),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Descarga ciudadana de capas en CSV (UTF-8 BOM), GeoJSON o Shapefile ZIP respetando allow_download."""
    cfg = await config_store.get_current_config(conn)
    clean_id = layer_id.strip().lower()
    layer_cfg = next((l for l in cfg.layers if l.id.lower() == clean_id), None)
    if not layer_cfg:
        raise HTTPException(status_code=404, detail="Capa no encontrada en la configuración del geoportal.")
    if not layer_cfg.allow_download:
        raise HTTPException(status_code=403, detail="La descarga de esta capa no está permitida.")
    if getattr(layer_cfg, "source_type", "geoserver") != "geoserver":
        raise HTTPException(
            status_code=400,
            detail="Las capas de servicios OGC externos deben descargarse desde su origen o proxy WFS externo.",
        )

    fmt = format.strip().lower()
    if fmt == "shp" and GEOSERVER_ENABLED and http_client is not None:
        try:
            wfs_url = f"{GEOSERVER_URL}/{GEOSERVER_WORKSPACE}/wfs"
            resp = await http_client.get(
                wfs_url,
                params={
                    "service": "WFS",
                    "version": "2.0.0",
                    "request": "GetFeature",
                    "typeName": layer_cfg.geoserver_layer,
                    "outputFormat": "shape-zip",
                },
                timeout=20.0,
            )
            if resp.status_code == 200 and resp.content[:2] == b"PK":
                return RawResponse(
                    content=resp.content,
                    status_code=200,
                    headers={
                        "Content-Type": "application/zip",
                        "Content-Disposition": f'attachment; filename="{layer_cfg.id}.zip"',
                    },
                )
        except Exception as exc:
            logger.info("Fallback exportación SHP desde PostGIS para %s: %s", layer_cfg.id, exc)

    try:
        payload, media_type, filename = await spatial_service.export_layer_data(conn, layer_cfg, fmt)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    return RawResponse(
        content=payload,
        status_code=200,
        headers={
            "Content-Type": media_type,
            "Content-Disposition": f'attachment; filename="{filename}"',
        },
    )


# ==============================================================================
# ENDPOINTS ADMINISTRATIVOS (CMS, GEOSERVER, SHAPEFILES/GEOJSON)
# ==============================================================================

async def _validate_and_normalize_layer_attributes(
    conn: asyncpg.Connection,
    layer: config_schema.LayerItem,
) -> None:
    """Valida y normaliza atributos de etiquetas y clasificación contra el esquema real."""
    if getattr(layer, "source_type", "geoserver") != "geoserver":
        return

    needs_labels = bool(layer.labels and layer.labels.enabled)
    needs_class = layer.style.type in ("categorized", "choropleth") and bool((layer.style.attribute or "").strip())

    if needs_labels and not (layer.labels.attribute or "").strip():
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=f"La capa '{layer.title}' tiene etiquetas activadas pero no tiene campo atributo seleccionado.",
        )

    if not needs_labels and not needs_class:
        return

    known_cols: List[str] = []
    try:
        cols_dict = await spatial_service.get_table_columns(conn, layer.geoserver_layer)
        known_cols = [c for c in cols_dict.keys() if c != "geom"]
    except Exception:
        known_cols = []

    if not known_cols and GEOSERVER_ENABLED and http_client is not None:
        try:
            fields = await geoserver_client.describe_layer_feature_type(http_client, layer.geoserver_layer)
            known_cols = [f["name"] for f in fields if f.get("name")]
        except Exception:
            known_cols = []

    if not known_cols:
        return

    lower_map = {c.lower(): c for c in known_cols}
    avail_preview = ", ".join(known_cols[:12])

    if needs_labels:
        attr = layer.labels.attribute.strip()
        if attr.lower() in lower_map:
            layer.labels.attribute = lower_map[attr.lower()]
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"El campo de etiqueta '{attr}' no existe en la capa '{layer.title}'. Campos disponibles: {avail_preview}",
            )

    if needs_class:
        sattr = layer.style.attribute.strip()
        if sattr.lower() in lower_map:
            layer.style.attribute = lower_map[sattr.lower()]
        else:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"El campo clasificador '{sattr}' no existe en la capa '{layer.title}'. Campos disponibles: {avail_preview}",
            )


async def _resolve_layer_smart_label_attr(
    conn: Optional[asyncpg.Connection],
    layer: config_schema.LayerItem,
    smart_cfg: Optional[config_schema.SmartPointLabelsConfig],
) -> Optional[str]:
    """Resuelve el atributo de etiquetado inteligente para una capa de puntos sin etiqueta manual."""
    if not smart_cfg or not smart_cfg.enabled:
        return None
    if getattr(layer, "source_type", "geoserver") != "geoserver":
        return None
    if "point" not in (layer.geometry_type or "").lower():
        return None
    if layer.labels and layer.labels.enabled and (layer.labels.attribute or "").strip():
        return None

    cols: Dict[str, str] = {}
    if conn is not None:
        try:
            cols = await spatial_service.get_table_columns(conn, layer.geoserver_layer)
        except Exception:
            cols = {}

    if cols:
        return spatial_service.resolve_smart_label_attribute(layer, cols)
    return layer.search_fields[0] if layer.search_fields else None


async def _audit_and_repair_geoserver_styles(
    cfg: config_schema.PortalConfig,
    conn: Optional[asyncpg.Connection] = None,
) -> Dict[str, Any]:
    """Audita los SLD publicados en GeoServer y auto-repara estilos faltantes, inválidos o sin etiquetado inteligente."""
    if not GEOSERVER_ENABLED or http_client is None:
        return {"checked": 0, "repaired": []}

    repaired: List[str] = []
    checked = 0
    smart_cfg = getattr(cfg, "smart_point_labels", None)
    for layer in cfg.layers:
        if getattr(layer, "source_type", "geoserver") != "geoserver":
            continue
        checked += 1
        style_name = f"style_{layer.id}"
        current_sld = await geoserver_client.get_style_sld(http_client, style_name)
        smart_attr = await _resolve_layer_smart_label_attr(conn, layer, smart_cfg)
        needs_smart_upgrade = bool(smart_attr) and (current_sld is not None and "TextSymbolizer" not in current_sld)
        needs_repair = (
            current_sld is None
            or len(sld_builder.validate_sld_xml(current_sld, raise_on_error=False)) > 0
            or needs_smart_upgrade
        )
        if needs_repair:
            try:
                sld_xml = sld_builder.build_sld_for_layer(
                    layer,
                    style_name,
                    smart_point_labels=smart_cfg,
                    resolved_label_attr=smart_attr,
                )
                ok_pub = await geoserver_client.publish_or_update_style(http_client, style_name, sld_xml)
                if ok_pub:
                    await geoserver_client.assign_style_to_layer(http_client, layer.geoserver_layer, style_name)
                    repaired.append(layer.id)
            except Exception as exc:
                logger.warning("No se pudo auto-reparar SLD para '%s': %s", layer.id, exc)

    if repaired:
        await geoserver_client.reset_catalog(http_client)
    return {"checked": checked, "repaired": repaired}


async def _sync_all_styles_parallel(
    cfg: config_schema.PortalConfig,
    conn: Optional[asyncpg.Connection] = None,
) -> Dict[str, Any]:
    """Sincroniza en paralelo los estilos SLD de todas las capas hacia GeoServer y reporta fallos."""
    if not GEOSERVER_ENABLED:
        return {"ok": True, "synced": [], "failed": [], "mode": "postgis-native"}
    gs_layers = [l for l in cfg.layers if getattr(l, "source_type", "geoserver") == "geoserver"]
    if http_client is None:
        return {"ok": False, "synced": [], "failed": [l.id for l in gs_layers]}

    smart_cfg = getattr(cfg, "smart_point_labels", None)
    smart_attrs: Dict[str, Optional[str]] = {}
    for layer in gs_layers:
        smart_attrs[layer.id] = await _resolve_layer_smart_label_attr(conn, layer, smart_cfg)

    sem = asyncio.Semaphore(4)

    async def _sync_one(layer: config_schema.LayerItem):
        async with sem:
            try:
                sld_xml = sld_builder.build_sld_for_layer(
                    layer,
                    smart_point_labels=smart_cfg,
                    resolved_label_attr=smart_attrs.get(layer.id),
                )
                style_name = f"style_{layer.id}"
                ok_pub = await geoserver_client.publish_or_update_style(http_client, style_name, sld_xml)
                if not ok_pub:
                    logger.warning("GeoServer rechazó publicación de estilo '%s' para capa '%s'", style_name, layer.id)
                    return layer.id, False
                ok_assign = await geoserver_client.assign_style_to_layer(http_client, layer.geoserver_layer, style_name)
                if not ok_assign:
                    logger.warning("GeoServer rechazó asignación de estilo '%s' a capa '%s'", style_name, layer.id)
                    return layer.id, False
                return layer.id, True
            except Exception as exc:
                logger.warning("No se pudo sincronizar SLD para '%s': %s", layer.id, exc)
                return layer.id, False

    results = await asyncio.gather(*[_sync_one(l) for l in gs_layers], return_exceptions=False)
    synced = [lid for lid, ok in results if ok]
    failed = [lid for lid, ok in results if not ok]
    if synced:
        await geoserver_client.reset_catalog(http_client)
    return {"ok": len(failed) == 0, "synced": synced, "failed": failed}


@app.put("/api/admin/config")
async def api_save_config(
    new_cfg_data: Dict[str, Any],
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Guarda y publica la configuración de capas, estilos y herramientas."""
    payload = dict(new_cfg_data)
    raw_summary = payload.pop("summary", None) or request.headers.get("X-Config-Summary") or "Publicación desde Modo Supervisor"

    try:
        parsed_config = config_schema.PortalConfig.model_validate(payload)
    except Exception as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Esquema inválido: {e}")

    for layer in parsed_config.layers:
        await _validate_and_normalize_layer_attributes(conn, layer)

    try:
        saved_cfg = await config_store.save_config(conn, parsed_config, updated_by=session["username"], summary=raw_summary)
    except config_store.ConflictError as ce:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(ce))

    sync_res = await _sync_all_styles_parallel(saved_cfg, conn)
    suffix = f"_{session['user_id']}"
    for k in [key for key in _draft_styles_cache if key.endswith(suffix)]:
        _draft_styles_cache.pop(k, None)
    if GEOSERVER_ENABLED and http_client is not None:
        await geoserver_client.cleanup_draft_styles(http_client, user_id=session["user_id"])

    await auth.record_audit_log(
        conn,
        "CONFIG_SAVE",
        user_id=session["user_id"],
        username=session["username"],
        details={
            "version": saved_cfg.version,
            "layers_count": len(saved_cfg.layers),
            "summary": raw_summary,
            "geoserver_sync_ok": sync_res["ok"],
            "geoserver_failed": sync_res["failed"],
        },
        ip_address=_get_client_ip(request),
    )

    return {"success": True, "config": saved_cfg.model_dump(), "geoserver_sync": sync_res}


@app.post("/api/admin/preview-style")
async def api_preview_style(
    payload: Dict[str, Any],
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Genera un estilo temporal __draft_* para preview en vivo sin alterar producción."""
    layer_dict = payload.get("layer")
    if not layer_dict:
        raise HTTPException(status_code=400, detail="Falta objeto layer.")

    try:
        layer_item = config_schema.LayerItem.model_validate(layer_dict)
    except ValidationError as ve:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Esquema de capa inválido: {ve}")
    await _validate_and_normalize_layer_attributes(conn, layer_item)
    cfg = await config_store.get_current_config(conn)
    smart_cfg = getattr(cfg, "smart_point_labels", None)
    smart_attr = await _resolve_layer_smart_label_attr(conn, layer_item, smart_cfg)
    draft_style_name = f"__draft_{layer_item.id}_{session['user_id']}"
    _draft_styles_cache[draft_style_name] = layer_item

    sld_xml = sld_builder.build_sld_for_layer(
        layer_item,
        draft_style_name,
        smart_point_labels=smart_cfg,
        resolved_label_attr=smart_attr,
    )
    if GEOSERVER_ENABLED and http_client is not None:
        try:
            await geoserver_client.publish_or_update_style(http_client, draft_style_name, sld_xml)
        except Exception as exc:
            logger.warning("No se pudo publicar estilo draft en GeoServer (se usará renderer PostGIS): %s", exc)

    return {"success": True, "style_name": draft_style_name}


@app.post("/api/admin/preview-style/cleanup")
async def api_cleanup_preview_styles(
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
):
    """Elimina los estilos temporales __draft_* del supervisor actual (todos o solo el de una capa)."""
    layer_id: Optional[str] = None
    try:
        raw_body = await request.body()
        if raw_body:
            body_json = json.loads(raw_body.decode("utf-8"))
            if isinstance(body_json, dict) and body_json.get("layer_id"):
                layer_id = str(body_json["layer_id"]).strip()
    except Exception:
        layer_id = None

    removed = 0
    if layer_id:
        draft_name = f"__draft_{layer_id}_{session['user_id']}"
        _draft_styles_cache.pop(draft_name, None)
        if GEOSERVER_ENABLED and http_client is not None:
            ok = await geoserver_client.delete_style(http_client, draft_name)
            removed = 1 if ok else 0
    else:
        suffix = f"_{session['user_id']}"
        for k in [key for key in _draft_styles_cache if key.endswith(suffix)]:
            _draft_styles_cache.pop(k, None)
        if GEOSERVER_ENABLED and http_client is not None:
            removed = await geoserver_client.cleanup_draft_styles(http_client, user_id=session["user_id"])
    return {"success": True, "removed": removed}


@app.get("/api/admin/geoserver/layers")
async def api_list_geoserver_layers(
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Lista las capas disponibles en GeoServer o PostGIS como respaldo."""
    layers: List[Dict[str, Any]] = []
    if GEOSERVER_ENABLED and http_client is not None:
        try:
            layers = await geoserver_client.get_geoserver_layers(http_client)
        except Exception:
            layers = []
    if not layers:
        layers = await spatial_service.list_postgis_layers(conn)
    return {"layers": layers}


@app.get("/api/admin/geoserver/layer-info/{layer_name}")
async def api_get_layer_info(
    layer_name: str,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Obtiene metadatos reales desde GeoServer o PostGIS como respaldo."""
    if GEOSERVER_ENABLED and http_client is not None:
        try:
            meta = await geoserver_client.get_layer_metadata(http_client, layer_name)
            if meta.get("fields") or meta.get("bbox"):
                return meta
        except Exception:
            pass
    try:
        return await spatial_service.get_postgis_layer_metadata(conn, layer_name)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))


@app.get("/api/admin/layers/{layer_id}/source-info")
async def api_get_layer_source_info(
    layer_id: str,
    request: Request,
    geoserver_layer: Optional[str] = Query(default=None),
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Retorna la naturaleza técnica y fuente real del dato de una capa (solo supervisor)."""
    cfg = await config_store.get_current_config(conn)
    layer_cfg = next((l for l in cfg.layers if l.id.lower() == layer_id.lower()), None)
    service_links = _build_layer_service_links(request, layer_cfg) if layer_cfg else None

    if layer_cfg and layer_cfg.source_type in ("external_wms", "external_wfs") and layer_cfg.external_config:
        ext = layer_cfg.external_config
        is_wms = layer_cfg.source_type == "external_wms"
        ver = ext.version or ("1.3.0" if is_wms else "2.0.0")
        return {
            "layer_id": layer_id,
            "geoserver_layer": ext.remote_layer,
            "geoserver_found": False,
            "nature": "WMS externo (Servicio conectado)" if is_wms else "WFS externo (Servicio conectado)",
            "protocol": f"WMS {ver} (Proxy externo)" if is_wms else f"WFS {ver} → GeoJSON (Proxy externo)",
            "source_detail": f"{ext.service_url} · capa remota: {ext.remote_layer}",
            "institution": layer_cfg.institution or layer_cfg.source,
            "datastore": f"Servicio externo #{ext.service_id}" if ext.service_id else "Servicio externo",
            "srs": "EPSG:4326 / EPSG:3857",
            "connection": None,
            "postgis_local": None,
            "upload_origin": None,
            "sld_valid": None,
            "sld_warnings": [],
            "service_links": service_links,
        }

    gs_layer_name = (layer_cfg.geoserver_layer if layer_cfg else None) or geoserver_layer or f"{GEOSERVER_WORKSPACE}:{layer_id}"

    gs_info = (
        await geoserver_client.get_layer_source_details(http_client, gs_layer_name)
        if GEOSERVER_ENABLED and http_client is not None
        else None
    )

    postgis_local: Optional[Dict[str, Any]] = None
    upload_origin: Optional[Dict[str, Any]] = None
    table_name: Optional[str] = None
    try:
        table_name = spatial_service.validate_identifier(gs_layer_name)
    except ValueError:
        table_name = None

    if table_name:
        pg_row = await conn.fetchrow(
            """
            SELECT f_table_schema, f_table_name, type, srid
            FROM geometry_columns
            WHERE f_table_schema = 'public' AND f_table_name = $1
            LIMIT 1
            """,
            table_name,
        )
        if pg_row:
            postgis_local = {
                "host": db.DB_HOST,
                "port": str(db.DB_PORT),
                "database": db.DB_NAME,
                "schema": pg_row["f_table_schema"],
                "table": pg_row["f_table_name"],
                "geometry_type": pg_row["type"],
                "srid": int(pg_row["srid"]) if pg_row["srid"] is not None else None,
            }

        try:
            up_row = await conn.fetchrow(
                """
                SELECT layer_id, table_name, source_format, record_count, uploaded_by, created_at
                FROM auth.uploaded_layers
                WHERE layer_id = $1 OR table_name = $2
                LIMIT 1
                """,
                layer_id.lower(),
                table_name,
            )
            if up_row:
                fmt = (up_row["source_format"] or "").lower()
                upload_origin = {
                    "format": fmt,
                    "label": "Shapefile (.zip)" if fmt == "shapefile" else ("GeoJSON" if fmt == "geojson" else fmt),
                    "record_count": up_row["record_count"],
                    "uploaded_by": up_row["uploaded_by"],
                }
        except Exception:
            upload_origin = None

    if gs_info:
        nature = gs_info["nature"]
        protocol = gs_info["protocol"] if postgis_local else gs_info["protocol"].replace(" + PostGIS", "")
        source_detail = gs_info["source_detail"]
        datastore = gs_info.get("store_name")
        connection = gs_info.get("connection")
        srs = gs_info.get("srs") or (f"EPSG:{postgis_local['srid']}" if postgis_local and postgis_local.get("srid") else None)
    elif postgis_local:
        nature = "PostgreSQL / PostGIS (directo)"
        protocol = "WMS nativo PostGIS (/proxy/wms) · PostGIS directo"
        source_detail = f"{db.DB_HOST}:{db.DB_PORT} / BD: {db.DB_NAME} · tabla: {postgis_local['schema']}.{postgis_local['table']}"
        datastore = None
        connection = {
            "host": db.DB_HOST,
            "port": str(db.DB_PORT),
            "database": db.DB_NAME,
            "schema": postgis_local["schema"],
            "table": postgis_local["table"],
        }
        srs = f"EPSG:{postgis_local['srid']}" if postgis_local.get("srid") else None
    else:
        nature = "No determinada"
        protocol = "WMS (/proxy/wms)"
        source_detail = "Sin origen detectado en GeoServer ni PostGIS"
        datastore = None
        connection = None
        srs = None

    sld_valid: Optional[bool] = None
    sld_warnings: List[str] = []
    if GEOSERVER_ENABLED and http_client is not None:
        style_name = f"style_{layer_cfg.id if layer_cfg else layer_id}"
        sld_text = await geoserver_client.get_style_sld(http_client, style_name)
        if sld_text:
            sld_warnings = sld_builder.validate_sld_xml(sld_text, raise_on_error=False)
            sld_valid = len(sld_warnings) == 0

    return {
        "layer_id": layer_id,
        "geoserver_layer": gs_layer_name,
        "geoserver_found": bool(gs_info),
        "nature": nature,
        "protocol": protocol,
        "source_detail": source_detail,
        "institution": (layer_cfg.institution if layer_cfg else None) or "Instituto Nacional de Estadística (INE)",
        "datastore": datastore,
        "srs": srs,
        "connection": connection,
        "postgis_local": postgis_local,
        "upload_origin": upload_origin,
        "sld_valid": sld_valid,
        "sld_warnings": sld_warnings,
        "service_links": service_links,
    }


@app.post("/api/admin/geoserver/prepare-layer")
async def api_prepare_geoserver_layer(
    payload: Dict[str, Any],
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Asegura el estilo SLD inicial style_<id> en GeoServer (tolerante a fallos de red)."""
    layer_dict = payload.get("layer")
    if not layer_dict:
        raise HTTPException(status_code=400, detail="Falta objeto layer.")

    try:
        layer_item = config_schema.LayerItem.model_validate(layer_dict)
    except ValidationError as ve:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=f"Esquema de capa inválido: {ve}")
    await _validate_and_normalize_layer_attributes(conn, layer_item)
    style_name = f"style_{layer_item.id}"
    gs_synced = False
    if GEOSERVER_ENABLED and http_client is not None:
        try:
            exists = await geoserver_client.style_exists(http_client, style_name)
            if exists:
                gs_synced = True
            else:
                cfg = await config_store.get_current_config(conn)
                smart_cfg = getattr(cfg, "smart_point_labels", None)
                smart_attr = await _resolve_layer_smart_label_attr(conn, layer_item, smart_cfg)
                sld_xml = sld_builder.build_sld_for_layer(
                    layer_item,
                    style_name,
                    smart_point_labels=smart_cfg,
                    resolved_label_attr=smart_attr,
                )
                ok_pub = await geoserver_client.publish_or_update_style(http_client, style_name, sld_xml)
                if ok_pub:
                    gs_synced = await geoserver_client.assign_style_to_layer(http_client, layer_item.geoserver_layer, style_name)
        except Exception as exc:
            logger.warning("No se pudo preparar estilo en GeoServer para %s: %s", layer_item.id, exc)

    return {"success": True, "style_name": style_name, "geoserver_synced": gs_synced}


@app.get("/api/admin/geoserver/describe/{layer_name}")
async def api_describe_layer(
    layer_name: str,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Obtiene atributos reales combinando PostGIS y GeoServer."""
    fields: List[Dict[str, str]] = []
    try:
        cols = await spatial_service.get_table_columns(conn, layer_name)
        fields = [
            {"name": col, "type": dtype}
            for col, dtype in cols.items()
            if col not in ("gid", "geom")
        ]
    except Exception:
        fields = []

    if not fields and GEOSERVER_ENABLED and http_client is not None:
        fields = await geoserver_client.describe_layer_feature_type(http_client, layer_name)

    return {"fields": fields}


@app.get("/api/admin/geoserver/field-stats")
async def api_field_stats(
    layer: str,
    field: str,
    method: str = Query(default="equal_interval", pattern="^(equal_interval|quantile)$"),
    classes: int = Query(default=5, ge=2, le=9),
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Calcula valores únicos o rangos numéricos (intervalos iguales o cuantiles) de un campo."""
    try:
        return await spatial_service.compute_field_stats_and_breaks(
            conn, layer, field, method=method, num_classes=classes
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        logger.error("Error calculando stats de campo %s.%s: %s", layer, field, e)
        raise HTTPException(status_code=500, detail=f"Error calculando estadísticas del campo: {e}")


async def _handle_layer_upload(
    request: Request,
    session: Dict[str, Any],
    conn: asyncpg.Connection,
) -> Dict[str, Any]:
    """Handler unificado para subida asíncrona de Shapefile (.zip) y GeoJSON (.geojson/.json) con streaming limitado."""
    max_bytes = shapefile_service.MAX_UNCOMPRESSED_SIZE_BYTES
    chunks: List[bytes] = []
    total_bytes = 0
    async for chunk in request.stream():
        total_bytes += len(chunk)
        if total_bytes > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"El archivo excede el límite máximo permitido de {max_bytes // (1024 * 1024)} MB.",
            )
        chunks.append(chunk)
    contents = b"".join(chunks)
    if not contents or len(contents) < 4:
        raise HTTPException(status_code=400, detail="El archivo enviado está vacío o es inválido.")

    raw_title = request.headers.get("X-Layer-Title", "")
    title = urllib.parse.unquote(raw_title).strip() or None
    raw_fname = request.headers.get("X-File-Name", "")
    filename = urllib.parse.unquote(raw_fname).strip() or "capa_subida"

    is_zip = contents[:2] == b"PK"
    is_json_ext = filename.lower().endswith((".geojson", ".json"))
    stripped = contents.lstrip()[:1]

    try:
        if is_zip:
            result = await shapefile_service.process_and_publish_shapefile(
                contents,
                title_override=title,
                uploaded_by=session["username"],
                http_client=http_client,
            )
            fmt = "shapefile"
        elif is_json_ext or stripped == b"{":
            result = await shapefile_service.process_and_publish_geojson(
                contents,
                filename=filename,
                title_override=title,
                uploaded_by=session["username"],
                http_client=http_client,
            )
            fmt = "geojson"
        else:
            raise ValueError("Formato no soportado. Envía un Shapefile empaquetado en .zip o un archivo .geojson.")

        await auth.record_audit_log(
            conn,
            "LAYER_UPLOAD",
            user_id=session["user_id"],
            username=session["username"],
            details={"layer_id": result["layer_id"], "format": fmt, "records": result["record_count"]},
            ip_address=_get_client_ip(request),
        )
        return result
    except Exception as e:
        logger.error("Error procesando capa subida: %s", e)
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/admin/layers/upload")
async def api_upload_layer(
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Sube y publica una capa vectorial (.zip Shapefile o .geojson)."""
    return await _handle_layer_upload(request, session, conn)


@app.post("/api/admin/shapefiles/upload")
async def api_upload_shapefile(
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Alias retrocompatible para subida de Shapefiles/GeoJSON."""
    return await _handle_layer_upload(request, session, conn)


# ==============================================================================
# GOBERNANZA EXCLUSIVA DEL ROL ADMIN (USUARIOS, HISTORIAL, ROLLBACK, AUDITORIA)
# ==============================================================================

@app.get("/api/admin/users")
async def api_list_users(
    session: Dict[str, Any] = Depends(require_admin),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Lista los usuarios administrativos."""
    return {"users": await auth.list_users(conn)}


@app.post("/api/admin/users")
async def api_create_user(
    payload: Dict[str, Any],
    request: Request,
    session: Dict[str, Any] = Depends(require_admin),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Crea un usuario supervisor o admin."""
    try:
        user = await auth.create_user(
            conn,
            username=payload.get("username", ""),
            password=payload.get("password", ""),
            role=payload.get("role", "supervisor"),
            full_name=payload.get("full_name"),
            email=payload.get("email"),
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    await auth.record_audit_log(
        conn,
        "USER_CREATE",
        user_id=session["user_id"],
        username=session["username"],
        details={"target_username": user["username"], "role": user["role"]},
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "user": user}


@app.patch("/api/admin/users/{user_id}")
async def api_update_user(
    user_id: int,
    payload: Dict[str, Any],
    request: Request,
    session: Dict[str, Any] = Depends(require_admin),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Actualiza estado, rol, desbloqueo o contraseña de un usuario."""
    try:
        updated = await auth.update_user(
            conn,
            target_user_id=user_id,
            actor_user_id=session["user_id"],
            is_active=payload.get("is_active"),
            role=payload.get("role"),
            full_name=payload.get("full_name"),
            email=payload.get("email"),
            unlock=bool(payload.get("unlock", False)),
            new_password=payload.get("new_password"),
        )
    except LookupError as le:
        raise HTTPException(status_code=404, detail=str(le))
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    await auth.record_audit_log(
        conn,
        "USER_UPDATE",
        user_id=session["user_id"],
        username=session["username"],
        details={"target_user_id": user_id, "target_username": updated["username"], "unlock": bool(payload.get("unlock"))},
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "user": updated}


@app.get("/api/admin/config/history")
async def api_config_history(
    limit: int = Query(default=25, ge=1, le=100),
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Retorna el historial de versiones de configuración."""
    history = await config_store.get_config_history(conn, limit=limit)
    return {"history": history}


@app.post("/api/admin/config/rollback/{target_version}")
async def api_config_rollback(
    target_version: int,
    request: Request,
    session: Dict[str, Any] = Depends(require_admin),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Restaura una versión previa de la configuración y resincroniza estilos en GeoServer."""
    try:
        restored = await config_store.rollback_to_version(conn, target_version, updated_by=session["username"])
    except ValueError as ve:
        raise HTTPException(status_code=404, detail=str(ve))

    sync_res = await _sync_all_styles_parallel(restored, conn)

    await auth.record_audit_log(
        conn,
        "CONFIG_ROLLBACK",
        user_id=session["user_id"],
        username=session["username"],
        details={
            "restored_from": target_version,
            "new_version": restored.version,
            "geoserver_sync_ok": sync_res["ok"],
        },
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "config": restored.model_dump(), "geoserver_sync": sync_res}


@app.get("/api/admin/audit-log")
async def api_audit_log(
    limit: int = Query(default=100, ge=1, le=300),
    action: Optional[str] = Query(default=None),
    session: Dict[str, Any] = Depends(require_admin),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Retorna registros recientes de auditoría administrativa."""
    logs = await auth.list_audit_logs(conn, limit=limit, action_filter=action)
    return {"logs": logs}


@app.delete("/api/admin/layers/{layer_id}/storage")
async def api_delete_layer_storage(
    layer_id: str,
    request: Request,
    session: Dict[str, Any] = Depends(require_admin),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Elimina permanentemente de PostGIS/GeoServer una capa subida dinámicamente."""
    try:
        res = await shapefile_service.delete_uploaded_layer(layer_id, http_client=http_client)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    # Si la capa aún estaba en PortalConfig, quitarla y guardar nueva versión
    cfg = await config_store.get_current_config(conn)
    clean_id = res["deleted_layer_id"]
    filtered = [l for l in cfg.layers if l.id.lower() != clean_id]
    updated_cfg_dict = None
    if len(filtered) != len(cfg.layers):
        reordered = [l.model_copy(update={"order": idx}) for idx, l in enumerate(filtered, start=1)]
        new_cfg = cfg.model_copy(update={"layers": reordered})
        saved = await config_store.save_config(
            conn, new_cfg, updated_by=session["username"], summary=f"Eliminación de capa subida '{clean_id}'"
        )
        updated_cfg_dict = saved.model_dump()

    await auth.record_audit_log(
        conn,
        "LAYER_STORAGE_DELETE",
        user_id=session["user_id"],
        username=session["username"],
        details={"layer_id": clean_id},
        ip_address=_get_client_ip(request),
    )
    return {"success": True, **res, "config": updated_cfg_dict}


# ==============================================================================
# SERVICIOS EXTERNOS WMS / WFS (EXPLORACION Y CONEXION PERMANENTE)
# ==============================================================================

@app.get("/api/admin/external-services")
async def api_list_external_services(
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Lista los servicios externos WMS/WFS registrados y sus capas conectadas."""
    services = await external_ogc_service.list_external_services(conn)
    cfg = await config_store.get_current_config(conn)

    by_service: Dict[int, List[Dict[str, Any]]] = {}
    for l in cfg.layers:
        if l.source_type in ("external_wms", "external_wfs") and l.external_config and l.external_config.service_id is not None:
            sid = int(l.external_config.service_id)
            by_service.setdefault(sid, []).append({
                "id": l.id,
                "title": l.title,
                "group": l.group,
                "institution": l.institution or l.source,
                "remote_layer": l.external_config.remote_layer,
                "source_type": l.source_type,
                "visible": l.visible,
            })

    for svc in services:
        svc["connected_layers"] = by_service.get(svc["id"], [])
    return {"services": services}


@app.post("/api/admin/external-services/explore")
async def api_explore_external_service(
    payload: Dict[str, Any],
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Explora un servicio WMS/WFS vía GetCapabilities y devuelve las capas disponibles."""
    if http_client is None:
        raise HTTPException(status_code=503, detail="Cliente HTTP no inicializado.")
    url = str(payload.get("url") or "").strip()
    service_type = str(payload.get("service_type") or "").strip().lower()
    if not url or service_type not in ("wms", "wfs"):
        raise HTTPException(status_code=400, detail="Debes indicar 'url' válida y 'service_type' ('wms' o 'wfs').")

    try:
        catalog = await external_ogc_service.explore_external_service(http_client, url, service_type)
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Error consultando el servicio externo: {exc}")

    cfg = await config_store.get_current_config(conn)
    norm_url = catalog["url"].rstrip("/").lower()
    connected_map: Dict[str, str] = {}
    for l in cfg.layers:
        if l.external_config and l.external_config.service_type == service_type:
            if l.external_config.service_url.rstrip("/").lower() == norm_url:
                connected_map[l.external_config.remote_layer] = l.id

    for item in catalog.get("layers", []):
        rname = item.get("name", "")
        item["already_connected"] = rname in connected_map
        item["connected_layer_id"] = connected_map.get(rname)

    return catalog


@app.post("/api/admin/external-services")
async def api_register_external_service(
    payload: Dict[str, Any],
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Registra o actualiza permanentemente un servicio externo WMS/WFS con su institución."""
    try:
        svc = await external_ogc_service.create_or_update_external_service(
            conn,
            name=str(payload.get("name") or ""),
            institution=str(payload.get("institution") or ""),
            service_type=str(payload.get("service_type") or ""),
            url=str(payload.get("url") or ""),
            version=str(payload.get("version") or ""),
            description=str(payload.get("description") or ""),
            created_by=session["username"],
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))

    await auth.record_audit_log(
        conn,
        "EXTERNAL_SERVICE_REGISTER",
        user_id=session["user_id"],
        username=session["username"],
        details={
            "service_id": svc["id"],
            "service_type": svc["service_type"],
            "institution": svc["institution"],
            "url": svc["url"],
        },
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "service": svc}


@app.post("/api/admin/external-services/{service_id}/connect-layers")
async def api_connect_external_layers(
    service_id: int,
    payload: Dict[str, Any],
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Conecta capas seleccionadas de un servicio externo y las guarda de inmediato en PortalConfig."""
    svc = await external_ogc_service.get_external_service(conn, service_id)
    if not svc:
        raise HTTPException(status_code=404, detail="Servicio externo no encontrado o inactivo.")

    selected = payload.get("layers") or []
    if not isinstance(selected, list) or not selected:
        raise HTTPException(status_code=400, detail="Debes seleccionar al menos una capa para conectar.")

    target_group = str(payload.get("group") or "Servicios Externos").strip() or "Servicios Externos"
    cfg = await config_store.get_current_config(conn)
    new_layers = list(cfg.layers)
    existing_ids = {l.id.lower() for l in new_layers}
    already_remote = {
        (l.external_config.service_id, l.external_config.remote_layer)
        for l in new_layers
        if l.external_config and l.external_config.service_id is not None
    }

    added: List[config_schema.LayerItem] = []
    from datetime import datetime
    curr_year = str(datetime.now().year)

    for raw in selected:
        if not isinstance(raw, dict):
            continue
        remote_name = str(raw.get("name") or "").strip()
        if not remote_name:
            continue
        if (service_id, remote_name) in already_remote:
            continue

        lid = external_ogc_service.make_external_layer_id(service_id, remote_name, existing_ids)
        title = str(raw.get("title") or remote_name).strip()[:160]
        abstract = str(raw.get("abstract") or "").strip()
        if not abstract:
            abstract = f"Capa {svc['service_type'].upper()} conectada desde {svc['institution']} ({svc['name']})."

        raw_bbox = raw.get("bbox")
        valid_bbox = (
            [float(x) for x in raw_bbox]
            if isinstance(raw_bbox, list) and len(raw_bbox) == 4 and all(isinstance(x, (int, float)) for x in raw_bbox)
            else None
        )
        geom_type = str(raw.get("geometry_type") or "Polygon")
        if geom_type not in ("Polygon", "MultiPolygon", "LineString", "MultiLineString", "Point", "MultiPoint"):
            geom_type = "Polygon"

        is_wms = svc["service_type"] == "wms"
        ext_cfg = config_schema.ExternalLayerConfig(
            service_id=service_id,
            service_type=svc["service_type"],
            service_url=svc["url"],
            remote_layer=remote_name,
            version=str(raw.get("version") or svc["version"] or ("1.3.0" if is_wms else "2.0.0")),
            legend_url=raw.get("legend_url") if is_wms else None,
            queryable=bool(raw.get("queryable", True)) if is_wms else True,
            output_format=raw.get("output_format") if not is_wms else None,
        )

        layer_item = config_schema.LayerItem(
            id=lid,
            title=title,
            group=target_group,
            description=abstract,
            institution=svc["institution"],
            source=svc["institution"],
            updated_year=curr_year,
            source_type="external_wms" if is_wms else "external_wfs",
            external_config=ext_cfg,
            geoserver_layer=remote_name,
            geometry_type=geom_type,
            visible=True,
            opacity=0.85,
            order=len(new_layers) + 1,
            bbox=valid_bbox,
            allow_download=not is_wms,
        )
        new_layers.append(layer_item)
        added.append(layer_item)
        already_remote.add((service_id, remote_name))

    if not added:
        return {"success": True, "added": [], "config": cfg.model_dump(), "message": "Las capas seleccionadas ya estaban conectadas."}

    group_order = list(cfg.group_order or [])
    if target_group not in group_order:
        group_order.append(target_group)

    updated_cfg = cfg.model_copy(update={"layers": new_layers, "group_order": group_order})
    saved_cfg = await config_store.save_config(
        conn,
        updated_cfg,
        updated_by=session["username"],
        summary=f"Conexión externa {svc['service_type'].upper()} ({svc['institution']}): {len(added)} capa(s)",
    )

    await auth.record_audit_log(
        conn,
        "EXTERNAL_LAYER_CONNECT",
        user_id=session["user_id"],
        username=session["username"],
        details={
            "service_id": service_id,
            "institution": svc["institution"],
            "added_layers": [l.id for l in added],
        },
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "added": [l.model_dump() for l in added], "config": saved_cfg.model_dump()}


@app.delete("/api/admin/external-services/layers/{layer_id}")
async def api_disconnect_external_layer(
    layer_id: str,
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Da de baja permanentemente una capa externa conectada."""
    clean_id = layer_id.strip().lower()
    cfg = await config_store.get_current_config(conn)
    target = next((l for l in cfg.layers if l.id.lower() == clean_id), None)
    if not target:
        raise HTTPException(status_code=404, detail="Capa externa no encontrada.")
    if target.source_type not in ("external_wms", "external_wfs"):
        raise HTTPException(status_code=400, detail="La capa indicada no es un servicio externo.")

    remaining = [l for l in cfg.layers if l.id.lower() != clean_id]
    reordered = [l.model_copy(update={"order": idx}) for idx, l in enumerate(remaining, start=1)]

    saved_cfg = await config_store.save_config(
        conn,
        cfg.model_copy(update={"layers": reordered}),
        updated_by=session["username"],
        summary=f"Baja de capa externa '{target.title}'",
    )

    await auth.record_audit_log(
        conn,
        "EXTERNAL_LAYER_REMOVE",
        user_id=session["user_id"],
        username=session["username"],
        details={"layer_id": clean_id, "institution": target.institution},
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "config": saved_cfg.model_dump()}


@app.delete("/api/admin/external-services/{service_id}")
async def api_remove_external_service(
    service_id: int,
    request: Request,
    session: Dict[str, Any] = Depends(require_supervisor),
    conn: asyncpg.Connection = Depends(db.get_db_dep),
):
    """Da de baja un servicio externo y elimina permanentemente todas sus capas conectadas."""
    svc = await external_ogc_service.get_external_service(conn, service_id)
    if not svc:
        raise HTTPException(status_code=404, detail="Servicio externo no encontrado.")

    await external_ogc_service.deactivate_external_service(conn, service_id)
    cfg = await config_store.get_current_config(conn)
    removed_ids = [
        l.id for l in cfg.layers
        if l.external_config and l.external_config.service_id == service_id
    ]
    saved_cfg = cfg
    if removed_ids:
        remaining = [
            l for l in cfg.layers
            if not (l.external_config and l.external_config.service_id == service_id)
        ]
        reordered = [l.model_copy(update={"order": idx}) for idx, l in enumerate(remaining, start=1)]
        saved_cfg = await config_store.save_config(
            conn,
            cfg.model_copy(update={"layers": reordered}),
            updated_by=session["username"],
            summary=f"Baja de servicio externo '{svc['name']}' ({svc['institution']})",
        )

    await auth.record_audit_log(
        conn,
        "EXTERNAL_SERVICE_REMOVE",
        user_id=session["user_id"],
        username=session["username"],
        details={"service_id": service_id, "institution": svc["institution"], "removed_layers": removed_ids},
        ip_address=_get_client_ip(request),
    )
    return {"success": True, "removed_layers": removed_ids, "config": saved_cfg.model_dump()}


# ==============================================================================
# PROXIES SEGUROS PARA CAPAS EXTERNAS WMS / WFS (POR LAYER_ID REGISTRADO)
# ==============================================================================

@app.get("/proxy/external/wms/{layer_id}")
async def proxy_external_wms(layer_id: str, request: Request):
    """Proxy seguro para capas WMS externas registradas en PortalConfig."""
    if http_client is None:
        raise HTTPException(status_code=503, detail="Cliente HTTP no disponible.")

    async with db.get_connection() as conn:
        cfg = await config_store.get_current_config(conn)
    layer_cfg = next((l for l in cfg.layers if l.id.lower() == layer_id.strip().lower()), None)
    if not layer_cfg or layer_cfg.source_type != "external_wms" or not layer_cfg.external_config:
        raise HTTPException(status_code=404, detail="Capa WMS externa no registrada.")

    ext = layer_cfg.external_config
    raw_params = _parse_unique_query_params(request)
    params = {k: v for k, v in raw_params.items() if k.lower() in ALLOWED_WMS_PARAMS and k.lower() != "_v"}
    params_lower = {k.lower(): v for k, v in params.items()}
    req_op = params_lower.get("request", "getmap").strip().lower()

    if req_op == "getlegendgraphic" and ext.legend_url:
        try:
            target_url = external_ogc_service.validate_external_url(ext.legend_url)
            resp = await external_ogc_service.safe_http_get(http_client, target_url, timeout=10.0)
            if resp.status_code == 200 and resp.content:
                return RawResponse(
                    content=resp.content,
                    status_code=200,
                    headers={
                        "Content-Type": resp.headers.get("Content-Type", "image/png"),
                        "Cache-Control": "public, max-age=300",
                    },
                )
        except Exception as exc:
            logger.debug("Fallback GetLegendGraphic para %s: %s", layer_id, exc)

    try:
        base_url = external_ogc_service.validate_external_url(ext.service_url)
        if req_op == "getlegendgraphic":
            params.setdefault("SERVICE", "WMS")
            params.setdefault("VERSION", ext.version or "1.3.0")
            params.setdefault("REQUEST", "GetLegendGraphic")
            params.setdefault("FORMAT", "image/png")
            params["LAYER"] = ext.remote_layer
        else:
            params.setdefault("SERVICE", "WMS")
            params.setdefault("VERSION", ext.version or "1.3.0")
            params["LAYERS"] = ext.remote_layer

        target_url = external_ogc_service.build_ogc_url(base_url, params)
        resp = await external_ogc_service.safe_http_get(http_client, target_url, timeout=15.0)
        content_type = resp.headers.get("Content-Type", "image/png")
        return RawResponse(
            content=resp.content,
            status_code=resp.status_code,
            headers={
                "Content-Type": content_type,
                "Cache-Control": "public, max-age=180" if resp.status_code == 200 else "no-store",
            },
        )
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as exc:
        logger.warning("Error en proxy WMS externo para %s: %s", layer_id, exc)
        raise HTTPException(status_code=502, detail="Error de comunicación con servicio WMS externo.")


@app.get("/proxy/external/wfs/{layer_id}")
async def proxy_external_wfs(
    layer_id: str,
    bbox: Optional[str] = Query(default=None),
    max_features: int = Query(default=2000, ge=1, le=5000),
):
    """Proxy seguro para capas WFS externas registradas; entrega GeoJSON EPSG:4326."""
    if http_client is None:
        raise HTTPException(status_code=503, detail="Cliente HTTP no disponible.")

    async with db.get_connection() as conn:
        cfg = await config_store.get_current_config(conn)
    layer_cfg = next((l for l in cfg.layers if l.id.lower() == layer_id.strip().lower()), None)
    if not layer_cfg or layer_cfg.source_type != "external_wfs" or not layer_cfg.external_config:
        raise HTTPException(status_code=404, detail="Capa WFS externa no registrada.")

    try:
        geojson = await external_ogc_service.fetch_external_wfs_geojson(
            http_client, layer_cfg.external_config, bbox=bbox, max_features=max_features
        )
        return JSONResponse(
            content=geojson,
            headers={"Cache-Control": "public, max-age=120"},
        )
    except ValueError as ve:
        raise HTTPException(status_code=502, detail=str(ve))
    except Exception as exc:
        logger.warning("Error en proxy WFS externo para %s: %s", layer_id, exc)
        raise HTTPException(status_code=502, detail="Error de comunicación con servicio WFS externo.")


# ==============================================================================
# SERVICIOS OGC PUBLICADOS POR CAPA (/ogc/wms/{layer_id} y /ogc/wfs/{layer_id})
# ==============================================================================

async def _require_non_draft_styles(request: Request, params_lower: Dict[str, str]) -> str:
    requested_styles = f"{params_lower.get('styles', '')},{params_lower.get('style', '')}"
    if "__draft_" in requested_styles:
        token = request.cookies.get(auth.SESSION_COOKIE_NAME)
        session = None
        if token:
            async with db.get_connection() as conn:
                session = await auth.get_active_session(conn, token)
        if not session:
            raise HTTPException(status_code=403, detail="Estilo de borrador restringido a administradores.")
    return requested_styles


async def _wms_postgis_fallback_response(
    params_lower: Dict[str, str],
    requested_styles: str,
    req_op: str,
):
    """Respaldo cartográfico nativo sobre PostGIS para GetLegendGraphic, GetFeatureInfo y GetMap."""
    async with db.get_connection() as conn:
        cfg = await config_store.get_current_config(conn)

        if req_op == "getlegendgraphic":
            png_bytes = await wms_renderer.render_wms_legend(cfg, params_lower, _draft_styles_cache)
            return RawResponse(
                content=png_bytes,
                status_code=200,
                headers={
                    "Content-Type": "image/png",
                    "Cache-Control": "public, max-age=120" if "__draft_" not in requested_styles else "no-store",
                },
            )

        if req_op == "getfeatureinfo":
            try:
                srid, minx, miny, maxx, maxy = wms_renderer._parse_bbox_and_srid(params_lower)
                w = max(1, int(params_lower.get("width", "256")))
                h = max(1, int(params_lower.get("height", "256")))
                px = float(params_lower.get("i") or params_lower.get("x") or (w / 2))
                py = float(params_lower.get("j") or params_lower.get("y") or (h / 2))
                wx = minx + (px / w) * (maxx - minx)
                wy = maxy - (py / h) * (maxy - miny)
                pt_row = await conn.fetchrow(
                    "SELECT ST_Y(ST_Transform(ST_SetSRID(ST_MakePoint($1, $2), $3), 4326)) AS lat, "
                    "ST_X(ST_Transform(ST_SetSRID(ST_MakePoint($1, $2), $3), 4326)) AS lng",
                    wx, wy, srid,
                )
                qlayers = [
                    x.split(":")[-1].strip().lower()
                    for x in (params_lower.get("query_layers") or params_lower.get("layers") or "").split(",")
                    if x.strip()
                ]
                import math
                span_x = abs(maxx - minx)
                if srid == 4326 and span_x > 0:
                    est_zoom = max(1, min(20, int(round(math.log2((360.0 * w) / (256.0 * span_x))))))
                elif span_x > 0:
                    est_zoom = max(1, min(20, int(round(math.log2((40075016.68 * w) / (256.0 * span_x))))))
                else:
                    est_zoom = 10
                found = await spatial_service.identify_at_point(
                    conn, cfg, float(pt_row["lat"]), float(pt_row["lng"]), zoom=est_zoom, active_layer_ids=qlayers or None
                )
                features = []
                for lg in found:
                    for feat in lg.get("features", []):
                        props = {a["field"]: a["value"] for a in feat.get("attributes", [])}
                        features.append({
                            "type": "Feature",
                            "geometry": feat.get("geometry"),
                            "properties": props,
                        })
                return JSONResponse(content={"type": "FeatureCollection", "features": features})
            except Exception as exc:
                logger.warning("Fallback GetFeatureInfo falló: %s", exc)
                return JSONResponse(content={"type": "FeatureCollection", "features": []})

        try:
            png_bytes = await wms_renderer.render_wms_getmap(conn, cfg, params_lower, _draft_styles_cache)
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))

    return RawResponse(
        content=png_bytes,
        status_code=200,
        headers={
            "Content-Type": "image/png",
            "Cache-Control": "public, max-age=120" if "__draft_" not in requested_styles else "no-store",
        },
    )


def _build_postgis_wms_capabilities_xml(layer_cfg: config_schema.LayerItem, public_service_url: str) -> bytes:
    """Genera WMS 1.3.0 GetCapabilities XML nativo desde la configuración PostGIS."""
    pub_url = html_lib.escape(public_service_url.rstrip("?&/"), quote=True)
    lname = html_lib.escape(layer_cfg.geoserver_layer or layer_cfg.id)
    title = html_lib.escape(layer_cfg.title or layer_cfg.id)
    abstract = html_lib.escape(layer_cfg.description or layer_cfg.title or "")
    minx, miny, maxx, maxy = (
        layer_cfg.bbox
        if isinstance(layer_cfg.bbox, list) and len(layer_cfg.bbox) == 4
        else [-92.25, 13.73, -88.22, 17.82]
    )
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
  <Service>
    <Name>WMS</Name>
    <Title>{title} — Geoportal INE</Title>
    <Abstract>{abstract}</Abstract>
    <OnlineResource xlink:type="simple" xlink:href="{pub_url}"/>
  </Service>
  <Capability>
    <Request>
      <GetCapabilities>
        <Format>text/xml</Format>
        <DCPType><HTTP><Get><OnlineResource xlink:type="simple" xlink:href="{pub_url}?"/></Get></HTTP></DCPType>
      </GetCapabilities>
      <GetMap>
        <Format>image/png</Format>
        <DCPType><HTTP><Get><OnlineResource xlink:type="simple" xlink:href="{pub_url}?"/></Get></HTTP></DCPType>
      </GetMap>
      <GetFeatureInfo>
        <Format>application/json</Format>
        <DCPType><HTTP><Get><OnlineResource xlink:type="simple" xlink:href="{pub_url}?"/></Get></HTTP></DCPType>
      </GetFeatureInfo>
    </Request>
    <Layer>
      <Title>Geoportal INE (PostGIS Nativo)</Title>
      <CRS>EPSG:4326</CRS>
      <CRS>EPSG:3857</CRS>
      <CRS>EPSG:32616</CRS>
      <Layer queryable="1">
        <Name>{lname}</Name>
        <Title>{title}</Title>
        <Abstract>{abstract}</Abstract>
        <CRS>EPSG:4326</CRS>
        <CRS>EPSG:3857</CRS>
        <CRS>EPSG:32616</CRS>
        <EX_GeographicBoundingBox>
          <westBoundLongitude>{minx}</westBoundLongitude>
          <eastBoundLongitude>{maxx}</eastBoundLongitude>
          <southBoundLatitude>{miny}</southBoundLatitude>
          <northBoundLatitude>{maxy}</northBoundLatitude>
        </EX_GeographicBoundingBox>
      </Layer>
    </Layer>
  </Capability>
</WMS_Capabilities>"""
    return xml.encode("utf-8")


def _build_postgis_wfs_capabilities_xml(layer_cfg: config_schema.LayerItem, public_service_url: str) -> bytes:
    """Genera WFS 2.0.0 GetCapabilities XML nativo desde la configuración PostGIS."""
    pub_url = html_lib.escape(public_service_url.rstrip("?&/"), quote=True)
    lname = html_lib.escape(layer_cfg.geoserver_layer or layer_cfg.id)
    title = html_lib.escape(layer_cfg.title or layer_cfg.id)
    abstract = html_lib.escape(layer_cfg.description or layer_cfg.title or "")
    minx, miny, maxx, maxy = (
        layer_cfg.bbox
        if isinstance(layer_cfg.bbox, list) and len(layer_cfg.bbox) == 4
        else [-92.25, 13.73, -88.22, 17.82]
    )
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<wfs:WFS_Capabilities version="2.0.0"
  xmlns:wfs="http://www.opengis.net/wfs/2.0"
  xmlns:ows="http://www.opengis.net/ows/1.1"
  xmlns:xlink="http://www.w3.org/1999/xlink">
  <ows:ServiceIdentification>
    <ows:Title>{title} — Geoportal INE</ows:Title>
    <ows:Abstract>{abstract}</ows:Abstract>
    <ows:ServiceType>WFS</ows:ServiceType>
    <ows:ServiceTypeVersion>2.0.0</ows:ServiceTypeVersion>
  </ows:ServiceIdentification>
  <ows:OperationsMetadata>
    <ows:Operation name="GetCapabilities">
      <ows:DCP><ows:HTTP><ows:Get xlink:href="{pub_url}?"/></ows:HTTP></ows:DCP>
    </ows:Operation>
    <ows:Operation name="GetFeature">
      <ows:DCP><ows:HTTP><ows:Get xlink:href="{pub_url}?"/></ows:HTTP></ows:DCP>
    </ows:Operation>
  </ows:OperationsMetadata>
  <FeatureTypeList>
    <FeatureType>
      <Name>{lname}</Name>
      <Title>{title}</Title>
      <Abstract>{abstract}</Abstract>
      <DefaultCRS>urn:ogc:def:crs:EPSG::4326</DefaultCRS>
      <ows:WGS84BoundingBox>
        <ows:LowerCorner>{minx} {miny}</ows:LowerCorner>
        <ows:UpperCorner>{maxx} {maxy}</ows:UpperCorner>
      </ows:WGS84BoundingBox>
    </FeatureType>
  </FeatureTypeList>
</wfs:WFS_Capabilities>"""
    return xml.encode("utf-8")


@app.get("/ogc/wms/{layer_id}")
async def ogc_layer_wms(layer_id: str, request: Request):
    """Endpoint WMS público dedicado por capa publicada (compatible con QGIS, ArcGIS y visor)."""
    raw_params = _parse_unique_query_params(request)
    params = {k: v for k, v in raw_params.items() if k.lower() in ALLOWED_WMS_PARAMS}
    params_lower = {k.lower(): v for k, v in params.items()}

    async with db.get_connection() as conn:
        cfg = await config_store.get_current_config(conn)
    layer_cfg = next((l for l in cfg.layers if l.id.lower() == layer_id.strip().lower()), None)
    if not layer_cfg:
        raise HTTPException(status_code=404, detail="Capa no publicada en el geoportal.")
    if layer_cfg.source_type == "external_wfs":
        raise HTTPException(status_code=404, detail="Esta capa es un servicio WFS externo y no expone servicio WMS.")

    if "service" not in params_lower:
        params["SERVICE"] = "WMS"
    if "request" not in params_lower:
        params["REQUEST"] = "GetCapabilities"
    if "version" not in params_lower:
        ext_ver = layer_cfg.external_config.version if layer_cfg.external_config else ""
        params["VERSION"] = ext_ver or "1.3.0"

    params_lower = {k.lower(): v for k, v in params.items()}
    req_op = params_lower.get("request", "getcapabilities").strip().lower()
    requested_styles = await _require_non_draft_styles(request, params_lower)
    public_service_url = f"{_get_public_base_url(request)}/ogc/wms/{urllib.parse.quote(layer_cfg.id, safe='')}"

    if layer_cfg.source_type == "external_wms" and layer_cfg.external_config:
        if http_client is None:
            raise HTTPException(status_code=503, detail="Cliente HTTP no disponible.")
        ext = layer_cfg.external_config
        _drop_param_case_insensitive(params, "_v")
        if req_op == "getlegendgraphic" and ext.legend_url:
            try:
                target_url = external_ogc_service.validate_external_url(ext.legend_url)
                resp = await external_ogc_service.safe_http_get(http_client, target_url, timeout=10.0)
                if resp.status_code == 200 and resp.content:
                    return RawResponse(
                        content=resp.content,
                        status_code=200,
                        headers={
                            "Content-Type": resp.headers.get("Content-Type", "image/png"),
                            "Cache-Control": "public, max-age=300",
                        },
                    )
            except Exception as exc:
                logger.debug("Fallback GetLegendGraphic para %s: %s", layer_id, exc)
        try:
            base_url = external_ogc_service.validate_external_url(ext.service_url)
            if req_op == "getlegendgraphic":
                _drop_param_case_insensitive(params, "layer")
                params.setdefault("FORMAT", "image/png")
                params["LAYER"] = ext.remote_layer
            elif req_op in ("getmap", "getfeatureinfo"):
                _drop_param_case_insensitive(params, "layers", "query_layers")
                params["LAYERS"] = ext.remote_layer
                if req_op == "getfeatureinfo":
                    params["QUERY_LAYERS"] = ext.remote_layer
            target_url = external_ogc_service.build_ogc_url(base_url, params)
            resp = await external_ogc_service.safe_http_get(http_client, target_url, timeout=15.0)
            content_type = resp.headers.get("Content-Type", "application/xml" if req_op == "getcapabilities" else "image/png")
            content = resp.content
            if resp.status_code == 200 and (req_op == "getcapabilities" or "xml" in content_type.lower()):
                content = _rewrite_ogc_capabilities_xml(content, public_service_url)
            return RawResponse(
                content=content,
                status_code=resp.status_code,
                headers={
                    "Content-Type": content_type,
                    "Cache-Control": "public, max-age=180" if resp.status_code == 200 else "no-store",
                },
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception as exc:
            logger.warning("Error en /ogc/wms/%s externo: %s", layer_id, exc)
            raise HTTPException(status_code=502, detail="Error de comunicación con servicio WMS externo.")

    ws, short_name = _resolve_geoserver_ws_and_layer(layer_cfg.geoserver_layer)
    if req_op == "getmap":
        _drop_param_case_insensitive(params, "layers")
        params["LAYERS"] = layer_cfg.geoserver_layer
    elif req_op == "getfeatureinfo":
        _drop_param_case_insensitive(params, "layers", "query_layers")
        params["LAYERS"] = layer_cfg.geoserver_layer
        params["QUERY_LAYERS"] = layer_cfg.geoserver_layer
    elif req_op == "getlegendgraphic":
        _drop_param_case_insensitive(params, "layer")
        params["LAYER"] = layer_cfg.geoserver_layer

    params_lower = {k.lower(): v for k, v in params.items()}
    target_url = f"{GEOSERVER_URL}/{ws}/{short_name}/wms"
    if GEOSERVER_ENABLED and http_client is not None:
        try:
            resp = await http_client.get(target_url, params=params, timeout=10.0)
            content_type = resp.headers.get("Content-Type", "image/png")
            is_valid_image_req = req_op in ("getmap", "getlegendgraphic")
            if resp.status_code == 200 and (not is_valid_image_req or content_type.lower().startswith("image/")):
                content = resp.content
                if req_op == "getcapabilities" or "xml" in content_type.lower():
                    content = _rewrite_ogc_capabilities_xml(content, public_service_url)
                is_cacheable_image = (
                    content_type.lower().startswith("image/")
                    and "__draft_" not in requested_styles
                )
                return RawResponse(
                    content=content,
                    status_code=200,
                    headers={
                        "Content-Type": content_type,
                        "Cache-Control": "public, max-age=300" if (is_cacheable_image or req_op == "getcapabilities") else "no-store",
                    },
                )
        except Exception as e:
            logger.debug("GeoServer WMS por capa no disponible (%s): %s", layer_id, e)

    if req_op == "getcapabilities":
        if GEOSERVER_ENABLED:
            raise HTTPException(status_code=503, detail="Servicio WMS GetCapabilities temporalmente no disponible.")
        return RawResponse(
            content=_build_postgis_wms_capabilities_xml(layer_cfg, public_service_url),
            status_code=200,
            headers={"Content-Type": "application/xml; charset=utf-8", "Cache-Control": "public, max-age=300"},
        )

    return await _wms_postgis_fallback_response(params_lower, requested_styles, req_op)


@app.get("/ogc/wfs/{layer_id}")
async def ogc_layer_wfs(layer_id: str, request: Request):
    """Endpoint WFS dedicado por capa publicada (compatible con QGIS, ArcGIS y clientes OGC)."""
    params = _parse_unique_query_params(request)
    params_lower = {k.lower(): v for k, v in params.items()}
    if "storedquery_id" in params_lower:
        raise HTTPException(status_code=403, detail="Consultas WFS storedQuery_id no permitidas.")

    async with db.get_connection() as conn:
        cfg = await config_store.get_current_config(conn)
    layer_cfg = next((l for l in cfg.layers if l.id.lower() == layer_id.strip().lower()), None)
    if not layer_cfg:
        raise HTTPException(status_code=404, detail="Capa no publicada en el geoportal.")
    if layer_cfg.source_type == "external_wms":
        raise HTTPException(status_code=404, detail="Esta capa es un servicio WMS externo y no expone servicio WFS.")

    if "service" not in params_lower:
        params["SERVICE"] = "WFS"
    if "request" not in params_lower:
        params["REQUEST"] = "GetCapabilities"
    if "version" not in params_lower:
        ext_ver = layer_cfg.external_config.version if layer_cfg.external_config else ""
        params["VERSION"] = ext_ver or "2.0.0"

    params_lower = {k.lower(): v for k, v in params.items()}
    request_op = params_lower.get("request", "getcapabilities").strip().lower()
    output_format = params_lower.get("outputformat", "").lower()
    is_archive_download = "zip" in output_format or "shape" in output_format

    if (request_op == "getfeature" or is_archive_download) and not layer_cfg.allow_download:
        raise HTTPException(status_code=403, detail="La descarga de esta capa no está permitida.")

    public_service_url = f"{_get_public_base_url(request)}/ogc/wfs/{urllib.parse.quote(layer_cfg.id, safe='')}"

    if layer_cfg.source_type == "external_wfs" and layer_cfg.external_config:
        if http_client is None:
            raise HTTPException(status_code=503, detail="Cliente HTTP no disponible.")
        ext = layer_cfg.external_config
        try:
            base_url = external_ogc_service.validate_external_url(ext.service_url)
            if request_op in ("getfeature", "describefeaturetype"):
                _drop_param_case_insensitive(params, "typename", "typenames")
                ver_str = params_lower.get("version") or ext.version or "2.0.0"
                param_key = "typeNames" if ver_str.startswith("2.") else "typeName"
                params[param_key] = ext.remote_layer
            target_url = external_ogc_service.build_ogc_url(base_url, params)
            resp = await external_ogc_service.safe_http_get(http_client, target_url, timeout=20.0)
            content_type = resp.headers.get("Content-Type", "application/xml")
            content = resp.content
            if resp.status_code == 200 and (request_op in ("getcapabilities", "describefeaturetype") or "xml" in content_type.lower()):
                content = _rewrite_ogc_capabilities_xml(content, public_service_url)
            return RawResponse(
                content=content,
                status_code=resp.status_code,
                headers={"Content-Type": content_type},
            )
        except ValueError as ve:
            raise HTTPException(status_code=400, detail=str(ve))
        except Exception as exc:
            logger.warning("Error en /ogc/wfs/%s externo: %s", layer_id, exc)
            raise HTTPException(status_code=502, detail="Error de comunicación con servicio WFS externo.")

    ws, short_name = _resolve_geoserver_ws_and_layer(layer_cfg.geoserver_layer)
    if request_op in ("getfeature", "describefeaturetype"):
        _drop_param_case_insensitive(params, "typename", "typenames")
        ver_str = params_lower.get("version", "2.0.0")
        param_key = "typeNames" if ver_str.startswith("2.") else "typeName"
        params[param_key] = layer_cfg.geoserver_layer

    if not GEOSERVER_ENABLED:
        if request_op == "getcapabilities":
            return RawResponse(
                content=_build_postgis_wfs_capabilities_xml(layer_cfg, public_service_url),
                status_code=200,
                headers={"Content-Type": "application/xml; charset=utf-8", "Cache-Control": "public, max-age=300"},
            )
        if request_op == "describefeaturetype":
            async with db.get_connection() as conn:
                meta = await spatial_service.get_postgis_layer_metadata(conn, layer_cfg.geoserver_layer)
            return JSONResponse(content=meta)
        fmt = "shp" if is_archive_download else "geojson"
        async with db.get_connection() as conn:
            payload, media_type, filename = await spatial_service.export_layer_data(conn, layer_cfg, fmt)
        return RawResponse(
            content=payload,
            status_code=200,
            headers={
                "Content-Type": media_type,
                "Content-Disposition": f'attachment; filename="{filename}"',
            },
        )

    if http_client is None:
        raise HTTPException(status_code=503, detail="Cliente HTTP no disponible.")

    target_url = f"{GEOSERVER_URL}/{ws}/{short_name}/wfs"
    try:
        resp = await http_client.get(target_url, params=params, timeout=20.0)
        content_type = resp.headers.get("Content-Type", "application/json")
        content = resp.content
        if resp.status_code == 200 and (request_op in ("getcapabilities", "describefeaturetype") or "xml" in content_type.lower()):
            content = _rewrite_ogc_capabilities_xml(content, public_service_url)
        return RawResponse(
            content=content,
            status_code=resp.status_code,
            headers={"Content-Type": content_type},
        )
    except Exception as e:
        logger.error("Error en /ogc/wfs/%s: %s", layer_id, e)
        raise HTTPException(status_code=502, detail="Error de comunicación con GeoServer.")


# ==============================================================================
# PROXIES WMS / WFS DE GEOSERVER
# ==============================================================================

@app.get("/proxy/wms")
async def proxy_wms(request: Request):
    """Proxy WMS hacia GeoServer con whitelist de parámetros y defensa anti-HPP."""
    raw_params = _parse_unique_query_params(request)
    params = {k: v for k, v in raw_params.items() if k.lower() in ALLOWED_WMS_PARAMS}
    params_lower = {k.lower(): v for k, v in params.items()}
    req_op = params_lower.get("request", "getmap").strip().lower()
    requested_styles = await _require_non_draft_styles(request, params_lower)

    target_url = f"{GEOSERVER_URL}/{GEOSERVER_WORKSPACE}/wms"
    if GEOSERVER_ENABLED and http_client is not None:
        try:
            resp = await http_client.get(target_url, params=params, timeout=4.0)
            content_type = resp.headers.get("Content-Type", "image/png")
            is_valid_image_req = req_op in ("getmap", "getlegendgraphic")
            if resp.status_code == 200 and (not is_valid_image_req or content_type.lower().startswith("image/")):
                content = resp.content
                if req_op == "getcapabilities" or "xml" in content_type.lower():
                    content = _rewrite_ogc_capabilities_xml(content, f"{_get_public_base_url(request)}/proxy/wms")
                is_cacheable_image = (
                    content_type.lower().startswith("image/")
                    and "__draft_" not in requested_styles
                )
                return RawResponse(
                    content=content,
                    status_code=200,
                    headers={
                        "Content-Type": content_type,
                        "Cache-Control": "public, max-age=300" if is_cacheable_image else "no-store",
                    },
                )
        except Exception as e:
            logger.debug("GeoServer WMS no disponible (%s), usando render PostGIS.", e)

    return await _wms_postgis_fallback_response(params_lower, requested_styles, req_op)


@app.get("/proxy/wfs")
async def proxy_wfs(request: Request):
    """Proxy WFS con bloqueo estricto de GetFeature cuando allow_download=False y defensa anti-HPP."""
    params = _parse_unique_query_params(request)
    params_lower = {k.lower(): v for k, v in params.items()}
    request_op = params_lower.get("request", "").strip().lower()
    output_format = params_lower.get("outputformat", "").lower()

    if "storedquery_id" in params_lower:
        raise HTTPException(status_code=403, detail="Consultas WFS storedQuery_id no permitidas.")

    type_name = (params_lower.get("typename", "") or params_lower.get("typenames", "")).strip("() ")
    requested_types = [
        t.strip("() ").split(":")[-1].strip().lower()
        for t in type_name.split(",")
        if t.strip("() ")
    ]

    is_archive_download = "zip" in output_format or "shape" in output_format
    matched_layers: List[config_schema.LayerItem] = []
    if request_op == "getfeature" or is_archive_download:
        if not requested_types:
            raise HTTPException(status_code=400, detail="Parámetro typeName/typeNames requerido para GetFeature.")
        async with db.get_connection() as conn:
            cfg = await config_store.get_current_config(conn)
        for simple_type in requested_types:
            layer_cfg = next(
                (
                    l for l in cfg.layers
                    if l.id.lower() == simple_type or l.geoserver_layer.split(":")[-1].lower() == simple_type
                ),
                None,
            )
            if layer_cfg and not layer_cfg.allow_download:
                raise HTTPException(status_code=403, detail="La descarga de esta capa no está permitida.")
            if layer_cfg:
                matched_layers.append(layer_cfg)

    if not GEOSERVER_ENABLED:
        if request_op == "getfeature" and matched_layers:
            fmt = "shp" if is_archive_download else "geojson"
            async with db.get_connection() as conn:
                payload, media_type, _filename = await spatial_service.export_layer_data(conn, matched_layers[0], fmt)
            return RawResponse(content=payload, status_code=200, headers={"Content-Type": media_type})
        raise HTTPException(status_code=404, detail="Capa WFS no encontrada en modo PostGIS nativo.")

    if http_client is None:
        raise HTTPException(status_code=503, detail="Cliente HTTP no disponible.")

    target_url = f"{GEOSERVER_URL}/{GEOSERVER_WORKSPACE}/wfs"
    try:
        resp = await http_client.get(target_url, params=params)
        content_type = resp.headers.get("Content-Type", "application/json")
        content = resp.content
        if resp.status_code == 200 and (request_op in ("getcapabilities", "describefeaturetype") or "xml" in content_type.lower()):
            content = _rewrite_ogc_capabilities_xml(content, f"{_get_public_base_url(request)}/proxy/wfs")
        return RawResponse(
            content=content,
            status_code=resp.status_code,
            headers={"Content-Type": content_type},
        )
    except Exception as e:
        logger.error("Error en proxy WFS: %s", e)
        raise HTTPException(status_code=502, detail="Error de comunicación con GeoServer.")


# ==============================================================================
# RUTAS DE INTERFAZ UNIFICADA (VISOR Y MODO SUPERVISOR)
# ==============================================================================

@app.get("/", response_class=HTMLResponse)
async def serve_public_viewer():
    """Modo Visor: Geoportal público sin botones de administración ni login."""
    index_file = BASE_DIR / "index.html"
    if not index_file.exists():
        raise HTTPException(status_code=404, detail="index.html no encontrado.")
    return HTMLResponse(content=index_file.read_text(encoding="utf-8"))


@app.get("/admin/login", response_class=HTMLResponse)
async def serve_admin_login(
    session: Optional[Dict[str, Any]] = Depends(get_current_session),
):
    """Ruta dedicada de acceso al Modo Supervisor; redirige a /admin/ si ya existe sesión."""
    no_store = {"Cache-Control": "no-store, private"}
    if session:
        return RedirectResponse(url="/admin/", status_code=302, headers=no_store)
    login_file = BASE_DIR / "templates" / "admin_login.html"
    if not login_file.exists():
        raise HTTPException(status_code=404, detail="Template de login no encontrado.")
    return HTMLResponse(content=login_file.read_text(encoding="utf-8"), headers=no_store)


@app.get("/admin/", response_class=HTMLResponse)
async def serve_admin_portal(
    request: Request,
    session: Optional[Dict[str, Any]] = Depends(get_current_session),
):
    """Modo Supervisor: entrega login o geoportal unificado en modo administrador."""
    no_store = {"Cache-Control": "no-store, private"}
    if not session:
        login_file = BASE_DIR / "templates" / "admin_login.html"
        if not login_file.exists():
            raise HTTPException(status_code=404, detail="Template de login no encontrado.")
        return HTMLResponse(content=login_file.read_text(encoding="utf-8"), headers=no_store)

    index_file = BASE_DIR / "index.html"
    return HTMLResponse(content=index_file.read_text(encoding="utf-8"), headers=no_store)


# ==============================================================================
# ARCHIVOS ESTATICOS SEGUROS (SIN /shapes EXPUESTO)
# ==============================================================================

@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon():
    """Sirve el logo institucional como favicon para evitar 404."""
    logo_file = BASE_DIR / "logo" / "logo_ine.png"
    if logo_file.exists():
        return FileResponse(path=str(logo_file), media_type="image/png")
    raise HTTPException(status_code=404)


app.mount("/js", StaticFiles(directory=str(BASE_DIR / "js")), name="js")
app.mount("/logo", StaticFiles(directory=str(BASE_DIR / "logo")), name="logo")

css_dir = BASE_DIR / "css"
css_dir.mkdir(parents=True, exist_ok=True)
app.mount("/css", StaticFiles(directory=str(css_dir)), name="css")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host=HOST, port=PORT, reload=False)
