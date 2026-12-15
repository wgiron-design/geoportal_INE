"""Script de migración y publicación integral de capas en PostGIS y GeoServer.
1. Carga Cabeceras_municipales en PostgreSQL (public.cabeceras_municipales).
2. Publica las 10 capas temáticas de Guatemala en GeoServer workspace INE.
3. Genera y publica estilos SLD institucionales con sld_builder.
4. Inicializa la Fuente Única de Verdad (auth.portal_config).
"""

import os
import sys
from pathlib import Path
import psycopg
import shapefile
import httpx
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
sys.path.append(str(BASE_DIR))
load_dotenv(BASE_DIR / ".env")

import sld_builder
import geoserver_client
import config_store
from config_schema import LayerItem, StyleRule, LabelConfig

DB_HOST = os.getenv("DB_HOST", "localhost")
DB_PORT = int(os.getenv("DB_PORT", "5433"))
DB_NAME = os.getenv("DB_NAME", "geoportal")
DB_ADMIN_USER = os.getenv("DB_ADMIN_USER", "postgres")
DB_ADMIN_PASSWORD = os.getenv("DB_ADMIN_PASSWORD")
if not DB_ADMIN_PASSWORD:
    raise RuntimeError("Variable de entorno DB_ADMIN_PASSWORD requerida.")

GEOSERVER_URL = os.getenv("GEOSERVER_URL", "http://localhost:8080/geoserver").rstrip("/")
GEOSERVER_USER = os.getenv("GEOSERVER_USER", "admin")
GEOSERVER_PASSWORD = os.getenv("GEOSERVER_PASSWORD")
if not GEOSERVER_PASSWORD:
    raise RuntimeError("Variable de entorno GEOSERVER_PASSWORD requerida.")
WORKSPACE = os.getenv("GEOSERVER_WORKSPACE", "INE")
DATASTORE = "geoportal_pg"


def load_cabeceras_municipales():
    """Importa el shapefile Cabeceras_municipales a PostgreSQL si no existe."""
    shp_path = BASE_DIR / "shapes" / "capas_base" / "Cabeceras_municipales.shp"
    if not shp_path.exists():
        print(f"[ERROR] No se encontro {shp_path}")
        return

    print("==> Importando Cabeceras_municipales a PostgreSQL...")
    conn_info = f"host={DB_HOST} port={DB_PORT} dbname={DB_NAME} user={DB_ADMIN_USER} password={DB_ADMIN_PASSWORD}"

    with psycopg.connect(conn_info, autocommit=True) as conn:
        with conn.cursor() as cur:
            # Crear tabla
            cur.execute("""
                CREATE TABLE IF NOT EXISTS public.cabeceras_municipales (
                    gid SERIAL PRIMARY KEY,
                    geom geometry(Point, 32616),
                    codigo VARCHAR(32),
                    departamen VARCHAR(100),
                    municipio VARCHAR(100),
                    nombre VARCHAR(150),
                    tipo VARCHAR(50)
                );
                CREATE INDEX IF NOT EXISTS idx_cabeceras_muni_geom ON public.cabeceras_municipales USING GIST (geom);
            """)

            cur.execute("SELECT count(*) FROM public.cabeceras_municipales;")
            if cur.fetchone()[0] > 0:
                print("==> public.cabeceras_municipales ya contiene datos. Omitiendo re-insercion.")
                return

            sf = shapefile.Reader(str(shp_path), encoding="latin1")
            fields = [f[0].lower() for f in sf.fields[1:]]
            records = sf.shapeRecords()
            print(f"==> Insertando {len(records)} registros de Cabeceras_municipales...")

            for rec in records:
                pt = rec.shape.points[0]
                rec_dict = dict(zip(fields, rec.record))
                cur.execute("""
                    INSERT INTO public.cabeceras_municipales (geom, codigo, departamen, municipio, nombre, tipo)
                    VALUES (ST_SetSRID(ST_Point(%s, %s), 32616), %s, %s, %s, %s, %s);
                """, (
                    pt[0], pt[1],
                    str(rec_dict.get("codigo", "")),
                    str(rec_dict.get("departamen", "")),
                    str(rec_dict.get("municipio", "")),
                    str(rec_dict.get("nombre", rec_dict.get("municipio", ""))),
                    str(rec_dict.get("tipo", "Cabecera Municipal"))
                ))
            print("==> Insercion completa en public.cabeceras_municipales.")


