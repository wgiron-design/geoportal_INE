"""Motor Cartográfico Nativo WMS sobre PostGIS + Pillow.
Genera teselas PNG RGBA anti-aliased (GetMap) y gráficos de leyenda (GetLegendGraphic)
directamente desde PostGIS cuando GeoServer no está accesible o devuelve error.
Soporta EPSG:3857, EPSG:4326, EPSG:32616, simbología simple/categorizada/coroplética,
huecos en polígonos, trazos punteados, formas de marcador y etiquetas con halo.
"""

import asyncio
import io
import json
import logging
import math
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import asyncpg
from PIL import Image, ImageDraw, ImageFont

from config_schema import LabelConfig, LayerItem, PortalConfig, StyleRule
import sld_builder
import spatial_service

logger = logging.getLogger("geoportal.wms_renderer")

FONT_CANDIDATES = [
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
    Path("C:/Windows/Fonts/segoeuib.ttf"),
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("C:/Windows/Fonts/segoeui.ttf"),
    Path("C:/Windows/Fonts/arial.ttf"),
]


def _load_font(size: int) -> ImageFont.ImageFont:
    for fpath in FONT_CANDIDATES:
        if fpath.exists():
            try:
                return ImageFont.truetype(str(fpath), size=size)
            except Exception:
                continue
    return ImageFont.load_default()


def _parse_hex_rgba(hex_color: str, opacity: float = 1.0) -> Tuple[int, int, int, int]:
    s = (hex_color or "#1976D2").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(c * 2 for c in s)
    if len(s) != 6:
        return (25, 118, 210, max(0, min(255, int(round(opacity * 255)))))
    try:
        r = int(s[0:2], 16)
        g = int(s[2:4], 16)
        b = int(s[4:6], 16)
    except ValueError:
        r, g, b = 25, 118, 210
    a = max(0, min(255, int(round(max(0.0, min(1.0, opacity)) * 255))))
    return (r, g, b, a)


def _parse_bbox_and_srid(params_lower: Dict[str, str]) -> Tuple[int, float, float, float, float]:
    crs_raw = (params_lower.get("crs") or params_lower.get("srs") or "EPSG:3857").strip().upper()
    bbox_raw = params_lower.get("bbox", "")
    parts = [float(x) for x in bbox_raw.split(",") if x.strip()]
    if len(parts) != 4:
        raise ValueError("Parámetro BBOX inválido o ausente.")

    b0, b1, b2, b3 = parts
    if "3857" in crs_raw or "900913" in crs_raw:
        return 3857, b0, b1, b2, b3
    if "32616" in crs_raw:
        return 32616, b0, b1, b2, b3

    # EPSG:4326 en WMS 1.3.0 suele enviar lat,lon (ej: 13.7,-92.3,17.9,-88.2)
    version = params_lower.get("version", "1.3.0")
    is_130_latlon = (
        "crs" in params_lower
        and version.startswith("1.3")
        and -90.0 <= b0 <= 90.0
        and -90.0 <= b2 <= 90.0
        and (b1 < -30.0 or b3 < -30.0 or abs(b1) > 90.0 or abs(b3) > 90.0)
    )
    if is_130_latlon:
        return 4326, b1, b0, b3, b2
    return 4326, b0, b1, b2, b3


def _resolve_feature_fill_color(style: StyleRule, sval: Any) -> str:
    if style.type == "categorized" and style.categories:
        s_str = "" if sval is None else str(sval).strip()
        for cat in style.categories:
            if str(cat.get("value", "")).strip() == s_str:
                return cat.get("fill_color", style.fill_color)
        return style.fill_color

    if style.type == "choropleth" and style.ranges:
        try:
            num = float(sval)
        except (TypeError, ValueError):
            return style.fill_color
        last_idx = len(style.ranges) - 1
        for idx, rng in enumerate(style.ranges):
            rmin = float(rng.get("min", float("-inf")))
            rmax = float(rng.get("max", float("inf")))
            in_range = (rmin <= num <= rmax) if idx == last_idx else (rmin <= num < rmax)
            if in_range:
                return rng.get("fill_color", style.fill_color)
        return style.fill_color

    return style.fill_color


