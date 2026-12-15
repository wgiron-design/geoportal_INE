"""Generador de la Presentación Institucional del Geoportal INE (IDE).

Extrae activos visuales oficiales de los manuales técnicos (.docx), genera
infografías/diagramas institucionales de alta resolución (300 DPI) y ensambla
la presentación ejecutable en PowerPoint (.pptx) en formato 16:9.
"""

from __future__ import annotations

import argparse
import shutil
import zipfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, FancyBboxPatch, Circle, Wedge, Rectangle
from PIL import Image

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml import parse_xml
from pptx.oxml.ns import nsdecls
from pptx.util import Inches, Pt


# ------------------------------------------------------------------------------
# Rutas del Proyecto
# ------------------------------------------------------------------------------
BASE_DIR = Path(__file__).resolve().parent.parent
DOCS_DIR = BASE_DIR / "docs"
ASSETS_DIR = DOCS_DIR / "ppt_assets"
LOGO_PATH = BASE_DIR / "logo" / "logo_ine.png"
OUTPUT_MAIN = BASE_DIR / "Presentacion_Geoportal_Institucional_INE.pptx"
OUTPUT_DOCS = DOCS_DIR / "Presentacion_Geoportal_Institucional_INE.pptx"

# ------------------------------------------------------------------------------
# Paleta Institucional INE
# ------------------------------------------------------------------------------
HEX_NAVY = "#0A192F"
HEX_PRIMARY = "#0D47A1"
HEX_BLUE = "#1976D2"
HEX_BLUE_LIGHT = "#E3F2FD"
HEX_ORANGE = "#F57C00"
HEX_ORANGE_LIGHT = "#FFF3E0"
HEX_GREEN = "#2E7D32"
HEX_GREEN_LIGHT = "#E8F5E9"
HEX_BG = "#F4F7FB"
HEX_WHITE = "#FFFFFF"
HEX_BORDER = "#CBD5E1"
HEX_BORDER_BLUE = "#90CAF9"
HEX_TEXT = "#0F172A"
HEX_MUTED = "#334155"
HEX_SOFT_MUTED = "#64748B"

C_NAVY = RGBColor(10, 25, 47)
C_PRIMARY = RGBColor(13, 71, 161)
C_BLUE = RGBColor(25, 118, 210)
C_BLUE_LIGHT = RGBColor(227, 242, 253)
C_BLUE_PALE = RGBColor(239, 246, 255)
C_ORANGE = RGBColor(245, 124, 0)
C_ORANGE_LIGHT = RGBColor(255, 243, 224)
C_GREEN = RGBColor(46, 125, 50)
C_GREEN_LIGHT = RGBColor(232, 245, 233)
C_BG = RGBColor(244, 247, 251)
C_WHITE = RGBColor(255, 255, 255)
C_BORDER = RGBColor(203, 213, 225)
C_BORDER_BLUE = RGBColor(144, 202, 249)
C_TEXT = RGBColor(15, 23, 42)
C_MUTED = RGBColor(51, 65, 85)
C_SOFT = RGBColor(100, 116, 139)
C_ROW_ALT = RGBColor(248, 250, 252)

FONT_FAMILY = "Calibri"
SLIDE_W_IN = 13.333
SLIDE_H_IN = 7.5
TOTAL_SLIDES = 14


# ==============================================================================
# 1. EXTRACCIÓN DE IMÁGENES REALES DESDE LOS MANUALES .DOCX
# ==============================================================================
def extract_docx_images() -> None:
    """Extrae las capturas y diagramas oficiales desde los manuales .docx."""
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    mapping: List[Tuple[Path, Dict[str, str]]] = [
        (
            DOCS_DIR / "01_Manual_Usuario_Final_Geoportal_INE.docx",
            {
                "word/media/image2.png": "visor_principal.png",
                "word/media/image3.png": "buscador_wfs.png",
                "word/media/image4.png": "modal_coordenadas.png",
                "word/media/image5.png": "mapa_coordenadas_popup.png",
                "word/media/image6.png": "leyenda_consolidada.png",
                "word/media/image7.png": "compartir_vista.png",
                "word/media/image8.png": "login_supervisor.png",
            },
        ),
        (
            DOCS_DIR / "02_Arquitectura_Tecnica_Plataforma_Geoportal_INE.docx",
            {
                "word/media/image2.png": "arq_4_capas.png",
                "word/media/image3.png": "seq_auth_draft_save.png",
                "word/media/image4.png": "pipeline_shapefile_sld.png",
                "word/media/image5.png": "erd_postgis_auth.png",
            },
        ),
        (
            DOCS_DIR / "03_Manual_Instalacion_Puesta_en_Produccion_Geoportal_INE.docx",
            {
                "word/media/image2.png": "topologia_servidor_web.png",
            },
        ),
    ]

    for doc_path, files in mapping:
        if not doc_path.exists():
            raise FileNotFoundError(f"Manual no encontrado: {doc_path}")
        with zipfile.ZipFile(doc_path, "r") as zf:
            for src, dst in files.items():
                target = ASSETS_DIR / dst
                target.write_bytes(zf.read(src))


# ==============================================================================
# 2. GENERACIÓN DE DIAGRAMAS E INFOGRAFÍAS EN ALTA RESOLUCIÓN (300 DPI)
# ==============================================================================
def _new_diagram_canvas(width_in: float = 10.0, height_in: float = 6.2):
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = ["Calibri", "DejaVu Sans", "Arial"]
    fig, ax = plt.subplots(figsize=(width_in, height_in), dpi=300)
    fig.patch.set_facecolor(HEX_WHITE)
    ax.set_facecolor(HEX_WHITE)
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")
    return fig, ax


def _draw_card(
    ax,
    x: float,
    y: float,
    w: float,
    h: float,
    header_color: str,
    title: str,
    lines: Sequence[str],
    fill_color: str = HEX_WHITE,
    border_color: Optional[str] = None,
    header_h: float = 7.2,
    title_size: float = 10.5,
    body_size: float = 8.6,
    align: str = "left",
):
    bcol = border_color or header_color
    box = FancyBboxPatch(
        (x, y),
        w,
        h,
        boxstyle="round,pad=0.3,rounding_size=1.8",
        facecolor=fill_color,
        edgecolor=bcol,
        linewidth=1.8,
        zorder=2,
    )
    ax.add_patch(box)

    # Header bar
    hdr_y = y + h - header_h
    hdr = FancyBboxPatch(
        (x, hdr_y),
        w,
        header_h,
        boxstyle="round,pad=0.3,rounding_size=1.4",
        facecolor=header_color,
        edgecolor=header_color,
        linewidth=1.0,
        zorder=3,
    )
    ax.add_patch(hdr)

    ax.text(
        x + w / 2.0,
        hdr_y + header_h / 2.0,
        title,
        color=HEX_WHITE,
        fontsize=title_size,
        fontweight="bold",
        ha="center",
        va="center",
        zorder=4,
    )

    body_top = hdr_y - 2.2
    body_bot = y + 1.4
    n = max(len(lines), 1)
    step = (body_top - body_bot) / max(n, 1)
    for idx, line in enumerate(lines):
        ty = body_top - idx * step - step * 0.25
        tx = x + 2.2 if align == "left" else x + w / 2.0
        ax.text(
            tx,
            ty,
            line,
            color=HEX_TEXT,
            fontsize=body_size,
            ha=align,
            va="center",
            zorder=4,
        )


def _draw_arrow(ax, start: Tuple[float, float], end: Tuple[float, float], color: str = HEX_PRIMARY, label: str = "", label_offset: Tuple[float, float] = (0, 2.2), bidirectional: bool = False):
    style = "<|-|>" if bidirectional else "-|>"
    arr = FancyArrowPatch(
        start,
        end,
        arrowstyle=style,
        mutation_scale=15,
        linewidth=2.2,
        color=color,
        zorder=5,
    )
    ax.add_patch(arr)
    if label:
        mx = (start[0] + end[0]) / 2.0 + label_offset[0]
        my = (start[1] + end[1]) / 2.0 + label_offset[1]
        ax.text(
            mx,
            my,
            label,
            color=color,
            fontsize=8.2,
            fontweight="bold",
            ha="center",
            va="center",
            bbox=dict(boxstyle="round,pad=0.25", facecolor=HEX_WHITE, edgecolor=color, linewidth=0.8),
            zorder=6,
        )


def generate_objetivos_diagram() -> None:
    """Infografía de los 5 pilares estratégicos de la IDE del INE."""
    fig, ax = _new_diagram_canvas(8.8, 6.2)

    ax.text(50, 95.5, "Pilares Estratégicos — Geoportal IDE INE", color=HEX_PRIMARY, fontsize=14, fontweight="bold", ha="center", va="center")
    ax.text(50, 90.8, "Ecosistema interoperable centrado en el ciudadano y la gobernanza técnica", color=HEX_MUTED, fontsize=9.5, ha="center", va="center")

    # Centro
    hub = Circle((50, 48), radius=14.5, facecolor=HEX_NAVY, edgecolor=HEX_ORANGE, linewidth=3.2, zorder=4)
    ax.add_patch(hub)
    ax.text(50, 52.5, "GEOPORTAL", color=HEX_WHITE, fontsize=11.5, fontweight="bold", ha="center", va="center", zorder=5)
    ax.text(50, 47.0, "IDE · INE", color="#90CAF9", fontsize=11, fontweight="bold", ha="center", va="center", zorder=5)
    ax.text(50, 41.2, "SSoT · OGC", color=HEX_ORANGE, fontsize=9, fontweight="bold", ha="center", va="center", zorder=5)

    nodes = [
        (4, 65, 31, 19, HEX_PRIMARY, "1. Acceso Ciudadano", ["• Visor público abierto (/)", "• Consulta rápida WFS/WMS", "• Descarga GeoJSON / SHP"], (35.5, 72), (39, 58)),
        (65, 65, 31, 19, HEX_GREEN, "2. 100% Código Abierto", ["• Cero licencias privativas", "• PostGIS + GeoServer + FastAPI", "• Código auditable y escalable"], (64.5, 72), (61, 58)),
        (4, 15, 31, 19, HEX_BLUE, "3. Tiempo Real OGC", ["• Conexión directa PostGIS", "• Sin archivos estáticos previos", "• WMS 1.3.0 y WFS 2.0.0 en vivo"], (35.5, 25), (39, 38)),
        (65, 15, 31, 19, HEX_ORANGE, "4. Autogestión SLD", ["• Editor visual de simbología", "• Ingesta segura de Shapefiles", "• Previsualización __draft_*"], (64.5, 25), (61, 38)),
    ]

    for x, y, w, h, col, title, lines, p1, p2 in nodes:
        _draw_card(ax, x, y, w, h, col, title, lines, fill_color="#F8FAFC", header_h=5.8, title_size=9.8, body_size=8.3)
        _draw_arrow(ax, p1, p2, color=col, bidirectional=True)

    # Pilar 5 inferior centrado
    _draw_card(
        ax,
        24,
        1.5,
        52,
        11.2,
        HEX_NAVY,
        "5. Seguridad, Gobernanza y Auditoría Forense",
        ["Argon2id + SHA-256 + Anti-CSRF + Versionado Optimista + Bitácora JSONB"],
        fill_color=HEX_BLUE_LIGHT,
        header_h=4.8,
        title_size=9.5,
        body_size=8.2,
        align="center",
    )
    _draw_arrow(ax, (50, 13.5), (50, 33.2), color=HEX_NAVY, bidirectional=True)

    fig.savefig(ASSETS_DIR / "objetivos_ide_diagram.png", dpi=300, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)


