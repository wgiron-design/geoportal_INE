"""Módulo de Persistencia, Caché e Historial de la Fuente Única de Verdad (PortalConfig).
Controla el versionado optimista, locks transaccionales, seed predeterminado y rollback.
"""

import json
import logging
from typing import Any, Dict, List, Optional

import asyncpg

from config_schema import LabelConfig, LayerItem, MapConfig, PortalConfig, StyleRule, ToolsConfig
from db import CONFIG_ADVISORY_LOCK_ID
import spatial_service

logger = logging.getLogger("geoportal.config_store")

_cached_config: Optional[PortalConfig] = None

DEFAULT_GROUP_ORDER = [
    "Límites Administrativos",
    "Asentamientos Humanos",
    "Equipamiento Social",
    "Infraestructura",
    "Recursos Hídricos",
    "Capas Cargadas",
]

DEFAULT_LAYER_DESCRIPTIONS = {
    "departamentos": "División político-administrativa departamental de la República de Guatemala.",
    "municipios": "Límites municipales oficiales de los 340 municipios de Guatemala.",
    "lagos": "Principales lagos, lagunas y cuerpos de agua superficiales del país.",
    "rios": "Red hidrográfica de ríos principales y corrientes superficiales.",
    "caminos": "Red vial nacional, carreteras principales, secundarias y caminos rurales.",
    "cabeceras_departamentales": "Ubicación de las 22 cabeceras departamentales de Guatemala.",
    "cabeceras_municipales": "Ubicación de las cabeceras municipales del territorio nacional.",
    "poblados": "Lugares poblados, aldeas, caseríos y comunidades registradas.",
    "escuelas": "Ubicación y características de establecimientos educativos públicos y privados.",
    "servicios_salud": "Hospitales, centros de salud y puestos de atención médica.",
}


class ConflictError(Exception):
    """Lanzada cuando la versión de configuración enviada no coincide con la de la BD."""
    pass


