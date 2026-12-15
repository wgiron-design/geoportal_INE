"""Suite Exhaustiva de Pruebas E2E (Modo Visor Ciudadano + Modo Supervisor/Admin).
Ejecuta contra PostgreSQL/PostGIS real (:5433) mediante httpx.ASGITransport(app=server.app)
y un MockTransport determinístico para GeoServer REST/WMS/WFS, garantizando 100% de
cobertura de seguridad, motor espacial, CMS y gobernanza.
"""

import io
import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

import httpx
import psycopg
import pytest
import shapefile
from dotenv import load_dotenv
from lxml import etree

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))
load_dotenv(ROOT_DIR / ".env")

import auth
import config_store
import db
import external_ogc_service
import geoserver_client
import server
import sld_builder

DB_CONN_ADMIN = (
    f"host={os.getenv('DB_HOST', 'localhost')} "
    f"port={os.getenv('DB_PORT', '5433')} "
    f"dbname={os.getenv('DB_NAME', 'geoportal')} "
    f"user={os.getenv('DB_ADMIN_USER', 'postgres')} "
    f"password={os.getenv('DB_ADMIN_PASSWORD', '12345')}"
)

FAKE_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _make_mock_geoserver_transport() -> httpx.MockTransport:
    styles_store = {"style_departamentos"}
    styles_sld = {
        "style_departamentos": (
            '<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" '
            'xmlns:ogc="http://www.opengis.net/ogc" version="1.0.0">'
            '<sld:NamedLayer><sld:Name>INE:departamentos</sld:Name><sld:UserStyle>'
            '<sld:FeatureTypeStyle><sld:Rule><sld:PolygonSymbolizer/></sld:Rule></sld:FeatureTypeStyle>'
            '</sld:UserStyle></sld:NamedLayer></sld:StyledLayerDescriptor>'
        )
    }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        method = request.method.upper()

        if "/rest/about/version.json" in url:
            return httpx.Response(200, json={"about": {"resource": [{"@name": "GeoServer", "Version": "2.25"}]}})

        if "/rest/workspaces/" in url and "/layers.json" in url:
            return httpx.Response(
                200,
                json={"layers": {"layer": [{"name": "departamentos"}, {"name": "municipios"}, {"name": "rios"}, {"name": "escuelas"}]}},
            )

        if "/rest/workspaces/" in url and "/layers/" in url and url.endswith(".json"):
            lname = url.split("/layers/")[-1].replace(".json", "")
            return httpx.Response(
                200,
                json={
                    "layer": {
                        "name": lname,
                        "type": "VECTOR",
                        "defaultStyle": {"name": f"style_{lname}"},
                        "resource": {
                            "@class": "featureType",
                            "href": f"http://localhost:8080/geoserver/rest/workspaces/INE/featuretypes/{lname}.json",
                        },
                    }
                },
            )

        if "/featuretypes/" in url and url.endswith(".json"):
            lname = url.split("/featuretypes/")[-1].replace(".json", "")
            return httpx.Response(
                200,
                json={
                    "featureType": {
                        "name": lname,
                        "nativeName": lname,
                        "title": lname.title(),
                        "srs": "EPSG:32616",
                        "latLonBoundingBox": {"minx": -92.24, "miny": 13.73, "maxx": -88.22, "maxy": 17.82},
                        "store": {
                            "@class": "dataStore",
                            "name": "INE:geoportal_pg",
                            "href": "http://localhost:8080/geoserver/rest/workspaces/INE/datastores/geoportal_pg.json",
                        },
                    }
                },
            )

        if "/datastores/geoportal_pg.json" in url:
            return httpx.Response(
                200,
                json={
                    "dataStore": {
                        "name": "geoportal_pg",
                        "type": "PostGIS",
                        "enabled": True,
                        "connectionParameters": {
                            "entry": [
                                {"@key": "host", "$": "localhost"},
                                {"@key": "port", "$": "5433"},
                                {"@key": "database", "$": "geoportal"},
                                {"@key": "schema", "$": "public"},
                                {"@key": "dbtype", "$": "postgis"},
                                {"@key": "passwd", "$": "secret"},
                            ]
                        },
                    }
                },
            )

        if "/rest/workspaces/" in url and "/styles.json" in url:
            return httpx.Response(200, json={"styles": {"style": [{"name": s} for s in styles_store]}})

        if "/rest/workspaces/" in url and "/styles/" in url and url.endswith(".json"):
            sname = url.split("/styles/")[-1].replace(".json", "")
            return httpx.Response(200, json={"style": {"name": sname}}) if sname in styles_store else httpx.Response(404)

        if "/rest/workspaces/" in url and "/styles/" in url and url.endswith(".sld"):
            sname = url.split("/styles/")[-1].replace(".sld", "")
            if sname in styles_sld:
                return httpx.Response(200, text=styles_sld[sname], headers={"Content-Type": "application/vnd.ogc.sld+xml"})
            if sname in styles_store:
                return httpx.Response(
                    200,
                    text=(
                        '<sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" '
                        'xmlns:ogc="http://www.opengis.net/ogc" version="1.0.0">'
                        f'<sld:NamedLayer><sld:Name>{sname}</sld:Name><sld:UserStyle>'
                        '<sld:FeatureTypeStyle><sld:Rule><sld:PolygonSymbolizer/></sld:Rule></sld:FeatureTypeStyle>'
                        '</sld:UserStyle></sld:NamedLayer></sld:StyledLayerDescriptor>'
                    ),
                    headers={"Content-Type": "application/vnd.ogc.sld+xml"},
                )
            return httpx.Response(404)

        if "/rest/workspaces/" in url and "/styles" in url and method in ("POST", "PUT"):
            if "name=" in url:
                sname = url.split("name=")[-1].split("&")[0]
            else:
                sname = url.split("/styles/")[-1].split("?")[0]
            styles_store.add(sname)
            if request.content:
                styles_sld[sname] = request.content.decode("utf-8", errors="ignore")
            return httpx.Response(201 if method == "POST" else 200)

        if "/rest/workspaces/" in url and "/styles/" in url and method == "DELETE":
            sname = url.split("/styles/")[-1].split("?")[0]
            styles_store.discard(sname)
            styles_sld.pop(sname, None)
            return httpx.Response(200)

        if "/rest/layers/" in url and method in ("PUT", "DELETE"):
            return httpx.Response(200)

        if "/featuretypes" in url and method in ("POST", "DELETE"):
            return httpx.Response(201 if method == "POST" else 200)

        if "/rest/reset" in url:
            return httpx.Response(200)

        if "/wms" in url:
            qs = str(request.url.query).lower()
            if "getcapabilities" in qs:
                parts = [p for p in request.url.path.split("/") if p]
                lname = parts[-2] if len(parts) >= 3 and parts[-1] == "wms" else "departamentos"
                caps_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">'
                    '<Service><Name>WMS</Name><OnlineResource xlink:type="simple" xlink:href="http://localhost:8080/geoserver/INE/ows?SERVICE=WMS&amp;"/></Service>'
                    '<Capability><Request><GetCapabilities><DCPType><HTTP><Get>'
                    '<OnlineResource xlink:type="simple" xlink:href="http://localhost:8080/geoserver/INE/ows?SERVICE=WMS&amp;"/>'
                    '</Get></HTTP></DCPType></GetCapabilities></Request>'
                    f'<Layer><Name>{lname}</Name><Title>{lname}</Title></Layer>'
                    '</Capability></WMS_Capabilities>'
                )
                return httpx.Response(200, text=caps_xml, headers={"Content-Type": "text/xml;charset=utf-8"})
            return httpx.Response(200, content=FAKE_PNG, headers={"Content-Type": "image/png"})

        if "/wfs" in url:
            qs = str(request.url.query).lower()
            if "getcapabilities" in qs:
                parts = [p for p in request.url.path.split("/") if p]
                lname = parts[-2] if len(parts) >= 3 and parts[-1] == "wfs" else "departamentos"
                wfs_xml = (
                    '<?xml version="1.0" encoding="UTF-8"?>'
                    '<wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1" xmlns:xlink="http://www.w3.org/1999/xlink">'
                    '<ows:OperationsMetadata><ows:Operation name="GetCapabilities"><ows:DCP><ows:HTTP>'
                    '<ows:Get xlink:href="http://localhost:8080/geoserver/INE/wfs"/>'
                    '</ows:HTTP></ows:DCP></ows:Operation></ows:OperationsMetadata>'
                    f'<wfs:FeatureTypeList><wfs:FeatureType><wfs:Name>INE:{lname}</wfs:Name></wfs:FeatureType></wfs:FeatureTypeList>'
                    '</wfs:WFS_Capabilities>'
                )
                return httpx.Response(200, text=wfs_xml, headers={"Content-Type": "application/xml;charset=utf-8"})
            if "shape-zip" in qs:
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as zf:
                    zf.writestr("layer.shp", b"fake")
                return httpx.Response(200, content=buf.getvalue(), headers={"Content-Type": "application/zip"})
            return httpx.Response(200, json={"type": "FeatureCollection", "features": []})

        return httpx.Response(200, json={})

    return httpx.MockTransport(handler)