def generate_opensource_stack_diagram() -> None:
    """Diagrama visual del stack 100% código abierto por capas."""
    fig, ax = _new_diagram_canvas(8.6, 6.4)

    ax.text(50, 96.2, "Ecosistema Tecnológico 100% Código Abierto", color=HEX_PRIMARY, fontsize=13.8, fontweight="bold", ha="center", va="center")
    ax.text(50, 91.6, "Estándares abiertos OGC · W3C · IETF sin dependencias privativas", color=HEX_GREEN, fontsize=9.6, fontweight="bold", ha="center", va="center")

    layers = [
        (74.5, 13.0, HEX_BLUE, "#EFF6FF", "NIVEL 1 · CLIENTE WEB & VISOR CARTOGRÁFICO",
         "HTML5 + CSS3 + JS ES6+   |   Leaflet 1.9.4   |   Leaflet.draw 1.0.4   |   Proj4js 2.9.0",
         "Renderizado de mapas, dibujo vectorial, medición y transformación WGS84 ↔ UTM 16N"),
        (56.5, 13.0, HEX_NAVY, "#F1F5F9", "NIVEL 2 · SERVIDOR WEB & PROXY INVERSO",
         "Nginx 1.24+ (HTTPS / TLS 1.3)   |   Uvicorn 0.51.0 (ASGI)",
         "Terminación TLS, redirección 80→443, carga hasta 110 MB y aislamiento de puertos internos"),
        (38.5, 13.0, HEX_PRIMARY, "#E3F2FD", "NIVEL 3 · BACKEND DE APLICACIÓN & SEGURIDAD",
         "Python 3.14 + FastAPI 0.140.7   |   Pydantic v2   |   Argon2id   |   PyShp + Shapely + lxml",
         "APIs REST, autenticación, compilación XML SLD 1.0.0, validación ZIP y Proxies WMS/WFS"),
        (20.5, 13.0, HEX_GREEN, "#E8F5E9", "NIVEL 4 · MOTOR GEOESPACIAL OGC",
         "GeoServer 2.24+ (Java JDK / Jetty)   |   Workspace INE   |   REST API",
         "Servicios WMS 1.3.0, WFS 2.0.0, DescribeFeatureType, GetLegendGraphic y SLD 1.0.0"),
        (2.5, 13.0, HEX_ORANGE, "#FFF3E0", "NIVEL 5 · BASE DE DATOS RELACIONAL Y ESPACIAL",
         "PostgreSQL 16+ (Puerto 5433)   +   PostGIS 3.4+ (EPSG:32616)   +   asyncpg / psycopg3",
         "Esquema auth (sesiones, auditoría, PortalConfig JSONB) + esquema public (tablas GiST)"),
    ]

    for y, h, col, bg, header, tech, desc in layers:
        box = FancyBboxPatch((4, y), 92, h, boxstyle="round,pad=0.2,rounding_size=1.5", facecolor=bg, edgecolor=col, linewidth=1.8, zorder=2)
        ax.add_patch(box)
        hdr = FancyBboxPatch((4, y + h - 4.4), 92, 4.4, boxstyle="round,pad=0.2,rounding_size=1.2", facecolor=col, edgecolor=col, linewidth=1.0, zorder=3)
        ax.add_patch(hdr)
        ax.text(6.5, y + h - 2.2, header, color=HEX_WHITE, fontsize=9.1, fontweight="bold", ha="left", va="center", zorder=4)
        ax.text(94.0, y + h - 2.2, "OPEN SOURCE", color="#E2E8F0", fontsize=7.6, fontweight="bold", ha="right", va="center", zorder=4)
        ax.text(50, y + 6.0, tech, color=HEX_TEXT, fontsize=9.3, fontweight="bold", ha="center", va="center", zorder=4)
        ax.text(50, y + 2.2, desc, color=HEX_MUTED, fontsize=8.0, ha="center", va="center", zorder=4)

    for y_top in [74.2, 56.2, 38.2, 20.2]:
        arr = FancyArrowPatch((50, y_top), (50, y_top - 4.4), arrowstyle="<|-|>", mutation_scale=11, linewidth=1.8, color=HEX_NAVY, zorder=5)
        ax.add_patch(arr)

    fig.savefig(ASSETS_DIR / "opensource_stack_diagram.png", dpi=300, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)


def generate_realtime_cartography_diagram() -> None:
    """Diagrama de conexión en tiempo real a la cartografía oficial del INE."""
    fig, ax = _new_diagram_canvas(9.4, 5.8)

    ax.text(50, 95.5, "Flujo en Tiempo Real: Del Dato Oficial PostGIS al Mapa en Pantalla", color=HEX_PRIMARY, fontsize=13.5, fontweight="bold", ha="center", va="center")
    ax.text(50, 90.6, "Sin generación de archivos estáticos intermedios · Cada consulta refleja el estado vivo de la BD", color=HEX_GREEN, fontsize=9.2, fontweight="bold", ha="center", va="center")

    # 4 nodos horizontales principales con espacios amplios para flechas claras
    _draw_card(
        ax, 2.0, 45, 19.5, 36, HEX_ORANGE, "1. PostGIS (BD Viva)",
        [
            "• Esquema public",
            "• Geometrías 32616",
            "• Índices R-Tree GiST",
            "• Datos oficiales vivos",
            "• Stats MIN/MAX",
        ],
        fill_color=HEX_ORANGE_LIGHT, header_h=7.2, title_size=9.3, body_size=8.0
    )

    _draw_card(
        ax, 27.5, 45, 19.5, 36, HEX_GREEN, "2. GeoServer OGC",
        [
            "• Pool JDBC geoportal",
            "• Render WMS 1.3.0",
            "• Consultas WFS 2.0.0",
            "• Estilos SLD 1.0.0",
            "• Exporta SHP/GeoJSON",
        ],
        fill_color=HEX_GREEN_LIGHT, header_h=7.2, title_size=9.3, body_size=8.0
    )

    _draw_card(
        ax, 53.0, 45, 19.5, 36, HEX_PRIMARY, "3. Proxy FastAPI",
        [
            "• /proxy/wms y /wfs",
            "• Cliente httpx async",
            "• Valida __draft_*",
            "• Control allow_download",
            "• Puerto :8080 oculto",
        ],
        fill_color=HEX_BLUE_LIGHT, header_h=7.2, title_size=9.3, body_size=8.0
    )

    _draw_card(
        ax, 78.5, 45, 19.5, 36, HEX_NAVY, "4. Visor / Admin",
        [
            "• Mapa Leaflet en vivo",
            "• Buscador CQL_FILTER",
            "• Ficha GetFeatureInfo",
            "• Leyenda dinámica",
            "• Preview instantáneo",
        ],
        fill_color="#F1F5F9", header_h=7.2, title_size=9.3, body_size=8.0
    )

    _draw_arrow(ax, (22.0, 61), (27.0, 61), color=HEX_ORANGE, label="JDBC", label_offset=(0, 5.5), bidirectional=True)
    _draw_arrow(ax, (47.5, 61), (52.5, 61), color=HEX_GREEN, label="OGC", label_offset=(0, 5.5), bidirectional=True)
    _draw_arrow(ax, (73.0, 61), (78.0, 61), color=HEX_PRIMARY, label="HTTPS", label_offset=(0, 5.5), bidirectional=True)

    # Carril inferior de actualización instantánea (Zero Downtime)
    sync_box = FancyBboxPatch((2.0, 4), 96, 31, boxstyle="round,pad=0.3,rounding_size=1.8", facecolor="#F8FAFC", edgecolor=HEX_BLUE, linewidth=1.8, zorder=2)
    ax.add_patch(sync_box)
    sync_hdr = FancyBboxPatch((2.0, 28.5), 96, 6.5, boxstyle="round,pad=0.3,rounding_size=1.4", facecolor=HEX_BLUE, edgecolor=HEX_BLUE, linewidth=1.0, zorder=3)
    ax.add_patch(sync_hdr)
    ax.text(50, 31.75, "Ciclo de Actualización Cartográfica en Caliente (Zero Downtime)", color=HEX_WHITE, fontsize=10.0, fontweight="bold", ha="center", va="center", zorder=4)

    steps = [
        (4.0, "A. Carga / Edición", "Supervisor sube .zip o\nedita estilo en /admin/"),
        (28.0, "B. PostGIS + REST", "Crea tabla GiST y registra\nFeatureType en GeoServer"),
        (52.0, "C. Compilación SLD", "sld_builder genera XML y\nlo asigna como defaultStyle"),
        (76.0, "D. Visor en Vivo", "Los usuarios ven la capa\ny datos al instante"),
    ]
    for sx, stitle, sdesc in steps:
        b = FancyBboxPatch((sx, 7.0), 20.0, 18.0, boxstyle="round,pad=0.2,rounding_size=1.2", facecolor=HEX_WHITE, edgecolor=HEX_BORDER, linewidth=1.2, zorder=3)
        ax.add_patch(b)
        ax.text(sx + 10.0, 21.6, stitle, color=HEX_PRIMARY, fontsize=8.6, fontweight="bold", ha="center", va="center", zorder=4)
        ax.text(sx + 10.0, 13.0, sdesc, color=HEX_MUTED, fontsize=7.9, ha="center", va="center", zorder=4)

    _draw_arrow(ax, (24.4, 16), (27.6, 16), color=HEX_BLUE)
    _draw_arrow(ax, (48.4, 16), (51.6, 16), color=HEX_BLUE)
    _draw_arrow(ax, (72.4, 16), (75.6, 16), color=HEX_GREEN)

    fig.savefig(ASSETS_DIR / "realtime_cartography_diagram.png", dpi=300, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)