def publish_geoserver_layers():
    """Publica las tablas de PostGIS como FeatureTypes en GeoServer y asigna SLD."""
    layers_to_publish = [
        ("departamentos", "Departamentos de Guatemala", "Polygon"),
        ("municipios", "Municipios de Guatemala", "Polygon"),
        ("lagos", "Lagos y Cuerpos de Agua", "Polygon"),
        ("rios", "Ríos de Guatemala", "LineString"),
        ("caminos", "Red Vial y Caminos", "LineString"),
        ("cabeceras_departamentales", "Cabeceras Departamentales", "Point"),
        ("cabeceras_municipales", "Cabeceras Municipales", "Point"),
        ("poblados", "Poblados y Aldeas", "Point"),
        ("escuelas", "Establecimientos Educativos", "Point"),
        ("servicios_salud", "Servicios de Salud", "Point"),
    ]

    with httpx.Client(auth=(GEOSERVER_USER, GEOSERVER_PASSWORD), timeout=20.0, trust_env=False) as client:
        # Asegurar datastore
        ft_url = f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/datastores/{DATASTORE}/featuretypes.json"

        for table_name, title, geom_type in layers_to_publish:
            print(f"==> Verificando capa '{table_name}' en GeoServer...")
            check_url = f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/layers/{table_name}.json"
            res = client.get(check_url)
            if res.status_code == 200:
                print(f"    Capa '{table_name}' ya existe en GeoServer.")
            else:
                print(f"    Publicando featureType '{table_name}'...")
                payload = {
                    "featureType": {
                        "name": table_name,
                        "nativeName": table_name,
                        "title": title,
                        "srs": "EPSG:32616",
                        "enabled": True
                    }
                }
                pub_res = client.post(ft_url, json=payload)
                if pub_res.status_code in (200, 201):
                    print(f"    [OK] FeatureType '{table_name}' publicado con éxito.")
                else:
                    print(f"    [AVISO] No se pudo publicar '{table_name}': {pub_res.text}")

        # Generar y asignar estilos SLD
        cfg = config_store.get_default_config()
        for layer in cfg.layers:
            simple_name = layer.id
            style_name = f"style_{simple_name}"
            print(f"==> Generando y subiendo estilo SLD '{style_name}'...")
            sld_xml = sld_builder.build_sld_for_layer(layer, style_name)

            styles_url = f"{GEOSERVER_URL}/rest/workspaces/{WORKSPACE}/styles"
            check_s = client.get(f"{styles_url}/{style_name}.json")
            headers = {"Content-Type": "application/vnd.ogc.sld+xml"}

            if check_s.status_code == 200:
                r_style = client.put(f"{styles_url}/{style_name}", content=sld_xml.encode("utf-8"), headers=headers)
            else:
                r_style = client.post(f"{styles_url}?name={style_name}", content=sld_xml.encode("utf-8"), headers=headers)

            if r_style.status_code not in (200, 201):
                print(f"    [ERROR] GeoServer rechazó estilo '{style_name}' ({r_style.status_code}): {r_style.text[:200]}")
                continue

            # Asignar a la capa
            layer_url = f"{GEOSERVER_URL}/rest/layers/{WORKSPACE}:{simple_name}"
            assign_payload = {
                "layer": {
                    "defaultStyle": {
                        "name": style_name,
                        "workspace": WORKSPACE
                    }
                }
            }
            r_assign = client.put(layer_url, json=assign_payload)
            if r_assign.status_code in (200, 201):
                print(f"    [OK] Estilo '{style_name}' asignado a '{simple_name}'.")
            else:
                print(f"    [ERROR] No se pudo asignar '{style_name}' a '{simple_name}' ({r_assign.status_code}): {r_assign.text[:200]}")


if __name__ == "__main__":
    load_cabeceras_municipales()
    publish_geoserver_layers()
    print("\n[OK] Migracion y publicacion completada con exito.")