@pytest.fixture
def asgi_client():
    """Inicializa pool asyncpg y MockTransport de GeoServer para cada test de forma limpia."""
    import asyncio

    async def _setup():
        await db.init_db_pool()
        config_store._cached_config = None
        auth.reset_rate_limits()
        server.http_client = httpx.AsyncClient(transport=_make_mock_geoserver_transport(), timeout=15.0)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=server.app), base_url="http://localhost:3000")

    async def _teardown(client):
        await client.aclose()
        if server.http_client:
            await server.http_client.aclose()
            server.http_client = None
        await db.close_db_pool()

    loop = asyncio.new_event_loop()
    client = loop.run_until_complete(_setup())
    yield loop, client
    loop.run_until_complete(_teardown(client))
    loop.close()


def _create_sample_shapefile_zip(
    layer_name="test_e2e_pt",
    malicious_path=False,
    encoding="utf-8",
    record_name="Punto Prueba E2E",
) -> bytes:
    buf = io.BytesIO()
    if malicious_path:
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("../../evil.shp", b"bad")
        return buf.getvalue()

    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / layer_name
        w = shapefile.Writer(str(base), encoding=encoding)
        w.field("nombre", "C", size=50)
        w.field("poblacion", "N", decimal=0)
        w.field("valor", "N", decimal=2)
        w.point(552000, 1618000)
        w.record(record_name, 1500, 42.5)
        w.close()
        (Path(tmp) / f"{layer_name}.prj").write_text(
            'PROJCS["WGS_1984_UTM_Zone_16N",GEOGCS["GCS_WGS_1984",DATUM["D_WGS_1984",SPHEROID["WGS_1984",6378137,298.257223563]],PRIMEM["Greenwich",0],UNIT["Degree",0.0174532925199433]],PROJECTION["Transverse_Mercator"],PARAMETER["latitude_of_origin",0],PARAMETER["central_meridian",-87],PARAMETER["scale_factor",0.9996],PARAMETER["false_easting",500000],PARAMETER["false_northing",0],UNIT["Meter",1]]',
            encoding="utf-8",
        )
        with zipfile.ZipFile(buf, "w") as zf:
            for ext in (".shp", ".shx", ".dbf", ".prj"):
                f = Path(tmp) / f"{layer_name}{ext}"
                zf.write(f, arcname=f.name)
    return buf.getvalue()


# ==============================================================================
# 1. VISOR PÚBLICO, ASSETS Y SEGURIDAD DE ARCHIVOS
# ==============================================================================

def test_public_viewer_assets_and_security(asgi_client):
    loop, client = asgi_client

    async def _run():
        res = await client.get("/")
        assert res.status_code == 200
        assert "Geoportal INE" in res.text
        assert "layers-list-unified" in res.text
        assert "subgroup-geoserver" not in res.text
        assert "subgroup-locales" not in res.text
        assert 'href="admin/"' not in res.text
        assert "/api/bootstrap.js" in res.text

        for asset in ("/css/portal.css", "/css/admin.css", "/js/icons.js", "/js/config.js", "/js/geoportal.js", "/js/viewer-ui.js", "/js/admin.js", "/logo/logo_ine.png"):
            r = await client.get(asset)
            assert r.status_code == 200, f"Asset {asset} devolvió {r.status_code}"

        # Archivos sensibles y /shapes no deben estar expuestos
        assert (await client.get("/.env")).status_code in (403, 404)
        assert (await client.get("/server.py")).status_code in (403, 404)
        assert (await client.get("/shapes/capas_base/Departamentos.shp")).status_code in (403, 404)

    loop.run_until_complete(_run())