def generate_admin_bar_editor_mockup() -> None:
    """Mockup fiel de la barra #supervisor-bar y el Editor Visual de 3 pestañas."""
    fig, ax = _new_diagram_canvas(9.4, 5.8)

    # 1. Barra superior #supervisor-bar (#0A192F + borde #F57C00)
    bar = FancyBboxPatch((1.5, 84), 97, 13, boxstyle="round,pad=0.2,rounding_size=1.0", facecolor=HEX_NAVY, edgecolor=HEX_ORANGE, linewidth=2.5, zorder=2)
    ax.add_patch(bar)
    # Badge MODO SUPERVISOR
    badge = FancyBboxPatch((3.2, 87.2), 16.5, 6.5, boxstyle="round,pad=0.1,rounding_size=0.8", facecolor=HEX_ORANGE, edgecolor=HEX_ORANGE, zorder=3)
    ax.add_patch(badge)
    ax.text(11.45, 90.45, "MODO SUPERVISOR", color=HEX_WHITE, fontsize=7.8, fontweight="bold", ha="center", va="center", zorder=4)
    # Status dot
    dot = Circle((22.5, 90.45), radius=1.1, facecolor="#2E7D32", edgecolor=HEX_WHITE, linewidth=0.7, zorder=3)
    ax.add_patch(dot)
    ax.text(24.3, 90.45, "Sincronizado", color="#90CAF9", fontsize=8.0, fontweight="bold", ha="left", va="center", zorder=4)

    btns = [
        (36.0, 14.5, HEX_GREEN, "Guardar Cambios"),
        (51.5, 13.5, "#1E3A5F", "+ Capa WMS"),
        (66.0, 14.0, "#1E3A5F", "Subir Shapefile"),
        (81.0, 11.0, "#1E3A5F", "Ajustes"),
        (92.8, 4.6, "#7F1D1D", "Salir"),
    ]
    for bx, bw, bcol, blbl in btns:
        b = FancyBboxPatch((bx, 87.2), bw, 6.5, boxstyle="round,pad=0.1,rounding_size=0.8", facecolor=bcol, edgecolor="#64748B", linewidth=0.9, zorder=3)
        ax.add_patch(b)
        ax.text(bx + bw / 2.0, 90.45, blbl, color=HEX_WHITE, fontsize=7.4, fontweight="bold", ha="center", va="center", zorder=4)

    # 2. Panel izquierdo: Árbol administrativo con drag & drop
    tree_box = FancyBboxPatch((1.5, 3.5), 32.0, 76, boxstyle="round,pad=0.3,rounding_size=1.4", facecolor="#F8FAFC", edgecolor=HEX_BORDER_BLUE, linewidth=1.6, zorder=2)
    ax.add_patch(tree_box)
    tree_hdr = FancyBboxPatch((1.5, 72.5), 32.0, 7.0, boxstyle="round,pad=0.3,rounding_size=1.2", facecolor=HEX_PRIMARY, edgecolor=HEX_PRIMARY, zorder=3)
    ax.add_patch(tree_hdr)
    ax.text(17.5, 76.0, "Árbol de Capas (Admin)", color=HEX_WHITE, fontsize=9.2, fontweight="bold", ha="center", va="center", zorder=4)

    layer_cards = [
        (57, "Departamentos", "Límites Admin · Simple", True),
        (41, "Municipios", "Límites Admin · Etiquetas", False),
        (25, "Servicios de Salud", "Equipamiento · Puntos", True),
        (9, "Escuelas (SHP)", "Capas Cargadas · Coroplético", True),
    ]
    for ly, ltitle, lsub, vis in layer_cards:
        lc = FancyBboxPatch((3.0, ly), 29.0, 13.0, boxstyle="round,pad=0.2,rounding_size=1.0", facecolor=HEX_WHITE, edgecolor=HEX_BORDER, linewidth=1.2, zorder=3)
        ax.add_patch(lc)
        # Checkbox visual dibujado en matplotlib (evita glifos faltantes)
        chk_col = HEX_PRIMARY if vis else HEX_WHITE
        chk = Rectangle((4.2, ly + 7.5), 1.8, 2.7, facecolor=chk_col, edgecolor=HEX_PRIMARY, linewidth=1.1, zorder=4)
        ax.add_patch(chk)
        if vis:
            ax.text(5.1, ly + 8.85, "v", color=HEX_WHITE, fontsize=6.5, fontweight="bold", ha="center", va="center", zorder=5)
        ax.text(6.8, ly + 8.8, ltitle, color=HEX_TEXT, fontsize=8.0, fontweight="bold", ha="left", va="center", zorder=4)
        ax.text(4.2, ly + 3.4, lsub, color=HEX_SOFT_MUTED, fontsize=7.0, ha="left", va="center", zorder=4)
        # Botones [Ord] [Ed] [X]
        for bx, bw, txt, col, tcol in [
            (21.2, 3.6, "Ord", "#E2E8F0", HEX_TEXT),
            (25.3, 3.1, "Ed", HEX_BLUE_LIGHT, HEX_PRIMARY),
            (28.9, 2.3, "X", "#FEE2E2", "#B91C1C"),
        ]:
            bb = FancyBboxPatch((bx, ly + 6.8), bw, 4.2, boxstyle="round,pad=0.05,rounding_size=0.5", facecolor=col, edgecolor=HEX_BORDER, linewidth=0.7, zorder=4)
            ax.add_patch(bb)
            ax.text(bx + bw / 2.0, ly + 8.9, txt, color=tcol, fontsize=6.6, fontweight="bold", ha="center", va="center", zorder=5)

    # 3. Panel derecho: Modal Editor Visual (3 pestañas reales de admin.js)
    mod = FancyBboxPatch((36.0, 3.5), 62.5, 76, boxstyle="round,pad=0.3,rounding_size=1.6", facecolor=HEX_WHITE, edgecolor=HEX_PRIMARY, linewidth=2.0, zorder=2)
    ax.add_patch(mod)
    mod_hdr = FancyBboxPatch((36.0, 72.0), 62.5, 7.5, boxstyle="round,pad=0.3,rounding_size=1.2", facecolor="#EFF6FF", edgecolor=HEX_BORDER_BLUE, linewidth=1.2, zorder=3)
    ax.add_patch(mod_hdr)
    ax.text(38.2, 75.75, "Estilos y Configuración: Departamentos (SLD 1.0.0)", color=HEX_PRIMARY, fontsize=9.8, fontweight="bold", ha="left", va="center", zorder=4)

    # 3 Pestañas
    tabs = [
        (38.2, 17.0, True, "1. Simbología"),
        (56.7, 17.0, False, "2. Etiquetas"),
        (75.2, 21.0, False, "3. Búsqueda y Alias"),
    ]
    for tx, tw, active, tlbl in tabs:
        tc = HEX_PRIMARY if active else "#F1F5F9"
        tcol = HEX_WHITE if active else HEX_MUTED
        tb = FancyBboxPatch((tx, 64.5), tw, 5.5, boxstyle="round,pad=0.1,rounding_size=0.8", facecolor=tc, edgecolor=HEX_BORDER_BLUE, linewidth=1.0, zorder=3)
        ax.add_patch(tb)
        ax.text(tx + tw / 2.0, 67.25, tlbl, color=tcol, fontsize=8.3, fontweight="bold", ha="center", va="center", zorder=4)

    # Contenido Simbología + Resumen de las otras dos pestañas
    sec1 = FancyBboxPatch((38.2, 40.5), 58, 21.5, boxstyle="round,pad=0.2,rounding_size=1.0", facecolor="#F8FAFC", edgecolor=HEX_BORDER, linewidth=1.1, zorder=3)
    ax.add_patch(sec1)
    ax.text(40.0, 58.8, "Modo: Símbolo Único | Categorizada | Coroplética / Graduada", color=HEX_PRIMARY, fontsize=8.5, fontweight="bold", ha="left", va="center", zorder=4)
    ax.text(40.0, 53.5, "• Relleno: #3B82F6 (Opacidad 25%)   • Borde: #1E3A8A (2.0 px, Trazo Sólido)", color=HEX_TEXT, fontsize=8.0, ha="left", va="center", zorder=4)
    ax.text(40.0, 48.5, "• Puntos: radio y forma (circle, square, triangle, star)", color=HEX_TEXT, fontsize=8.0, ha="left", va="center", zorder=4)
    ax.text(40.0, 43.5, "• Clasificación automática desde PostGIS (field-stats: categorías / rangos)", color=HEX_GREEN, fontsize=8.0, fontweight="bold", ha="left", va="center", zorder=4)

    # Bloques resumen Pestañas 2 y 3
    sec2 = FancyBboxPatch((38.2, 17.0), 28, 21.0, boxstyle="round,pad=0.2,rounding_size=1.0", facecolor=HEX_BLUE_LIGHT, edgecolor=HEX_BLUE, linewidth=1.1, zorder=3)
    ax.add_patch(sec2)
    ax.text(52.2, 34.5, "Pestaña: Etiquetas", color=HEX_PRIMARY, fontsize=8.6, fontweight="bold", ha="center", va="center", zorder=4)
    ax.text(40.2, 29.0, "• Activar TextSymbolizer", color=HEX_TEXT, fontsize=7.9, ha="left", va="center", zorder=4)
    ax.text(40.2, 24.5, "• Atributo y tamaño (8–24 px)", color=HEX_TEXT, fontsize=7.9, ha="left", va="center", zorder=4)
    ax.text(40.2, 20.0, "• Color de texto y Halo", color=HEX_TEXT, fontsize=7.9, ha="left", va="center", zorder=4)

    sec3 = FancyBboxPatch((68.2, 17.0), 28, 21.0, boxstyle="round,pad=0.2,rounding_size=1.0", facecolor=HEX_ORANGE_LIGHT, edgecolor=HEX_ORANGE, linewidth=1.1, zorder=3)
    ax.add_patch(sec3)
    ax.text(82.2, 34.5, "Pestaña: Búsqueda y Alias", color=HEX_ORANGE, fontsize=8.6, fontweight="bold", ha="center", va="center", zorder=4)
    ax.text(70.2, 29.0, "• Campos buscables WFS", color=HEX_TEXT, fontsize=7.9, ha="left", va="center", zorder=4)
    ax.text(70.2, 24.5, "• Permitir descarga SHP/GJ", color=HEX_TEXT, fontsize=7.9, ha="left", va="center", zorder=4)
    ax.text(70.2, 20.0, "• Alias en español (Popup)", color=HEX_TEXT, fontsize=7.9, ha="left", va="center", zorder=4)

    # Footer modal con Previsualizar y Aplicar
    fbtns = [
        (38.2, 25.5, HEX_BLUE, "Previsualizar en Mapa (__draft_*)"),
        (65.7, 12.2, "#E2E8F0", "Cancelar"),
        (79.4, 16.8, HEX_GREEN, "Aplicar a la Capa"),
    ]
    for bx, bw, bcol, blbl in fbtns:
        b = FancyBboxPatch((bx, 6.5), bw, 7.2, boxstyle="round,pad=0.1,rounding_size=0.9", facecolor=bcol, edgecolor=HEX_BORDER, linewidth=0.9, zorder=3)
        ax.add_patch(b)
        tcol = HEX_TEXT if bcol == "#E2E8F0" else HEX_WHITE
        ax.text(bx + bw / 2.0, 10.1, blbl, color=tcol, fontsize=8.0, fontweight="bold", ha="center", va="center", zorder=4)

    fig.savefig(ASSETS_DIR / "admin_bar_editor_mockup.png", dpi=300, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)


def generate_security_defense_diagram() -> None:
    """Diagrama de Defensa en Profundidad (7 capas de seguridad)."""
    fig, ax = _new_diagram_canvas(8.2, 6.4)

    ax.text(50, 96.0, "Arquitectura de Seguridad: Defensa en Profundidad", color=HEX_PRIMARY, fontsize=13.5, fontweight="bold", ha="center", va="center")
    ax.text(50, 91.4, "Controles criptográficos, aislamiento de red, validación de archivos y auditoría", color=HEX_MUTED, fontsize=9.1, ha="center", va="center")

    rings = [
        (3.0, 81.0, 94.0, 8.0, HEX_NAVY, "CAPA 1 · FRONTERA WEB (Nginx TLS 1.3)", "HTTPS obligatorio · Proxy inverso · Puertos 3000/5433/8080 ocultos", HEX_WHITE),
        (5.5, 69.0, 89.0, 8.5, HEX_PRIMARY, "CAPA 2 · SESIONES & ANTI-CSRF", "Cookie HttpOnly + SameSite=Lax · Token opaco SHA-256 · Header X-CSRF-Token", HEX_WHITE),
        (8.0, 57.0, 84.0, 8.5, HEX_BLUE, "CAPA 3 · CRIPTOGRAFÍA & FUERZA BRUTA", "Argon2id (64 MB, threadpool) · DUMMY_HASH anti-timing · Lockout 5 fallos / 15 min", HEX_WHITE),
        (10.5, 45.0, 79.0, 8.5, HEX_ORANGE, "CAPA 4 · PROXIES OGC GOBERNADOS", "/proxy/wms bloquea __draft_* sin sesión (403) · /proxy/wfs valida allow_download (403)", HEX_WHITE),
        (13.0, 33.0, 74.0, 8.5, "#B71C1C", "CAPA 5 · INGESTA SEGURA DE SHAPEFILES", "Defensa Zip Slip (path resolve) · Límite Zip Bomb 100 MB · sanitize_identifier()", HEX_WHITE),
        (15.5, 21.0, 69.0, 8.5, HEX_GREEN, "CAPA 6 · INTEGRIDAD TRANSACCIONAL", "Pydantic v2 + pg_advisory_xact_lock + Versionado Optimista (HTTP 409)", HEX_WHITE),
        (18.0, 7.0, 64.0, 10.5, "#0F172A", "CAPA 7 · NÚCLEO POSTGRESQL / POSTGIS", "Rol mínimo privilegio geoportal_app (solo SELECT en public) + portal_audit_log JSONB", "#90CAF9"),
    ]

    for x, y, w, h, col, title, desc, subcol in rings:
        box = FancyBboxPatch((x, y), w, h, boxstyle="round,pad=0.25,rounding_size=1.4", facecolor=col, edgecolor=HEX_WHITE, linewidth=1.5, zorder=2)
        ax.add_patch(box)
        ax.text(50, y + h * 0.65, title, color=HEX_WHITE, fontsize=9.1, fontweight="bold", ha="center", va="center", zorder=3)
        ax.text(50, y + h * 0.28, desc, color=subcol, fontsize=7.9, ha="center", va="center", zorder=3)

    for y_arr in [80.8, 68.8, 56.8, 44.8, 32.8, 20.8]:
        _draw_arrow(ax, (50, y_arr), (50, y_arr - 3.0), color=HEX_ORANGE)

    fig.savefig(ASSETS_DIR / "security_defense_diagram.png", dpi=300, bbox_inches="tight", pad_inches=0.12)
    plt.close(fig)


