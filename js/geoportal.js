/**
 * geoportal.js — Módulo WMS/WFS del Geoportal INE
 * ================================================
 * ARQUITECTURA:
 *   - WMS: visualización de capas en el mapa Leaflet (tile overlay).
 *   - WFS: descarga de datos bajo demanda (solo al hacer clic en descarga).
 *   - Panel GeoServer: muestra ÚNICAMENTE las capas marcadas como
 *     enabled=true en el panel de administración (localStorage).
 *   - No duplica capas: una capa aparece una sola vez en el panel.
 *
 * Dependencias (cargadas antes):
 *   - Leaflet.js  (variable global L)
 *   - js/config.js (GEOSERVER_CONFIG, KNOWN_LAYERS, getLayersConfig, …)
 */

'use strict';

/* ─────────────────────────────────────────────────────────────
   ESTADO INTERNO
───────────────────────────────────────────────────────────── */
const wmsState = {
  /** Array de { name, title, geomType, enabled, leafletLayer, visible } */
  layers: [],
  initialized: false,
  _map: null,
};

/* ─────────────────────────────────────────────────────────────
   HELPERS: construir lista de capas desde admin config
───────────────────────────────────────────────────────────── */

/**
 * Construye la lista de capas a mostrar en el panel.
 * Solo incluye capas enabled=true del localStorage del admin.
 * Si localStorage está vacío, usa KNOWN_LAYERS como valores por defecto.
 * @param {Object} existingLeafletLayers - mapa name→leafletLayer para reutilizar tiles
 * @returns {Array}
 */
function _buildLayerList(existingLeafletLayers = {}) {
  const lsConfig = getLayersConfig();
  const lsHasData = Object.keys(lsConfig).length > 0;
  const entries = [];

  if (lsHasData) {
    // Solo capas marcadas como publicadas en el admin
    Object.entries(lsConfig).forEach(([name, cfg]) => {
      if (cfg.enabled !== true) return;
      const known = KNOWN_LAYERS[name] || {};
      entries.push({
        name,
        title:        cfg.title    || known.title    || name,
        geomType:     cfg.geomType || known.geomType || 'unknown',
        enabled:      true,
        leafletLayer: existingLeafletLayers[name] || null,
        visible:      true,
      });
    });
  } else {
    // Primera vez (sin admin): mostrar KNOWN_LAYERS como punto de partida
    Object.entries(KNOWN_LAYERS).forEach(([name, meta]) => {
      entries.push({
        name,
        title:        meta.title    || name,
        geomType:     meta.geomType || 'unknown',
        enabled:      true,
        leafletLayer: existingLeafletLayers[name] || null,
        visible:      true,
      });
    });
  }

  // Ordenar: polygon → line → point → unknown
  entries.sort((a, b) => getDrawOrder(a.geomType) - getDrawOrder(b.geomType));
  return entries;
}

/* ─────────────────────────────────────────────────────────────
   1. PUNTO DE ENTRADA PRINCIPAL
───────────────────────────────────────────────────────────── */
function initGeoServerPanel(map) {
  const panel = document.getElementById('panel-geoserver');
  if (!panel) {
    console.error('[geoportal] No se encontró #panel-geoserver en el DOM.');
    return;
  }

  wmsState._map = map;

  // Construir lista de capas (WMS para visualización)
  wmsState.layers = _buildLayerList();
  wmsState.initialized = true;

  // Renderizar el panel lateral
  renderGsLayerPanel(map);

  // Añadir al mapa vía WMS tile (solo visualización, sin cargar datos)
  addEnabledLayersToMap(map);

  // En paralelo: intentar GetCapabilities para descubrir capas extra
  _fetchAndMergeCapabilities(map);
}