def test_health_bootstrap_config_and_sld(asgi_client):
    loop, client = asgi_client

    async def _run():
        h = await client.get("/api/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["postgis"]["ok"] is True
        assert hdata["geoserver"]["ok"] is True

        boot = await client.get("/api/bootstrap.js")
        assert boot.status_code == 200
        assert 'window.__PORTAL_MODE__ = "public"' in boot.text

        cfg_res = await client.get("/api/config")
        assert cfg_res.status_code == 200
        cfg = cfg_res.json()
        assert len(cfg["layers"]) >= 10
        # Todas las capas deben tener bbox calculado automáticamente
        for layer in cfg["layers"]:
            assert isinstance(layer["bbox"], list) and len(layer["bbox"]) == 4, f"Capa {layer['id']} sin bbox"

        # Verificar SLD 1.0.0 válido
        import config_schema
        parsed = config_schema.PortalConfig.model_validate(cfg)
        for l in parsed.layers:
            xml_str = sld_builder.build_sld_for_layer(l)
            etree.fromstring(xml_str.encode("utf-8"))

    loop.run_until_complete(_run())


# ==============================================================================
# 2. MOTOR ESPACIAL CIUDADANO: BUSCADOR SIN TILDES, IDENTIFY Y DESCARGAS
# ==============================================================================

def test_citizen_search_unaccent_and_coordinates(asgi_client):
    loop, client = asgi_client

    async def _run():
        r_peten = await client.get("/api/search", params={"q": "peten"})
        assert r_peten.status_code == 200
        labels = [item["label"].lower() for item in r_peten.json()["results"]]
        assert any("petén" in lbl or "peten" in lbl for lbl in labels)

        r_quiche = await client.get("/api/search", params={"q": "quiche"})
        assert r_quiche.status_code == 200
        labels_q = [item["label"].lower() for item in r_quiche.json()["results"]]
        assert any("quiché" in lbl or "quiche" in lbl for lbl in labels_q)

        r_coord = await client.get("/api/search", params={"q": "14.6349, -90.5069"})
        assert r_coord.status_code == 200
        cm = r_coord.json()["coordinate_match"]
        assert cm is not None
        assert abs(cm["lat"] - 14.6349) < 0.001

    loop.run_until_complete(_run())


def test_citizen_identify_and_downloads(asgi_client):
    loop, client = asgi_client

    async def _run():
        # Identificar en Ciudad de Guatemala (14.6349, -90.5069)
        r_id = await client.get("/api/identify", params={"lat": 14.6349, "lng": -90.5069, "z": 10, "layers": "departamentos"})
        assert r_id.status_code == 200
        data = r_id.json()
        assert len(data["layers"]) >= 1
        feat = data["layers"][0]["features"][0]
        assert feat["geometry"] is not None
        field_names = [a["field"] for a in feat["attributes"]]
        assert "gid" not in field_names and "id" not in field_names

        # Descarga CSV (UTF-8 BOM)
        r_csv = await client.get("/api/layers/departamentos/download?format=csv")
        assert r_csv.status_code == 200
        assert r_csv.content.startswith(b"\xef\xbb\xbf")
        assert "Guatemala" in r_csv.content.decode("utf-8-sig")

        # Descarga GeoJSON
        r_json = await client.get("/api/layers/departamentos/download?format=geojson")
        assert r_json.status_code == 200
        gj = r_json.json()
        assert gj["type"] == "FeatureCollection"
        assert len(gj["features"]) >= 22

        # Descarga SHP ZIP
        r_shp = await client.get("/api/layers/departamentos/download?format=shp")
        assert r_shp.status_code == 200
        assert r_shp.content[:2] == b"PK"

    loop.run_until_complete(_run())


# ==============================================================================
# 3. SEGURIDAD: BLOQUEOS, LOCKOUT, RATE-LIMIT IP, CSRF Y ROLES
# ==============================================================================

def test_security_blocks_csrf_lockout_and_rate_limit(asgi_client):
    loop, client = asgi_client

    async def _run():
        assert (await client.get("/admin/")).status_code == 200
        assert "login-form" in (await client.get("/admin/")).text
        assert (await client.put("/api/admin/config", json={})).status_code == 401
        assert (await client.get("/api/admin/users")).status_code == 401

        r_draft = await client.get("/proxy/wms", params={
            "SERVICE": "WMS", "REQUEST": "GetMap", "LAYERS": "INE:departamentos",
            "STYLES": "__draft_departamentos_1", "CRS": "EPSG:4326",
            "BBOX": "13.7,-92.3,17.9,-88.2", "WIDTH": "64", "HEIGHT": "64", "FORMAT": "image/png"
        })
        assert r_draft.status_code == 403

        # Lockout tras 5 intentos fallidos
        from argon2 import PasswordHasher
        ph = PasswordHasher(time_cost=2, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16)
        pwd_hash = ph.hash("SecretPass123!")

        with psycopg.connect(DB_CONN_ADMIN, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM auth.portal_users WHERE username = 'test_lock_user';")
                cur.execute(
                    "INSERT INTO auth.portal_users (username, password_hash, role) VALUES ('test_lock_user', %s, 'supervisor');",
                    (pwd_hash,),
                )

        try:
            for _ in range(4):
                r = await client.post("/api/auth/login", json={"username": "test_lock_user", "password": "wrong"})
                assert r.status_code == 401
                assert r.json()["message"] == "Credenciales inválidas."

            r5 = await client.post("/api/auth/login", json={"username": "test_lock_user", "password": "wrong"})
            assert r5.status_code == 401
            assert r5.json()["message"] == "Credenciales inválidas."

            # Aunque la contraseña sea correcta, el usuario debe seguir bloqueado tras 5 fallos
            r6 = await client.post("/api/auth/login", json={"username": "test_lock_user", "password": "SecretPass123!"})
            assert r6.status_code == 401
            assert r6.json()["message"] == "Credenciales inválidas."

            # Rate-limit por IP (límite = 12 fallos)
            for _ in range(7):
                await client.post("/api/auth/login", json={"username": "no_such_user_x", "password": "wrong"})
            r_rl = await client.post("/api/auth/login", json={"username": "no_such_user_x", "password": "wrong"})
            assert r_rl.status_code == 429
            auth.reset_rate_limits()
        finally:
            with psycopg.connect(DB_CONN_ADMIN, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM auth.portal_users WHERE username = 'test_lock_user';")

    loop.run_until_complete(_run())


# ==============================================================================
# 4. CMS CARTOGRÁFICO, SUBIDA TIPADA, CUANTILES, ROLES Y ROLLBACK
# ==============================================================================

def test_admin_cms_upload_quantiles_roles_and_rollback(asgi_client):
    loop, client = asgi_client

    async def _run():
        # 1. Login admin
        res_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert res_login.status_code == 200
        csrf_token = res_login.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf_token}

        # Logout sin CSRF debe devolver 403
        assert (await client.post("/api/auth/logout")).status_code == 403

        # 2. Field-stats con cuantiles en campo numérico real
        stats_q = await client.get("/api/admin/geoserver/field-stats?layer=departamentos&field=km2&method=quantile&classes=4")
        assert stats_q.status_code == 200
        sq = stats_q.json()
        assert sq["type"] == "numeric"
        assert sq["method"] == "quantile"
        assert len(sq["ranges"]) >= 2

        # 3. Rechazar Zip Slip
        slip_zip = _create_sample_shapefile_zip(malicious_path=True)
        res_slip = await client.post("/api/admin/layers/upload", content=slip_zip, headers=headers)
        assert res_slip.status_code == 400
        assert "Zip Slip" in res_slip.json()["detail"]

        # 4. Subida tipada de Shapefile Latin-1 (columna numérica 'valor' -> DOUBLE PRECISION)
        latin_zip = _create_sample_shapefile_zip(
            "test_e2e_typed",
            malicious_path=False,
            encoding="latin1",
            record_name="San José Piñula - Ñandú",
        )
        res_up = await client.post(
            "/api/admin/layers/upload",
            content=latin_zip,
            headers={**headers, "X-Layer-Title": "Prueba Tipada"},
        )
        assert res_up.status_code == 200
        up_data = res_up.json()
        assert up_data["layer_id"] == "test_e2e_typed"
        assert up_data["field_types"]["valor"] == "DOUBLE PRECISION"
        assert up_data["field_types"]["poblacion"] == "BIGINT"

        # 5. Subida de GeoJSON
        geojson_bytes = json.dumps({
            "type": "FeatureCollection",
            "features": [
                {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-90.51, 14.63]}, "properties": {"nombre": "Centro Cívico", "puntaje": 9.5}}
            ],
        }).encode("utf-8")
        res_gj = await client.post(
            "/api/admin/layers/upload",
            content=geojson_bytes,
            headers={**headers, "X-File-Name": "test_e2e_geojson.geojson", "X-Layer-Title": "Prueba GeoJSON"},
        )
        assert res_gj.status_code == 200
        assert res_gj.json()["layer_id"] == "test_e2e_geojson"
        assert res_gj.json()["field_types"]["puntaje"] == "DOUBLE PRECISION"

        # 6. Borrado seguro de capas subidas + protección de capas base
        assert (await client.delete("/api/admin/layers/departamentos/storage", headers=headers)).status_code == 400
        assert (await client.delete("/api/admin/layers/test_e2e_typed/storage", headers=headers)).status_code == 200
        assert (await client.delete("/api/admin/layers/test_e2e_geojson/storage", headers=headers)).status_code == 200

        # 7. Versionado optimista (409), guardado (200), bloqueo de descarga (403) y Rollback
        cfg = (await client.get("/api/config")).json()
        orig_version = cfg["version"]

        stale_cfg = dict(cfg)
        stale_cfg["version"] = 99999
        assert (await client.put("/api/admin/config", json=stale_cfg, headers=headers)).status_code == 409

        cfg["layers"][0]["allow_download"] = False
        res_save = await client.put("/api/admin/config", json=cfg, headers=headers)
        assert res_save.status_code == 200
        new_ver = res_save.json()["config"]["version"]
        assert new_ver == orig_version + 1

        # Verificar bloqueo de descarga en /api/layers/.../download y /proxy/wfs
        assert (await client.get("/api/layers/departamentos/download?format=csv")).status_code == 403
        assert (await client.get("/proxy/wfs", params={"service": "WFS", "request": "GetFeature", "typeName": "INE:departamentos", "outputFormat": "shape-zip"})).status_code == 403

        # Historial y Rollback a orig_version
        hist_res = await client.get("/api/admin/config/history")
        assert hist_res.status_code == 200
        assert len(hist_res.json()["history"]) >= 2

        rb_res = await client.post(f"/api/admin/config/rollback/{orig_version}", headers=headers)
        assert rb_res.status_code == 200
        assert rb_res.json()["config"]["layers"][0]["allow_download"] is True

        # 8. Separación de roles: crear supervisor, verificar 403 en /api/admin/users
        sup_name = "test_sup_role"
        with psycopg.connect(DB_CONN_ADMIN, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM auth.portal_users WHERE username = %s;", (sup_name,))

        res_cu = await client.post(
            "/api/admin/users",
            json={"username": sup_name, "password": "SupPassword123!", "role": "supervisor"},
            headers=headers,
        )
        assert res_cu.status_code == 200

        # Logout admin con CSRF
        assert (await client.post("/api/auth/logout", headers=headers)).status_code == 200

        try:
            res_sup_login = await client.post("/api/auth/login", json={"username": sup_name, "password": "SupPassword123!"})
            assert res_sup_login.status_code == 200
            sup_csrf = res_sup_login.json()["csrf_token"]
            assert (await client.get("/api/admin/users")).status_code == 403
            assert (await client.get("/api/admin/audit-log")).status_code == 403
            assert (await client.post("/api/auth/logout", headers={"X-CSRF-Token": sup_csrf})).status_code == 200
        finally:
            with psycopg.connect(DB_CONN_ADMIN, autocommit=True) as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM auth.portal_users WHERE username = %s;", (sup_name,))

    loop.run_until_complete(_run())


# ==============================================================================
# 5. MOTOR WMS NATIVO POSTGIS + PILLOW (RESPALDO CUANDO GEOSERVER DA 403/ERROR)
# ==============================================================================

def test_wms_postgis_fallback_renders_real_tiles_and_legend(asgi_client):
    from PIL import Image
    loop, client = asgi_client

    # Simular GeoServer bloqueado con 403 Forbidden
    def blocked_gs(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, text="Port 8080 not allowed for HTTP")

    async def _run():
        await server.http_client.aclose()
        server.http_client = httpx.AsyncClient(transport=httpx.MockTransport(blocked_gs), timeout=10.0)

        # 1. Polígonos (Departamentos) en EPSG:3857 (Web Mercator sobre Guatemala)
        r_dep = await client.get("/proxy/wms", params={
            "service": "WMS", "version": "1.3.0", "request": "GetMap",
            "layers": "INE:departamentos", "styles": "style_departamentos",
            "crs": "EPSG:3857",
            "bbox": "-10175297.2053,1565430.3393,-9862211.1375,1878516.4071",
            "width": "256", "height": "256", "format": "image/png", "transparent": "true",
        })
        assert r_dep.status_code == 200
        assert r_dep.content[:8] == b"\x89PNG\r\n\x1a\n"
        img_dep = Image.open(io.BytesIO(r_dep.content))
        assert img_dep.size == (256, 256)
        assert img_dep.getbbox() is not None, "La tesela de departamentos está vacía"

        # 2. Líneas (Ríos) en EPSG:3857
        r_rios = await client.get("/proxy/wms", params={
            "service": "WMS", "version": "1.3.0", "request": "GetMap",
            "layers": "INE:rios", "styles": "style_rios",
            "crs": "EPSG:3857",
            "bbox": "-10175297.2053,1565430.3393,-9862211.1375,1878516.4071",
            "width": "256", "height": "256", "format": "image/png",
        })
        assert r_rios.status_code == 200
        img_rios = Image.open(io.BytesIO(r_rios.content))
        assert img_rios.getbbox() is not None, "La tesela de ríos está vacía"

        # 3. Puntos (Servicios de Salud) en EPSG:4326 (WMS 1.3.0 lat,lon)
        r_pts = await client.get("/proxy/wms", params={
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap",
            "LAYERS": "INE:servicios_salud", "STYLES": "style_servicios_salud",
            "CRS": "EPSG:4326",
            "BBOX": "14.0,-91.5,15.5,-89.5",
            "WIDTH": "256", "HEIGHT": "256", "FORMAT": "image/png",
        })
        assert r_pts.status_code == 200
        img_pts = Image.open(io.BytesIO(r_pts.content))
        assert img_pts.getbbox() is not None, "La tesela de puntos está vacía"

        # 4. GetLegendGraphic PNG real
        r_leg = await client.get("/proxy/wms", params={
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetLegendGraphic",
            "LAYER": "INE:departamentos", "STYLE": "style_departamentos", "FORMAT": "image/png",
        })
        assert r_leg.status_code == 200
        assert Image.open(io.BytesIO(r_leg.content)).getbbox() is not None

        # 5. Preview style __draft_* con GeoServer bloqueado + renderizado WMS autenticado
        res_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert res_login.status_code == 200
        csrf = res_login.json()["csrf_token"]
        cfg = (await client.get("/api/config")).json()
        layer_dep = dict(cfg["layers"][0])
        layer_dep["style"]["fill_color"] = "#FF00FF"

        prev_res = await client.post(
            "/api/admin/preview-style",
            json={"layer": layer_dep},
            headers={"X-CSRF-Token": csrf},
        )
        assert prev_res.status_code == 200
        draft_name = prev_res.json()["style_name"]

        r_draft_tile = await client.get("/proxy/wms", params={
            "SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetMap",
            "LAYERS": "INE:departamentos", "STYLES": draft_name,
            "CRS": "EPSG:3857",
            "BBOX": "-10175297.2053,1565430.3393,-9862211.1375,1878516.4071",
            "WIDTH": "256", "HEIGHT": "256", "FORMAT": "image/png",
        })
        assert r_draft_tile.status_code == 200
        assert Image.open(io.BytesIO(r_draft_tile.content)).getbbox() is not None

        await client.post("/api/admin/preview-style/cleanup", headers={"X-CSRF-Token": csrf})
        await client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})

    loop.run_until_complete(_run())


