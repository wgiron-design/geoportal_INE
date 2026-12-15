"""Esquema Pydantic para la Fuente Única de Verdad (PortalConfig).
Garantiza paridad 100% entre lo configurado por el supervisor y lo desplegado en el visor.
Mantiene retrocompatibilidad completa con configuraciones previas almacenadas en JSONB.
"""

import re
from typing import List, Dict, Optional, Literal, Any
from pydantic import BaseModel, Field, field_validator, model_validator

HEX_COLOR_RE = re.compile(r"^#([0-9A-Fa-f]{3}|[0-9A-Fa-f]{6})$")


class MapConfig(BaseModel):
    center: List[float] = Field(default=[15.8742, -89.9945], description="[lat, lng] inicial")
    zoom: int = Field(default=8, ge=1, le=20, description="Nivel de zoom inicial")
    min_zoom: int = Field(default=5, ge=1, le=20)
    max_zoom: int = Field(default=19, ge=1, le=22)
    default_basemap: str = Field(default="osm", description="osm, esri_sat, carto_light, carto_dark, topo")
    bounds: Optional[List[List[float]]] = Field(default=None, description="[[min_lat, min_lng], [max_lat, max_lng]]")

    @field_validator("center")
    @classmethod
    def validate_center(cls, v):
        if len(v) != 2:
            raise ValueError("center debe contener exactamente [latitud, longitud]")
        lat, lng = float(v[0]), float(v[1])
        if not (-85.0 <= lat <= 85.0) or not (-180.0 <= lng <= 180.0):
            raise ValueError("center fuera de rango geográfico válido (lat [-85,85], lng [-180,180])")
        return [lat, lng]

    @model_validator(mode="after")
    def validate_zoom_order(self):
        if self.min_zoom > self.max_zoom:
            raise ValueError("map.min_zoom no puede ser mayor que map.max_zoom")
        return self


class StyleRule(BaseModel):
    type: Literal["simple", "categorized", "choropleth"] = Field(
        default="simple",
        description="Tipo de simbologia: simple, categorizada o coropletica"
    )
    stroke_color: str = Field(default="#0D47A1", description="Color de linea en formato hex")
    stroke_width: float = Field(default=1.5, ge=0.1, le=20.0, description="Grosor de linea en pixeles")
    stroke_opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    stroke_dash: Optional[str] = Field(default=None, description="Patron de guiones SLD, ej '5 5'")
    fill_color: str = Field(default="#1976D2", description="Color de relleno")
    fill_opacity: float = Field(default=0.4, ge=0.0, le=1.0)
    point_radius: Optional[float] = Field(default=6.0, ge=1.0, le=50.0)
    point_shape: Optional[str] = Field(default="circle", description="circle, square, triangle, star")

    # Parámetros de clasificación
    attribute: Optional[str] = Field(default=None, description="Campo clasificador")
    classification_method: Literal["equal_interval", "quantile"] = Field(
        default="equal_interval",
        description="Método estadístico de corte para coropléticos"
    )
    color_ramp: str = Field(default="blues", description="Identificador de rampa ColorBrewer/INE")
    num_classes: int = Field(default=5, ge=2, le=9)
    invert_ramp: bool = Field(default=False)

    categories: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Lista de categorias: [{'value': 'X', 'fill_color': '#...', 'label': '...'}]"
    )
    ranges: Optional[List[Dict[str, Any]]] = Field(
        default=None,
        description="Rangos coropleticos: [{'min': 0, 'max': 50, 'fill_color': '#...', 'label': '...'}]"
    )

    @field_validator("stroke_color", "fill_color")
    @classmethod
    def validate_hex_color(cls, v: str) -> str:
        if not HEX_COLOR_RE.match((v or "").strip()):
            raise ValueError(f"Color hexadecimal inválido: '{v}'")
        return v.strip()

    @field_validator("categories", "ranges")
    @classmethod
    def validate_rule_items_hex(cls, items):
        if not items:
            return items
        for item in items:
            if isinstance(item, dict) and item.get("fill_color") is not None:
                c = str(item["fill_color"]).strip()
                if not HEX_COLOR_RE.match(c):
                    raise ValueError(f"Color hexadecimal inválido en regla de clasificación: '{c}'")
                item["fill_color"] = c
        return items