def _draw_dashed_polyline(
    draw: ImageDraw.ImageDraw,
    pts: List[Tuple[float, float]],
    color: Tuple[int, int, int, int],
    width: int,
    dash_pattern: Optional[str],
) -> None:
    if len(pts) < 2:
        return
    if not dash_pattern:
        draw.line(pts, fill=color, width=width, joint="curve")
        return

    try:
        segs = [max(2.0, float(x) * 2.0) for x in dash_pattern.replace(",", " ").split() if x.strip()]
    except ValueError:
        segs = []
    if not segs:
        draw.line(pts, fill=color, width=width, joint="curve")
        return
    if len(segs) % 2 == 1:
        segs = segs * 2

    pat_idx = 0
    rem = segs[0]
    drawing = True

    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        dx = x1 - x0
        dy = y1 - y0
        seg_len = math.hypot(dx, dy)
        if seg_len <= 0.01:
            continue
        ux, uy = dx / seg_len, dy / seg_len
        pos = 0.0
        while pos < seg_len:
            step = min(rem, seg_len - pos)
            nx = x0 + ux * (pos + step)
            ny = y0 + uy * (pos + step)
            if drawing:
                draw.line([(x0 + ux * pos, y0 + uy * pos), (nx, ny)], fill=color, width=width)
            pos += step
            rem -= step
            if rem <= 1e-4:
                pat_idx = (pat_idx + 1) % len(segs)
                rem = segs[pat_idx]
                drawing = not drawing


def _draw_point_marker(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    shape_name: str,
    fill_rgba: Tuple[int, int, int, int],
    stroke_rgba: Tuple[int, int, int, int],
    stroke_w: int,
) -> None:
    r = max(2.0, radius)
    s = (shape_name or "circle").lower()
    if s == "square":
        draw.rectangle([cx - r, cy - r, cx + r, cy + r], fill=fill_rgba, outline=stroke_rgba, width=stroke_w)
    elif s == "triangle":
        pts = [(cx, cy - r * 1.15), (cx + r * 1.05, cy + r * 0.85), (cx - r * 1.05, cy + r * 0.85)]
        draw.polygon(pts, fill=fill_rgba, outline=stroke_rgba, width=stroke_w)
    elif s == "star":
        pts = []
        for i in range(10):
            ang = -math.pi / 2 + i * (math.pi / 5)
            rad = r * 1.2 if i % 2 == 0 else r * 0.5
            pts.append((cx + math.cos(ang) * rad, cy + math.sin(ang) * rad))
        draw.polygon(pts, fill=fill_rgba, outline=stroke_rgba, width=stroke_w)
    else:
        draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=fill_rgba, outline=stroke_rgba, width=stroke_w)