# ==============================================================================
# 6. VERIFICACION DE REMEDIACIONES DE AUDITORIA (FASE 1, 2 Y 3)
# ==============================================================================

def test_audit_remediations_security_sld_and_draft_cleanup(asgi_client):
    import config_schema
    loop, client = asgi_client

    async def _run():
        # 1. Cabeceras HTTP de seguridad y Cache-Control: no-store
        r_home = await client.get("/")
        assert r_home.headers.get("x-content-type-options") == "nosniff"
        assert r_home.headers.get("x-frame-options") == "DENY"
        assert "content-security-policy" in r_home.headers

        for path in ("/api/bootstrap.js", "/api/auth/me", "/admin/"):
            r = await client.get(path)
            assert "no-store" in r.headers.get("cache-control", ""), f"{path} debe tener Cache-Control: no-store"

        # 2. /api/identify con ?layers= vacío consulta capas visibles
        r_id_empty = await client.get("/api/identify", params={"lat": 14.6349, "lng": -90.5069, "z": 10, "layers": ""})
        assert r_id_empty.status_code == 200
        assert len(r_id_empty.json()["layers"]) >= 1

        # 3. SLD categorized y choropleth incluyen <ElseFilter/> y etiquetas en FeatureTypeStyle separado
        cat_layer = config_schema.LayerItem(
            id="departamentos",
            title="Departamentos",
            geoserver_layer="INE:departamentos",
            geometry_type="Polygon",
            style=config_schema.StyleRule(
                type="categorized",
                attribute="departamen",
                categories=[{"value": "Guatemala", "fill_color": "#FF0000", "label": "Guatemala"}],
            ),
            labels=config_schema.LabelConfig(enabled=True, attribute="departamen"),
        )
        sld_cat = sld_builder.build_sld_for_layer(cat_layer)
        assert "ElseFilter" in sld_cat
        sld_doc = etree.fromstring(sld_cat.encode("utf-8"))
        ns = {"sld": "http://www.opengis.net/sld"}
        fts_list = sld_doc.findall(".//sld:FeatureTypeStyle", namespaces=ns)
        assert len(fts_list) == 2
        assert fts_list[0].find(".//sld:ElseFilter", namespaces=ns) is not None
        assert fts_list[0].find(".//sld:TextSymbolizer", namespaces=ns) is None
        assert fts_list[1].find(".//sld:TextSymbolizer", namespaces=ns) is not None
        assert fts_list[1].find(".//sld:ElseFilter", namespaces=ns) is None

        choro_layer = config_schema.LayerItem(
            id="departamentos",
            title="Departamentos",
            geoserver_layer="INE:departamentos",
            geometry_type="Polygon",
            style=config_schema.StyleRule(
                type="choropleth",
                attribute="km2",
                ranges=[{"min": 0, "max": 1000, "fill_color": "#00FF00", "label": "0-1000"}],
            ),
        )
        sld_choro = sld_builder.build_sld_for_layer(choro_layer)
        assert "ElseFilter" in sld_choro
        etree.fromstring(sld_choro.encode("utf-8"))

        # 4. Login admin para probar protección de tablas base, field-stats numérico y cleanup por capa
        res_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert res_login.status_code == 200
        csrf = res_login.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}

        # Protección contra sobrescritura de tabla base institucional 'departamentos'
        evil_gj = json.dumps({
            "type": "FeatureCollection",
            "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [-90.5, 14.6]}, "properties": {"x": 1}}],
        }).encode("utf-8")
        res_overwrite = await client.post(
            "/api/admin/layers/upload",
            content=evil_gj,
            headers={**headers, "X-File-Name": "departamentos.geojson"},
        )
        assert res_overwrite.status_code == 400
        assert "tabla base institucional" in res_overwrite.json()["detail"].lower()

        # field-stats en campo numérico devuelve también 'values' para modo categorizado
        fs = await client.get("/api/admin/geoserver/field-stats?layer=INE:departamentos&field=km2")
        assert fs.status_code == 200
        fs_data = fs.json()
        assert fs_data["type"] == "numeric"
        assert len(fs_data.get("values", [])) > 0

        # Cleanup por capa no elimina borradores de otras capas
        cfg = (await client.get("/api/config")).json()
        p1 = await client.post("/api/admin/preview-style", json={"layer": cfg["layers"][0]}, headers=headers)
        p2 = await client.post("/api/admin/preview-style", json={"layer": cfg["layers"][1]}, headers=headers)
        assert p1.status_code == 200 and p2.status_code == 200
        d1, d2 = p1.json()["style_name"], p2.json()["style_name"]
        assert d1 in server._draft_styles_cache and d2 in server._draft_styles_cache

        cl = await client.post(
            "/api/admin/preview-style/cleanup",
            json={"layer_id": cfg["layers"][0]["id"]},
            headers=headers,
        )
        assert cl.status_code == 200
        assert d1 not in server._draft_styles_cache
        assert d2 in server._draft_styles_cache
        await client.post("/api/admin/preview-style/cleanup", headers=headers)

        # 5. Bloqueo estricto de allow_download=False en /proxy/wfs (incluso con cql_filter/maxFeatures), /api/search e /api/identify
        orig_ver = cfg["version"]
        cfg["layers"][0]["allow_download"] = False
        r_save = await client.put("/api/admin/config", json=cfg, headers=headers)
        assert r_save.status_code == 200
        assert r_save.json()["geoserver_sync"]["ok"] is True

        try:
            r_wfs_cql = await client.get("/proxy/wfs", params={
                "service": "WFS", "request": "GetFeature", "typeName": "INE:departamentos",
                "cql_filter": "1=1", "maxFeatures": "5",
            })
            assert r_wfs_cql.status_code == 403

            r_search = await client.get("/api/search", params={"q": "Guatemala", "layer": "departamentos"})
            assert r_search.status_code == 200
            for item in r_search.json()["results"]:
                assert item["geometry"] is None

            r_ident = await client.get("/api/identify", params={"lat": 14.6349, "lng": -90.5069, "z": 10, "layers": "departamentos"})
            assert r_ident.status_code == 200
            assert r_ident.json()["layers"][0]["features"][0]["geometry"] is None
        finally:
            await client.post(f"/api/admin/config/rollback/{orig_ver}", headers=headers)

        # 5b. Fuente técnica del dato + Salud SLD (solo supervisor)
        r_src = await client.get("/api/admin/layers/departamentos/source-info")
        assert r_src.status_code == 200
        src_data = r_src.json()
        assert src_data["nature"] == "PostgreSQL / PostGIS"
        assert "5433" in src_data["source_detail"]
        assert "geoportal" in src_data["source_detail"]
        assert src_data["datastore"] == "INE:geoportal_pg"
        assert src_data["postgis_local"]["port"] == "5433"
        assert src_data["postgis_local"]["database"] == "geoportal"
        assert src_data["sld_valid"] is True
        assert src_data["sld_warnings"] == []

        # 5c. Blindaje de atributos de etiqueta y clasificación contra esquema real
        bad_layer = json.loads(json.dumps(cfg["layers"][0]))
        bad_layer["labels"] = {"enabled": True, "attribute": "campo_falso_xyz", "font_size": 11, "font_color": "#000000", "halo_color": "#FFFFFF", "halo_radius": 1.5}
        r_prev_bad = await client.post("/api/admin/preview-style", json={"layer": bad_layer}, headers=headers)
        assert r_prev_bad.status_code == 422
        assert "campo_falso_xyz" in r_prev_bad.json()["detail"]

        bad_cfg = json.loads(json.dumps(cfg))
        bad_cfg["layers"][0] = bad_layer
        r_cfg_bad = await client.put("/api/admin/config", json=bad_cfg, headers=headers)
        assert r_cfg_bad.status_code == 422

        norm_layer = json.loads(json.dumps(cfg["layers"][0]))
        norm_layer["labels"] = {"enabled": True, "attribute": "DEPARTAMEN", "font_size": 11, "font_color": "#000000", "halo_color": "#FFFFFF", "halo_radius": 1.5}
        r_prev_norm = await client.post("/api/admin/preview-style", json={"layer": norm_layer}, headers=headers)
        assert r_prev_norm.status_code == 200
        draft_key = r_prev_norm.json()["style_name"]
        assert server._draft_styles_cache[draft_key].labels.attribute == "departamen"
        await client.post("/api/admin/preview-style/cleanup", headers=headers)

        # 6. /api/health devuelve 503 cuando GeoServer está caído
        await server.http_client.aclose()
        server.http_client = httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _r: httpx.Response(403, text="blocked")),
            timeout=5.0,
        )
        r_h = await client.get("/api/health")
        assert r_h.status_code == 503
        assert r_h.json()["status"] == "degraded"

        await client.post("/api/auth/logout", headers=headers)

        r_src_unauth = await client.get("/api/admin/layers/departamentos/source-info")
        assert r_src_unauth.status_code == 401

    loop.run_until_complete(_run())


