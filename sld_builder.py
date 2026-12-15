"""Generador de Estilos SLD 1.0.0 utilizando lxml.
Construye documentos StyledLayerDescriptor seguros para GeoServer con soporte para
polígonos, líneas, puntos, etiquetas, simbología simple, categorizada, coroplética y zoom.
"""

from typing import List, Optional
from lxml import etree

from config_schema import LayerItem, LabelConfig, SmartPointLabelsConfig

NSMAP = {
    "sld": "http://www.opengis.net/sld",
    "ogc": "http://www.opengis.net/ogc",
    "xlink": "http://www.w3.org/1999/xlink",
    "xsi": "http://www.w3.org/2001/XMLSchema-instance"
}

SLD_SCHEMA_LOCATION = "http://www.opengis.net/sld StyledLayerDescriptor.xsd"


class SLDValidationError(ValueError):
    """Error estructural en un documento SLD que comprometería el renderizado en GeoServer."""
    pass


_SAFE_SLD_PARSER = etree.XMLParser(resolve_entities=False, no_network=True)


def validate_sld_xml(sld_xml: str, raise_on_error: bool = True) -> List[str]:
    """Valida estructura XML, reglas ElseFilter y TextSymbolizer de un SLD 1.0."""
    errors: List[str] = []
    try:
        doc = etree.fromstring((sld_xml or "").encode("utf-8"), parser=_SAFE_SLD_PARSER)
    except Exception as exc:
        msg = f"XML SLD mal formado: {exc}"
        if raise_on_error:
            raise SLDValidationError(msg) from exc
        return [msg]

    ns = {"sld": "http://www.opengis.net/sld", "ogc": "http://www.opengis.net/ogc"}

    for fts_idx, fts in enumerate(doc.findall(".//sld:FeatureTypeStyle", namespaces=ns)):
        rules = fts.findall("./sld:Rule", namespaces=ns)
        has_else = any(r.find("./sld:ElseFilter", namespaces=ns) is not None for r in rules)
        if has_else:
            for r in rules:
                if r.find(".//sld:TextSymbolizer", namespaces=ns) is not None:
                    errors.append(
                        f"FeatureTypeStyle[{fts_idx}] mezcla <ElseFilter/> con <TextSymbolizer>, lo que anula el respaldo 'Otros'."
                    )
                    break
                if r.find("./sld:ElseFilter", namespaces=ns) is None and r.find("./ogc:Filter", namespaces=ns) is None:
                    errors.append(
                        f"FeatureTypeStyle[{fts_idx}] contiene una regla sin <ogc:Filter> junto a <ElseFilter/>."
                    )
                    break

    for ts_idx, ts in enumerate(doc.findall(".//sld:TextSymbolizer", namespaces=ns)):
        label_el = ts.find("./sld:Label", namespaces=ns)
        if label_el is None:
            errors.append(f"TextSymbolizer[{ts_idx}] no tiene elemento <sld:Label>.")
            continue
        prop_el = label_el.find(".//ogc:PropertyName", namespaces=ns)
        lit_el = label_el.find(".//ogc:Literal", namespaces=ns)
        has_prop = prop_el is not None and bool((prop_el.text or "").strip())
        has_lit = lit_el is not None and bool((lit_el.text or "").strip())
        if not has_prop and not has_lit:
            errors.append(f"TextSymbolizer[{ts_idx}] tiene <sld:Label> vacío sin <ogc:PropertyName>.")

    if errors and raise_on_error:
        raise SLDValidationError("; ".join(errors))
    return errors


def zoom_to_scale_denominator(zoom: int) -> int:
    """Convierte aproximadamente un nivel de zoom Web Mercator a denominador de escala OGC."""
    clamped = max(1, min(22, int(zoom)))
    return max(100, int(round(559082264.0 / (2 ** clamped))))


def label_min_zoom_to_max_scale(min_zoom: int) -> int:
    """Calcula MaxScaleDenominator con margen 1.35x para activar etiquetas exactamente desde min_zoom."""
    return max(100, int(round(zoom_to_scale_denominator(min_zoom) * 1.35)))