/* ─────────────────────────────────────────────────────────────
   2. GetCapabilities EN BACKGROUND (no bloquea el panel)
───────────────────────────────────────────────────────────── */
async function _fetchAndMergeCapabilities(map) {
  try {
    const url = new URL(GEOSERVER_CONFIG.wmsUrl, window.location.origin);
    url.searchParams.set('SERVICE', 'WMS');
    url.searchParams.set('VERSION', GEOSERVER_CONFIG.wmsVersion);
    url.searchParams.set('REQUEST', 'GetCapabilities');

    const resp = await fetch(url.toString(), { signal: AbortSignal.timeout(10000) });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);

    const capLayers = _parseCapabilities(await resp.text());
    const lsConfig  = getLayersConfig();
    let added = false;

    // Agregar al wmsState capas de GeoServer que estén habilitadas
    // en localStorage pero no encontradas aún en KNOWN_LAYERS
    capLayers.forEach(cap => {
      if (wmsState.layers.some(l => l.name === cap.name)) return;
      const cfg = lsConfig[cap.name];
      if (!cfg || cfg.enabled !== true) return;  // solo las publicadas
      wmsState.layers.push({
        name:         cap.name,
        title:        cfg.title    || cap.title,
        geomType:     cfg.geomType || 'unknown',
        enabled:      true,
        leafletLayer: null,
        visible:      true,
      });
      added = true;
    });

    if (added) {
      wmsState.layers.sort((a, b) => getDrawOrder(a.geomType) - getDrawOrder(b.geomType));
      renderGsLayerPanel(wmsState._map || map);
      addEnabledLayersToMap(wmsState._map || map);
    }

    showGsPanelMessage('✅ GeoServer conectado.', 'success');
  } catch (err) {
    console.warn('[geoportal] GetCapabilities falló (no crítico):', err.message);
    // No bloquear — el panel ya funciona con KNOWN_LAYERS
  }
}

function _parseCapabilities(xmlText) {
  const parser = new DOMParser();
  const doc = parser.parseFromString(xmlText, 'text/xml');
  if (doc.querySelector('parsererror')) return [];

  const layers = [];
  doc.querySelectorAll('Layer').forEach(el => {
    const nameEl = el.querySelector(':scope > Name');
    if (!nameEl) return;
    const name = nameEl.textContent.trim();
    if (!name || name === GEOSERVER_CONFIG.workspace) return;
    if (layers.some(l => l.name === name)) return;
    const titleEl = el.querySelector(':scope > Title');
    layers.push({ name, title: titleEl?.textContent.trim() || name });
  });
  return layers;
}

/* ─────────────────────────────────────────────────────────────
   3. WMS: AÑADIR CAPAS AL MAPA (solo visualización)
───────────────────────────────────────────────────────────── */
function addEnabledLayersToMap(map) {
  const ordered = [...wmsState.layers].sort(
    (a, b) => getDrawOrder(a.geomType) - getDrawOrder(b.geomType)
  );
  for (const entry of ordered) {
    if (!entry.enabled) continue;
    _addWmsTile(entry, map);
  }
}

function _addWmsTile(entry, map) {
  if (entry.leafletLayer) {
    if (!map.hasLayer(entry.leafletLayer)) {
      entry.leafletLayer.addTo(map);
    }
    return;
  }

  // Crear tile WMS — solo para visualización, no descarga datos
  entry.leafletLayer = L.tileLayer.wms(GEOSERVER_CONFIG.wmsUrl, {
    layers:      entry.name,
    format:      GEOSERVER_CONFIG.defaultFormat,
    transparent: true,
    version:     GEOSERVER_CONFIG.wmsVersion,
    opacity:     1,
    attribution: `GeoServer INE — ${entry.title}`,
  });

  entry.leafletLayer.addTo(map);
  entry.visible = true;
}