def generate_all_assets() -> None:
    extract_docx_images()
    generate_objetivos_diagram()
    generate_opensource_stack_diagram()
    generate_realtime_cartography_diagram()
    generate_admin_bar_editor_mockup()
    generate_security_defense_diagram()
    print(f"Activos generados en: {ASSETS_DIR}")


# ==============================================================================
# 3. UTILIDADES DE ENSAMBLAJE POWERPOINT (16:9 · SIN DEFORMACIONES)
# ==============================================================================
def set_slide_bg(slide, color: RGBColor) -> None:
    bg = slide.background
    fill = bg.fill
    fill.solid()
    fill.fore_color.rgb = color


def add_rect(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    fill_color: Optional[RGBColor] = None,
    line_color: Optional[RGBColor] = None,
    line_pt: float = 1.0,
    rounded: bool = False,
):
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    shp = slide.shapes.add_shape(shape_type, Inches(left), Inches(top), Inches(width), Inches(height))
    if rounded and len(shp.adjustments) > 0:
        shp.adjustments[0] = 0.05
    if fill_color is not None:
        shp.fill.solid()
        shp.fill.fore_color.rgb = fill_color
    else:
        shp.fill.background()
    if line_color is not None:
        shp.line.color.rgb = line_color
        shp.line.width = Pt(line_pt)
    else:
        shp.line.fill.background()
    return shp


def add_textbox(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str = "",
    font_size: float = 11,
    bold: bool = False,
    italic: bool = False,
    color: RGBColor = C_TEXT,
    align: PP_ALIGN = PP_ALIGN.LEFT,
    valign: MSO_ANCHOR = MSO_ANCHOR.TOP,
    margin_lr: float = 0.05,
    margin_tb: float = 0.03,
):
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.vertical_anchor = valign
    tf.margin_left = Inches(margin_lr)
    tf.margin_right = Inches(margin_lr)
    tf.margin_top = Inches(margin_tb)
    tf.margin_bottom = Inches(margin_tb)
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.name = FONT_FAMILY
    run.font.size = Pt(font_size)
    run.font.bold = bold
    run.font.italic = italic
    run.font.color.rgb = color
    return tb


def add_rich_bullets(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    items: Sequence[Tuple[str, str]],
    font_size: float = 10.5,
    title_color: RGBColor = C_PRIMARY,
    body_color: RGBColor = C_MUTED,
    space_after: float = 4.5,
):
    """Agrega lista de viñetas con título en negrita y descripción."""
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    tf.margin_left = Inches(0.06)
    tf.margin_right = Inches(0.06)
    tf.margin_top = Inches(0.04)
    tf.margin_bottom = Inches(0.04)

    for idx, (head, desc) in enumerate(items):
        p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
        p.space_after = Pt(space_after)
        p.line_spacing = 1.12
        if head:
            r1 = p.add_run()
            r1.text = f"▸ {head}: " if desc else f"▸ {head}"
            r1.font.name = FONT_FAMILY
            r1.font.size = Pt(font_size)
            r1.font.bold = True
            r1.font.color.rgb = title_color
        if desc:
            r2 = p.add_run()
            r2.text = desc
            r2.font.name = FONT_FAMILY
            r2.font.size = Pt(font_size)
            r2.font.bold = False
            r2.font.color.rgb = body_color
    return tb


def add_image_fit(
    slide,
    img_path: Path,
    left: float,
    top: float,
    width: float,
    height: float,
    frame_bg: Optional[RGBColor] = C_WHITE,
    frame_border: Optional[RGBColor] = C_BORDER,
    pad: float = 0.06,
    caption: Optional[str] = None,
):
    """Inserta una imagen respetando su relación de aspecto original sin deformarla."""
    cap_h = 0.28 if caption else 0.0
    if frame_bg is not None or frame_border is not None:
        add_rect(slide, left, top, width, height, fill_color=frame_bg, line_color=frame_border, line_pt=1.0, rounded=True)

    avail_w = max(width - 2 * pad, 0.2)
    avail_h = max(height - 2 * pad - cap_h, 0.2)

    with Image.open(img_path) as im:
        iw, ih = im.size
    ratio = iw / float(ih)
    box_ratio = avail_w / float(avail_h)

    if ratio >= box_ratio:
        draw_w = avail_w
        draw_h = avail_w / ratio
    else:
        draw_h = avail_h
        draw_w = avail_h * ratio

    draw_left = left + pad + (avail_w - draw_w) / 2.0
    draw_top = top + pad + (avail_h - draw_h) / 2.0

    slide.shapes.add_picture(str(img_path), Inches(draw_left), Inches(draw_top), width=Inches(draw_w), height=Inches(draw_h))

    if caption:
        add_textbox(
            slide,
            left + 0.08,
            top + height - cap_h - 0.02,
            width - 0.16,
            cap_h,
            text=caption,
            font_size=8.5,
            italic=True,
            color=C_SOFT,
            align=PP_ALIGN.CENTER,
            valign=MSO_ANCHOR.MIDDLE,
            margin_lr=0.02,
            margin_tb=0.01,
        )


def add_card_box(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    title: str,
    header_color: RGBColor = C_PRIMARY,
    fill_color: RGBColor = C_WHITE,
    border_color: RGBColor = C_BORDER,
    header_h: float = 0.38,
    title_size: float = 11.5,
):
    """Crea una tarjeta institucional con encabezado coloreado."""
    add_rect(slide, left, top, width, height, fill_color=fill_color, line_color=border_color, line_pt=1.0, rounded=True)
    add_rect(slide, left, top, width, header_h, fill_color=header_color, line_color=header_color, line_pt=0.5, rounded=False)
    add_textbox(
        slide,
        left + 0.1,
        top + 0.02,
        width - 0.2,
        header_h - 0.04,
        text=title,
        font_size=title_size,
        bold=True,
        color=C_WHITE,
        valign=MSO_ANCHOR.MIDDLE,
    )


def _set_cell_borders(cell, border_color: str = "CBD5E1", border_width: str = "6350") -> None:
    tcPr = cell._tc.get_or_add_tcPr()
    for edge in ("lnL", "lnR", "lnT", "lnB"):
        existing = tcPr.find(f"{{http://schemas.openxmlformats.org/drawingml/2006/main}}{edge}")
        if existing is not None:
            tcPr.remove(existing)
        ln = parse_xml(
            f'<a:{edge} {nsdecls("a")} w="{border_width}" cap="flat" cmpd="sng" algn="ctr">'
            f'<a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill>'
            f'</a:{edge}>'
        )
        tcPr.append(ln)


def add_styled_table(
    slide,
    left: float,
    top: float,
    width: float,
    height: float,
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    col_widths: Sequence[float],
    header_color: RGBColor = C_PRIMARY,
    font_size: float = 9.0,
    header_size: float = 9.5,
    bold_col0: bool = True,
):
    """Inserta una tabla institucional con colores alternados y bordes limpios."""
    n_rows = len(rows) + 1
    n_cols = len(headers)
    shape = slide.shapes.add_table(n_rows, n_cols, Inches(left), Inches(top), Inches(width), Inches(height))
    table = shape.table

    for idx, cw in enumerate(col_widths):
        table.columns[idx].width = Inches(cw)

    # Header
    for c_idx, h_text in enumerate(headers):
        cell = table.cell(0, c_idx)
        cell.fill.solid()
        cell.fill.fore_color.rgb = header_color
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell.margin_left = Inches(0.07)
        cell.margin_right = Inches(0.07)
        cell.margin_top = Inches(0.04)
        cell.margin_bottom = Inches(0.04)
        _set_cell_borders(cell, "FFFFFF", "6350")
        p = cell.text_frame.paragraphs[0]
        p.alignment = PP_ALIGN.LEFT
        r = p.add_run()
        r.text = h_text
        r.font.name = FONT_FAMILY
        r.font.size = Pt(header_size)
        r.font.bold = True
        r.font.color.rgb = C_WHITE

    # Body
    for r_idx, row in enumerate(rows, start=1):
        bg_col = C_WHITE if r_idx % 2 == 1 else C_ROW_ALT
        for c_idx, val in enumerate(row):
            cell = table.cell(r_idx, c_idx)
            cell.fill.solid()
            cell.fill.fore_color.rgb = bg_col
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell.margin_left = Inches(0.07)
            cell.margin_right = Inches(0.07)
            cell.margin_top = Inches(0.03)
            cell.margin_bottom = Inches(0.03)
            _set_cell_borders(cell, "CBD5E1", "6350")
            p = cell.text_frame.paragraphs[0]
            p.alignment = PP_ALIGN.LEFT
            r = p.add_run()
            r.text = val
            r.font.name = FONT_FAMILY
            r.font.size = Pt(font_size)
            r.font.bold = (c_idx == 0 and bold_col0)
            r.font.color.rgb = C_PRIMARY if (c_idx == 0 and bold_col0) else C_TEXT

    return table


def add_chrome(
    slide,
    slide_num: int,
    section_tag: str,
    title: str,
    subtitle: str,
    accent_color: RGBColor = C_ORANGE,
) -> None:
    """Agrega encabezado institucional INE y pie de página estándar a diapositivas 2..14."""
    set_slide_bg(slide, C_BG)

    # Banda superior azul marino institucional
    add_rect(slide, 0, 0, SLIDE_W_IN, 1.05, fill_color=C_NAVY)
    add_rect(slide, 0, 1.05, SLIDE_W_IN, 0.05, fill_color=accent_color)

    # Etiqueta superior tipo píldora
    add_rect(slide, 0.45, 0.12, 2.55, 0.24, fill_color=accent_color, rounded=True)
    add_textbox(
        slide, 0.45, 0.12, 2.55, 0.24,
        text=section_tag.upper(), font_size=8.2, bold=True, color=C_WHITE,
        align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE, margin_lr=0.04, margin_tb=0.01
    )

    # Título y subtítulo
    add_textbox(
        slide, 0.45, 0.36, 9.7, 0.38,
        text=title, font_size=20.0, bold=True, color=C_WHITE, valign=MSO_ANCHOR.MIDDLE
    )
    add_textbox(
        slide, 0.45, 0.72, 9.7, 0.28,
        text=subtitle, font_size=10.5, color=RGBColor(191, 219, 254), valign=MSO_ANCHOR.MIDDLE
    )

    # Placa blanca derecha para el logotipo oficial del INE (letras azul marino)
    add_rect(slide, 10.35, 0.12, 2.55, 0.80, fill_color=C_WHITE, line_color=C_BORDER_BLUE, line_pt=1.0, rounded=True)
    add_image_fit(slide, LOGO_PATH, 10.42, 0.15, 2.41, 0.74, frame_bg=None, frame_border=None, pad=0.02)

    # Pie de página institucional
    add_rect(slide, 0, 7.14, SLIDE_W_IN, 0.36, fill_color=C_WHITE, line_color=C_BORDER, line_pt=0.75)
    add_textbox(
        slide, 0.45, 7.15, 9.8, 0.34,
        text="INSTITUTO NACIONAL DE ESTADÍSTICA (INE) · Geoportal Institucional (Infraestructura de Datos Espaciales) · Plataforma Open Source",
        font_size=8.5, color=C_SOFT, valign=MSO_ANCHOR.MIDDLE
    )
    add_textbox(
        slide, 10.8, 7.15, 2.1, 0.34,
        text=f"Diapositiva {slide_num} de {TOTAL_SLIDES}",
        font_size=8.8, bold=True, color=C_PRIMARY, align=PP_ALIGN.RIGHT, valign=MSO_ANCHOR.MIDDLE
    )


