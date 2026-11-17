/**
 * config.js — Configuración central del Geoportal INE
 * =====================================================
 * Centraliza todos los parámetros de conexión a GeoServer, la vista
 * inicial del mapa y las utilidades de persistencia (localStorage)
 * compartidas entre el geoportal público y el panel de administración.
 *
 * ARQUITECTURA DE PROXY (solución CORS):
 *   El servidor proxy_server.py corre en puerto 3000 y reenvía
 *   (únicamente bajo lista blanca hacia localhost:8080):
 *     /proxy/wms  →  http://localhost:8080/geoserver/INE/wms
 *     /proxy/wfs  →  http://localhost:8080/geoserver/INE/wfs
 *
 * Capas confirmadas en GeoServer (WFS DescribeFeatureType / GetCapabilities):
 *   INE:departamentos_16  →  polygon  (campo: departamen)
 *   INE:municipios_16     →  polygon  (campo: municipio)
 *   INE:rios_16           →  line     (campo: nombre)
 *   INE:poblados_16       →  point    (campo: lugar_pobl)
 */

'use strict';

/* ──────────────────────────────────────────────────────────────
   VISTA INICIAL Y EXTENT DEL MAPA (constante única)
   Basada en el Bounding Box oficial de Departamentos (INE:departamentos_16)
   obtenido de GeoServer WMS GetCapabilities:
     [-92.346012, 13.702831] → [-88.065637, 18.496952]
────────────────────────────────────────────────────────────── */
const MAP_INITIAL_VIEW = {
  center:  [16.10, -90.21],
  zoom:    7,
  minZoom: 2,
  maxZoom: 19,
  bounds: [
    [13.702831337131915, -92.34601202171598],
    [18.49695173393944,  -88.06563726681104],
  ],
};

/* ──────────────────────────────────────────────────────────────
   PARÁMETROS DE CONEXIÓN GEOSERVER
────────────────────────────────────────────────────────────── */
const GEOSERVER_CONFIG = {
  wmsUrl:        '/proxy/wms',
  wfsUrl:        '/proxy/wfs',
  wmsUrlReal:    'http://localhost:8080/geoserver/INE/wms',
  wfsUrlReal:    'http://localhost:8080/geoserver/INE/wfs',
  workspace:     'INE',
  adminUrl:      'http://localhost:8080/geoserver/web/',
  wmsVersion:    '1.3.0',
  wfsVersion:    '2.0.0',
  defaultFormat: 'image/png',
};

/* ──────────────────────────────────────────────────────────────
   CAPAS CONOCIDAS DE GEOSERVER
   CRS nativo: EPSG:32616 (UTM zona 16N)
   Estado inicial por defecto: solo Departamentos y Municipios activas.
────────────────────────────────────────────────────────────── */
const KNOWN_LAYERS = {
  'INE:departamentos_16': {
    geomType:       'polygon',
    title:          'Departamentos 2016',
    bbox:           [-92.346012, 13.702831, -88.065637, 18.496952],
    defaultVisible: true,
    searchField:    'departamen',
    defaultStyle:   {
      stroke:      '#e41a1c',
      strokeWidth: 3,
      fill:        '#e41a1c',
      fillOpacity: 0,
      labelField:  'departamen',
    },
  },
  'INE:municipios_16': {
    geomType:       'polygon',
    title:          'Municipios 2016',
    bbox:           [-92.346050, 13.703001, -88.065638, 18.496952],
    defaultVisible: true,
    searchField:    'municipio',
    defaultStyle:   {
      stroke:      '#ef8500',
      strokeWidth: 1.5,
      fill:        '#ef8500',
      fillOpacity: 0,
    },
  },
  'INE:rios_16': {
    geomType:       'line',
    title:          'Ríos 2016',
    bbox:           [-92.326538, 13.703872, -88.210578, 17.851067],
    defaultVisible: false,
    searchField:    'nombre',
    defaultStyle:   {
      stroke:      '#1169f7',
      strokeWidth: 1.5,
    },
  },
  'INE:poblados_16': {
    geomType:       'point',
    title:          'Poblados 2016',
    bbox:           [-92.305056, 13.714857, -88.241504, 17.809019],
    defaultVisible: false,
    searchField:    'lugar_pobl',
    defaultStyle:   {
      fill:        '#beb297',
      stroke:      '#232323',
      strokeWidth: 0.5,
      size:        5,
    },
  },
};

/* ──────────────────────────────────────────────────────────────
   CLAVE DE ADMIN (NO MODIFICAR — compartida con admin/index.html)
────────────────────────────────────────────────────────────── */
const LS_KEY = 'geoportal_ine_layers_config';