def _render_layers_pillow_sync(
    width: int,
    height: int,
    minx: float,
    miny: float,
    maxx: float,
    maxy: float,
    rendered_batches: List[Tuple[LayerItem, List[Dict[str, Any]]]],
) -> bytes:
    """Renderiza tesela PNG RGBA con supersampling 2x en hilo separado."""
    scale = 2
    w2 = width * scale
    h2 = height * scale
    span_x = max(1e-9, maxx - minx)
    span_y = max(1e-9, maxy - miny)

    def to_px(x: float, y: float) -> Tuple[float, float]:
        return ((x - minx) / span_x * w2, (maxy - y) / span_y * h2)

    canvas = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
    placed_label_boxes: List[Tuple[float, float, float, float]] = []

    for layer, rows in rendered_batches:
        if not rows:
            continue
        style = layer.style
        layer_img = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        draw = ImageDraw.Draw(layer_img, "RGBA")

        stroke_w = max(1, int(round((style.stroke_width or 1.5) * scale)))
        stroke_rgba = _parse_hex_rgba(style.stroke_color, style.stroke_opacity)
        fill_op = style.fill_opacity if style.fill_opacity is not None else 0.4
        if style.type != "simple" and "point" in layer.geometry_type.lower() and fill_op <= 0.0:
            fill_op = 1.0

        for row in rows:
            geom_json = row.get("_g")
            if not geom_json:
                continue
            geom = json.loads(geom_json)
            gtype = geom.get("type", "")
            coords = geom.get("coordinates")
            if not coords:
                continue

            fill_hex = _resolve_feature_fill_color(style, row.get("_sval"))
            fill_rgba = _parse_hex_rgba(fill_hex, fill_op)

            if gtype == "Point":
                px, py = to_px(coords[0], coords[1])
                _draw_point_marker(
                    draw, px, py,
                    (style.point_radius or 6.0) * scale,
                    style.point_shape or "circle",
                    fill_rgba, stroke_rgba, stroke_w,
                )
            elif gtype == "MultiPoint":
                for pt in coords:
                    px, py = to_px(pt[0], pt[1])
                    _draw_point_marker(
                        draw, px, py,
                        (style.point_radius or 6.0) * scale,
                        style.point_shape or "circle",
                        fill_rgba, stroke_rgba, stroke_w,
                    )
            elif gtype == "LineString":
                line_rgba = _parse_hex_rgba(fill_hex if style.type != "simple" else style.stroke_color, style.stroke_opacity)
                pts = [to_px(c[0], c[1]) for c in coords]
                _draw_dashed_polyline(draw, pts, line_rgba, stroke_w, style.stroke_dash)
            elif gtype == "MultiLineString":
                line_rgba = _parse_hex_rgba(fill_hex if style.type != "simple" else style.stroke_color, style.stroke_opacity)
                for part in coords:
                    pts = [to_px(c[0], c[1]) for c in part]
                    _draw_dashed_polyline(draw, pts, line_rgba, stroke_w, style.stroke_dash)
            elif gtype in ("Polygon", "MultiPolygon"):
                polys = [coords] if gtype == "Polygon" else coords
                for poly_rings in polys:
                    if not poly_rings:
                        continue
                    ext_pts = [to_px(c[0], c[1]) for c in poly_rings[0]]
                    if len(ext_pts) < 3:
                        continue
                    if fill_rgba[3] > 0:
                        if len(poly_rings) == 1:
                            draw.polygon(ext_pts, fill=fill_rgba)
                        else:
                            # Máscara para preservar huecos internos del polígono
                            mask = Image.new("L", (w2, h2), 0)
                            mdraw = ImageDraw.Draw(mask)
                            mdraw.polygon(ext_pts, fill=255)
                            for hole in poly_rings[1:]:
                                hole_pts = [to_px(c[0], c[1]) for c in hole]
                                if len(hole_pts) >= 3:
                                    mdraw.polygon(hole_pts, fill=0)
                            fill_patch = Image.new("RGBA", (w2, h2), fill_rgba)
                            layer_img.paste(fill_patch, (0, 0), mask)
                    if stroke_rgba[3] > 0:
                        for ring in poly_rings:
                            r_pts = [to_px(c[0], c[1]) for c in ring]
                            if len(r_pts) >= 2:
                                _draw_dashed_polyline(draw, r_pts, stroke_rgba, stroke_w, style.stroke_dash)

        # Etiquetas (solo dentro de la tesela sin padding para evitar duplicados)
        lbl_cfg = layer.labels
        if lbl_cfg and lbl_cfg.enabled and lbl_cfg.attribute:
            font = _load_font(max(12, int((lbl_cfg.font_size or 11) * scale)))
            text_rgba = _parse_hex_rgba(lbl_cfg.font_color, 1.0)
            halo_rgba = _parse_hex_rgba(lbl_cfg.halo_color, 1.0)
            halo_w = max(2, int(round((lbl_cfg.halo_radius or 1.5) * scale)))

            for row in rows:
                if len(placed_label_boxes) >= 48:
                    break
                lval = row.get("_lval")
                lx = row.get("_lx")
                ly = row.get("_ly")
                if not lval or lx is None or ly is None:
                    continue
                px, py = to_px(float(lx), float(ly))
                if not (0.0 <= px <= w2 and 0.0 <= py <= h2):
                    continue
                text_str = str(lval).strip()
                if not text_str:
                    continue
                bbox = draw.textbbox((px, py), text_str, font=font, anchor="mm")
                pad = 6
                cand = (bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad)
                if any(
                    not (cand[2] < b[0] or cand[0] > b[2] or cand[3] < b[1] or cand[1] > b[3])
                    for b in placed_label_boxes
                ):
                    continue
                placed_label_boxes.append(cand)
                draw.text(
                    (px, py),
                    text_str,
                    font=font,
                    fill=text_rgba,
                    anchor="mm",
                    stroke_width=halo_w,
                    stroke_fill=halo_rgba,
                )

        canvas = Image.alpha_composite(canvas, layer_img)

    out_img = canvas.resize((width, height), resample=Image.Resampling.BILINEAR)
    buf = io.BytesIO()
    out_img.save(buf, format="PNG")
    return buf.getvalue()