class LabelConfig(BaseModel):
    enabled: bool = Field(default=False)
    attribute: str = Field(default="", description="Nombre del atributo en la capa")
    font_size: int = Field(default=11, ge=6, le=36)
    font_color: str = Field(default="#000000")
    halo_color: str = Field(default="#FFFFFF")
    halo_radius: float = Field(default=1.5, ge=0.0, le=10.0)
    min_zoom: Optional[int] = Field(default=None, ge=1, le=22, description="Zoom mínimo cercano para mostrar etiquetas")
    min_scale: Optional[int] = Field(default=None)
    max_scale: Optional[int] = Field(default=None)

    @field_validator("font_color", "halo_color")
    @classmethod
    def validate_label_hex_color(cls, v: str) -> str:
        if not HEX_COLOR_RE.match((v or "").strip()):
            raise ValueError(f"Color hexadecimal inválido en etiqueta: '{v}'")
        return v.strip()


class SmartPointLabelsConfig(BaseModel):
    enabled: bool = Field(
        default=True,
        description="Habilita etiquetas automáticas en capas de puntos al acercar el mapa",
    )
    min_zoom: int = Field(
        default=12,
        ge=10,
        le=20,
        description="Nivel de zoom mínimo cercano para activar etiquetas de puntos",
    )
    font_size: int = Field(default=10, ge=8, le=18)
    font_color: str = Field(default="#1E293B")
    halo_color: str = Field(default="#FFFFFF")
    halo_radius: float = Field(default=1.5, ge=0.0, le=5.0)

    @field_validator("font_color", "halo_color")
    @classmethod
    def validate_smart_hex_color(cls, v: str) -> str:
        if not HEX_COLOR_RE.match((v or "").strip()):
            raise ValueError(f"Color hexadecimal inválido en etiquetado inteligente: '{v}'")
        return v.strip()


class ExternalLayerConfig(BaseModel):
    service_id: Optional[int] = Field(default=None, description="ID en auth.external_services")
    service_type: Literal["wms", "wfs"] = Field(..., description="Protocolo externo: wms o wfs")
    service_url: str = Field(..., description="URL base del servicio OGC externo")
    remote_layer: str = Field(..., description="Nombre técnico de la capa en el servicio remoto")
    version: str = Field(default="", description="Versión negociada del servicio OGC")
    legend_url: Optional[str] = Field(default=None, description="URL GetLegendGraphic si fue provista")
    queryable: bool = Field(default=True, description="Soporta consulta GetFeatureInfo")
    output_format: Optional[str] = Field(default=None, description="Formato preferido para WFS GetFeature")