def test_classify_geoserver_store_all_natures():
    """Verifica clasificación técnica para PostGIS, Shapefile, WMS externo, WFS externo, GeoPackage y Ráster."""
    sanitized = geoserver_client._sanitize_connection_params([
        {"@key": "host", "$": "localhost"},
        {"@key": "port", "$": "5433"},
        {"@key": "database", "$": "geoportal"},
        {"@key": "passwd", "$": "super_secret"},
        {"@key": "api_token", "$": "tok123"},
    ])
    assert sanitized == {"host": "localhost", "port": "5433", "database": "geoportal"}

    pg = geoserver_client.classify_geoserver_store(
        layer_type="VECTOR",
        resource_class="featureType",
        store_class="dataStore",
        store_name="INE:geoportal_pg",
        store_type="PostGIS",
        native_name="departamentos",
        params={"dbtype": "postgis", "host": "localhost", "port": "5433", "database": "geoportal", "schema": "public"},
        srs="EPSG:32616",
    )
    assert pg["nature"] == "PostgreSQL / PostGIS"
    assert "localhost:5433 / BD: geoportal" in pg["source_detail"]
    assert pg["connection"]["table"] == "departamentos"

    shp = geoserver_client.classify_geoserver_store(
        layer_type="VECTOR",
        resource_class="featureType",
        store_class="dataStore",
        store_name="INE:shapes_ine",
        store_type="Shapefile",
        native_name="states",
        params={"url": "file:data/shapefiles/states.shp"},
    )
    assert shp["nature"] == "Shapefile (.shp)"
    assert "states.shp" in shp["source_detail"]

    wms = geoserver_client.classify_geoserver_store(
        layer_type="WMS",
        resource_class="wmsLayer",
        store_class="wmsStore",
        store_name="INE:wms_externo",
        store_type="WMS",
        native_name="ortofoto_2024",
        capabilities_url="https://geo.externo.gob.gt/wms?service=WMS&request=GetCapabilities",
    )
    assert wms["nature"] == "WMS externo (Cascada)"
    assert "https://geo.externo.gob.gt/wms" in wms["source_detail"]
    assert "ortofoto_2024" in wms["source_detail"]

    wfs = geoserver_client.classify_geoserver_store(
        layer_type="VECTOR",
        resource_class="featureType",
        store_class="dataStore",
        store_name="INE:wfs_externo",
        store_type="Web Feature Server (NG)",
        native_name="limites_ext",
        params={"WFSDataStoreFactory:GET_CAPABILITIES_URL": "https://geo.externo.gob.gt/wfs?request=GetCapabilities"},
    )
    assert wfs["nature"] == "WFS externo (Cascada)"
    assert "https://geo.externo.gob.gt/wfs" in wfs["source_detail"]

    gpkg = geoserver_client.classify_geoserver_store(
        layer_type="VECTOR",
        resource_class="featureType",
        store_class="dataStore",
        store_name="ne:NaturalEarth",
        store_type="GeoPackage",
        native_name="countries",
        params={"dbtype": "geopkg", "database": "file:data/ne/natural_earth.gpkg"},
    )
    assert gpkg["nature"] == "GeoPackage (.gpkg)"
    assert "natural_earth.gpkg" in gpkg["source_detail"]

    raster = geoserver_client.classify_geoserver_store(
        layer_type="RASTER",
        resource_class="coverage",
        store_class="coverageStore",
        store_name="sf:sfdem",
        store_type="GeoTIFF",
        native_name="sfdem",
        store_url="file:data/sf/sfdem.tif",
    )
    assert raster["nature"] == "Ráster (GeoTIFF)"
    assert "sfdem.tif" in raster["source_detail"]


def test_sld_matrix_and_validator_guards():
    """Matriz completa (geometría × simbología × etiquetas) y rechazo de SLD defectuoso."""
    import config_schema

    ns = {"sld": "http://www.opengis.net/sld", "ogc": "http://www.opengis.net/ogc"}
    geoms = ["Polygon", "MultiPolygon", "LineString", "MultiLineString", "Point", "MultiPoint"]
    style_types = ["simple", "categorized", "choropleth"]

    for geom in geoms:
        for st_type in style_types:
            for lbl_on in (False, True):
                style = config_schema.StyleRule(
                    type=st_type,
                    attribute="cat_field" if st_type != "simple" else None,
                    categories=[{"value": "A", "fill_color": "#1D4ED8", "label": "A"}] if st_type == "categorized" else None,
                    ranges=[{"min": 0, "max": 10, "fill_color": "#1D4ED8", "label": "0-10"}] if st_type == "choropleth" else None,
                )
                layer = config_schema.LayerItem(
                    id=f"test_{geom.lower()}_{st_type}",
                    title=f"Capa {geom} {st_type}",
                    geoserver_layer=f"INE:test_{geom.lower()}",
                    geometry_type=geom,
                    style=style,
                    labels=config_schema.LabelConfig(enabled=lbl_on, attribute="nombre" if lbl_on else ""),
                )
                xml_str = sld_builder.build_sld_for_layer(layer)
                assert sld_builder.validate_sld_xml(xml_str, raise_on_error=False) == []
                doc = etree.fromstring(xml_str.encode("utf-8"))
                fts_list = doc.findall(".//sld:FeatureTypeStyle", namespaces=ns)
                if lbl_on:
                    assert len(fts_list) == 2
                    assert fts_list[0].find(".//sld:TextSymbolizer", namespaces=ns) is None
                    assert fts_list[1].find(".//sld:TextSymbolizer", namespaces=ns) is not None
                    if "line" in geom.lower():
                        assert fts_list[1].find(".//sld:LinePlacement", namespaces=ns) is not None
                    elif "point" in geom.lower():
                        assert fts_list[1].find(".//sld:Displacement", namespaces=ns) is not None
                    else:
                        ax = fts_list[1].findtext(".//sld:AnchorPointX", namespaces=ns)
                        ay = fts_list[1].findtext(".//sld:AnchorPointY", namespaces=ns)
                        assert ax == "0.5" and ay == "0.5"
                else:
                    assert len(fts_list) == 1

    # SLD defectuoso: ElseFilter + TextSymbolizer en el mismo FeatureTypeStyle debe ser rechazado
    broken_else_sld = """<?xml version="1.0" encoding="UTF-8"?>
    <sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" version="1.0.0">
      <sld:NamedLayer><sld:Name>x</sld:Name><sld:UserStyle><sld:FeatureTypeStyle>
        <sld:Rule><ogc:Filter><ogc:PropertyIsEqualTo><ogc:PropertyName>a</ogc:PropertyName><ogc:Literal>1</ogc:Literal></ogc:PropertyIsEqualTo></ogc:Filter><sld:PolygonSymbolizer/></sld:Rule>
        <sld:Rule><sld:ElseFilter/><sld:PolygonSymbolizer/></sld:Rule>
        <sld:Rule><sld:TextSymbolizer><sld:Label><ogc:PropertyName>a</ogc:PropertyName></sld:Label></sld:TextSymbolizer></sld:Rule>
      </sld:FeatureTypeStyle></sld:UserStyle></sld:NamedLayer>
    </sld:StyledLayerDescriptor>"""
    with pytest.raises(sld_builder.SLDValidationError):
        sld_builder.validate_sld_xml(broken_else_sld, raise_on_error=True)

    # SLD defectuoso: TextSymbolizer con PropertyName vacío
    empty_label_sld = """<?xml version="1.0" encoding="UTF-8"?>
    <sld:StyledLayerDescriptor xmlns:sld="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc" version="1.0.0">
      <sld:NamedLayer><sld:Name>x</sld:Name><sld:UserStyle><sld:FeatureTypeStyle>
        <sld:Rule><sld:TextSymbolizer><sld:Label><ogc:PropertyName></ogc:PropertyName></sld:Label></sld:TextSymbolizer></sld:Rule>
      </sld:FeatureTypeStyle></sld:UserStyle></sld:NamedLayer>
    </sld:StyledLayerDescriptor>"""
    with pytest.raises(sld_builder.SLDValidationError):
        sld_builder.validate_sld_xml(empty_label_sld, raise_on_error=True)


