"""Pruebas de preparación para despliegue Cloud (Neon + Cloudflare Pages + PostGIS nativo).
No requiere PostgreSQL local activo: valida parseo DATABASE_URL/Neon, modo GEOSERVER_ENABLED=false,
fuentes Linux en wms_renderer y empaquetado seguro para Cloudflare Pages.
"""

import asyncio
import importlib
import os
import sys
from pathlib import Path

import httpx
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

import config_store
import db
import server
import wms_renderer


def test_parse_db_settings_neon_pooler_and_direct(monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql://neondb_owner:my%40pass@ep-cool-123-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require",
    )
    monkeypatch.delenv("DB_USE_POOLER", raising=False)
    monkeypatch.delenv("DB_SSLMODE", raising=False)

    cfg = db.parse_db_settings(admin=False)
    assert cfg["from_url"] is True
    assert cfg["host"] == "ep-cool-123-pooler.us-east-2.aws.neon.tech"
    assert cfg["port"] == 5432
    assert cfg["database"] == "neondb"
    assert cfg["user"] == "neondb_owner"
    assert cfg["password"] == "my@pass"
    assert cfg["sslmode"] == "require"
    assert cfg["use_pooler"] is True

    conninfo = db.get_sync_conninfo(admin=False)
    assert "sslmode=require" in conninfo
    assert "host=ep-cool-123-pooler.us-east-2.aws.neon.tech" in conninfo


def test_wms_renderer_includes_linux_fonts():
    font_strs = [str(p) for p in wms_renderer.FONT_CANDIDATES]
    assert any("DejaVuSans" in s for s in font_strs)


def test_health_and_ogc_capabilities_postgis_native_mode(monkeypatch):
    class FakeConn:
        async def fetchval(self, query, *args):
            if "PostGIS_Lib_Version" in query:
                return "3.4 USE_GEOS=1"
            return 1

        async def fetchrow(self, query, *args):
            return None

    class FakeCtx:
        async def __aenter__(self):
            return FakeConn()

        async def __aexit__(self, exc_type, exc, tb):
            return False

    async def fake_db_dep():
        yield FakeConn()

    async def fake_get_cfg(_conn):
        return config_store.get_default_config()

    monkeypatch.setattr(server, "GEOSERVER_ENABLED", False)
    monkeypatch.setattr(db, "get_connection", lambda: FakeCtx())
    monkeypatch.setattr(config_store, "get_current_config", fake_get_cfg)
    server.app.dependency_overrides[db.get_db_dep] = fake_db_dep

    async def _run():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=server.app),
            base_url="https://geoportal-test.pages.dev",
        ) as client:
            h_res = await client.get("/api/health")
            assert h_res.status_code == 200
            h_json = h_res.json()
            assert h_json["status"] == "ok"
            assert h_json["postgis"]["ok"] is True
            assert h_json["geoserver"]["enabled"] is False
            assert h_json["geoserver"]["mode"] == "postgis-native"

            wms_cap = await client.get("/ogc/wms/departamentos?service=WMS&request=GetCapabilities")
            assert wms_cap.status_code == 200
            assert "WMS_Capabilities" in wms_cap.text
            assert "https://geoportal-test.pages.dev/ogc/wms/departamentos" in wms_cap.text

            wfs_cap = await client.get("/ogc/wfs/departamentos?service=WFS&request=GetCapabilities")
            assert wfs_cap.status_code == 200
            assert "WFS_Capabilities" in wfs_cap.text
            assert "https://geoportal-test.pages.dev/ogc/wfs/departamentos" in wfs_cap.text

    try:
        asyncio.run(_run())
    finally:
        server.app.dependency_overrides.pop(db.get_db_dep, None)


def test_geoserver_client_optional_when_disabled(monkeypatch):
    import geoserver_client

    monkeypatch.setenv("GEOSERVER_ENABLED", "false")
    monkeypatch.delenv("GEOSERVER_PASSWORD", raising=False)
    reloaded = importlib.reload(geoserver_client)
    assert reloaded.GEOSERVER_ENABLED is False

    # Restaurar módulo para el resto de la sesión
    monkeypatch.setenv("GEOSERVER_ENABLED", "true")
    monkeypatch.setenv("GEOSERVER_PASSWORD", os.getenv("GEOSERVER_PASSWORD", "test_pw"))
    importlib.reload(geoserver_client)


def test_build_pages_script_lf_and_safe_contents():
    script_path = ROOT_DIR / "scripts" / "build_pages.sh"
    raw = script_path.read_bytes()
    assert b"\r\n" not in raw, "build_pages.sh debe usar finales de línea LF (\\n)"

    for rel in (
        "deploy/pages/proxy.js",
        "deploy/pages/_headers",
        "functions/api/[[path]].js",
        "functions/proxy/[[path]].js",
        "functions/ogc/[[path]].js",
        "functions/admin/[[path]].js",
        "Dockerfile",
        ".dockerignore",
        "render.yaml",
    ):
        assert (ROOT_DIR / rel).exists(), f"Falta archivo esperado: {rel}"