def get_default_config() -> PortalConfig:
    """Configuración predeterminada institucional de Guatemala (EPSG:4326/EPSG:32616)."""
    return PortalConfig(
        version=1,
        portal_title="Geoportal INE",
        portal_subtitle="Sistema Nacional de Información Geográfica para la Ciudadanía",
        group_order=list(DEFAULT_GROUP_ORDER),
        map=MapConfig(
            center=[15.8742, -89.9945],
            zoom=8,
            min_zoom=6,
            max_zoom=18,
            default_basemap="osm",
            bounds=[[13.73, -92.25], [17.82, -88.22]]
        ),
        tools=ToolsConfig(
            search=True,
            measure_distance=True,
            measure_area=True,
            goto_coordinates=True,
            print_map=True,
            reset_view=True,
            fullscreen=True,
            geolocation=True,
            show_legend=True
        ),
        layers=[
            LayerItem(
                id="departamentos",
                title="Departamentos",
                group="Límites Administrativos",
                description=DEFAULT_LAYER_DESCRIPTIONS["departamentos"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:departamentos",
                geometry_type="Polygon",
                visible=True,
                opacity=0.85,
                order=1,
                search_fields=["departamen"],
                search_placeholder="Buscar departamento...",
                bbox=[-92.24, 13.73, -88.22, 17.82],
                style=StyleRule(
                    type="simple",
                    stroke_color="#1E3A8A",
                    stroke_width=2.0,
                    stroke_opacity=1.0,
                    fill_color="#3B82F6",
                    fill_opacity=0.25
                ),
                labels=LabelConfig(
                    enabled=True,
                    attribute="departamen",
                    font_size=11,
                    font_color="#0F172A",
                    halo_color="#FFFFFF",
                    halo_radius=1.5
                ),
                popup_fields={"departamen": "Departamento", "codigo_dep": "Código", "km2": "Área (km²)"},
                allow_download=True
            ),
            LayerItem(
                id="municipios",
                title="Municipios",
                group="Límites Administrativos",
                description=DEFAULT_LAYER_DESCRIPTIONS["municipios"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:municipios",
                geometry_type="Polygon",
                visible=False,
                opacity=0.7,
                order=2,
                search_fields=["municipio"],
                search_placeholder="Buscar municipio...",
                bbox=[-92.24, 13.73, -88.22, 17.82],
                style=StyleRule(
                    type="simple",
                    stroke_color="#475569",
                    stroke_width=1.0,
                    stroke_opacity=0.9,
                    fill_color="#94A3B8",
                    fill_opacity=0.2
                ),
                labels=LabelConfig(
                    enabled=False,
                    attribute="municipio",
                    font_size=10,
                    font_color="#1E293B",
                    halo_color="#FFFFFF",
                    halo_radius=1.0
                ),
                popup_fields={"municipio": "Municipio", "codigo": "Código"},
                allow_download=True
            ),
            LayerItem(
                id="lagos",
                title="Lagos y Lagunas",
                group="Recursos Hídricos",
                description=DEFAULT_LAYER_DESCRIPTIONS["lagos"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:lagos",
                geometry_type="Polygon",
                visible=True,
                opacity=0.9,
                order=3,
                search_fields=["nom_muni", "clase"],
                search_placeholder="Buscar lago...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#0284C7",
                    stroke_width=1.2,
                    stroke_opacity=1.0,
                    fill_color="#38BDF8",
                    fill_opacity=0.6
                ),
                popup_fields={"nom_muni": "Nombre / Municipio", "clase": "Clase"},
                allow_download=True
            ),
            LayerItem(
                id="rios",
                title="Ríos Principales",
                group="Recursos Hídricos",
                description=DEFAULT_LAYER_DESCRIPTIONS["rios"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:rios",
                geometry_type="LineString",
                visible=True,
                opacity=0.85,
                order=4,
                search_fields=["nombre"],
                search_placeholder="Buscar río...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#0369A1",
                    stroke_width=1.5,
                    stroke_opacity=1.0,
                    fill_color="#0369A1",
                    fill_opacity=0.0
                ),
                popup_fields={"nombre": "Nombre", "tipo": "Tipo", "naturaleza": "Naturaleza"},
                allow_download=True
            ),
            LayerItem(
                id="caminos",
                title="Red Vial y Caminos",
                group="Infraestructura",
                description=DEFAULT_LAYER_DESCRIPTIONS["caminos"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:caminos",
                geometry_type="LineString",
                visible=False,
                opacity=0.8,
                order=5,
                search_fields=["tipo"],
                search_placeholder="Buscar camino...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#EA580C",
                    stroke_width=1.5,
                    stroke_opacity=0.9,
                    fill_color="#EA580C",
                    fill_opacity=0.0
                ),
                popup_fields={"tipo": "Tipo de Vía"},
                allow_download=True
            ),
            LayerItem(
                id="cabeceras_departamentales",
                title="Cabeceras Departamentales",
                group="Asentamientos Humanos",
                description=DEFAULT_LAYER_DESCRIPTIONS["cabeceras_departamentales"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:cabeceras_departamentales",
                geometry_type="Point",
                visible=False,
                opacity=1.0,
                order=6,
                search_fields=["nombre"],
                search_placeholder="Buscar cabecera departamental...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#FFFFFF",
                    stroke_width=1.5,
                    stroke_opacity=1.0,
                    fill_color="#DC2626",
                    fill_opacity=1.0,
                    point_radius=7.0,
                    point_shape="circle"
                ),
                labels=LabelConfig(
                    enabled=True,
                    attribute="nombre",
                    font_size=11,
                    font_color="#991B1B",
                    halo_color="#FFFFFF",
                    halo_radius=1.5
                ),
                popup_fields={"nombre": "Cabecera Departamental"},
                allow_download=True
            ),
            LayerItem(
                id="cabeceras_municipales",
                title="Cabeceras Municipales",
                group="Asentamientos Humanos",
                description=DEFAULT_LAYER_DESCRIPTIONS["cabeceras_municipales"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:cabeceras_municipales",
                geometry_type="Point",
                visible=False,
                opacity=0.9,
                order=7,
                search_fields=["nombre", "municipio"],
                search_placeholder="Buscar cabecera municipal...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#FFFFFF",
                    stroke_width=1.0,
                    stroke_opacity=1.0,
                    fill_color="#D97706",
                    fill_opacity=1.0,
                    point_radius=5.5,
                    point_shape="circle"
                ),
                popup_fields={"nombre": "Cabecera", "municipio": "Municipio", "departamen": "Departamento"},
                allow_download=True
            ),
            LayerItem(
                id="poblados",
                title="Poblados y Aldeas",
                group="Asentamientos Humanos",
                description=DEFAULT_LAYER_DESCRIPTIONS["poblados"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:poblados",
                geometry_type="Point",
                visible=False,
                opacity=0.8,
                order=8,
                search_fields=["lugar_pobl"],
                search_placeholder="Buscar poblado...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#FFFFFF",
                    stroke_width=0.8,
                    stroke_opacity=1.0,
                    fill_color="#475569",
                    fill_opacity=1.0,
                    point_radius=4.0,
                    point_shape="circle"
                ),
                popup_fields={"lugar_pobl": "Lugar Poblado", "categoria": "Categoría"},
                allow_download=True
            ),
            LayerItem(
                id="escuelas",
                title="Establecimientos Educativos",
                group="Equipamiento Social",
                description=DEFAULT_LAYER_DESCRIPTIONS["escuelas"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:escuelas",
                geometry_type="Point",
                visible=False,
                opacity=0.9,
                order=9,
                search_fields=["nombre", "categoria"],
                search_placeholder="Buscar escuela...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#FFFFFF",
                    stroke_width=1.0,
                    stroke_opacity=1.0,
                    fill_color="#16A34A",
                    fill_opacity=1.0,
                    point_radius=5.0,
                    point_shape="circle"
                ),
                popup_fields={"nombre": "Establecimiento", "categoria": "Categoría", "jornada": "Jornada", "alumnos": "Alumnos"},
                allow_download=True
            ),
            LayerItem(
                id="servicios_salud",
                title="Servicios de Salud",
                group="Equipamiento Social",
                description=DEFAULT_LAYER_DESCRIPTIONS["servicios_salud"],
                source="Instituto Nacional de Estadística (INE)",
                updated_year="2024",
                geoserver_layer="INE:servicios_salud",
                geometry_type="Point",
                visible=False,
                opacity=0.9,
                order=10,
                search_fields=["servicio", "tipo_serv"],
                search_placeholder="Buscar centro de salud...",
                style=StyleRule(
                    type="simple",
                    stroke_color="#FFFFFF",
                    stroke_width=1.0,
                    stroke_opacity=1.0,
                    fill_color="#9333EA",
                    fill_opacity=1.0,
                    point_radius=5.5,
                    point_shape="circle"
                ),
                popup_fields={"servicio": "Servicio de Salud", "tipo_serv": "Tipo"},
                allow_download=True
            )
        ]
    )


def _enrich_metadata_defaults(cfg: PortalConfig) -> bool:
    """Completa metadatos ciudadanos y orden de grupos faltantes sin alterar configuraciones previas."""
    changed = False
    if not cfg.group_order:
        seen = []
        for g in DEFAULT_GROUP_ORDER:
            if g not in seen:
                seen.append(g)
        for l in cfg.layers:
            if l.group and l.group not in seen:
                seen.append(l.group)
        cfg.group_order = seen
        changed = True

    for layer in cfg.layers:
        if not layer.description and layer.id in DEFAULT_LAYER_DESCRIPTIONS:
            layer.description = DEFAULT_LAYER_DESCRIPTIONS[layer.id]
            changed = True
    return changed


async def _ensure_history_seeded(conn: asyncpg.Connection, cfg: PortalConfig, updated_by: str) -> None:
    """Asegura que la versión actual exista al menos una vez en auth.portal_config_history."""
    try:
        cnt = await conn.fetchval("SELECT COUNT(*) FROM auth.portal_config_history;")
        if cnt == 0:
            await conn.execute(
                """
                INSERT INTO auth.portal_config_history (version, config, summary, created_by, created_at)
                VALUES ($1, $2::jsonb, $3, $4, NOW())
                """,
                cfg.version,
                json.dumps(cfg.model_dump()),
                "Versión inicial registrada",
                updated_by or "system",
            )
    except Exception as exc:
        logger.warning("No se pudo inicializar portal_config_history: %s", exc)


async def get_current_config(conn: asyncpg.Connection, bypass_cache: bool = False) -> PortalConfig:
    """Obtiene la configuración actual desde caché o base de datos, enriqueciendo bbox faltantes."""
    global _cached_config
    if _cached_config is not None and not bypass_cache:
        return _cached_config

    row = await conn.fetchrow(
        "SELECT id, version, config, updated_at, updated_by FROM auth.portal_config WHERE id = 1"
    )

    if not row:
        logger.info("No existe configuracion en auth.portal_config. Inicializando seed predeterminado...")
        default_cfg = get_default_config()
        await spatial_service.ensure_layers_bbox(conn, default_cfg)
        cfg_json = json.dumps(default_cfg.model_dump())

        await conn.execute(
            """
            INSERT INTO auth.portal_config (id, version, config, updated_at, updated_by)
            VALUES (1, $1, $2::jsonb, NOW(), 'system_init')
            ON CONFLICT (id) DO NOTHING
            """,
            default_cfg.version, cfg_json
        )
        await _ensure_history_seeded(conn, default_cfg, "system_init")
        _cached_config = default_cfg
        return _cached_config

    config_data = row["config"]
    if isinstance(config_data, str):
        config_data = json.loads(config_data)

    config_data["version"] = row["version"]
    parsed_config = PortalConfig.model_validate(config_data)

    bbox_changed = await spatial_service.ensure_layers_bbox(conn, parsed_config)
    meta_changed = _enrich_metadata_defaults(parsed_config)
    if bbox_changed or meta_changed:
        async with conn.transaction():
            await conn.execute(f"SELECT pg_advisory_xact_lock({CONFIG_ADVISORY_LOCK_ID});")
            await conn.execute(
                "UPDATE auth.portal_config SET config = $1::jsonb WHERE id = 1",
                json.dumps(parsed_config.model_dump()),
            )

    await _ensure_history_seeded(conn, parsed_config, row["updated_by"] or "system")
    _cached_config = parsed_config
    return parsed_config


async def save_config(
    conn: asyncpg.Connection,
    new_config: PortalConfig,
    updated_by: str,
    summary: str = "Publicación desde Modo Supervisor",
) -> PortalConfig:
    """Guarda la configuración usando advisory lock transaccional, versionado optimista e historial."""
    global _cached_config

    async with conn.transaction():
        await conn.execute(f"SELECT pg_advisory_xact_lock({CONFIG_ADVISORY_LOCK_ID});")

        row = await conn.fetchrow("SELECT version, config, updated_by FROM auth.portal_config WHERE id = 1")
        current_version = row["version"] if row else 1

        if new_config.version != current_version:
            raise ConflictError(
                f"Conflicto de concurrencia: la versión enviada ({new_config.version}) "
                f"no coincide con la versión actual en la base de datos ({current_version}). "
                f"Por favor recargue la configuración antes de guardar."
            )

        # Asegurar bbox en capas nuevas antes de persistir
        await spatial_service.ensure_layers_bbox(conn, new_config)

        next_version = current_version + 1
        new_config.version = next_version
        cfg_json = json.dumps(new_config.model_dump())

        await conn.execute(
            """
            INSERT INTO auth.portal_config (id, version, config, updated_at, updated_by)
            VALUES (1, $1, $2::jsonb, NOW(), $3)
            ON CONFLICT (id) DO UPDATE
            SET version = EXCLUDED.version,
                config = EXCLUDED.config,
                updated_at = NOW(),
                updated_by = EXCLUDED.updated_by
            """,
            next_version, cfg_json, updated_by
        )

        await conn.execute(
            """
            INSERT INTO auth.portal_config_history (version, config, summary, created_by, created_at)
            VALUES ($1, $2::jsonb, $3, $4, NOW())
            """,
            next_version, cfg_json, (summary or "Publicación desde Modo Supervisor")[:250], updated_by
        )

    _cached_config = new_config
    logger.info("Configuración guardada exitosamente con versión %d por '%s'", next_version, updated_by)
    return new_config


async def get_config_history(conn: asyncpg.Connection, limit: int = 25) -> List[Dict[str, Any]]:
    """Retorna el historial reciente de versiones publicadas."""
    rows = await conn.fetch(
        """
        SELECT history_id, version, summary, created_by, created_at,
               jsonb_array_length(COALESCE(config->'layers', '[]'::jsonb)) AS layers_count
        FROM auth.portal_config_history
        ORDER BY version DESC, history_id DESC
        LIMIT $1
        """,
        max(1, min(100, int(limit))),
    )
    return [
        {
            "history_id": r["history_id"],
            "version": r["version"],
            "summary": r["summary"] or "",
            "created_by": r["created_by"] or "system",
            "created_at": r["created_at"].isoformat() if r["created_at"] else None,
            "layers_count": r["layers_count"],
        }
        for r in rows
    ]


async def rollback_to_version(
    conn: asyncpg.Connection,
    target_version: int,
    updated_by: str,
) -> PortalConfig:
    """Restaura una versión previa del historial creando una nueva versión incremental."""
    global _cached_config

    async with conn.transaction():
        await conn.execute(f"SELECT pg_advisory_xact_lock({CONFIG_ADVISORY_LOCK_ID});")

        target_row = await conn.fetchrow(
            """
            SELECT version, config
            FROM auth.portal_config_history
            WHERE version = $1
            ORDER BY history_id DESC
            LIMIT 1
            """,
            target_version,
        )
        if not target_row:
            raise ValueError(f"No existe la versión {target_version} en el historial.")

        cur_row = await conn.fetchrow("SELECT version FROM auth.portal_config WHERE id = 1")
        current_version = cur_row["version"] if cur_row else 1
        next_version = current_version + 1

        raw_cfg = target_row["config"]
        if isinstance(raw_cfg, str):
            raw_cfg = json.loads(raw_cfg)
        raw_cfg["version"] = next_version

        restored_cfg = PortalConfig.model_validate(raw_cfg)
        cfg_json = json.dumps(restored_cfg.model_dump())

        await conn.execute(
            """
            INSERT INTO auth.portal_config (id, version, config, updated_at, updated_by)
            VALUES (1, $1, $2::jsonb, NOW(), $3)
            ON CONFLICT (id) DO UPDATE
            SET version = EXCLUDED.version,
                config = EXCLUDED.config,
                updated_at = NOW(),
                updated_by = EXCLUDED.updated_by
            """,
            next_version, cfg_json, updated_by
        )

        await conn.execute(
            """
            INSERT INTO auth.portal_config_history (version, config, summary, created_by, created_at)
            VALUES ($1, $2::jsonb, $3, $4, NOW())
            """,
            next_version, cfg_json, f"Restauración (Rollback) desde v{target_version}", updated_by
        )

    _cached_config = restored_cfg
    logger.info("Rollback ejecutado a v%d -> nueva v%d por '%s'", target_version, next_version, updated_by)
    return restored_cfg


async def list_uploaded_layers(conn: asyncpg.Connection) -> List[str]:
    """Lista los IDs de capas subidas dinámicamente por administradores."""
    try:
        rows = await conn.fetch("SELECT layer_id FROM auth.uploaded_layers ORDER BY created_at DESC;")
        return [r["layer_id"] for r in rows]
    except Exception:
        return []