def _apply_layer_zoom_bounds(rule_el: etree.Element, layer: LayerItem) -> None:
    """Agrega MinScaleDenominator/MaxScaleDenominator si min_zoom o max_zoom están definidos."""
    if layer.max_zoom is not None:
        min_scale = etree.SubElement(rule_el, "{http://www.opengis.net/sld}MinScaleDenominator")
        min_scale.text = str(zoom_to_scale_denominator(layer.max_zoom))
    if layer.min_zoom is not None:
        max_scale = etree.SubElement(rule_el, "{http://www.opengis.net/sld}MaxScaleDenominator")
        max_scale.text = str(zoom_to_scale_denominator(layer.min_zoom))


def _create_css_param(parent: etree.Element, name: str, value: str) -> etree.Element:
    param = etree.SubElement(parent, "{http://www.opengis.net/sld}CssParameter", name=name)
    param.text = str(value)
    return param


def _create_fill(parent: etree.Element, color: str, opacity: float) -> etree.Element:
    fill = etree.SubElement(parent, "{http://www.opengis.net/sld}Fill")
    _create_css_param(fill, "fill", color)
    if opacity < 1.0:
        _create_css_param(fill, "fill-opacity", f"{opacity:.2f}")
    return fill


def _create_stroke(parent: etree.Element, color: str, width: float, opacity: float, dash: Optional[str] = None) -> etree.Element:
    stroke = etree.SubElement(parent, "{http://www.opengis.net/sld}Stroke")
    _create_css_param(stroke, "stroke", color)
    _create_css_param(stroke, "stroke-width", f"{width:.1f}")
    if opacity < 1.0:
        _create_css_param(stroke, "stroke-opacity", f"{opacity:.2f}")
    if dash:
        _create_css_param(stroke, "stroke-dasharray", dash)
    return stroke


def _add_vendor_option(parent: etree.Element, name: str, value: str) -> etree.Element:
    opt = etree.SubElement(parent, "{http://www.opengis.net/sld}VendorOption", name=name)
    opt.text = str(value)
    return opt


def _create_text_symbolizer(
    parent: etree.Element,
    label_cfg: LabelConfig,
    geometry_type: str = "Polygon",
) -> etree.Element:
    text_sym = etree.SubElement(parent, "{http://www.opengis.net/sld}TextSymbolizer")
    label = etree.SubElement(text_sym, "{http://www.opengis.net/sld}Label")
    prop = etree.SubElement(label, "{http://www.opengis.net/ogc}PropertyName")
    prop.text = label_cfg.attribute

    font = etree.SubElement(text_sym, "{http://www.opengis.net/sld}Font")
    _create_css_param(font, "font-family", "Arial")
    _create_css_param(font, "font-size", str(label_cfg.font_size))
    _create_css_param(font, "font-style", "normal")
    _create_css_param(font, "font-weight", "bold")

    geom_low = (geometry_type or "Polygon").lower()
    placement = etree.SubElement(text_sym, "{http://www.opengis.net/sld}LabelPlacement")
    if "line" in geom_low:
        etree.SubElement(placement, "{http://www.opengis.net/sld}LinePlacement")
        vendor_options = [
            ("followLine", "true"),
            ("group", "yes"),
            ("maxAngleDelta", "30"),
            ("partials", "false"),
        ]
    elif "point" in geom_low:
        pt_pl = etree.SubElement(placement, "{http://www.opengis.net/sld}PointPlacement")
        anchor = etree.SubElement(pt_pl, "{http://www.opengis.net/sld}AnchorPoint")
        etree.SubElement(anchor, "{http://www.opengis.net/sld}AnchorPointX").text = "0.5"
        etree.SubElement(anchor, "{http://www.opengis.net/sld}AnchorPointY").text = "0.0"
        disp = etree.SubElement(pt_pl, "{http://www.opengis.net/sld}Displacement")
        etree.SubElement(disp, "{http://www.opengis.net/sld}DisplacementX").text = "0"
        etree.SubElement(disp, "{http://www.opengis.net/sld}DisplacementY").text = "10"
        vendor_options = [
            ("autoWrap", "60"),
            ("maxDisplacement", "20"),
            ("spaceAround", "6"),
            ("partials", "false"),
        ]
    else:
        pt_pl = etree.SubElement(placement, "{http://www.opengis.net/sld}PointPlacement")
        anchor = etree.SubElement(pt_pl, "{http://www.opengis.net/sld}AnchorPoint")
        etree.SubElement(anchor, "{http://www.opengis.net/sld}AnchorPointX").text = "0.5"
        etree.SubElement(anchor, "{http://www.opengis.net/sld}AnchorPointY").text = "0.5"
        vendor_options = [
            ("group", "yes"),
            ("goodnessOfFit", "0.5"),
            ("autoWrap", "60"),
            ("maxDisplacement", "40"),
            ("partials", "false"),
        ]

    if label_cfg.halo_radius > 0:
        halo = etree.SubElement(text_sym, "{http://www.opengis.net/sld}Halo")
        radius = etree.SubElement(halo, "{http://www.opengis.net/sld}Radius")
        radius.text = f"{label_cfg.halo_radius:.1f}"
        _create_fill(halo, label_cfg.halo_color, 1.0)

    _create_fill(text_sym, label_cfg.font_color, 1.0)

    vendor_options.append(("inclusion", "mapOnly"))
    for vname, vval in vendor_options:
        _add_vendor_option(text_sym, vname, vval)

    return text_sym


