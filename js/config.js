/**
 * config.js — Configuración central, paletas cartográficas y utilidades de vista
 * ==============================================================================
 * Lee la Fuente Única de Verdad (window.__PORTAL_CONFIG__) inyectada por /api/bootstrap.js.
 */

'use strict';

const bootstrapCfg = window.__PORTAL_CONFIG__ || {};
const mapCfg = bootstrapCfg.map || {};

const MAP_INITIAL_VIEW = {
  center:  mapCfg.center || [15.8742, -89.9945],
  zoom:    mapCfg.zoom || 8,
  minZoom: mapCfg.min_zoom || 5,
  maxZoom: mapCfg.max_zoom || 19,
  bounds:  mapCfg.bounds || [
    [13.70, -92.35],
    [18.50, -88.06]
  ]
};

const GEOSERVER_CONFIG = {
  wmsUrl:        '/proxy/wms',
  wfsUrl:        '/proxy/wfs',
  workspace:     'INE',
  wmsVersion:    '1.3.0',
  wfsVersion:    '2.0.0',
  defaultFormat: 'image/png'
};

const COLOR_RAMPS = {
  blues: {
    label: 'Azules (Institucional)',
    colors: ['#eff3ff', '#c6dbef', '#9ecae1', '#6baed6', '#3182bd', '#08519c', '#08306b']
  },
  greens: {
    label: 'Verdes (Ambiental)',
    colors: ['#edf8e9', '#c7e9c0', '#a1d99b', '#74c476', '#41ab5d', '#238b45', '#005a32']
  },
  oranges: {
    label: 'Naranjas (Densidad)',
    colors: ['#feedde', '#fdd0a2', '#fdae6b', '#fd8d3c', '#f16913', '#d94801', '#8c2d04']
  },
  reds: {
    label: 'Rojos (Intensidad)',
    colors: ['#fee5d9', '#fcbba1', '#fc9272', '#fb6a4a', '#ef3b2c', '#cb181d', '#99000d']
  },
  purples: {
    label: 'Púrpuras (Social)',
    colors: ['#f2f0f7', '#dadaeb', '#bcbddc', '#9e9ac8', '#807dba', '#6a51a3', '#4a1486']
  },
  viridis: {
    label: 'Viridis (Perceptual)',
    colors: ['#440154', '#443983', '#31688e', '#21918c', '#35b779', '#90d743', '#fde725']
  },
  ylorrd: {
    label: 'Amarillo → Rojo (Riesgo)',
    colors: ['#ffffb2', '#fed976', '#feb24c', '#fd8d3c', '#fc4e2a', '#e31a1c', '#b10026']
  },
  rdylgn: {
    label: 'Semáforo (Rojo → Verde)',
    colors: ['#d73027', '#fc8d59', '#fee08b', '#ffffbf', '#d9ef8b', '#91cf60', '#1a9850']
  },
  categorical_ine: {
    label: 'Categorías INE',
    colors: ['#1d4ed8', '#059669', '#d97706', '#dc2626', '#7c3aed', '#0891b2', '#db2777', '#65a30d', '#ea580c', '#475569']
  }
};
window.COLOR_RAMPS = COLOR_RAMPS;

function sampleColorRamp(rampKey, count, invert = false) {
  const ramp = COLOR_RAMPS[rampKey] || COLOR_RAMPS.blues;
  const base = invert ? [...ramp.colors].reverse() : [...ramp.colors];
  if (count <= 1) return [base[Math.floor(base.length / 2)]];
  if (rampKey === 'categorical_ine') {
    return Array.from({ length: count }, (_, i) => base[i % base.length]);
  }
  const out = [];
  for (let i = 0; i < count; i++) {
    const pos = Math.round((i * (base.length - 1)) / (count - 1));
    out.push(base[pos]);
  }
  return out;
}
window.sampleColorRamp = sampleColorRamp;

const LS_KEY = 'geoportal:v3:state';

function loadPortalState() {
  try {
    const raw = localStorage.getItem(LS_KEY);
    return raw ? JSON.parse(raw) : {};
  } catch (e) {
    return {};
  }
}

function savePortalState(state) {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(state));
  } catch (e) {}
}