function getLayersConfig() {
  try {
    const raw = localStorage.getItem(LS_KEY);
    if (!raw) return {};
    const parsed = JSON.parse(raw);
    return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
  } catch (e) {
    console.warn('[config] Error leyendo localStorage admin:', e);
    return {};
  }
}

function saveLayersConfig(config) {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(config));
  } catch (e) {
    console.error('[config] Error guardando en localStorage admin:', e);
    throw e;
  }
}

function isLayerEnabled(layerName) {
  const config = getLayersConfig();
  return config[layerName]?.enabled === true;
}

/* ──────────────────────────────────────────────────────────────
   PERSISTENCIA DE ESTADO DEL VISOR (geoportal:capas:v1)
   Valida esquema estricto y ofrece fallback seguro ante corrupción.
────────────────────────────────────────────────────────────── */
const PORTAL_STATE_KEY = 'geoportal:capas:v1';
const HEX_COLOR_RE = /^#[0-9a-fA-F]{6}$/;

function isValidHexColor(val) {
  return typeof val === 'string' && HEX_COLOR_RE.test(val.trim());
}

function _clampNumber(val, min, max, fallback) {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

function _sanitizeStylePatch(patch) {
  if (!patch || typeof patch !== 'object' || Array.isArray(patch)) return null;
  const out = {};
  if (isValidHexColor(patch.stroke)) out.stroke = patch.stroke.trim();
  if (isValidHexColor(patch.fill))   out.fill   = patch.fill.trim();
  if (patch.fillOpacity !== undefined) {
    out.fillOpacity = _clampNumber(patch.fillOpacity, 0, 1, 0.25);
  }
  if (patch.weight !== undefined) {
    out.weight = _clampNumber(patch.weight, 0.5, 10, 2);
  }
  if (patch.size !== undefined) {
    out.size = _clampNumber(patch.size, 2, 20, 5);
  }
  if (typeof patch.cssFilter === 'string' && patch.cssFilter.length < 120) {
    out.cssFilter = patch.cssFilter;
  }
  return Object.keys(out).length > 0 ? out : null;
}

function _defaultPortalState() {
  return {
    version:        1,
    basemap:        'osm',
    basemapOpacity: 1,
    wmsOrder:       [],
    wms:            {},
    local:          {},
  };
}

/**
 * Lee y valida geoportal:capas:v1 desde localStorage.
 * Si el JSON está corrupto o tiene estructura inválida, devuelve estado por defecto.
 */
function loadPortalState() {
  const fallback = _defaultPortalState();
  try {
    const raw = localStorage.getItem(PORTAL_STATE_KEY);
    if (!raw) return fallback;
    const data = JSON.parse(raw);
    if (!data || typeof data !== 'object' || Array.isArray(data) || data.version !== 1) {
      return fallback;
    }

    const validBasemaps = ['osm', 'satellite', 'dark', 'topo'];
    const result = _defaultPortalState();
    result.basemap = validBasemaps.includes(data.basemap) ? data.basemap : 'osm';
    result.basemapOpacity = _clampNumber(data.basemapOpacity, 0, 1, 1);

    if (Array.isArray(data.wmsOrder)) {
      result.wmsOrder = data.wmsOrder.filter(x => typeof x === 'string' && x.length > 0 && x.length < 120);
    }

    if (data.wms && typeof data.wms === 'object' && !Array.isArray(data.wms)) {
      for (const [k, v] of Object.entries(data.wms)) {
        if (!v || typeof v !== 'object' || Array.isArray(v)) continue;
        result.wms[k] = {
          visible:     typeof v.visible === 'boolean' ? v.visible : undefined,
          opacity:     v.opacity !== undefined ? _clampNumber(v.opacity, 0, 1, 1) : 1,
          styleName:   typeof v.styleName === 'string' ? v.styleName : null,
          customStyle: _sanitizeStylePatch(v.customStyle),
        };
      }
    }

    if (data.local && typeof data.local === 'object' && !Array.isArray(data.local)) {
      for (const [k, v] of Object.entries(data.local)) {
        if (!v || typeof v !== 'object' || Array.isArray(v)) continue;
        result.local[k] = {
          visible:     typeof v.visible === 'boolean' ? v.visible : false,
          opacity:     v.opacity !== undefined ? _clampNumber(v.opacity, 0, 1, 1) : 1,
          customStyle: _sanitizeStylePatch(v.customStyle),
        };
      }
    }

    return result;
  } catch (e) {
    console.warn('[config] localStorage geoportal:capas:v1 corrupto, usando fallback:', e);
    return fallback;
  }
}

function savePortalState(stateObj) {
  try {
    const payload = {
      version:        1,
      basemap:        stateObj.basemap || 'osm',
      basemapOpacity: _clampNumber(stateObj.basemapOpacity, 0, 1, 1),
      wmsOrder:       Array.isArray(stateObj.wmsOrder) ? stateObj.wmsOrder : [],
      wms:            stateObj.wms && typeof stateObj.wms === 'object' ? stateObj.wms : {},
      local:          stateObj.local && typeof stateObj.local === 'object' ? stateObj.local : {},
    };
    localStorage.setItem(PORTAL_STATE_KEY, JSON.stringify(payload));
  } catch (e) {
    console.warn('[config] No se pudo guardar geoportal:capas:v1:', e);
  }
}

/* ──────────────────────────────────────────────────────────────
   CLASIFICACIÓN DE GEOMETRÍA
────────────────────────────────────────────────────────────── */
async function classifyLayer(layerName) {
  if (KNOWN_LAYERS[layerName]) {
    return KNOWN_LAYERS[layerName].geomType;
  }
  const short     = layerName.includes(':') ? layerName.split(':').pop() : layerName;
  const heuristic = classifyLayerByName(short);
  if (heuristic !== 'unknown') return heuristic;
  return classifyLayerByWFS(layerName);
}

function classifyLayerByName(name) {
  const lower = name.toLowerCase();
  const lineHints    = ['rio', 'rios', 'camino', 'caminos', 'via', 'vias', 'red', 'linea', 'lineas', 'carretera', 'ruta', 'limite', 'limites', 'frontera', 'canal', 'quebrada', 'arroyo'];
  const pointHints   = ['poblad', 'pueblo', 'aldea', 'caserio', 'paraje', 'finca', 'ciudad', 'cabecera', 'punto', 'lugar', 'hospital', 'escuela', 'centro', 'puesto', 'delegacion', 'estacion'];
  const polygonHints = ['depto', 'departamento', 'municipio', 'region', 'zona', 'area', 'poligono', 'parcela', 'predio', 'lago', 'laguna', 'embalse', 'parque', 'reserva', 'bosque'];

  for (const hint of lineHints)    if (lower.includes(hint)) return 'line';
  for (const hint of pointHints)   if (lower.includes(hint)) return 'point';
  for (const hint of polygonHints) if (lower.includes(hint)) return 'polygon';
  return 'unknown';
}

async function classifyLayerByWFS(layerName) {
  try {
    const url = new URL(GEOSERVER_CONFIG.wfsUrl, window.location.origin);
    url.searchParams.set('service',      'WFS');
    url.searchParams.set('version',      GEOSERVER_CONFIG.wfsVersion);
    url.searchParams.set('request',      'DescribeFeatureType');
    url.searchParams.set('typeName',     layerName);
    url.searchParams.set('outputFormat', 'application/json');

    const resp = await fetch(url.toString(), { signal: AbortSignal.timeout(6000) });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

    const json  = await resp.json();
    const props = json?.featureTypes?.[0]?.properties || [];
    for (const prop of props) {
      const type = (prop.localType || prop.type || '').toLowerCase();
      if (type.includes('polygon') || type.includes('multipolygon')) return 'polygon';
      if (type.includes('linestring') || type.includes('multilinestring')) return 'line';
      if (type.includes('point') || type.includes('multipoint')) return 'point';
    }
    return 'unknown';
  } catch (e) {
    console.debug('[config] classifyLayerByWFS falló para', layerName, ':', e.message);
    return 'unknown';
  }
}

function getDrawOrder(geomType) {
  return { polygon: 0, line: 1, point: 2, unknown: 1 }[geomType] ?? 1;
}

/* ──────────────────────────────────────────────────────────────
   EXPORTAR COMO GLOBALES
────────────────────────────────────────────────────────────── */
window.MAP_INITIAL_VIEW     = MAP_INITIAL_VIEW;
window.GEOSERVER_CONFIG     = GEOSERVER_CONFIG;
window.KNOWN_LAYERS         = KNOWN_LAYERS;
window.PORTAL_STATE_KEY     = PORTAL_STATE_KEY;
window.getLayersConfig      = getLayersConfig;
window.saveLayersConfig     = saveLayersConfig;
window.isLayerEnabled       = isLayerEnabled;
window.loadPortalState      = loadPortalState;
window.savePortalState      = savePortalState;
window.isValidHexColor      = isValidHexColor;
window.classifyLayer        = classifyLayer;
window.classifyLayerByName  = classifyLayerByName;
window.getDrawOrder         = getDrawOrder;