def build_sld_for_layer(
    layer: LayerItem,
    style_name: Optional[str] = None,
    smart_point_labels: Optional[SmartPointLabelsConfig] = None,
    resolved_label_attr: Optional[str] = None,
) -> str:
    """Construye un documento SLD 1.0.0 completo en XML válido para una capa dada."""
    sname = style_name or f"style_{layer.id}"
    root = etree.Element(
        "{http://www.opengis.net/sld}StyledLayerDescriptor",
        version="1.0.0",
        nsmap=NSMAP
    )
    root.set("{http://www.w3.org/2001/XMLSchema-instance}schemaLocation", SLD_SCHEMA_LOCATION)

    named_layer = etree.SubElement(root, "{http://www.opengis.net/sld}NamedLayer")
    layer_name = etree.SubElement(named_layer, "{http://www.opengis.net/sld}Name")
    layer_name.text = layer.geoserver_layer

    user_style = etree.SubElement(named_layer, "{http://www.opengis.net/sld}UserStyle")
    name_el = etree.SubElement(user_style, "{http://www.opengis.net/sld}Name")
    name_el.text = sname
    title_el = etree.SubElement(user_style, "{http://www.opengis.net/sld}Title")
    title_el.text = layer.title

    feature_type_style = etree.SubElement(user_style, "{http://www.opengis.net/sld}FeatureTypeStyle")

    geom_type = layer.geometry_type.lower()
    is_polygon = "polygon" in geom_type
    is_line = "line" in geom_type
    is_point = "point" in geom_type

    style = layer.style

    def append_symbolizer_to_rule(rule_el: etree.Element, fill_color: str, fill_opacity: float):
        if is_polygon:
            poly_sym = etree.SubElement(rule_el, "{http://www.opengis.net/sld}PolygonSymbolizer")
            _create_fill(poly_sym, fill_color, fill_opacity)
            _create_stroke(poly_sym, style.stroke_color, style.stroke_width, style.stroke_opacity, style.stroke_dash)
        elif is_line:
            line_sym = etree.SubElement(rule_el, "{http://www.opengis.net/sld}LineSymbolizer")
            _create_stroke(
                line_sym,
                fill_color if style.type != "simple" else style.stroke_color,
                style.stroke_width,
                style.stroke_opacity,
                style.stroke_dash
            )
        elif is_point:
            point_sym = etree.SubElement(rule_el, "{http://www.opengis.net/sld}PointSymbolizer")
            graphic = etree.SubElement(point_sym, "{http://www.opengis.net/sld}Graphic")
            mark = etree.SubElement(graphic, "{http://www.opengis.net/sld}Mark")
            wkn = etree.SubElement(mark, "{http://www.opengis.net/sld}WellKnownName")
            wkn.text = style.point_shape or "circle"
            pt_opacity = 1.0 if style.type != "simple" and fill_opacity <= 0.0 else fill_opacity
            _create_fill(mark, fill_color, pt_opacity)
            _create_stroke(mark, style.stroke_color, style.stroke_width, style.stroke_opacity)
            size = etree.SubElement(graphic, "{http://www.opengis.net/sld}Size")
            size.text = str(int(style.point_radius * 2 if style.point_radius else 12))

    # Caso 1: Clasificación Categorizada
    if style.type == "categorized" and style.attribute and style.categories:
        for idx, cat in enumerate(style.categories):
            rule_el = etree.SubElement(feature_type_style, "{http://www.opengis.net/sld}Rule")
            r_name = etree.SubElement(rule_el, "{http://www.opengis.net/sld}Name")
            r_name.text = f"rule_{idx}"
            r_title = etree.SubElement(rule_el, "{http://www.opengis.net/sld}Title")
            r_title.text = cat.get("label", str(cat.get("value", "")))

            filter_el = etree.SubElement(rule_el, "{http://www.opengis.net/ogc}Filter")
            eq_el = etree.SubElement(filter_el, "{http://www.opengis.net/ogc}PropertyIsEqualTo")
            prop = etree.SubElement(eq_el, "{http://www.opengis.net/ogc}PropertyName")
            prop.text = style.attribute
            lit = etree.SubElement(eq_el, "{http://www.opengis.net/ogc}Literal")
            lit.text = str(cat.get("value", ""))

            _apply_layer_zoom_bounds(rule_el, layer)
            cat_fill = cat.get("fill_color", style.fill_color)
            append_symbolizer_to_rule(rule_el, cat_fill, style.fill_opacity)

        else_rule = etree.SubElement(feature_type_style, "{http://www.opengis.net/sld}Rule")
        er_name = etree.SubElement(else_rule, "{http://www.opengis.net/sld}Name")
        er_name.text = "else_rule"
        er_title = etree.SubElement(else_rule, "{http://www.opengis.net/sld}Title")
        er_title.text = "Otros"
        etree.SubElement(else_rule, "{http://www.opengis.net/sld}ElseFilter")
        _apply_layer_zoom_bounds(else_rule, layer)
        append_symbolizer_to_rule(else_rule, style.fill_color, style.fill_opacity)

    # Caso 2: Clasificación Coroplética / Graduada
    elif style.type == "choropleth" and style.attribute and style.ranges:
        for idx, rng in enumerate(style.ranges):
            rule_el = etree.SubElement(feature_type_style, "{http://www.opengis.net/sld}Rule")
            r_name = etree.SubElement(rule_el, "{http://www.opengis.net/sld}Name")
            r_name.text = f"range_{idx}"
            r_title = etree.SubElement(rule_el, "{http://www.opengis.net/sld}Title")
            r_title.text = rng.get("label", f"{rng.get('min')} - {rng.get('max')}")

            filter_el = etree.SubElement(rule_el, "{http://www.opengis.net/ogc}Filter")
            and_el = etree.SubElement(filter_el, "{http://www.opengis.net/ogc}And")

            gte_el = etree.SubElement(and_el, "{http://www.opengis.net/ogc}PropertyIsGreaterThanOrEqualTo")
            p1 = etree.SubElement(gte_el, "{http://www.opengis.net/ogc}PropertyName")
            p1.text = style.attribute
            l1 = etree.SubElement(gte_el, "{http://www.opengis.net/ogc}Literal")
            l1.text = str(rng.get("min", 0))

            upper_tag = (
                "{http://www.opengis.net/ogc}PropertyIsLessThan"
                if idx < len(style.ranges) - 1
                else "{http://www.opengis.net/ogc}PropertyIsLessThanOrEqualTo"
            )
            lte_el = etree.SubElement(and_el, upper_tag)
            p2 = etree.SubElement(lte_el, "{http://www.opengis.net/ogc}PropertyName")
            p2.text = style.attribute
            l2 = etree.SubElement(lte_el, "{http://www.opengis.net/ogc}Literal")
            l2.text = str(rng.get("max", 0))

            _apply_layer_zoom_bounds(rule_el, layer)
            rng_fill = rng.get("fill_color", style.fill_color)
            append_symbolizer_to_rule(rule_el, rng_fill, style.fill_opacity)

        else_rule = etree.SubElement(feature_type_style, "{http://www.opengis.net/sld}Rule")
        er_name = etree.SubElement(else_rule, "{http://www.opengis.net/sld}Name")
        er_name.text = "else_rule"
        er_title = etree.SubElement(else_rule, "{http://www.opengis.net/sld}Title")
        er_title.text = "Sin rango"
        etree.SubElement(else_rule, "{http://www.opengis.net/sld}ElseFilter")
        _apply_layer_zoom_bounds(else_rule, layer)
        append_symbolizer_to_rule(else_rule, style.fill_color, style.fill_opacity)

    # Caso 3: Simbología Simple
    else:
        rule_el = etree.SubElement(feature_type_style, "{http://www.opengis.net/sld}Rule")
        r_name = etree.SubElement(rule_el, "{http://www.opengis.net/sld}Name")
        r_name.text = "default_rule"
        r_title = etree.SubElement(rule_el, "{http://www.opengis.net/sld}Title")
        r_title.text = layer.title

        _apply_layer_zoom_bounds(rule_el, layer)
        append_symbolizer_to_rule(rule_el, style.fill_color, style.fill_opacity)

    # Regla de Etiquetas en su propio FeatureTypeStyle (no invalida ElseFilter y dibuja etiquetas encima)
    effective_labels: Optional[LabelConfig] = None
    if layer.labels and layer.labels.enabled and (layer.labels.attribute or "").strip():
        effective_labels = layer.labels
    elif (
        is_point
        and smart_point_labels is not None
        and smart_point_labels.enabled
        and (resolved_label_attr or "").strip()
    ):
        effective_labels = LabelConfig(
            enabled=True,
            attribute=resolved_label_attr.strip(),
            font_size=smart_point_labels.font_size,
            font_color=smart_point_labels.font_color,
            halo_color=smart_point_labels.halo_color,
            halo_radius=smart_point_labels.halo_radius,
            max_scale=label_min_zoom_to_max_scale(smart_point_labels.min_zoom),
        )

    if effective_labels is not None:
        label_fts = etree.SubElement(user_style, "{http://www.opengis.net/sld}FeatureTypeStyle")
        lbl_rule = etree.SubElement(label_fts, "{http://www.opengis.net/sld}Rule")
        lbl_name = etree.SubElement(lbl_rule, "{http://www.opengis.net/sld}Name")
        lbl_name.text = "labels_rule"

        layer_min_scale = zoom_to_scale_denominator(layer.max_zoom) if layer.max_zoom is not None else None
        layer_max_scale = zoom_to_scale_denominator(layer.min_zoom) if layer.min_zoom is not None else None

        min_scale_candidates = [s for s in (effective_labels.min_scale, layer_min_scale) if s is not None]
        if min_scale_candidates:
            min_scale_el = etree.SubElement(lbl_rule, "{http://www.opengis.net/sld}MinScaleDenominator")
            min_scale_el.text = str(max(min_scale_candidates))

        lbl_max_scale = effective_labels.max_scale
        if lbl_max_scale is None and effective_labels.min_zoom is not None:
            lbl_max_scale = label_min_zoom_to_max_scale(effective_labels.min_zoom)
        max_scale_candidates = [s for s in (lbl_max_scale, layer_max_scale) if s is not None]
        if max_scale_candidates:
            max_scale_el = etree.SubElement(lbl_rule, "{http://www.opengis.net/sld}MaxScaleDenominator")
            max_scale_el.text = str(min(max_scale_candidates))

        _create_text_symbolizer(lbl_rule, effective_labels, layer.geometry_type)

    xml_str = etree.tostring(root, pretty_print=True, xml_declaration=True, encoding="UTF-8").decode("utf-8")
    validate_sld_xml(xml_str, raise_on_error=True)
    return xml_str