function parsePortalHash() {
  try {
    const h = window.location.hash.replace(/^#/, '');
    if (!h) return null;
    const p = new URLSearchParams(h);
    const lat = parseFloat(p.get('lat'));
    const lng = parseFloat(p.get('lng'));
    const z   = parseInt(p.get('z'), 10);
    const bm  = p.get('bm');
    const layersRaw = p.get('layers');
    let layers = null;
    if (layersRaw !== null && layersRaw.trim() !== '') {
      if (layersRaw.trim().toLowerCase() === 'none') {
        layers = [];
      } else {
        layers = layersRaw.split(',').map(s => s.trim()).filter(Boolean);
      }
    }

    const hasCenter = Number.isFinite(lat) && Number.isFinite(lng) && Number.isFinite(z);
    const validBm = bm && ['osm', 'satellite', 'dark', 'topo'].includes(bm) ? bm : null;
    if (hasCenter || validBm || layers !== null) {
      return {
        center: hasCenter ? [Math.max(-85, Math.min(85, lat)), Math.max(-180, Math.min(180, lng))] : null,
        zoom:   hasCenter ? Math.max(MAP_INITIAL_VIEW.minZoom, Math.min(MAP_INITIAL_VIEW.maxZoom, z)) : null,
        bm:     validBm,
        layers
      };
    }
  } catch (_) {}
  return null;
}
window.parsePortalHash = parsePortalHash;

function buildPortalHash({ center, zoom, basemap, activeLayerIds }) {
  const params = new URLSearchParams();
  params.set('lat', Number(center.lat).toFixed(4));
  params.set('lng', Number(center.lng).toFixed(4));
  params.set('z', String(zoom));
  params.set('bm', basemap || 'osm');
  if (Array.isArray(activeLayerIds)) {
    params.set('layers', activeLayerIds.length > 0 ? activeLayerIds.join(',') : 'none');
  }
  return `#${params.toString()}`;
}
window.buildPortalHash = buildPortalHash;

function formatCitizenValue(val) {
  if (val === null || val === undefined) return '';
  if (typeof val === 'number') {
    if (!Number.isFinite(val)) return String(val);
    if (Number.isInteger(val)) return val.toLocaleString('es-GT');
    return val.toLocaleString('es-GT', { maximumFractionDigits: 2 });
  }
  const str = String(val).trim();
  if (/^-?\d+\.\d+$/.test(str)) {
    const num = parseFloat(str);
    if (Number.isFinite(num)) {
      return num.toLocaleString('es-GT', { maximumFractionDigits: 2 });
    }
  }
  return str;
}
window.formatCitizenValue = formatCitizenValue;

function isValidHexColor(str) {
  return typeof str === 'string' && /^#([0-9A-Fa-f]{3}){1,2}$/.test(str);
}

function getDrawOrder(geomType) {
  const g = String(geomType).toLowerCase();
  if (g.includes('point'))   return 30;
  if (g.includes('line'))    return 20;
  if (g.includes('polygon')) return 10;
  return 0;
}

function buildLayerServiceLinks(layer) {
  if (!layer || !layer.id) {
    return { wmsUrl: null, wfsUrl: null, layerName: '', wfsRestricted: false };
  }
  const origin = window.location.origin;
  const encodedId = encodeURIComponent(layer.id);
  const srcType = layer.source_type || 'geoserver';

  if (srcType === 'external_wms') {
    const ver = layer.external_config?.version || '1.3.0';
    return {
      wmsUrl: `${origin}/ogc/wms/${encodedId}?service=WMS&version=${encodeURIComponent(ver)}&request=GetCapabilities`,
      wfsUrl: null,
      layerName: layer.external_config?.remote_layer || layer.geoserver_layer || layer.id,
      wfsRestricted: false
    };
  }

  if (srcType === 'external_wfs') {
    const ver = layer.external_config?.version || '2.0.0';
    return {
      wmsUrl: null,
      wfsUrl: `${origin}/ogc/wfs/${encodedId}?service=WFS&version=${encodeURIComponent(ver)}&request=GetCapabilities`,
      layerName: layer.external_config?.remote_layer || layer.geoserver_layer || layer.id,
      wfsRestricted: layer.allow_download === false
    };
  }

  return {
    wmsUrl: `${origin}/ogc/wms/${encodedId}?service=WMS&version=1.3.0&request=GetCapabilities`,
    wfsUrl: `${origin}/ogc/wfs/${encodedId}?service=WFS&version=2.0.0&request=GetCapabilities`,
    layerName: layer.geoserver_layer || layer.id,
    wfsRestricted: layer.allow_download === false
  };
}
window.buildLayerServiceLinks = buildLayerServiceLinks;

async function copyTextToClipboard(text) {
  const value = String(text || '');
  if (!value) return false;
  if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch (_) {}
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = value;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    ta.style.left = '-9999px';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return Boolean(ok);
  } catch (_) {
    return false;
  }
}
window.copyTextToClipboard = copyTextToClipboard;