async def render_wms_getmap(
    conn: asyncpg.Connection,
    cfg: PortalConfig,
    params_lower: Dict[str, str],
    draft_styles_cache: Optional[Dict[str, LayerItem]] = None,
) -> bytes:
    """Consulta las geometrías en PostGIS dentro del BBOX y devuelve una tesela PNG."""
    width = max(16, min(1024, int(params_lower.get("width", "256"))))
    height = max(16, min(1024, int(params_lower.get("height", "256"))))
    srid, minx, miny, maxx, maxy = _parse_bbox_and_srid(params_lower)

    layers_param = params_lower.get("layers", "")
    styles_param = params_lower.get("styles", "") or params_lower.get("style", "")
    req_layers = [x.strip() for x in layers_param.split(",") if x.strip()]
    req_styles = [x.strip() for x in styles_param.split(",")]

    rx = (maxx - minx) / max(1, width)
    ry = (maxy - miny) / max(1, height)
    pad_x = rx * 14.0
    pad_y = ry * 14.0
    simplify_tol = min(rx, ry) * 0.55

    # Estimar nivel de zoom aproximado para respetar min_zoom/max_zoom en todos los SRID
    approx_zoom = None
    span_x_bbox = maxx - minx
    if span_x_bbox > 0:
        if srid == 4326:
            approx_zoom = math.log2((360.0 * (width / 256.0)) / span_x_bbox)
        else:
            world_m = 40075016.68557849
            approx_zoom = math.log2((world_m * (width / 256.0)) / span_x_bbox)

    batches: List[Tuple[LayerItem, List[Dict[str, Any]]]] = []
    for idx, raw_layer in enumerate(req_layers):
        simple_name = raw_layer.split(":")[-1].strip().lower()
        req_style = req_styles[idx] if idx < len(req_styles) else ""

        layer_cfg = None
        if req_style and draft_styles_cache and req_style in draft_styles_cache:
            layer_cfg = draft_styles_cache[req_style]
        else:
            layer_cfg = next(
                (
                    l for l in cfg.layers
                    if l.id.lower() == simple_name or l.geoserver_layer.split(":")[-1].lower() == simple_name
                ),
                None,
            )

        if layer_cfg is None:
            try:
                table_name = spatial_service.validate_identifier(simple_name)
                cols = await spatial_service.get_table_columns(conn, table_name)
                if "geom" not in cols:
                    continue
                layer_cfg = LayerItem(
                    id=table_name,
                    title=table_name.title(),
                    geoserver_layer=f"INE:{table_name}",
                )
            except Exception:
                continue

        if approx_zoom is not None:
            if layer_cfg.min_zoom is not None and approx_zoom < (layer_cfg.min_zoom - 0.5):
                continue
            if layer_cfg.max_zoom is not None and approx_zoom > (layer_cfg.max_zoom + 0.5):
                continue

        try:
            table_name = spatial_service.validate_identifier(layer_cfg.geoserver_layer)
            cols = await spatial_service.get_table_columns(conn, table_name)
            if "geom" not in cols:
                continue

            extra_cols = []
            st = layer_cfg.style
            if st.type in ("categorized", "choropleth") and st.attribute and st.attribute in cols:
                extra_cols.append(f'"{st.attribute}" AS _sval')

            effective_lbl = layer_cfg.labels
            is_point_layer = "point" in (layer_cfg.geometry_type or "").lower()
            smart_cfg = getattr(cfg, "smart_point_labels", None)
            if not (effective_lbl and effective_lbl.enabled and (effective_lbl.attribute or "").strip()):
                if is_point_layer and smart_cfg and smart_cfg.enabled:
                    smart_attr = spatial_service.resolve_smart_label_attribute(layer_cfg, cols)
                    if smart_attr:
                        effective_lbl = LabelConfig(
                            enabled=True,
                            attribute=smart_attr,
                            font_size=smart_cfg.font_size,
                            font_color=smart_cfg.font_color,
                            halo_color=smart_cfg.halo_color,
                            halo_radius=smart_cfg.halo_radius,
                            min_zoom=smart_cfg.min_zoom,
                            max_scale=sld_builder.label_min_zoom_to_max_scale(smart_cfg.min_zoom),
                        )

            draw_labels = False
            if effective_lbl and effective_lbl.enabled and effective_lbl.attribute and effective_lbl.attribute in cols:
                draw_labels = True
                if approx_zoom is not None:
                    approx_scale = 559082264.0 / (2 ** approx_zoom)
                    if effective_lbl.min_zoom is not None and approx_zoom < (effective_lbl.min_zoom - 0.35):
                        draw_labels = False
                    elif effective_lbl.max_scale is not None and approx_scale > effective_lbl.max_scale:
                        draw_labels = False
                    elif effective_lbl.min_scale is not None and approx_scale < effective_lbl.min_scale:
                        draw_labels = False

            if draw_labels:
                extra_cols.append(f'CAST("{effective_lbl.attribute}" AS TEXT) AS _lval')
                extra_cols.append(f"ST_X(ST_Transform(ST_PointOnSurface(geom), {srid})) AS _lx")
                extra_cols.append(f"ST_Y(ST_Transform(ST_PointOnSurface(geom), {srid})) AS _ly")
                render_layer = layer_cfg.model_copy(update={"labels": effective_lbl})
            else:
                render_layer = layer_cfg.model_copy(update={"labels": LabelConfig(enabled=False)})

            extra_sql = (", " + ", ".join(extra_cols)) if extra_cols else ""
            table_srid = await conn.fetchval(
                "SELECT COALESCE(NULLIF(Find_SRID('public', $1, 'geom'), 0), 32616)",
                table_name,
            ) or 32616
            sql = f"""
                WITH env AS (
                    SELECT ST_Transform(ST_MakeEnvelope($1, $2, $3, $4, $5), {int(table_srid)}) AS g
                )
                SELECT ST_AsGeoJSON(
                    CASE
                        WHEN GeometryType(geom) IN ('POINT', 'MULTIPOINT')
                        THEN ST_Transform(geom, $5)
                        ELSE ST_SimplifyPreserveTopology(ST_Transform(geom, $5), $6)
                    END
                ) AS _g{extra_sql}
                FROM public."{table_name}", env
                WHERE geom IS NOT NULL AND geom && env.g
                LIMIT 35000
            """
            rows = await conn.fetch(
                sql,
                minx - pad_x,
                miny - pad_y,
                maxx + pad_x,
                maxy + pad_y,
                srid,
                simplify_tol,
            )
            batches.append((render_layer, [dict(r) for r in rows]))
        except Exception as exc:
            logger.warning("Error renderizando WMS PostGIS para capa %s: %s", layer_cfg.id, exc)

    return await asyncio.to_thread(
        _render_layers_pillow_sync, width, height, minx, miny, maxx, maxy, batches
    )