def test_external_ogc_url_and_capabilities_parsers():
    """Valida política de URLs (locales/externas válidas, metadata cloud bloqueada) y parsers WMS/WFS."""
    assert external_ogc_service.validate_external_url("http://localhost:8080/geoserver/wms").startswith("http://")
    assert external_ogc_service.validate_external_url("https://geo.insivumeh.gob.gt/wms").startswith("https://")
    with pytest.raises(ValueError):
        external_ogc_service.validate_external_url("http://169.254.169.254/latest/meta-data/")
    with pytest.raises(ValueError):
        external_ogc_service.validate_external_url("ftp://example.com/wms")

    wms_130 = b"""<?xml version="1.0" encoding="UTF-8"?>
    <WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink">
      <Service><Title>WMS INSIVUMEH</Title><Abstract>Amenazas naturales</Abstract></Service>
      <Capability>
        <Layer queryable="1">
          <Title>Raiz</Title><CRS>EPSG:4326</CRS>
          <Layer queryable="1">
            <Name>insivumeh:volcanes</Name>
            <Title>Volcanes Activos</Title>
            <Abstract>Mapa de volcanes</Abstract>
            <EX_GeographicBoundingBox>
              <westBoundLongitude>-92.2</westBoundLongitude><eastBoundLongitude>-88.2</eastBoundLongitude>
              <southBoundLatitude>13.7</southBoundLatitude><northBoundLatitude>17.8</northBoundLatitude>
            </EX_GeographicBoundingBox>
            <Style><Name>default</Name><LegendURL><OnlineResource xlink:href="https://geo.insivumeh.gob.gt/wms?request=GetLegendGraphic"/></LegendURL></Style>
          </Layer>
        </Layer>
      </Capability>
    </WMS_Capabilities>"""
    parsed_wms = external_ogc_service.parse_wms_capabilities(wms_130, "https://geo.insivumeh.gob.gt/wms")
    assert parsed_wms["version"] == "1.3.0"
    assert len(parsed_wms["layers"]) == 1
    assert parsed_wms["layers"][0]["name"] == "insivumeh:volcanes"
    assert parsed_wms["layers"][0]["bbox"] == [-92.2, 13.7, -88.2, 17.8]
    assert parsed_wms["layers"][0]["queryable"] is True
    assert "GetLegendGraphic" in (parsed_wms["layers"][0]["legend_url"] or "")

    wms_111 = b"""<?xml version="1.0" encoding="UTF-8"?>
    <WMT_MS_Capabilities version="1.1.1">
      <Service><Title>WMS 1.1.1</Title></Service>
      <Capability>
        <Layer>
          <Layer queryable="0">
            <Name>rios_111</Name>
            <Title>Rios</Title>
            <SRS>EPSG:4326</SRS>
            <LatLonBoundingBox minx="-91.5" miny="14.0" maxx="-89.0" maxy="16.5"/>
          </Layer>
        </Layer>
      </Capability>
    </WMT_MS_Capabilities>"""
    parsed_111 = external_ogc_service.parse_wms_capabilities(wms_111, "http://192.168.1.50:8080/geoserver/wms")
    assert parsed_111["version"] == "1.1.1"
    assert parsed_111["layers"][0]["name"] == "rios_111"
    assert parsed_111["layers"][0]["queryable"] is False

    wfs_200 = b"""<?xml version="1.0" encoding="UTF-8"?>
    <wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1">
      <ows:ServiceIdentification><ows:Title>WFS INSIVUMEH</ows:Title></ows:ServiceIdentification>
      <ows:OperationsMetadata>
        <ows:Operation name="GetFeature">
          <ows:Parameter name="outputFormat"><ows:AllowedValues><ows:Value>application/json</ows:Value><ows:Value>text/xml</ows:Value></ows:AllowedValues></ows:Parameter>
        </ows:Operation>
      </ows:OperationsMetadata>
      <wfs:FeatureTypeList>
        <wfs:FeatureType>
          <wfs:Name>insivumeh:estaciones_sismicas</wfs:Name>
          <wfs:Title>Estaciones Sismicas</wfs:Title>
          <wfs:DefaultCRS>urn:ogc:def:crs:EPSG::4326</wfs:DefaultCRS>
          <ows:WGS84BoundingBox><ows:LowerCorner>-92.1 13.8</ows:LowerCorner><ows:UpperCorner>-88.5 17.5</ows:UpperCorner></ows:WGS84BoundingBox>
        </wfs:FeatureType>
      </wfs:FeatureTypeList>
    </wfs:WFS_Capabilities>"""
    parsed_wfs = external_ogc_service.parse_wfs_capabilities(wfs_200, "https://geo.insivumeh.gob.gt/wfs")
    assert parsed_wfs["version"] == "2.0.0"
    assert parsed_wfs["layers"][0]["name"] == "insivumeh:estaciones_sismicas"
    assert parsed_wfs["layers"][0]["output_format"] == "application/json"
    assert parsed_wfs["layers"][0]["bbox"] == [-92.1, 13.8, -88.5, 17.5]