/* ─────────────────────────────────────────────────────────────
   4. RENDERIZADO DEL PANEL
───────────────────────────────────────────────────────────── */
function renderGsLayerPanel(map) {
  const list = document.getElementById('gs-layers-list');
  if (!list) return;

  list.innerHTML = '';
  const enabledLayers = wmsState.layers.filter(l => l.enabled);

  if (enabledLayers.length === 0) {
    list.innerHTML = `
      <div class="gs-empty-state">
        <svg width="32" height="32" viewBox="0 0 32 32" fill="none" stroke="#90CAF9" stroke-width="1.5">
          <rect x="4" y="4" width="24" height="24" rx="4"/>
          <line x1="11" y1="16" x2="21" y2="16"/>
          <line x1="16" y1="11" x2="16" y2="21"/>
        </svg>
        <div>No hay capas publicadas.</div>
        <div style="font-size:10px;color:#90CAF9;margin-top:4px;">
          Habilita capas en el
          <a href="admin/" target="_blank" style="color:#BBDEFB">Panel de Administración</a>.
        </div>
      </div>`;
    updateGsBadge();
    return;
  }

  // Agrupar por tipo de geometría
  const groups = { polygon: [], line: [], point: [], unknown: [] };
  enabledLayers.forEach(l => { groups[l.geomType]?.push(l); });

  const geomLabels = {
    polygon: { label: 'Polígonos', icon: '⬛', color: '#1565C0' },
    line:    { label: 'Líneas',    icon: '〰️', color: '#2E7D32' },
    point:   { label: 'Puntos',   icon: '⚫', color: '#E65100' },
    unknown: { label: 'Otras',    icon: '❓', color: '#546E7A' },
  };

  ['polygon', 'line', 'point', 'unknown'].forEach(geomType => {
    const group = groups[geomType];
    if (group.length === 0) return;

    const { label, icon, color } = geomLabels[geomType];
    const header = document.createElement('div');
    header.className = 'gs-group-header';
    header.innerHTML = `<span style="color:${color}">${icon} ${label}</span><span class="gs-group-count">${group.length}</span>`;
    list.appendChild(header);

    group.forEach(entry => {
      list.appendChild(_createLayerCard(entry, wmsState._map || map));
    });
  });

  updateGsBadge();
}

/* ─────────────────────────────────────────────────────────────
   5. TARJETA DE CAPA
───────────────────────────────────────────────────────────── */
function _createLayerCard(entry, map) {
  const card = document.createElement('div');
  card.className = 'gs-layer-card';
  card.id = `gs-card-${entry.name.replace(/[^a-zA-Z0-9]/g, '_')}`;

  const geomIcon = { polygon: '⬛', line: '〰️', point: '⚫', unknown: '❓' };
  // Estado inicial: visible (se volverá activo cuando se añada al mapa)
  const activeClass = 'gs-active';

  card.innerHTML = `
    <div class="gs-layer-row">
      <span class="gs-geom-icon" title="Tipo: ${entry.geomType}">${geomIcon[entry.geomType] || '❓'}</span>
      <div class="gs-layer-info">
        <div class="gs-layer-title" title="${escapeHtmlGs(entry.title)}">${escapeHtmlGs(entry.title)}</div>
        <div class="gs-layer-name">${escapeHtmlGs(entry.name)}</div>
      </div>
      <div class="gs-layer-actions">

        <!-- Toggle de visibilidad en el mapa (WMS) -->
        <button class="gs-btn gs-btn-toggle ${activeClass}"
                title="Visible — clic para ocultar"
                aria-label="Alternar visibilidad de ${escapeHtmlGs(entry.title)}">
          <svg width="14" height="14" viewBox="0 0 14 14" fill="none" stroke="currentColor"
               stroke-width="1.8" stroke-linecap="round">
            <ellipse cx="7" cy="7" rx="5.5" ry="3.5"/>
            <circle cx="7" cy="7" r="1.8" fill="currentColor" stroke="none"/>
          </svg>
        </button>

        <!-- Botones de descarga — usan WFS GetFeature (no duplican visualización) -->
        <div style="display:flex; gap:3px; flex-wrap:wrap; margin-top:4px;">
          <button class="btn-download shp gs-dl-btn"
                  data-name="${escapeHtmlGs(entry.name)}"
                  data-title="${escapeHtmlGs(entry.title)}"
                  data-format="SHAPE-ZIP"
                  title="Descargar vía WFS como Shapefile (.zip)">
            📁 SHP
          </button>
          <button class="btn-download json gs-dl-btn"
                  data-name="${escapeHtmlGs(entry.name)}"
                  data-title="${escapeHtmlGs(entry.title)}"
                  data-format="application/json"
                  title="Descargar vía WFS como GeoJSON">
            {} JSON
          </button>
          <button class="btn-download gpkg gs-dl-btn"
                  data-name="${escapeHtmlGs(entry.name)}"
                  data-title="${escapeHtmlGs(entry.title)}"
                  data-format="geopackage"
                  title="Descargar vía WFS como GeoPackage">
            🗄️ GPKG
          </button>
        </div>

      </div>
    </div>
  `;

  // Toggle WMS (solo visibilidad, no carga datos)
  const toggleBtn = card.querySelector('.gs-btn-toggle');
  toggleBtn.addEventListener('click', () => _toggleVisibility(entry, map, toggleBtn));

  // Descarga WFS (se llama solo al hacer clic, no duplica el WMS)
  card.querySelectorAll('.gs-dl-btn').forEach(btn => {
    btn.addEventListener('click', () =>
      _downloadWfs(btn.dataset.name, btn.dataset.title, btn.dataset.format)
    );
  });

  return card;
}