class LayerItem(BaseModel):
    id: str = Field(..., description="ID unico en minusculas, ej 'departamentos'")
    title: str = Field(..., description="Nombre amigable visible en la UI")
    group: str = Field(default="Capas Base", description="Grupo de agrupacion tematica")
    description: str = Field(default="", description="Descripción amigable para la ciudadanía")
    institution: str = Field(default="Instituto Nacional de Estadística (INE)", description="Institución a la que pertenece la capa")
    source: str = Field(default="Instituto Nacional de Estadística (INE)", description="Fuente oficial de los datos")
    updated_year: str = Field(default="2024", description="Año de actualización o referencia")
    source_type: Literal["geoserver", "external_wms", "external_wfs"] = Field(
        default="geoserver",
        description="Origen de la capa: geoserver (PostGIS/GeoServer local), external_wms o external_wfs"
    )
    external_config: Optional[ExternalLayerConfig] = Field(
        default=None,
        description="Parámetros de conexión cuando source_type es external_wms o external_wfs"
    )
    geoserver_layer: str = Field(..., description="Nombre en GeoServer workspace:layer o identificador remoto")
    geometry_type: Literal["Polygon", "MultiPolygon", "LineString", "MultiLineString", "Point", "MultiPoint"] = Field(
        default="Polygon"
    )
    visible: bool = Field(default=True, description="Estado de visibilidad inicial en el visor")
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    order: int = Field(default=0, description="Posicion en el arbol de capas y z-index")
    min_zoom: Optional[int] = Field(default=None, ge=1, le=22)
    max_zoom: Optional[int] = Field(default=None, ge=1, le=22)
    search_fields: List[str] = Field(default_factory=list, description="Campos habilitados para busqueda")
    search_placeholder: Optional[str] = Field(default=None)
    bbox: Optional[List[float]] = Field(default=None, description="[min_lon, min_lat, max_lon, max_lat]")
    style: StyleRule = Field(default_factory=StyleRule)
    labels: Optional[LabelConfig] = Field(default_factory=LabelConfig)
    popup_fields: Optional[Dict[str, str]] = Field(
        default_factory=dict,
        description="Mapeo de nombres de atributos tecnicos a etiquetas en español"
    )
    hidden_popup_fields: List[str] = Field(
        default_factory=lambda: ["id", "gid"],
        description="Campos técnicos ocultos en la ficha ciudadana"
    )
    popup_field_order: List[str] = Field(
        default_factory=list,
        description="Orden explícito de campos en la ficha ciudadana"
    )
    allow_download: bool = Field(default=True, description="Permite descargar CSV/GeoJSON/Shapefile en visor")

    @field_validator("id")
    @classmethod
    def validate_layer_id(cls, v: str) -> str:
        cleaned = (v or "").strip()
        if not re.match(r"^[a-zA-Z0-9_-]{1,63}$", cleaned):
            raise ValueError(f"ID de capa inválido: '{v}'. Use solo letras, números, '-' o '_' (1-63 caracteres).")
        return cleaned

    @model_validator(mode="after")
    def validate_zoom_bounds(self):
        if self.min_zoom is not None and self.max_zoom is not None and self.min_zoom > self.max_zoom:
            raise ValueError("min_zoom no puede ser mayor que max_zoom.")
        return self


class ToolsConfig(BaseModel):
    search: bool = Field(default=True, description="Buscador ciudadano")
    measure_distance: bool = Field(default=True, description="Herramienta de medicion de distancia")
    measure_area: bool = Field(default=True, description="Herramienta de medicion de area poligonal")
    goto_coordinates: bool = Field(default=True, description="Herramienta de ir a coordenadas UTM 16N / LatLng")
    print_map: bool = Field(default=True, description="Impresion cartografica institucional")
    reset_view: bool = Field(default=True, description="Restablecer centro y zoom predeterminados")
    fullscreen: bool = Field(default=True, description="Pantalla completa")
    geolocation: bool = Field(default=True, description="Geolocalizacion GPS del usuario")
    show_legend: bool = Field(default=True, description="Leyenda cartografica consolidada")


class PortalConfig(BaseModel):
    version: int = Field(default=1, description="Version incremental para control optimista")
    portal_title: str = Field(default="Geoportal INE")
    portal_subtitle: str = Field(default="Sistema Nacional de Información Geográfica para la Ciudadanía")
    group_order: List[str] = Field(default_factory=list)
    map: MapConfig = Field(default_factory=MapConfig)
    tools: ToolsConfig = Field(default_factory=ToolsConfig)
    smart_point_labels: SmartPointLabelsConfig = Field(default_factory=SmartPointLabelsConfig)
    layers: List[LayerItem] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_unique_layer_ids(self):
        seen = set()
        for lyr in self.layers:
            key = lyr.id.lower()
            if key in seen:
                raise ValueError(f"ID de capa duplicado en PortalConfig: '{lyr.id}'")
            seen.add(key)
        return self