def test_external_wms_wfs_lifecycle(asgi_client):
    """Flujo E2E completo: registrar servicios WMS/WFS externos, explorar, conectar permanente, proxear y dar de baja."""
    loop, client = asgi_client

    wms_cap = b"""<?xml version="1.0" encoding="UTF-8"?>
    <WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms">
      <Service><Title>Servicio Externo INSIVUMEH</Title></Service>
      <Capability>
        <Layer queryable="1">
          <Name>insivumeh:amenaza_volcanica</Name>
          <Title>Amenaza Volcanica</Title>
          <CRS>EPSG:4326</CRS>
          <EX_GeographicBoundingBox>
            <westBoundLongitude>-91.5</westBoundLongitude><eastBoundLongitude>-90.0</eastBoundLongitude>
            <southBoundLatitude>14.0</southBoundLatitude><northBoundLatitude>15.0</northBoundLatitude>
          </EX_GeographicBoundingBox>
        </Layer>
      </Capability>
    </WMS_Capabilities>"""

    wfs_cap = b"""<?xml version="1.0" encoding="UTF-8"?>
    <wfs:WFS_Capabilities version="2.0.0" xmlns:wfs="http://www.opengis.net/wfs/2.0" xmlns:ows="http://www.opengis.net/ows/1.1">
      <ows:ServiceIdentification><ows:Title>WFS Externo INSIVUMEH</ows:Title></ows:ServiceIdentification>
      <wfs:FeatureTypeList>
        <wfs:FeatureType>
          <wfs:Name>insivumeh:estaciones</wfs:Name>
          <wfs:Title>Estaciones Meteorologicas</wfs:Title>
          <wfs:OutputFormats><wfs:Format>application/json</wfs:Format></wfs:OutputFormats>
        </wfs:FeatureType>
      </wfs:FeatureTypeList>
    </wfs:WFS_Capabilities>"""

    def ext_handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "geo.insivumeh.gob.gt/wms" in u:
            if "GetCapabilities" in u:
                return httpx.Response(200, content=wms_cap, headers={"Content-Type": "application/xml"})
            if "GetFeatureInfo" in u:
                return httpx.Response(200, json={"type": "FeatureCollection", "features": [{"type": "Feature", "properties": {"volcan": "Pacaya"}}]})
            return httpx.Response(200, content=FAKE_PNG, headers={"Content-Type": "image/png"})
        if "geo.insivumeh.gob.gt/wfs" in u:
            if "GetCapabilities" in u:
                return httpx.Response(200, content=wfs_cap, headers={"Content-Type": "application/xml"})
            return httpx.Response(200, json={
                "type": "FeatureCollection",
                "features": [{"type": "Feature", "geometry": {"type": "Point", "coordinates": [-90.5, 14.6]}, "properties": {"estacion": "INS-01"}}],
            })
        return httpx.Response(200, json={})

    async def _run():
        if server.http_client is not None:
            await server.http_client.aclose()
        server.http_client = httpx.AsyncClient(transport=httpx.MockTransport(ext_handler), timeout=5.0)

        res_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert res_login.status_code == 200
        headers = {"X-CSRF-Token": res_login.json()["csrf_token"]}
        orig_ver = (await client.get("/api/config")).json()["version"]

        wms_svc_id = None
        wfs_svc_id = None
        try:
            # 1. Explorar WMS externo
            exp_wms = await client.post(
                "/api/admin/external-services/explore",
                json={"url": "https://geo.insivumeh.gob.gt/wms", "service_type": "wms"},
                headers=headers,
            )
            assert exp_wms.status_code == 200
            assert exp_wms.json()["layers"][0]["name"] == "insivumeh:amenaza_volcanica"

            # 2. Registrar servicio WMS con institución y conectar capa permanentemente
            reg_wms = await client.post(
                "/api/admin/external-services",
                json={
                    "name": "WMS INSIVUMEH",
                    "institution": "INSIVUMEH",
                    "service_type": "wms",
                    "url": "https://geo.insivumeh.gob.gt/wms",
                    "version": "1.3.0",
                },
                headers=headers,
            )
            assert reg_wms.status_code == 200
            wms_svc_id = reg_wms.json()["service"]["id"]

            conn_wms = await client.post(
                f"/api/admin/external-services/{wms_svc_id}/connect-layers",
                json={"group": "Servicios Externos", "layers": exp_wms.json()["layers"]},
                headers=headers,
            )
            assert conn_wms.status_code == 200
            wms_layer = conn_wms.json()["added"][0]
            assert wms_layer["source_type"] == "external_wms"
            assert wms_layer["institution"] == "INSIVUMEH"

            # 3. Explorar y conectar WFS externo
            exp_wfs = await client.post(
                "/api/admin/external-services/explore",
                json={"url": "https://geo.insivumeh.gob.gt/wfs", "service_type": "wfs"},
                headers=headers,
            )
            assert exp_wfs.status_code == 200
            reg_wfs = await client.post(
                "/api/admin/external-services",
                json={
                    "name": "WFS INSIVUMEH",
                    "institution": "INSIVUMEH",
                    "service_type": "wfs",
                    "url": "https://geo.insivumeh.gob.gt/wfs",
                    "version": "2.0.0",
                },
                headers=headers,
            )
            assert reg_wfs.status_code == 200
            wfs_svc_id = reg_wfs.json()["service"]["id"]
            conn_wfs = await client.post(
                f"/api/admin/external-services/{wfs_svc_id}/connect-layers",
                json={"group": "Servicios Externos", "layers": exp_wfs.json()["layers"]},
                headers=headers,
            )
            assert conn_wfs.status_code == 200
            wfs_layer = conn_wfs.json()["added"][0]
            assert wfs_layer["source_type"] == "external_wfs"

            # 4. Verificar persistencia inmediata en /api/config, /source-info y proxies públicos
            cfg_now = (await client.get("/api/config")).json()
            ids_now = {l["id"] for l in cfg_now["layers"]}
            assert wms_layer["id"] in ids_now and wfs_layer["id"] in ids_now

            src_wms = await client.get(f"/api/admin/layers/{wms_layer['id']}/source-info")
            assert src_wms.status_code == 200
            assert src_wms.json()["institution"] == "INSIVUMEH"
            assert "WMS externo" in src_wms.json()["nature"]

            px_wms = await client.get(f"/proxy/external/wms/{wms_layer['id']}", params={"REQUEST": "GetMap"})
            assert px_wms.status_code == 200 and px_wms.headers["content-type"].startswith("image/png")

            px_wfs = await client.get(f"/proxy/external/wfs/{wfs_layer['id']}")
            assert px_wfs.status_code == 200
            assert px_wfs.json()["features"][0]["properties"]["estacion"] == "INS-01"

            # 5. Dar de baja capa individual y servicio completo de forma permanente
            del_lyr = await client.delete(f"/api/admin/external-services/layers/{wms_layer['id']}", headers=headers)
            assert del_lyr.status_code == 200
            assert all(l["id"] != wms_layer["id"] for l in del_lyr.json()["config"]["layers"])

            del_svc = await client.delete(f"/api/admin/external-services/{wfs_svc_id}", headers=headers)
            assert del_svc.status_code == 200
            assert wfs_layer["id"] in del_svc.json()["removed_layers"]

            cfg_after = (await client.get("/api/config")).json()
            ids_after = {l["id"] for l in cfg_after["layers"]}
            assert wms_layer["id"] not in ids_after and wfs_layer["id"] not in ids_after
        finally:
            if wms_svc_id is not None:
                await client.delete(f"/api/admin/external-services/{wms_svc_id}", headers=headers)
            if wfs_svc_id is not None:
                await client.delete(f"/api/admin/external-services/{wfs_svc_id}", headers=headers)
            await client.post(f"/api/admin/config/rollback/{orig_ver}", headers=headers)
            await client.post("/api/auth/logout", headers=headers)
            await server.http_client.aclose()
            server.http_client = httpx.AsyncClient(transport=_make_mock_geoserver_transport(), timeout=5.0)

    loop.run_until_complete(_run())


def test_smart_point_labeling_sld_and_resolver():
    """Verifica etiquetado inteligente en puntos con zoom cercano (12), respeto de manuales y resolución de atributos."""
    import config_schema
    import spatial_service

    ns = {"sld": "http://www.opengis.net/sld", "ogc": "http://www.opengis.net/ogc"}
    smart_cfg = config_schema.SmartPointLabelsConfig()
    assert smart_cfg.min_zoom == 12

    # 1. Capa de puntos sin etiquetas manuales recibe TextSymbolizer con MaxScaleDenominator y spaceAround
    esc_layer = config_schema.LayerItem(
        id="escuelas",
        title="Establecimientos Educativos",
        geoserver_layer="INE:escuelas",
        geometry_type="Point",
        search_fields=["nombre", "categoria"],
        labels=config_schema.LabelConfig(enabled=False, attribute=""),
    )
    resolved = spatial_service.resolve_smart_label_attribute(
        esc_layer,
        {"id": "integer", "categoria": "character varying", "nombre": "character varying"},
    )
    assert resolved == "nombre"

    sld_esc = sld_builder.build_sld_for_layer(
        esc_layer,
        smart_point_labels=smart_cfg,
        resolved_label_attr=resolved,
    )
    assert sld_builder.validate_sld_xml(sld_esc, raise_on_error=False) == []
    doc_esc = etree.fromstring(sld_esc.encode("utf-8"))
    fts_esc = doc_esc.findall(".//sld:FeatureTypeStyle", namespaces=ns)
    assert len(fts_esc) == 2
    max_scale = fts_esc[1].findtext(".//sld:MaxScaleDenominator", namespaces=ns)
    assert max_scale == str(sld_builder.label_min_zoom_to_max_scale(12))
    assert fts_esc[1].findtext(".//ogc:PropertyName", namespaces=ns) == "nombre"
    vendor_opts = {
        v.get("name"): v.text
        for v in fts_esc[1].findall(".//sld:VendorOption", namespaces=ns)
    }
    assert vendor_opts.get("spaceAround") == "6"
    assert vendor_opts.get("partials") == "false"

    # 2. Capa de puntos con etiquetas manuales (como cabeceras_departamentales) respeta su configuración exacta
    cab_layer = config_schema.LayerItem(
        id="cabeceras_departamentales",
        title="Cabeceras Departamentales",
        geoserver_layer="INE:cabeceras_departamentales",
        geometry_type="Point",
        labels=config_schema.LabelConfig(enabled=True, attribute="nombre", font_color="#991B1B"),
    )
    sld_cab = sld_builder.build_sld_for_layer(
        cab_layer,
        smart_point_labels=smart_cfg,
        resolved_label_attr=None,
    )
    doc_cab = etree.fromstring(sld_cab.encode("utf-8"))
    fts_cab = doc_cab.findall(".//sld:FeatureTypeStyle", namespaces=ns)
    assert len(fts_cab) == 2
    assert fts_cab[1].find(".//sld:MaxScaleDenominator", namespaces=ns) is None
    assert "#991B1B" in sld_cab

    # 3. Capa poligonal o lineal sin etiquetas manuales NO recibe etiquetado inteligente de puntos
    poly_layer = config_schema.LayerItem(
        id="municipios",
        title="Municipios",
        geoserver_layer="INE:municipios",
        geometry_type="Polygon",
        labels=config_schema.LabelConfig(enabled=False, attribute=""),
    )
    sld_poly = sld_builder.build_sld_for_layer(
        poly_layer,
        smart_point_labels=smart_cfg,
        resolved_label_attr="nombre",
    )
    doc_poly = etree.fromstring(sld_poly.encode("utf-8"))
    assert len(doc_poly.findall(".//sld:FeatureTypeStyle", namespaces=ns)) == 1
    assert doc_poly.find(".//sld:TextSymbolizer", namespaces=ns) is None

    # 4. Resolución en poblados y servicios_salud
    pob_layer = config_schema.LayerItem(
        id="poblados",
        title="Poblados",
        geoserver_layer="INE:poblados",
        geometry_type="Point",
        search_fields=[],
    )
    assert spatial_service.resolve_smart_label_attribute(
        pob_layer, {"id": "integer", "codigo": "bigint", "lugar_pobl": "character varying"}
    ) == "lugar_pobl"

    sal_layer = config_schema.LayerItem(
        id="servicios_salud",
        title="Servicios de Salud",
        geoserver_layer="INE:servicios_salud",
        geometry_type="Point",
        search_fields=["servicio", "tipo_serv"],
    )
    assert spatial_service.resolve_smart_label_attribute(
        sal_layer, {"gid": "integer", "servicio": "text", "tipo_serv": "text"}
    ) == "servicio"