/* ─────────────────────────────────────────────────────────────
   6. TOGGLE VISIBILIDAD WMS
───────────────────────────────────────────────────────────── */
function _toggleVisibility(entry, map, btn) {
  if (!entry.leafletLayer) {
    _addWmsTile(entry, map);
    btn.classList.add('gs-active');
    btn.title = 'Visible — clic para ocultar';
    return;
  }
  if (map.hasLayer(entry.leafletLayer)) {
    map.removeLayer(entry.leafletLayer);
    entry.visible = false;
    btn.classList.remove('gs-active');
    btn.title = 'Oculta — clic para mostrar';
  } else {
    entry.leafletLayer.addTo(map);
    entry.visible = true;
    btn.classList.add('gs-active');
    btn.title = 'Visible — clic para ocultar';
  }
}

/* ─────────────────────────────────────────────────────────────
   7. DESCARGA WFS (solo bajo demanda, no duplica nada)
───────────────────────────────────────────────────────────── */
async function _downloadWfs(layerName, layerTitle, format = 'application/json') {
  showDownloadToast(`⏳ Descargando ${layerTitle}...`, 'info');

  const url = new URL(GEOSERVER_CONFIG.wfsUrl, window.location.origin);
  url.searchParams.set('service',      'WFS');
  url.searchParams.set('version',      GEOSERVER_CONFIG.wfsVersion);
  url.searchParams.set('request',      'GetFeature');
  url.searchParams.set('typeName',     layerName);
  url.searchParams.set('outputFormat', format);
  url.searchParams.set('srsName',      'EPSG:4326');

  try {
    const resp = await fetch(url.toString());
    if (!resp.ok) throw new Error(`HTTP ${resp.status} — ${resp.statusText}`);

    let blob, ext, countMsg = '';
    if (format === 'application/json') {
      const data = await resp.json();
      countMsg = ` (${(data.features?.length || 0).toLocaleString()} entidades)`;
      blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
      ext = 'geojson';
    } else {
      blob = await resp.blob();
      ext = format === 'SHAPE-ZIP' ? 'zip' : format === 'geopackage' ? 'gpkg' : 'bin';
    }

    const blobUrl = URL.createObjectURL(blob);
    const a = Object.assign(document.createElement('a'), {
      href: blobUrl,
      download: `${layerName.replace(':', '_')}.${ext}`,
    });
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(blobUrl);

    showDownloadToast(`✅ ${layerTitle} descargada${countMsg}`, 'success');
  } catch (err) {
    showDownloadToast(`❌ Error: ${err.message}`, 'error');
    console.error('[geoportal] _downloadWfs:', err);
  }
}