def _render_legend_pillow_sync(layer: LayerItem) -> bytes:
    """Genera una imagen PNG limpia de leyenda para simbología simple, categorizada o coroplética."""
    style = layer.style
    entries: List[Tuple[str, str]] = []
    if style.type == "categorized" and style.categories:
        for cat in style.categories:
            entries.append((cat.get("fill_color", style.fill_color), str(cat.get("label") or cat.get("value") or "")))
    elif style.type == "choropleth" and style.ranges:
        for rng in style.ranges:
            lbl = rng.get("label") or f"{rng.get('min')} - {rng.get('max')}"
            entries.append((rng.get("fill_color", style.fill_color), str(lbl)))
    else:
        col = style.stroke_color if "line" in layer.geometry_type.lower() else style.fill_color
        entries.append((col, layer.title))

    font = _load_font(12)
    row_h = 24
    padding = 8
    tmp_img = Image.new("RGBA", (1, 1))
    tmp_draw = ImageDraw.Draw(tmp_img)
    max_text_w = max(
        (tmp_draw.textlength(lbl[:48], font=font) for _, lbl in entries),
        default=120,
    )
    img_w = max(240, min(380, int(round(48 + max_text_w))))
    img_h = max(36, padding * 2 + row_h * len(entries))
    img = Image.new("RGBA", (img_w, img_h), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")

    stroke_rgba = _parse_hex_rgba(style.stroke_color, 1.0)
    gtype = layer.geometry_type.lower()

    for idx, (col_hex, label) in enumerate(entries):
        y = padding + idx * row_h
        fill_rgba = _parse_hex_rgba(col_hex, max(0.65, style.fill_opacity or 0.8))
        if "line" in gtype:
            draw.line([(10, y + 10), (30, y + 10)], fill=_parse_hex_rgba(col_hex, 1.0), width=3)
        elif "point" in gtype:
            _draw_point_marker(draw, 20, y + 10, 6.0, style.point_shape or "circle", fill_rgba, stroke_rgba, 1)
        else:
            draw.rectangle([10, y + 3, 30, y + 17], fill=fill_rgba, outline=stroke_rgba, width=1)
        draw.text((38, y + 10), label[:48], font=font, fill=(15, 23, 42, 255), anchor="lm")

    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


async def render_wms_legend(
    cfg: PortalConfig,
    params_lower: Dict[str, str],
    draft_styles_cache: Optional[Dict[str, LayerItem]] = None,
) -> bytes:
    """Genera el PNG de leyenda para GetLegendGraphic."""
    raw_layer = (params_lower.get("layer") or params_lower.get("layers") or "").split(":")[-1].strip().lower()
    req_style = (params_lower.get("style") or params_lower.get("styles") or "").strip()

    layer_cfg = None
    if req_style and draft_styles_cache and req_style in draft_styles_cache:
        layer_cfg = draft_styles_cache[req_style]
    else:
        layer_cfg = next(
            (l for l in cfg.layers if l.id.lower() == raw_layer or l.geoserver_layer.split(":")[-1].lower() == raw_layer),
            None,
        )
    if layer_cfg is None:
        layer_cfg = LayerItem(id=raw_layer or "capa", title=raw_layer or "Capa", geoserver_layer=f"INE:{raw_layer or 'capa'}")

    return await asyncio.to_thread(_render_legend_pillow_sync, layer_cfg)