# ==============================================================================
# 4. CONSTRUCCIÓN DE LAS 14 DIAPOSITIVAS
# ==============================================================================
def build_slide_01_portada(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    set_slide_bg(slide, C_NAVY)

    # Detalles geométricos institucionales
    add_rect(slide, 0, 0, 0.22, SLIDE_H_IN, fill_color=C_ORANGE)
    add_rect(slide, 0.22, 0, 0.08, SLIDE_H_IN, fill_color=C_BLUE)
    add_rect(slide, 0.30, 6.95, SLIDE_W_IN - 0.30, 0.55, fill_color=RGBColor(7, 17, 34))

    # Placa blanca con logotipo oficial INE
    add_rect(slide, 0.65, 0.55, 3.65, 1.15, fill_color=C_WHITE, line_color=C_BORDER_BLUE, line_pt=1.5, rounded=True)
    add_image_fit(slide, LOGO_PATH, 0.72, 0.60, 3.51, 1.05, frame_bg=None, frame_border=None, pad=0.04)

    # Etiqueta institucional
    add_rect(slide, 0.65, 1.98, 4.45, 0.34, fill_color=C_ORANGE, rounded=True)
    add_textbox(
        slide, 0.65, 1.98, 4.45, 0.34,
        text="PLATAFORMA CARTOGRÁFICA NACIONAL · DOCUMENTACIÓN EJECUTIVA",
        font_size=9.2, bold=True, color=C_WHITE, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE
    )

    # Título exacto requerido
    add_textbox(
        slide, 0.65, 2.48, 6.2, 1.65,
        text="Geoportal Institucional INE\n(Infraestructura de Datos Espaciales)",
        font_size=31.0, bold=True, color=C_WHITE, valign=MSO_ANCHOR.TOP
    )

    # Línea de acento
    add_rect(slide, 0.65, 4.18, 2.2, 0.07, fill_color=C_ORANGE)

    # Subtítulo descriptivo
    add_textbox(
        slide, 0.65, 4.40, 6.1, 1.15,
        text="Sistema web unificado 100% de Código Abierto para la publicación, administración visual SLD, consulta multicapa y conexión en tiempo real con la cartografía oficial del Instituto Nacional de Estadística.",
        font_size=13.0, color=RGBColor(203, 213, 225)
    )

    # 5 badges inferiores
    badges = [
        ("100% Código Abierto", C_GREEN),
        ("PostgreSQL + PostGIS", C_BLUE),
        ("GeoServer OGC WMS/WFS", C_PRIMARY),
        ("Cartografía en Tiempo Real", C_ORANGE),
        ("Seguridad Argon2id + CSRF", RGBColor(30, 58, 138)),
    ]
    bx = 0.65
    for lbl, col in badges:
        bw = 2.28
        add_rect(slide, bx, 5.82, bw, 0.42, fill_color=col, line_color=RGBColor(148, 163, 184), line_pt=0.75, rounded=True)
        add_textbox(slide, bx, 5.82, bw, 0.42, text=lbl, font_size=9.2, bold=True, color=C_WHITE, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE)
        bx += bw + 0.14

    # Captura real del sistema en tarjeta derecha
    add_image_fit(
        slide,
        ASSETS_DIR / "visor_principal.png",
        7.05, 0.55, 5.80, 4.95,
        frame_bg=C_WHITE, frame_border=C_BLUE, pad=0.08,
        caption="Vista real del Geoportal Institucional INE en operación (Visor Cartográfico Web)"
    )

    # Footer portada
    add_textbox(
        slide, 0.65, 7.02, 10.0, 0.40,
        text="INSTITUTO NACIONAL DE ESTADÍSTICA (INE) · República de Guatemala · Arquitectura IDE v2.0",
        font_size=9.8, color=RGBColor(148, 163, 184), valign=MSO_ANCHOR.MIDDLE
    )
    add_textbox(
        slide, 10.9, 7.02, 2.0, 0.40,
        text="Diapositiva 1 de 14",
        font_size=9.8, bold=True, color=C_ORANGE, align=PP_ALIGN.RIGHT, valign=MSO_ANCHOR.MIDDLE
    )


def build_slide_02_descripcion(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 2, "1. Descripción General",
        "¿Qué es el Geoportal Institucional INE (IDE)?",
        "Infraestructura de Datos Espaciales oficial para publicar, consultar y administrar cartografía nacional"
    )

    # Columna izquierda: 3 tarjetas descriptivas
    add_card_box(slide, 0.45, 1.28, 5.85, 1.95, "Plataforma Cartográfica Web Oficial del INE", C_PRIMARY)
    add_rich_bullets(slide, 0.55, 1.70, 5.65, 1.48, [
        ("Definición IDE", "Portal geoespacial institucional diseñado para almacenar, estilizar, consultar y distribuir información geográfica estadística oficial bajo estándares abiertos del OGC."),
        ("Interfaz Única Dual", "Unifica en un mismo motor cartográfico el Visor Público (/) para la ciudadanía y el Modo Supervisor (/admin/) para la gestión técnica."),
    ], font_size=10.2)

    add_card_box(slide, 0.45, 3.36, 5.85, 1.85, "Fuente Única de Verdad (PortalConfig SSoT)", C_BLUE)
    add_rich_bullets(slide, 0.55, 3.78, 5.65, 1.38, [
        ("Paridad Total 100%", "Toda la configuración (vista inicial, herramientas y catálogo de capas) reside en PostgreSQL JSONB y se inyecta síncronamente vía /api/bootstrap.js."),
        ("Doble Proyección Espacial", "Almacenamiento oficial en UTM Zona 16N (EPSG:32616) y visualización/conversión en tiempo real a WGS84 (EPSG:4326)."),
    ], font_size=10.2)

    add_card_box(slide, 0.45, 5.34, 5.85, 1.66, "Alcance e Impacto Institucional", C_GREEN)
    add_rich_bullets(slide, 0.55, 5.76, 5.65, 1.18, [
        ("Transparencia y Accesibilidad", "Cumplimiento de accesibilidad WCAG 2.1 AA, impresión cartográfica oficial con membrete INE y enlaces compartibles."),
        ("Autonomía Operativa", "Publicación inmediata de nuevas capas Shapefile sin intervención de programación."),
    ], font_size=10.2)

    # Columna derecha: Imagen real + Tabla del catálogo base (10 capas)
    add_image_fit(
        slide, ASSETS_DIR / "leyenda_consolidada.png",
        6.50, 1.28, 6.38, 3.15,
        caption="Figura: Leyenda cartográfica dinámica consolidada y navegación del Geoportal INE"
    )

    add_textbox(
        slide, 6.50, 4.50, 6.38, 0.28,
        text="Catálogo Cartográfico Base Semilla (10 Capas Institucionales en 5 Grupos)",
        font_size=10.5, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 6.50, 4.80, 6.38, 2.20,
        headers=["Grupo Temático", "Capas Oficiales (Esquema public)", "Geometría"],
        rows=[
            ["Límites Administrativos", "Departamentos, Municipios", "MultiPolygon"],
            ["Recursos Hídricos", "Lagos y Lagunas, Ríos Principales", "Polygon / Line"],
            ["Infraestructura", "Red Vial y Caminos", "MultiLineString"],
            ["Asentamientos Humanos", "Cabeceras Dep., Cabeceras Mun., Poblados", "Point"],
            ["Equipamiento Social", "Establecimientos Educativos, Servicios de Salud", "Point"],
        ],
        col_widths=[1.85, 3.33, 1.20],
        header_color=C_NAVY, font_size=8.6, header_size=9.0
    )


def build_slide_03_objetivos(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 3, "2. Objetivos Estratégicos",
        "Objetivos del Geoportal Institucional INE",
        "Propósito institucional, soberanía tecnológica y metas operativas de la Infraestructura de Datos Espaciales"
    )

    # Banner Objetivo General
    add_rect(slide, 0.45, 1.24, 12.43, 0.72, fill_color=C_PRIMARY, line_color=C_BLUE, line_pt=1.0, rounded=True)
    add_textbox(
        slide, 0.60, 1.27, 12.15, 0.66,
        text="OBJETIVO GENERAL: Democratizar, modernizar y centralizar el acceso y administración de la cartografía oficial del INE mediante una IDE web interoperable, segura, en tiempo real y 100% basada en software de código abierto.",
        font_size=11.0, bold=True, color=C_WHITE, valign=MSO_ANCHOR.MIDDLE
    )

    # Izquierda: 5 Objetivos específicos en tarjetas limpias
    objetivos = [
        ("1. Acceso Público y Transparente", "Ofrecer a la ciudadanía, academia y Estado un visor ágil con búsqueda multicapa, fichas en español y descarga controlada.", C_PRIMARY),
        ("2. Soberanía Tecnológica (Open Source)", "Eliminar costos de licenciamiento privativo apoyándose al 100% en PostgreSQL/PostGIS, GeoServer, FastAPI y Leaflet.", C_GREEN),
        ("3. Autogestión Cartográfica SLD", "Empoderar al equipo supervisor del INE para cargar Shapefiles y diseñar simbología temática sin editar código.", C_ORANGE),
        ("4. Conexión en Tiempo Real (OGC)", "Servir capas vivas directamente desde PostGIS mediante WMS 1.3.0 y WFS 2.0.0 sin generar archivos estáticos.", C_BLUE),
        ("5. Gobernanza y Trazabilidad Total", "Blindar el sistema con Argon2id, tokens CSRF, bloqueo anti-fuerza bruta, versionado optimista y bitácora de auditoría.", C_NAVY),
    ]
    oy = 2.08
    for otitle, odesc, ocol in objetivos:
        add_rect(slide, 0.45, oy, 6.15, 0.90, fill_color=C_WHITE, line_color=C_BORDER, line_pt=1.0, rounded=True)
        add_rect(slide, 0.45, oy, 0.14, 0.90, fill_color=ocol)
        add_textbox(slide, 0.68, oy + 0.04, 5.82, 0.28, text=otitle, font_size=10.8, bold=True, color=ocol)
        add_textbox(slide, 0.68, oy + 0.31, 5.82, 0.54, text=odesc, font_size=9.5, color=C_MUTED)
        oy += 0.99

    # Derecha: Infografía generada en alta resolución
    add_image_fit(
        slide, ASSETS_DIR / "objetivos_ide_diagram.png",
        6.80, 2.08, 6.08, 4.90,
        caption="Figura: Modelo integrado de los 5 objetivos estratégicos de la IDE del INE"
    )


def build_slide_04_arquitectura(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 4, "3. Arquitectura del Sistema",
        "Arquitectura General del Geoportal (Modelo de 4 Capas)",
        "Diseño desacoplado de alta cohesión, arranque síncrono SSoT y aislamiento estricto mediante proxies OGC"
    )

    # Izquierda: Diagrama oficial de 4 capas
    add_image_fit(
        slide, ASSETS_DIR / "arq_4_capas.png",
        0.45, 1.26, 6.85, 5.72,
        caption="Figura oficial: Arquitectura general de 4 capas y flujo de comunicación del Geoportal INE"
    )

    # Derecha: Detalle de las 4 capas
    capas = [
        ("CAPA 1 · Presentación Web Unificada (Navegador)", C_BLUE,
         "HTML5 + CSS3 + JS (ES6+), Leaflet 1.9.4, Leaflet.draw 1.0.4 y Proj4js 2.9.0. Lee /api/bootstrap.js para activar PortalEngine y condicionalmente SupervisorModule (/admin/)."),
        ("CAPA 2 · Aplicación, Orquestación y Seguridad (FastAPI :3000)", C_PRIMARY,
         "Servidor ASGI (server.py + Uvicorn) que ejecuta auth.py, config_store.py, compilador XML sld_builder.py, shapefile_service.py y los proxies /proxy/wms y /proxy/wfs."),
        ("CAPA 3 · Motor Cartográfico OGC (GeoServer :8080)", C_GREEN,
         "Servidor geoespacial sobre Java/Jetty (Workspace INE, Datastore geoportal_pg). Renderiza mapas WMS 1.3.0, responde WFS 2.0.0 y aplica estilos SLD 1.0.0 vía REST API."),
        ("CAPA 4 · Persistencia Espacial y Transaccional (PostgreSQL :5433)", C_NAVY,
         "Base de datos geoportal con separación de esquemas: auth (usuarios, sesiones SHA-256, auditoría, PortalConfig JSONB) y public (tablas espaciales PostGIS EPSG:32616)."),
    ]
    cy = 1.26
    for ctitle, ccol, cdesc in capas:
        add_card_box(slide, 7.48, cy, 5.40, 1.34, ctitle, ccol, header_h=0.35, title_size=10.2)
        add_textbox(slide, 7.56, cy + 0.37, 5.24, 0.92, text=cdesc, font_size=10.0, color=C_MUTED, valign=MSO_ANCHOR.MIDDLE)
        cy += 1.46


def build_slide_05_tecnologia_opensource(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 5, "4. Tecnología 100% Código Abierto",
        "Tecnología Utilizada: Ecosistema 100% Software Libre y Open Source",
        "Soberanía tecnológica institucional: cero costos de licenciamiento, estándares OGC y librerías auditables",
        accent_color=C_GREEN
    )

    # Banner Open Source
    add_rect(slide, 0.45, 1.22, 12.43, 0.48, fill_color=C_GREEN_LIGHT, line_color=C_GREEN, line_pt=1.2, rounded=True)
    add_textbox(
        slide, 0.60, 1.24, 12.15, 0.44,
        text="100% CÓDIGO ABIERTO (OPEN SOURCE): Todo el stack —desde el navegador web y servidor proxy hasta el motor GIS y base de datos espacial— opera sin licencias privativas.",
        font_size=10.2, bold=True, color=C_GREEN, align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE
    )

    # Izquierda: Diagrama del stack Open Source
    add_image_fit(
        slide, ASSETS_DIR / "opensource_stack_diagram.png",
        0.45, 1.80, 5.10, 5.20,
        caption="Figura: Stack tecnológico 100% Open Source en 5 niveles"
    )

    # Derecha: Tabla completa verificada
    add_styled_table(
        slide, 5.72, 1.80, 7.16, 5.20,
        headers=["Componente / Capa", "Tecnología Open Source", "Versión", "Rol en el Geoportal INE"],
        rows=[
            ["Servidor Web / Proxy", "Nginx / IIS Reverse Proxy", "1.24+", "Terminación HTTPS/TLS 1.3, proxy pass (:3000) y cargas de hasta 110 MB"],
            ["Servidor Web ASGI", "Python + FastAPI + Uvicorn", "3.14 / 0.140 / 0.51", "APIs REST, bootstrap síncrono, seguridad y proxies WMS/WFS"],
            ["Base de Datos ACID", "PostgreSQL", "16+ (:5433)", "PortalConfig JSONB (SSoT), usuarios, sesiones SHA-256 y auditoría"],
            ["Extensión Espacial", "PostGIS + Índices GiST", "3.4+", "Geometrías EPSG:32616, ST_Transform, ST_Extent y estadísticas"],
            ["Motor Cartográfico", "GeoServer (Java / Jetty)", "2.24+ (:8080)", "Servicios OGC WMS 1.3.0, WFS 2.0.0, REST API y SLD 1.0.0"],
            ["Drivers y GIS Python", "asyncpg + psycopg3 + PyShp + Shapely", "0.31 / 3.3 / 3.1 / 2.1", "Pool asíncrono BD, lectura .shp/.dbf, validación WKT y carga PostGIS"],
            ["Estilos y Contratos", "lxml + Pydantic v2", "6.1.1 / 2.13.4", "Compilación XML SLD 1.0.0 y validación estricta de esquemas"],
            ["Criptografía y QA", "argon2-cffi + httpx + pytest", "25.1 / 0.28 / 9.1", "Hashing Argon2id en threadpool, cliente HTTP asíncrono y pruebas E2E"],
            ["Front-End Cartográfico", "Leaflet + Leaflet.draw + Proj4js", "1.9.4 / 1.0.4 / 2.9.0", "Visor interactivo, dibujo vectorial y reproyección WGS84 ↔ UTM 16N"],
        ],
        col_widths=[1.48, 1.95, 1.05, 2.68],
        header_color=C_PRIMARY, font_size=8.4, header_size=8.8
    )


def build_slide_06_base_datos_postgis(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 6, "5. Base de Datos PostgreSQL + PostGIS",
        "Base de Datos Espacial: PostgreSQL 16+ y PostGIS 3.4+",
        "Separación de esquemas 'auth' (seguridad y SSoT) y 'public' (cartografía vectorial indexada EPSG:32616)"
    )

    # Izquierda: Diagrama ERD oficial
    add_image_fit(
        slide, ASSETS_DIR / "erd_postgis_auth.png",
        0.45, 1.26, 6.25, 5.72,
        caption="Figura oficial: Modelo Entidad-Relación (esquemas auth y public en BD geoportal)"
    )

    # Derecha arriba: Capacidades PostGIS
    add_card_box(slide, 6.88, 1.26, 6.00, 2.18, "Capacidades Geoespaciales con PostGIS (Esquema public)", C_GREEN)
    add_rich_bullets(slide, 6.98, 1.68, 5.80, 1.70, [
        ("Geometrías Tipadas en UTM 16N", "Cada capa almacena su columna geom en EPSG:32616 (MultiPolygon, MultiLineString o Point) con llave primaria gid SERIAL."),
        ("Índices Espaciales R-Tree (GiST)", "Creación automática de idx_<capa>_geom USING GIST(geom) para renderizado y consultas espaciales instantáneas."),
        ("Funciones Espaciales Activas", "ST_Transform(..., 4326) y ST_Extent para calcular el BBOX real, además de estadísticas MIN/MAX/DISTINCT para clasificación."),
    ], font_size=9.4, title_color=C_GREEN)

    # Derecha abajo: Diccionario resumido de tablas
    add_textbox(
        slide, 6.88, 3.54, 6.00, 0.28,
        text="Esquemas y Tablas Nucleares en PostgreSQL (Puerto 5433 · BD geoportal)",
        font_size=10.2, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 6.88, 3.84, 6.00, 3.14,
        headers=["Tabla / Esquema", "Estructura", "Función en el Sistema"],
        rows=[
            ["auth.portal_config", "Singleton (id=1) JSONB", "Almacena PortalConfig (version, map, tools, layers[]) como Fuente Única de Verdad."],
            ["auth.portal_users", "SERIAL + Argon2id", "Cuentas de supervisor/admin, failed_login_attempts, locked_until y token_version."],
            ["auth.portal_sessions", "PK SHA-256 (64 chars)", "Sesiones opacas, csrf_token, IP, user_agent, expiración (8 h) y revocación."],
            ["auth.portal_audit_log", "BIGSERIAL + JSONB", "Bitácora inmutable de logins, bloqueos, cargas de shapefiles y publicaciones."],
            ["public.<capa_ine>", "PostGIS + GIST + SELECT", "Tablas cartográficas oficiales consultadas por GeoServer (JDBC) y stats SQL."],
        ],
        col_widths=[1.62, 1.48, 2.90],
        header_color=C_NAVY, font_size=8.5, header_size=8.8
    )


def build_slide_07_servidor_web_despliegue(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 7, "6. Servidor Web y Despliegue",
        "Infraestructura Completa: Desde PostGIS hasta el Servidor Web",
        "Topología de producción con terminación TLS/HTTPS en Nginx, servidor ASGI Uvicorn y aislamiento de puertos internos"
    )

    # Izquierda: Topología oficial hasta servidor web
    add_image_fit(
        slide, ASSETS_DIR / "topologia_servidor_web.png",
        0.45, 1.26, 6.55, 5.72,
        caption="Figura oficial: Topología de red desde la frontera HTTPS (Nginx) hasta PostGIS (:5433)"
    )

    # Derecha arriba: Explicación de capas de servidor web
    add_card_box(slide, 7.18, 1.26, 5.70, 2.65, "Cadena de Servidores Web y Proxy Inverso", C_PRIMARY)
    add_rich_bullets(slide, 7.28, 1.68, 5.50, 2.15, [
        ("Servidor Web Frontera (Nginx / IIS — :80 / :443)", "Único punto expuesto al usuario. Gestiona certificados SSL/TLS 1.3, redirección HTTP→HTTPS, headers X-Forwarded-* y límite client_max_body_size 110M para Shapefiles."),
        ("Servidor Web ASGI (Uvicorn + FastAPI — :3000)", "Corre como servicio persistente (systemd o Windows NSSM). Entrega las interfaces (/ y /admin/), archivos estáticos (/js, /css, /logo) y actúa como Gateway OGC."),
        ("Aislamiento Perimetral (Zero Direct Exposure)", "Los puertos 3000, 8080 (GeoServer) y 5433 (PostgreSQL) permanecen cerrados al exterior; todo tráfico espacial pasa por FastAPI."),
    ], font_size=9.2)

    # Derecha abajo: Matriz de servidores y puertos
    add_textbox(
        slide, 7.18, 4.02, 5.70, 0.28,
        text="Matriz de Servidores, Puertos y Política de Exposición",
        font_size=10.2, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 7.18, 4.32, 5.70, 2.66,
        headers=["Nivel", "Software Servidor", "Puerto / Bind", "Exposición"],
        rows=[
            ["Servidor Web Frontera", "Nginx 1.24+ / IIS+ARR", "80 / 443 (TCP)", "Público / Intranet HTTPS"],
            ["Servidor Aplicación", "Uvicorn + FastAPI", "127.0.0.1:3000", "Solo Reverse Proxy"],
            ["Servidor Mapas OGC", "GeoServer + Jetty", "127.0.0.1:8080", "Solo FastAPI (REST/OGC)"],
            ["Base de Datos GIS", "PostgreSQL + PostGIS", "127.0.0.1:5433", "Solo FastAPI + GeoServer"],
        ],
        col_widths=[1.35, 1.55, 1.25, 1.55],
        header_color=C_NAVY, font_size=8.6, header_size=8.8
    )


def build_slide_08_tiempo_real(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 8, "7. Conexión en Tiempo Real",
        "Conexión en Tiempo Real a la Cartografía Oficial del INE",
        "Sincronización viva directa contra PostgreSQL/PostGIS y GeoServer sin archivos estáticos intermedios",
        accent_color=C_ORANGE
    )

    # Banner destacado de alto impacto
    add_rect(slide, 0.45, 1.22, 12.43, 0.46, fill_color=C_ORANGE_LIGHT, line_color=C_ORANGE, line_pt=1.4, rounded=True)
    add_textbox(
        slide, 0.58, 1.24, 12.18, 0.42,
        text="CAPACIDAD CLAVE · CONEXIÓN EN TIEMPO REAL: Cada movimiento de mapa, búsqueda, identificación o publicación consulta y renderiza directamente la cartografía viva en PostGIS.",
        font_size=10.0, bold=True, color=RGBColor(180, 83, 9), align=PP_ALIGN.CENTER, valign=MSO_ANCHOR.MIDDLE
    )

    # Izquierda: Diagrama especializado en tiempo real
    add_image_fit(
        slide, ASSETS_DIR / "realtime_cartography_diagram.png",
        0.45, 1.78, 7.25, 5.22,
        caption="Figura: Conexión bidireccional en vivo entre PostGIS, GeoServer OGC, Proxy FastAPI y Clientes"
    )

    # Derecha: 4 tarjetas de capacidades en tiempo real
    cards = [
        ("1. Enlace Directo JDBC a PostGIS", C_ORANGE,
         "GeoServer lee directamente el esquema public vía datastore geoportal_pg. Si un dato geográfico cambia en la BD, el WMS/WFS lo refleja al instante."),
        ("2. Publicación Instantánea (Zero Downtime)", C_GREEN,
         "Al subir un Shapefile o cambiar estilos en /admin/, el backend compila SLD 1.0.0 vía REST API y actualiza el visor público sin reiniciar servidores."),
        ("3. Búsqueda y Consulta Vectorial en Vivo", C_PRIMARY,
         "El buscador multicapa ejecuta peticiones WFS 2.0.0 con CQL_FILTER y la ficha de atributos consulta GetFeatureInfo en tiempo real."),
        ("4. Previsualización __draft_* y Descarga Viva", C_BLUE,
         "Los supervisores previsualizan cambios de simbología al instante con __draft_*, y los usuarios descargan SHP/GeoJSON actualizados al segundo."),
    ]
    ry = 1.78
    for rtitle, rcol, rdesc in cards:
        add_card_box(slide, 7.88, ry, 5.00, 1.22, rtitle, rcol, header_h=0.34, title_size=10.1)
        add_textbox(slide, 7.96, ry + 0.36, 4.84, 0.82, text=rdesc, font_size=9.8, color=C_MUTED, valign=MSO_ANCHOR.MIDDLE)
        ry += 1.33


def build_slide_09_modo_visor_exploracion(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 9, "8. Modo Visor Público (/)",
        "Modo Visor Público (/): Exploración Cartográfica Ciudadana",
        "Interfaz pública limpia y accesible (WCAG 2.1 AA) con control dinámico de capas, opacidad, mapas base y enlaces compartibles"
    )

    # Izquierda: Dos capturas reales del Modo Visor
    add_image_fit(
        slide, ASSETS_DIR / "visor_principal.png",
        0.45, 1.26, 6.20, 3.20,
        caption="Captura real: Visor Público con árbol de capas agrupado y barra de herramientas"
    )
    add_image_fit(
        slide, ASSETS_DIR / "compartir_vista.png",
        0.45, 4.56, 6.20, 2.44,
        caption="Captura real: Confirmación Toast al compartir enlace exacto de la vista actual"
    )

    # Derecha: Capacidades del Visor Público
    add_card_box(slide, 6.85, 1.26, 6.03, 1.85, "Interfaz Pública Sin Distracciones Administrativas", C_PRIMARY)
    add_rich_bullets(slide, 6.95, 1.68, 5.83, 1.38, [
        ("Acceso Libre (GET /)", "Inyecta window.__PORTAL_MODE__ = 'public'. Oculta toda barra o botón de administración."),
        ("Persistencia Local", "Recuerda la preferencia del usuario en localStorage (geoportal:v2:state) y permite compartir vistas por hash URL."),
    ], font_size=9.8)

    add_card_box(slide, 6.85, 3.24, 6.03, 2.00, "Gestión Interactiva del Árbol de Capas Temáticas", C_BLUE)
    add_rich_bullets(slide, 6.95, 3.66, 5.83, 1.50, [
        ("Grupos y Controles Masivos", "Capas organizadas por grupo temático con botones 'Mostrar todas' / 'Ocultar todas' y contador activo."),
        ("Control por Capa", "Slider de transparencia en tiempo real (0–100%), lupa de Zoom al BBOX y descarga directa (GeoJSON / Shapefile) cuando está autorizada."),
    ], font_size=9.8)

    add_card_box(slide, 6.85, 5.36, 6.03, 1.64, "5 Mapas Base Intercambiables y Leyenda Dinámica", C_GREEN)
    add_rich_bullets(slide, 6.95, 5.78, 5.83, 1.15, [
        ("Selector de Mapas Base", "OpenStreetMap, Esri Satelital, Carto Claro, Carto Oscuro y Topográfico (OpenTopoMap) con ajuste de opacidad."),
        ("Leyenda Cartográfica Viva", "Ventana flotante consolidada alimentada vía WMS GetLegendGraphic de las capas visibles."),
    ], font_size=9.8)


def build_slide_10_modo_visor_herramientas(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 10, "9. Herramientas del Modo Visor",
        "Modo Visor Público: Búsqueda WFS, Coordenadas Duales y Análisis",
        "Suite completa de 9 herramientas geográficas gobernadas desde el administrador y atajos de teclado (I, M, Home)"
    )

    # Fila superior: 3 capturas reales lado a lado
    add_image_fit(
        slide, ASSETS_DIR / "buscador_wfs.png",
        0.45, 1.24, 4.00, 2.85,
        caption="Buscador WFS multicapa agrupado por capa"
    )
    add_image_fit(
        slide, ASSETS_DIR / "modal_coordenadas.png",
        4.66, 1.24, 4.00, 2.85,
        caption="Modal 'Ir a Coordenadas' (WGS84 / UTM 16N)"
    )
    add_image_fit(
        slide, ASSETS_DIR / "mapa_coordenadas_popup.png",
        8.87, 1.24, 4.00, 2.85,
        caption="Ubicación con popup bilingüe WGS84 y UTM 16N"
    )

    # Fila inferior: Tabla completa de herramientas del Visor
    add_textbox(
        slide, 0.45, 4.18, 12.43, 0.28,
        text="Catálogo de Herramientas Analíticas y Cartográficas Disponibles en el Visor Público",
        font_size=10.5, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 0.45, 4.48, 12.43, 2.52,
        headers=["Herramienta", "Atajo / Servicio", "Capacidades y Valor Operativo para el Usuario"],
        rows=[
            ["Buscador Multicapa", "WFS 2.0 + CQL_FILTER", "Búsqueda paralela sobre los campos habilitados de todas las capas; agrupa resultados y acerca al elemento."],
            ["Identificar Atributos", "Tecla I · GetFeatureInfo", "Consulta interactiva al hacer clic; despliega panel lateral con los alias configurados en español."],
            ["Ir a Coordenadas + Barra", "Proj4js (4326 ↔ 32616)", "Barra inferior con lectura continua WGS84 / UTM Zona 16N / Zoom; modal de salto directo en ambos sistemas."],
            ["Medición Geodésica y Dibujo", "Tecla M · Leaflet.draw", "Medición de distancias (m/km) y áreas (m²/ha/km²); dibujo vectorial de marcadores, líneas y polígonos."],
            ["Navegación e Impresión INE", "Tecla Home · @media print", "Restablecer vista inicial, GPS, pantalla completa, enlace compartible y diseño limpio de impresión institucional."],
        ],
        col_widths=[2.35, 2.25, 7.83],
        header_color=C_NAVY, font_size=8.8, header_size=9.2
    )


def build_slide_11_modo_administrador(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 11, "10. Sección de Administración",
        "Modo Administrador / Supervisor (/admin/): Gobernanza Unificada",
        "Acceso autenticado sobre el mismo geoportal con barra #supervisor-bar, control de estado 'dirty' y publicación transaccional",
        accent_color=C_ORANGE
    )

    # Izquierda: Login real + Mockup barra/editor
    add_image_fit(
        slide, ASSETS_DIR / "login_supervisor.png",
        0.45, 1.26, 4.55, 3.00,
        caption="Captura real: Pantalla de acceso seguro (/admin/)"
    )
    add_image_fit(
        slide, ASSETS_DIR / "admin_bar_editor_mockup.png",
        0.45, 4.35, 4.55, 2.65,
        caption="Esquema UI: Barra #supervisor-bar, árbol admin y Editor Visual"
    )

    # Derecha: Explicación del Modo Administrador y sus funciones globales
    add_card_box(slide, 5.20, 1.26, 7.68, 2.02, "Arquitectura WYSIWYG del Modo Supervisor (admin.js)", C_NAVY)
    add_rich_bullets(slide, 5.30, 1.68, 7.48, 1.55, [
        ("Inyección Condicional Segura", "Sin sesión válida, GET /admin/ entrega templates/admin_login.html. Con sesión válida, /api/bootstrap.js activa window.__PORTAL_MODE__ = 'supervisor' e inyecta __CSRF_TOKEN__."),
        ("Semáforo de Sincronización y Protección", "Indicador verde 'Sincronizado' cambia a naranja pulsante 'Cambios sin guardar' al editar; alerta beforeunload previene pérdidas accidentales."),
    ], font_size=9.7)

    add_textbox(
        slide, 5.20, 3.38, 7.68, 0.28,
        text="Acciones Globales en la Barra Superior de Administración (#supervisor-bar)",
        font_size=10.5, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 5.20, 3.68, 7.68, 3.32,
        headers=["Botón / Módulo Admin", "Endpoint API", "¿Qué puede hacer el Administrador?"],
        rows=[
            ["Guardar Cambios", "PUT /api/admin/config", "Valida PortalConfig (Pydantic), verifica versión optimista, publica SLD en GeoServer y registra auditoría."],
            ["+ Agregar Capa WMS", "GET/POST geoserver/*", "Explora el workspace INE de GeoServer, lee geometría/BBOX/campos reales e incorpora la capa al catálogo."],
            ["Subir Shapefile (.zip)", "POST shapefiles/upload", "Importa archivos .zip (hasta 100 MB), crea tabla PostGIS GiST en EPSG:32616 y publica en GeoServer."],
            ["Ajustes Mapa y Herram.", "Configuración SSoT", "Fija centro/zoom inicial (con botón 'Capturar Vista Actual') y activa/desactiva las 9 herramientas del visor."],
            ["Árbol Admin de Capas", "Orden y Grupos", "Reordena capas (Drag & Drop o flechas), cambia grupo temático, edita estilos o retira capas del catálogo."],
            ["Cerrar Sesión", "POST /api/auth/logout", "Revoca la sesión en auth.portal_sessions y elimina la cookie HttpOnly del navegador."],
        ],
        col_widths=[1.85, 1.95, 3.88],
        header_color=C_ORANGE, font_size=8.6, header_size=9.0
    )


def build_slide_12_todo_en_administrador(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 12, "11. Todo en la Sección Administrador",
        "Capacidades Detalladas del Administrador: Editor SLD e Ingesta GIS",
        "Control total sobre simbología SLD 1.0.0, etiquetado, búsqueda WFS, permisos de descarga, alias e ingesta de Shapefiles",
        accent_color=C_ORANGE
    )

    # Izquierda: Tabla exhaustiva de todo lo configurable por capa + preview
    add_textbox(
        slide, 0.45, 1.22, 6.65, 0.28,
        text="Editor Visual por Capa (Modal 'Estilos y Configuración') — 3 Pestañas + Preview",
        font_size=10.2, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 0.45, 1.52, 6.65, 4.10,
        headers=["Pestaña / Función", "Capacidades Específicas del Administrador"],
        rows=[
            ["1. Simbología\n(Simple / SLD)", "Configura color y opacidad de relleno, color/grosor/opacidad de borde, estilo de trazo (Sólida, Punteada, Discontinua) y radio/forma de punto (círculo, cuadrado, triángulo, estrella)."],
            ["1. Simbología\nCategorizada", "Consulta /field-stats en PostgreSQL para extraer valores únicos y asignar color y etiqueta de leyenda individual mediante filtros OGC PropertyIsEqualTo."],
            ["1. Simbología\nCoroplética", "Calcula mínimo/máximo numérico en PostgreSQL y genera rangos graduados de color (PropertyIsGreaterThanOrEqualTo + LessThanOrEqualTo) para mapas temáticos."],
            ["2. Etiquetas\n(TextSymbolizer)", "Activa/desactiva rótulos sobre el mapa, selecciona el campo atributo, tamaño de fuente (8–24 px), color de texto y color de halo con ajuste automático (autoWrap)."],
            ["3. Búsqueda, Alias\ny Descarga", "Edita título amigable y grupo temático; elige campos buscables en WFS; define placeholder; traduce columnas técnicas a alias en español; activa o bloquea la descarga (allow_download)."],
            ["Previsualizar\n(__draft_*)", "Genera un estilo temporal __draft_<id>_<uid> en GeoServer para ver los cambios en el mapa real antes de publicarlos al visor público."],
        ],
        col_widths=[1.50, 5.15],
        header_color=C_PRIMARY, font_size=8.4, header_size=8.8
    )

    # Tarjeta inferior izquierda: Operaciones adicionales de Shapefile
    add_card_box(slide, 0.45, 5.72, 6.65, 1.28, "Ingesta Automatizada de Shapefiles (.zip) sin Programación", C_GREEN, header_h=0.32, title_size=9.8)
    add_rich_bullets(slide, 0.55, 6.08, 6.45, 0.88, [
        ("Autodetección Completa", "Detecta codificación (.cpg / UTF-8 / CP1252 / Latin-1) y sistema de referencia (.prj → 4326 o 32616), reproyectando automáticamente a EPSG:32616."),
        ("Publicación de Punta a Punta", "Crea tabla con índice GIST en PostGIS, asigna SELECT a geoportal_app, registra FeatureType y genera estilo SLD inicial."),
    ], font_size=8.7, title_color=C_GREEN, space_after=2.5)

    # Derecha superior: Pipeline oficial en formato apaisado natural (más grande y legible)
    add_image_fit(
        slide, ASSETS_DIR / "pipeline_shapefile_sld.png",
        7.28, 1.26, 5.60, 3.38,
        caption="Figura oficial: Pipeline de seguridad, carga PostGIS, GeoServer REST y SLD 1.0.0"
    )

    # Derecha inferior: Compilación declarativa SLD 1.0.0
    add_card_box(slide, 7.28, 4.76, 5.60, 2.24, "Compilación Automática de Estilos OGC SLD 1.0.0", C_NAVY, header_h=0.34, title_size=10.0)
    add_rich_bullets(slide, 7.38, 5.18, 5.40, 1.74, [
        ("Cero Edición Manual de XML", "sld_builder.py (con lxml) compila en memoria documentos StyledLayerDescriptor 1.0.0 válidos en UTF-8."),
        ("Flujo Seguro Borrador → Oficial", "Previsualiza con __draft_<id>_<uid> (bloqueado al público en /proxy/wms) y al guardar publica style_<id> como defaultStyle."),
        ("Soporte Multigeometría", "Genera reglas PolygonSymbolizer, LineSymbolizer, PointSymbolizer y TextSymbolizer."),
    ], font_size=9.0, space_after=3.0)


def build_slide_13_comparativa_modos(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 13, "12. Visor vs. Administrador",
        "Comparativa Integral: Modo Visor Público vs. Modo Administrador",
        "Un solo código base unificado con comportamiento diferenciado por sesión, seguridad y capacidades operativas"
    )

    # Izquierda: Tabla comparativa de 10 dimensiones
    add_styled_table(
        slide, 0.45, 1.26, 7.05, 5.74,
        headers=["Criterio / Dimensión", "Modo Visor Público (/)", "Modo Administrador (/admin/)"],
        rows=[
            ["Ruta y Autenticación", "GET / — Acceso ciudadano abierto sin login", "GET /admin/ — Requiere usuario/clave Argon2id"],
            ["Estado Bootstrap JS", "window.__PORTAL_MODE__ = 'public'", "window.__PORTAL_MODE__ = 'supervisor' + CSRF"],
            ["Barra Superior UI", "Navbar institucional + buscador + 9 herramientas", "Agrega #supervisor-bar con semáforo de cambios"],
            ["Gestión de Capas", "Encender/apagar, opacidad y zoom a extensión", "Drag & Drop orden, agregar WMS, editar y quitar"],
            ["Estilos SLD 1.0.0", "Renderiza exclusivamente estilos style_<id>", "Diseña Simple, Categorizada, Coroplética y Etiquetas"],
            ["Estilos Borrador", "Bloqueado en /proxy/wms (HTTP 403)", "Previsualización en vivo con __draft_<id>_<uid>"],
            ["Carga de Cartografía", "No disponible", "Sube Shapefile .zip → PostGIS + GeoServer + SLD"],
            ["Consultas y Popups", "Visualiza fichas con alias amigables en español", "Elige campos buscables WFS y edita alias del popup"],
            ["Descargas GeoJSON/SHP", "Permitido solo en capas con allow_download=true", "Activa o restringe allow_download por cada capa"],
            ["Persistencia y Trazas", "Solo lectura desde caché / BD", "PUT /api/admin/config (v+1) + portal_audit_log"],
        ],
        col_widths=[1.65, 2.55, 2.85],
        header_color=C_NAVY, font_size=8.2, header_size=8.8
    )

    # Derecha superior: Diagrama oficial de secuencia en tamaño óptimo
    add_image_fit(
        slide, ASSETS_DIR / "seq_auth_draft_save.png",
        7.68, 1.26, 5.20, 3.55,
        caption="Figura oficial: Secuencia desde login Argon2id hasta publicación al Visor Público"
    )

    # Derecha inferior: Síntesis de gobernanza y paridad
    add_card_box(slide, 7.68, 4.92, 5.20, 2.08, "Beneficios del Modelo Unificado SSoT", C_PRIMARY, header_h=0.34, title_size=10.0)
    add_rich_bullets(slide, 7.78, 5.34, 5.00, 1.58, [
        ("Paridad WYSIWYG Garantizada", "El supervisor valida exactamente la misma interfaz, escala y simbología que verá el ciudadano."),
        ("Control de Concurrencia (HTTP 409)", "El versionado optimista + pg_advisory_xact_lock impide sobrescribir cambios simultáneos entre dos administradores."),
    ], font_size=9.1, space_after=3.5)


def build_slide_14_seguridad(prs: Presentation) -> None:
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    add_chrome(
        slide, 14, "13. Seguridad de la Plataforma",
        "Seguridad Utilizada: Arquitectura de Defensa en Profundidad",
        "Criptografía moderna, protección contra fuerza bruta, validación de archivos y control estricto de privilegios",
        accent_color=C_GREEN
    )

    # Izquierda: Diagrama de Defensa en Profundidad
    add_image_fit(
        slide, ASSETS_DIR / "security_defense_diagram.png",
        0.45, 1.26, 5.15, 5.74,
        caption="Figura: Modelo de 7 capas de seguridad implementado en el Geoportal INE"
    )

    # Derecha: Matriz detallada de los 7 controles de seguridad verificados en el código
    add_textbox(
        slide, 5.78, 1.24, 7.10, 0.28,
        text="Controles Criptográficos, Defensivos y de Auditoría Verificados en Código",
        font_size=10.4, bold=True, color=C_PRIMARY
    )
    add_styled_table(
        slide, 5.78, 1.54, 7.10, 5.46,
        headers=["Dominio", "Mecanismo Técnico Implementado", "Amenaza Mitigada"],
        rows=[
            ["Criptografía\n(auth.py)", "Argon2id (64 MB RAM, time_cost=2, parallelism=2) en threadpool + DUMMY_HASH constante.", "Craqueo GPU/ASIC y Timing Attacks (enumeración de usuarios)."],
            ["Anti-Fuerza Bruta\n(auth.py)", "Bloqueo automático (Lockout) por 15 minutos tras 5 intentos fallidos persistido en PostgreSQL.", "Ataques de diccionario y fuerza bruta automatizada."],
            ["Sesiones Opacas\n(auth.py / server.py)", "Token de 256 bits (token_urlsafe) hasheado con SHA-256 en BD; cookie HttpOnly, SameSite=Lax; token_version.", "Robo por XSS, exposición de tokens en BD y sesiones obsoletas."],
            ["Anti-CSRF y CORS\n(server.py)", "Validación obligatoria de header X-CSRF-Token en POST/PUT/DELETE/PATCH y CORS restringido.", "Cross-Site Request Forgery (CSRF) y peticiones de orígenes externos."],
            ["Ingesta Segura\n(shapefile_service.py)", "Validación canónica contra Zip Slip, límite 100 MB (Zip Bomb) y sanitize_identifier() SQL.", "Path Traversal, Denegación de Servicio (DoS) e Inyección SQL."],
            ["Gobernanza Proxies\n(server.py)", "/proxy/wms bloquea __draft_* sin sesión (403); /proxy/wfs bloquea descargas si allow_download=False (403).", "Acceso a borradores privados y extracción masiva no autorizada."],
            ["Mínimo Privilegio\n(001_init.sql / db.py)", "Rol geoportal_app limitado a SELECT en public; advisory lock + versión (409) + portal_audit_log JSONB.", "Alteración indebida de tablas espaciales, race conditions y falta de trazabilidad."],
        ],
        col_widths=[1.48, 3.22, 2.40],
        header_color=C_NAVY, font_size=8.4, header_size=8.8
    )


def build_presentation() -> None:
    generate_all_assets()

    prs = Presentation()
    prs.slide_width = Inches(SLIDE_W_IN)
    prs.slide_height = Inches(SLIDE_H_IN)

    builders = [
        build_slide_01_portada,
        build_slide_02_descripcion,
        build_slide_03_objetivos,
        build_slide_04_arquitectura,
        build_slide_05_tecnologia_opensource,
        build_slide_06_base_datos_postgis,
        build_slide_07_servidor_web_despliegue,
        build_slide_08_tiempo_real,
        build_slide_09_modo_visor_exploracion,
        build_slide_10_modo_visor_herramientas,
        build_slide_11_modo_administrador,
        build_slide_12_todo_en_administrador,
        build_slide_13_comparativa_modos,
        build_slide_14_seguridad,
    ]

    for fn in builders:
        fn(prs)

    prs.save(str(OUTPUT_MAIN))
    shutil.copy2(OUTPUT_MAIN, OUTPUT_DOCS)
    print(f"Presentación generada exitosamente ({len(prs.slides)} diapositivas):")
    print(f"  - {OUTPUT_MAIN}")
    print(f"  - {OUTPUT_DOCS}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Constructor de la presentación PowerPoint del Geoportal INE.")
    parser.add_argument("--assets-only", action="store_true", help="Solo extrae y genera las imágenes/diagramas.")
    args = parser.parse_args()

    if args.assets_only:
        generate_all_assets()
    else:
        build_presentation()


if __name__ == "__main__":
    main()