/* ─────────────────────────────────────────────────────────────
   8. RECARGA
───────────────────────────────────────────────────────────── */

/**
 * Recarga el panel leyendo el localStorage actualizado.
 * Conserva tiles WMS ya creados para evitar parpadeos.
 */
function refreshGsPanel(map) {
  const _m = map || wmsState._map;
  if (!_m) return;

  // Guardar referencias existentes
  const existing = {};
  wmsState.layers.forEach(e => { existing[e.name] = e.leafletLayer; });

  // Quitar del mapa todas las capas actuales
  wmsState.layers.forEach(e => {
    if (e.leafletLayer && _m.hasLayer(e.leafletLayer)) {
      _m.removeLayer(e.leafletLayer);
    }
  });

  // Reconstruir con la config actualizada
  wmsState.layers = _buildLayerList(existing);
  renderGsLayerPanel(_m);
  addEnabledLayersToMap(_m);
}

/**
 * Fuerza una reconsulta completa a GetCapabilities.
 * Se activa al pulsar el botón "Actualizar".
 */
async function reloadCapabilities(map) {
  const _m = map || wmsState._map;

  // Quitar capas del mapa
  wmsState.layers.forEach(e => {
    if (e.leafletLayer && _m?.hasLayer(e.leafletLayer)) {
      _m.removeLayer(e.leafletLayer);
    }
    e.leafletLayer = null;
  });
  wmsState.layers = [];
  wmsState.initialized = false;

  initGeoServerPanel(_m);
}

/* ─────────────────────────────────────────────────────────────
   9. UTILIDADES DE UI
───────────────────────────────────────────────────────────── */
function setGsPanelLoading(visible, msg = 'Cargando...') {
  const overlay = document.getElementById('gs-loading');
  const text    = document.getElementById('gs-loading-text');
  if (!overlay) return;
  if (text) text.textContent = msg;
  overlay.style.display = visible ? 'flex' : 'none';
}

function showGsPanelMessage(msg, type = 'info') {
  const el = document.getElementById('gs-message');
  if (!el) return;
  el.textContent = msg;
  el.className = `gs-message gs-message-${type}`;
  el.style.display = 'block';
  setTimeout(() => { el.style.display = 'none'; }, 4000);
}

function updateGsBadge() {
  const badge = document.getElementById('gs-layer-badge');
  if (badge) badge.textContent = wmsState.layers.filter(l => l.enabled).length;
}

function showDownloadToast(msg, type = 'info') {
  document.getElementById('gs-download-toast')?.remove();
  const colors = {
    info:    'rgba(13,71,161,0.95)',
    success: 'rgba(27,94,32,0.95)',
    error:   'rgba(183,28,28,0.95)',
    warning: 'rgba(230,81,0,0.95)',
  };
  const toast = Object.assign(document.createElement('div'), { id: 'gs-download-toast' });
  toast.style.cssText = `
    position:fixed; bottom:70px; left:50%; transform:translateX(-50%);
    background:${colors[type] || colors.info}; color:#fff; font-size:12px; font-weight:500;
    padding:10px 18px; border-radius:8px; z-index:9999;
    box-shadow:0 4px 20px rgba(0,0,0,0.3); white-space:nowrap;
  `;
  toast.textContent = msg;
  document.body.appendChild(toast);
  setTimeout(() => { toast.parentNode && toast.remove(); }, 4000);
}

function escapeHtmlGs(str) {
  return String(str)
    .replace(/&/g,  '&amp;')
    .replace(/</g,  '&lt;')
    .replace(/>/g,  '&gt;')
    .replace(/"/g,  '&quot;')
    .replace(/'/g,  '&#039;');
}

/* ─────────────────────────────────────────────────────────────
   EXPORTAR GLOBALES
───────────────────────────────────────────────────────────── */
window.initGeoServerPanel = initGeoServerPanel;
window.refreshGsPanel     = refreshGsPanel;
window.reloadCapabilities = reloadCapabilities;
window.wmsState           = wmsState;
