/**
 * config.js — Configuración central del Geoportal INE
 * =====================================================
 * Centraliza todos los parámetros de conexión a GeoServer y las
 * utilidades de persistencia (localStorage) compartidas entre el
 * geoportal público y el panel de administración.
 *
 * ARQUITECTURA DE PROXY (solución CORS):
 *   El servidor proxy_server.py corre en puerto 3000 y reenvía:
 *     /proxy/wms  →  http://localhost:8080/geoserver/INE/wms
 *     /proxy/wfs  →  http://localhost:8080/geoserver/INE/wfs
 *
 *   Esto permite que el browser haga fetch a mismo origen (localhost:3000)
 *   sin restricciones CORS, y el proxy Python agrega los headers necesarios.
 *
 * Capas confirmadas en GeoServer (obtenidas de WFS GetCapabilities):
 *   INE:departamentos_16  →  polygon
 *   INE:municipios_16     →  polygon
 *   INE:rios_16           →  line
 *   INE:poblados_16       →  point
 */

'use strict';

/* ──────────────────────────────────────────────────────────────
   PARÁMETROS DE CONEXIÓN GEOSERVER
   URLs reales (directas a GeoServer, para referencia):
     WMS: http://localhost:8080/geoserver/INE/wms?request=GetCapabilities
     WFS: http://localhost:8080/geoserver/INE/wfs?request=GetCapabilities
   URLs usadas por el cliente (vía proxy CORS en puerto 3000):
     /proxy/wms
     /proxy/wfs
────────────────────────────────────────────────────────────── */
const GEOSERVER_CONFIG = {
  /**
   * URL de proxy WMS (relativa al servidor actual en puerto 3000).
   * El proxy_server.py reenvía estas peticiones a GeoServer :8080.
   * URL directa real: http://localhost:8080/geoserver/INE/wms
   */
  wmsUrl: '/proxy/wms',

  /**
   * URL de proxy WFS (relativa al servidor actual en puerto 3000).
   * URL directa real: http://localhost:8080/geoserver/INE/wfs
   */
  wfsUrl: '/proxy/wfs',

  /** URL real del WMS (para mostrar en UI informativa) */
  wmsUrlReal: 'http://localhost:8080/geoserver/INE/wms',

  /** URL real del WFS (para mostrar en UI informativa) */
  wfsUrlReal: 'http://localhost:8080/geoserver/INE/wfs',

  /** Workspace de GeoServer */
  workspace: 'INE',

  /** URL de administración GeoServer */
  adminUrl: 'http://localhost:8080/geoserver/web/',

  /** Versión WMS confirmada (responde WMS_Capabilities version="1.3.0") */
  wmsVersion: '1.3.0',

  /** Versión WFS confirmada (responde WFS_Capabilities version="2.0.0") */
  wfsVersion: '2.0.0',

  /** Formato de imagen WMS */
  defaultFormat: 'image/png',
};

/* ──────────────────────────────────────────────────────────────
   CAPAS CONOCIDAS (obtenidas del WFS GetCapabilities real)
   Fuente: http://localhost:8080/geoserver/INE/wfs?request=GetCapabilities
   CRS nativo: EPSG:32616 (UTM zona 16N)
   BBOX WGS84: Guatemala ~[-92.35, 13.70] → [-88.07, 18.50]
────────────────────────────────────────────────────────────── */
const KNOWN_LAYERS = {
  'INE:departamentos_16': {
    geomType: 'polygon',
    title:    'Departamentos 2016',
    bbox:     [-92.346, 13.703, -88.066, 18.497],
  },
  'INE:municipios_16': {
    geomType: 'polygon',
    title:    'Municipios 2016',
    bbox:     [-92.346, 13.703, -88.066, 18.497],
  },
  'INE:rios_16': {
    geomType: 'line',
    title:    'Ríos 2016',
    bbox:     [-92.327, 13.704, -88.211, 17.851],
  },
  'INE:poblados_16': {
    geomType: 'point',
    title:    'Poblados 2016',
    bbox:     [-92.305, 13.715, -88.242, 17.809],
  },
};

/* ──────────────────────────────────────────────────────────────
   CLAVE DE ALMACENAMIENTO EN localStorage
────────────────────────────────────────────────────────────── */
const LS_KEY = 'geoportal_ine_layers_config';

/**
 * Lee la configuración de capas desde localStorage.
 * @returns {Object} { "INE:capa": { enabled, title, geomType, order }, ... }
 */