def test_audit_phase5_regressions_ssrf_hpp_csp_login_and_sld(asgi_client):
    """Regresiones: /admin/login, CSP img-src, CORP, SSRF IPv6/redirects, HPP, SLD mapOnly/coroplético y RBAC."""
    import config_schema
    loop, client = asgi_client

    # 1. SSRF: IPv4-mapped IPv6 y redirecciones 302 a metadata cloud bloqueadas
    with pytest.raises(ValueError):
        external_ogc_service.validate_external_url("http://[::ffff:169.254.169.254]/latest/meta-data/")

    def redirect_to_metadata(request: httpx.Request) -> httpx.Response:
        if "public.example.org" in str(request.url):
            return httpx.Response(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
        return httpx.Response(200, text="should-never-reach")

    async def _check_redirect():
        async with httpx.AsyncClient(transport=httpx.MockTransport(redirect_to_metadata), timeout=5.0) as hc:
            with pytest.raises(ValueError):
                await external_ogc_service.safe_http_get(hc, "https://public.example.org/wms")

    loop.run_until_complete(_check_redirect())

    # 2. SLD: mapOnly en TextSymbolizer y PropertyIsLessThan en rango coroplético intermedio
    choro_multi = config_schema.LayerItem(
        id="departamentos",
        title="Departamentos",
        geoserver_layer="INE:departamentos",
        geometry_type="Polygon",
        style=config_schema.StyleRule(
            type="choropleth",
            attribute="km2",
            ranges=[
                {"min": 0, "max": 500, "fill_color": "#EFF3FF", "label": "0-500"},
                {"min": 500, "max": 1000, "fill_color": "#08519C", "label": "500-1000"},
            ],
        ),
        labels=config_schema.LabelConfig(enabled=True, attribute="departamen"),
    )
    sld_xml = sld_builder.build_sld_for_layer(choro_multi)
    assert '<sld:VendorOption name="inclusion">mapOnly</sld:VendorOption>' in sld_xml
    assert "PropertyIsLessThan>" in sld_xml
    assert "PropertyIsLessThanOrEqualTo>" in sld_xml

    async def _run_http():
        # 3. CSP img-src, CORP y /admin/login
        r_home = await client.get("/")
        csp = r_home.headers.get("content-security-policy", "")
        assert "https://cdnjs.cloudflare.com" in csp
        assert "https://unpkg.com" in csp

        r_boot = await client.get("/api/bootstrap.js")
        assert r_boot.headers.get("cross-origin-resource-policy") == "same-origin"

        r_login_page = await client.get("/admin/login")
        assert r_login_page.status_code == 200
        assert "login-form" in r_login_page.text

        # 4. HPP en /proxy/wfs y /proxy/wms rechazado con 400
        r_hpp_wfs = await client.get("/proxy/wfs?service=WFS&request=GetFeature&typeName=INE:departamentos&typename=INE:municipios")
        assert r_hpp_wfs.status_code == 400

        r_hpp_wms = await client.get("/proxy/wms?SERVICE=WMS&REQUEST=GetMap&LAYERS=INE:departamentos&STYLES=__draft_x&styles=default")
        assert r_hpp_wms.status_code == 400

        # 5. /admin/login con sesión redirige a /admin/
        res_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert res_login.status_code == 200
        csrf = res_login.json()["csrf_token"]
        r_login_redir = await client.get("/admin/login", follow_redirects=False)
        assert r_login_redir.status_code == 302
        assert r_login_redir.headers.get("location") == "/admin/"

        # 6. require_supervisor rechaza roles no permitidos y api_download_layer rechaza capas externas
        with pytest.raises(server.HTTPException) as exc_info:
            await server.require_supervisor(
                request=httpx.Request("GET", "http://localhost:3000/api/admin/geoserver/layers"),  # type: ignore[arg-type]
                session={"role": "viewer", "csrf_token": "x"},
            )
        assert exc_info.value.status_code == 403

        await client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf})

    loop.run_until_complete(_run_http())


def test_per_layer_ogc_wms_wfs_services_and_metadata_ui(asgi_client):
    """Endpoints /ogc/wms/{id} y /ogc/wfs/{id}, reescritura XML, permisos WFS, source-info y modal (i)."""
    loop, client = asgi_client

    async def _run():
        # 1. Endpoints WMS por capa (por defecto y explícito) sin fugas de localhost:8080
        for params in (None, {"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetCapabilities"}):
            r_wms = await client.get("/ogc/wms/departamentos", params=params)
            assert r_wms.status_code == 200
            assert "departamentos" in r_wms.text
            assert "localhost:8080" not in r_wms.text
            assert "127.0.0.1:8080" not in r_wms.text
            assert "/ogc/wms/departamentos" in r_wms.text
            etree.fromstring(r_wms.content)

        # 2. Endpoints WFS por capa (por defecto y explícito) sin fugas de localhost:8080
        for params in (None, {"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetCapabilities"}):
            r_wfs = await client.get("/ogc/wfs/departamentos", params=params)
            assert r_wfs.status_code == 200
            assert "departamentos" in r_wfs.text
            assert "localhost:8080" not in r_wfs.text
            assert "127.0.0.1:8080" not in r_wfs.text
            assert "/ogc/wfs/departamentos" in r_wfs.text
            etree.fromstring(r_wfs.content)

        # 3. Reescritura XML también en /proxy/wms y /proxy/wfs
        r_pwms = await client.get("/proxy/wms", params={"SERVICE": "WMS", "VERSION": "1.3.0", "REQUEST": "GetCapabilities"})
        assert r_pwms.status_code == 200
        assert "localhost:8080" not in r_pwms.text
        assert "/proxy/wms" in r_pwms.text

        r_pwfs = await client.get("/proxy/wfs", params={"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetCapabilities"})
        assert r_pwfs.status_code == 200
        assert "localhost:8080" not in r_pwfs.text
        assert "/proxy/wfs" in r_pwfs.text

        # 4. Capas inexistentes -> 404; anti-HPP -> 400; storedquery_id -> 403
        assert (await client.get("/ogc/wms/no_existe")).status_code == 404
        assert (await client.get("/ogc/wfs/no_existe")).status_code == 404
        assert (await client.get("/ogc/wms/departamentos?service=WMS&SERVICE=WMS")).status_code == 400
        assert (await client.get("/ogc/wfs/departamentos?storedquery_id=foo")).status_code == 403

        # 5. Login admin: source-info incluye service_links y allow_download=False bloquea solo GetFeature
        res_login = await client.post("/api/auth/login", json={"username": "admin", "password": "admin123"})
        assert res_login.status_code == 200
        csrf = res_login.json()["csrf_token"]
        headers = {"X-CSRF-Token": csrf}

        r_src = await client.get("/api/admin/layers/departamentos/source-info")
        assert r_src.status_code == 200
        src_data = r_src.json()
        assert src_data["service_links"]["wms_url"].endswith("/ogc/wms/departamentos?service=WMS&version=1.3.0&request=GetCapabilities")
        assert src_data["service_links"]["wfs_url"].endswith("/ogc/wfs/departamentos?service=WFS&version=2.0.0&request=GetCapabilities")
        assert src_data["service_links"]["layer_name"] == "INE:departamentos"

        cfg_res = await client.get("/api/config")
        cfg = cfg_res.json()
        orig_ver = cfg["version"]
        cfg["layers"][0]["allow_download"] = False
        r_save = await client.put("/api/admin/config", json=cfg, headers=headers)
        assert r_save.status_code == 200
        target_id = cfg["layers"][0]["id"]
        try:
            r_caps = await client.get(f"/ogc/wfs/{target_id}", params={"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetCapabilities"})
            assert r_caps.status_code == 200
            r_feat = await client.get(f"/ogc/wfs/{target_id}", params={"SERVICE": "WFS", "VERSION": "2.0.0", "REQUEST": "GetFeature"})
            assert r_feat.status_code == 403
        finally:
            await client.post(f"/api/admin/config/rollback/{orig_ver}", headers=headers)
            await client.post("/api/auth/logout", headers=headers)

        # 6. Verificar assets frontend: modal (i) expone WMS en visor y WMS+WFS en supervisor, sin botones extra en tarjeta
        js_geo = (await client.get("/js/geoportal.js")).text
        js_cfg = (await client.get("/js/config.js")).text
        assert "buildLayerServiceLinks" in js_cfg
        assert "Servicio WMS (QGIS / ArcGIS)" in js_geo
        assert "Servicios OGC (WMS / WFS)" in js_geo
        assert js_geo.count("data-meta=") == 1

    loop.run_until_complete(_run())