function getLayersConfig() {
  try {
    const raw = localStorage.getItem(LS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch (e) {
    console.warn('[config] Error leyendo localStorage:', e);
    return {};
  }
}

/**
 * Persiste la configuración de capas en localStorage.
 * @param {Object} config
 */
function saveLayersConfig(config) {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(config));
  } catch (e) {
    console.error('[config] Error guardando en localStorage:', e);
    throw e;
  }
}

/**
 * Verifica si una capa específica está habilitada para el geoportal.
 * @param {string} layerName
 * @returns {boolean}
 */
function isLayerEnabled(layerName) {
  const config = getLayersConfig();
  return config[layerName]?.enabled === true;
}

/* ──────────────────────────────────────────────────────────────
   CLASIFICACIÓN DE GEOMETRÍA
────────────────────────────────────────────────────────────── */

/**
 * Devuelve el tipo de geometría de una capa.
 * Primero busca en KNOWN_LAYERS (capas confirmadas).
 * Luego aplica heurística por nombre.
 * Finalmente consulta WFS DescribeFeatureType como fallback.
 *
 * @param {string} layerName - Ej: "INE:departamentos_16"
 * @returns {Promise<'polygon'|'line'|'point'|'unknown'>}
 */
async function classifyLayer(layerName) {
  // 1) Capas conocidas (instantáneo, sin red)
  if (KNOWN_LAYERS[layerName]) {
    return KNOWN_LAYERS[layerName].geomType;
  }

  // 2) Heurística por nombre
  const short     = layerName.includes(':') ? layerName.split(':').pop() : layerName;
  const heuristic = classifyLayerByName(short);
  if (heuristic !== 'unknown') return heuristic;

  // 3) WFS DescribeFeatureType (fallback de red)
  return classifyLayerByWFS(layerName);
}

/**
 * Heurística de clasificación por nombre de capa.
 * @param {string} name - Nombre corto (sin prefijo de workspace)
 * @returns {'polygon'|'line'|'point'|'unknown'}
 */
function classifyLayerByName(name) {
  const lower = name.toLowerCase();

  const lineHints = [
    'rio', 'rios', 'camino', 'caminos', 'via', 'vias', 'red',
    'linea', 'lineas', 'carretera', 'ruta', 'limite', 'limites',
    'frontera', 'canal', 'quebrada', 'arroyo',
  ];
  const pointHints = [
    'poblad', 'pueblo', 'aldea', 'caserio', 'paraje', 'finca',
    'ciudad', 'cabecera', 'punto', 'lugar', 'hospital', 'escuela',
    'centro', 'puesto', 'delegacion', 'estacion',
  ];
  const polygonHints = [
    'depto', 'departamento', 'municipio', 'region', 'zona',
    'area', 'poligono', 'parcela', 'predio', 'lago', 'laguna',
    'embalse', 'parque', 'reserva', 'bosque',
  ];

  for (const hint of lineHints)    if (lower.includes(hint)) return 'line';
  for (const hint of pointHints)   if (lower.includes(hint)) return 'point';
  for (const hint of polygonHints) if (lower.includes(hint)) return 'polygon';

  return 'unknown';
}

/**
 * Detecta la geometría consultando WFS DescribeFeatureType.
 * @param {string} layerName
 * @returns {Promise<'polygon'|'line'|'point'|'unknown'>}
 */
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
      if (type.includes('point') || type.includes('multipoint'))   return 'point';
    }
    return 'unknown';
  } catch (e) {
    console.debug('[config] classifyLayerByWFS falló para', layerName, ':', e.message);
    return 'unknown';
  }
}

/**
 * Orden de dibujado: polígonos primero (fondo), puntos al final (encima).
 * @param {'polygon'|'line'|'point'|'unknown'} geomType
 * @returns {number}
 */
function getDrawOrder(geomType) {
  return { polygon: 0, line: 1, point: 2, unknown: 1 }[geomType] ?? 1;
}

/* ──────────────────────────────────────────────────────────────
   EXPORTAR COMO GLOBALES
   (compatible con <script> sin módulos ES)
────────────────────────────────────────────────────────────── */
window.GEOSERVER_CONFIG      = GEOSERVER_CONFIG;
window.KNOWN_LAYERS          = KNOWN_LAYERS;
window.getLayersConfig       = getLayersConfig;
window.saveLayersConfig      = saveLayersConfig;
window.isLayerEnabled        = isLayerEnabled;
window.classifyLayer         = classifyLayer;
window.classifyLayerByName   = classifyLayerByName;
window.getDrawOrder          = getDrawOrder;
