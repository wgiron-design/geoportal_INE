/**
 * geoportal.js — Módulo WMS/WFS de GeoServer para el Geoportal INE
 * =================================================================
 * - Visualización WMS 1.3.0 (CRS=EPSG:3857) con control de opacidad,
 *   simbología dinámica (estilos nombrados / SLD_BODY / fallback CSS),
 *   leyendas (GetLegendGraphic), metadatos y ordenación Drag & Drop.
 * - Consulta GetFeatureInfo (WMS 1.3.0, application/json).
 * - Buscador de entidades vía WFS 2.0.0 con CQL_FILTER.
 * - Descargas vectoriales bajo demanda vía WFS (SHP, GeoJSON, GPKG).
 * - Persistencia en geoportal:capas:v1 respetando geoportal_ine_layers_config.
 */

'use strict';

const COLOR_SWATCHES = [
  '#e41a1c', '#1565C0', '#2E7D32', '#F57C00',
  '#6A1B9A', '#00838F', '#37474F', '#C62828',
];

const wmsState = {
  layers:      [],
  initialized: false,
  _map:        null,
  _onStateChange: null,
};

/* ─────────────────────────────────────────────────────────────
   HELPERS: XML, SLD_BODY, PERSISTENCIA
───────────────────────────────────────────────────────────── */
function _escXml(str) {
  return String(str)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&apos;');
}

function _cloneObj(obj) {
  return obj ? JSON.parse(JSON.stringify(obj)) : {};
}

function _getDefaultStyleForLayer(name, geomType) {
  const known = KNOWN_LAYERS[name]?.defaultStyle;
  if (known) return _cloneObj(known);
  if (geomType === 'line')  return { stroke: '#1565C0', strokeWidth: 2 };
  if (geomType === 'point') return { fill: '#F57C00', stroke: '#232323', strokeWidth: 1, size: 6 };
  return { stroke: '#1565C0', strokeWidth: 2, fill: '#42A5F5', fillOpacity: 0.25 };
}

/**
 * Construye SLD 1.0.0 dinámico compatible con GeoServer WMS 1.3.0.
 */
function _buildSldBody(layerName, geomType, styleCfg) {
  const stroke      = isValidHexColor(styleCfg.stroke) ? styleCfg.stroke : '#1565C0';
  const fill        = isValidHexColor(styleCfg.fill)   ? styleCfg.fill   : stroke;
  const strokeWidth = Number(styleCfg.strokeWidth) || 2;
  const fillOpacity = styleCfg.fillOpacity !== undefined ? Number(styleCfg.fillOpacity) : 0;
  const size        = Number(styleCfg.size) || 5;

  let symbolizer = '';
  if (geomType === 'polygon') {
    const fillBlock = fillOpacity > 0
      ? `<Fill><CssParameter name="fill">${fill}</CssParameter><CssParameter name="fill-opacity">${fillOpacity.toFixed(2)}</CssParameter></Fill>`
      : '';
    const labelBlock = styleCfg.labelField
      ? `<Rule><TextSymbolizer><Label><ogc:PropertyName>${_escXml(styleCfg.labelField)}</ogc:PropertyName></Label><Font><CssParameter name="font-family">SansSerif</CssParameter><CssParameter name="font-size">10</CssParameter></Font><Halo><Radius>2</Radius><Fill><CssParameter name="fill">#fafafa</CssParameter></Fill></Halo><Fill><CssParameter name="fill">#263238</CssParameter></Fill><VendorOption name="maxDisplacement">1</VendorOption></TextSymbolizer></Rule>`
      : '';
    symbolizer = `<Rule><PolygonSymbolizer>${fillBlock}<Stroke><CssParameter name="stroke">${stroke}</CssParameter><CssParameter name="stroke-width">${strokeWidth}</CssParameter></Stroke></PolygonSymbolizer></Rule>${labelBlock}`;
  } else if (geomType === 'line') {
    symbolizer = `<Rule><LineSymbolizer><Stroke><CssParameter name="stroke">${stroke}</CssParameter><CssParameter name="stroke-width">${strokeWidth}</CssParameter></Stroke></LineSymbolizer></Rule>`;
  } else {
    symbolizer = `<Rule><PointSymbolizer><Graphic><Mark><WellKnownName>circle</WellKnownName><Fill><CssParameter name="fill">${fill}</CssParameter></Fill><Stroke><CssParameter name="stroke">${stroke}</CssParameter><CssParameter name="stroke-width">${strokeWidth}</CssParameter></Stroke></Mark><Size>${size}</Size></Graphic></PointSymbolizer></Rule>`;
  }

  return `<?xml version="1.0" encoding="UTF-8"?><StyledLayerDescriptor version="1.0.0" xmlns="http://www.opengis.net/sld" xmlns:ogc="http://www.opengis.net/ogc"><NamedLayer><Name>${_escXml(layerName)}</Name><UserStyle><FeatureTypeStyle>${symbolizer}</FeatureTypeStyle></UserStyle></NamedLayer></StyledLayerDescriptor>`;
}

function getWmsLegendUrl(entry) {
  const url = new URL(GEOSERVER_CONFIG.wmsUrl, window.location.origin);
  url.searchParams.set('SERVICE', 'WMS');
  url.searchParams.set('VERSION', GEOSERVER_CONFIG.wmsVersion);
  url.searchParams.set('REQUEST', 'GetLegendGraphic');
  url.searchParams.set('FORMAT', 'image/png');
  url.searchParams.set('LAYER', entry.name);
  url.searchParams.set('LEGEND_OPTIONS', 'fontAntiAliasing:true;forceLabels:on');

  if (entry.customStyle) {
    const sld = _buildSldBody(entry.name, entry.geomType, {
      ...entry.defaultStyle,
      ...entry.customStyle,
    });
    if (sld.length < 1800) {
      url.searchParams.set('SLD_BODY', sld);
    }
  } else if (entry.activeStyleName) {
    url.searchParams.set('STYLE', entry.activeStyleName);
  }
  return url.toString();
}

function _persistWmsState() {
  const current = loadPortalState();
  current.wmsOrder = wmsState.layers.map(l => l.name);
  current.wms = {};
  wmsState.layers.forEach(l => {
    current.wms[l.name] = {
      visible:     Boolean(l.visible),
      opacity:     typeof l.opacity === 'number' ? l.opacity : 1,
      styleName:   l.activeStyleName || null,
      customStyle: l.customStyle ? _cloneObj(l.customStyle) : null,
    };
  });
  savePortalState(current);
  if (typeof wmsState._onStateChange === 'function') {
    wmsState._onStateChange();
  }
}

/* ─────────────────────────────────────────────────────────────
   CONSTRUCCIÓN DE LISTA DE CAPAS
───────────────────────────────────────────────────────────── */
function _buildLayerList(existingLeafletLayers = {}) {
  const lsConfig    = getLayersConfig();
  const lsHasData   = Object.keys(lsConfig).length > 0;
  const portalState = loadPortalState();
  const entries     = [];

  const addEntry = (name, title, geomType) => {
    const known   = KNOWN_LAYERS[name] || {};
    const saved   = portalState.wms[name];
    const defVis  = known.defaultVisible !== undefined ? known.defaultVisible : true;
    const visible = saved && typeof saved.visible === 'boolean' ? saved.visible : defVis;
    const opacity = saved && typeof saved.opacity === 'number' ? saved.opacity : 1;

    entries.push({
      name,
      title:           title || known.title || name,
      geomType:        geomType || known.geomType || 'unknown',
      enabled:         true,
      visible,
      opacity,
      bbox:            known.bbox || null,
      abstract:        '',
      crsList:         ['EPSG:32616', 'CRS:84'],
      styles:          [],
      activeStyleName: saved?.styleName || null,
      defaultStyle:    _getDefaultStyleForLayer(name, geomType || known.geomType),
      customStyle:     saved?.customStyle ? _cloneObj(saved.customStyle) : null,
      leafletLayer:    existingLeafletLayers[name] || null,
      _debounceTimer:  null,
      _rafId:          null,
    });
  };

  if (lsHasData) {
    Object.entries(lsConfig).forEach(([name, cfg]) => {
      if (cfg.enabled !== true) return;
      addEntry(name, cfg.title, cfg.geomType);
    });
  } else {
    Object.entries(KNOWN_LAYERS).forEach(([name, meta]) => {
      addEntry(name, meta.title, meta.geomType);
    });
  }

  // Respetar orden guardado si existe; si no, puntos arriba, luego líneas, luego polígonos
  const savedOrder = portalState.wmsOrder || [];
  if (savedOrder.length > 0) {
    entries.sort((a, b) => {
      const ia = savedOrder.indexOf(a.name);
      const ib = savedOrder.indexOf(b.name);
      if (ia !== -1 && ib !== -1) return ia - ib;
      if (ia !== -1) return -1;
      if (ib !== -1) return 1;
      return getDrawOrder(b.geomType) - getDrawOrder(a.geomType);
    });
  } else {
    entries.sort((a, b) => getDrawOrder(b.geomType) - getDrawOrder(a.geomType));
  }

  return entries;
}

/* ─────────────────────────────────────────────────────────────
   INICIALIZACIÓN Y GETCAPABILITIES
───────────────────────────────────────────────────────────── */
function initGeoServerPanel(map, options = {}) {
  const panel = document.getElementById('gs-layers-list');
  if (!panel) {
    console.error('[geoportal] No se encontró #gs-layers-list en el DOM.');
    return;
  }

  wmsState._map = map;
  if (typeof options.onStateChange === 'function') {
    wmsState._onStateChange = options.onStateChange;
  }

  wmsState.layers      = _buildLayerList();
  wmsState.initialized = true;

  syncWmsLayersOnMap(map);
  renderGsLayerPanel(map);
  _fetchAndMergeCapabilities(map);
}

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
    let needsRender = false;

    capLayers.forEach(cap => {
      const existing = wmsState.layers.find(l => l.name === cap.name);
      if (existing) {
        existing.abstract = cap.abstract || existing.abstract;
        existing.crsList  = cap.crsList.length ? cap.crsList : existing.crsList;
        existing.bbox     = cap.bbox || existing.bbox;
        existing.styles   = cap.styles;
        if (!existing.defaultStyleName && cap.styles.length > 0) {
          existing.defaultStyleName = cap.styles[0].name;
        }
        needsRender = true;
        return;
      }

      const cfg = lsConfig[cap.name];
      if (!cfg || cfg.enabled !== true) return;
      wmsState.layers.push({
        name:             cap.name,
        title:            cfg.title || cap.title,
        geomType:         cfg.geomType || 'unknown',
        enabled:          true,
        visible:          false,
        opacity:          1,
        bbox:             cap.bbox,
        abstract:         cap.abstract,
        crsList:          cap.crsList,
        styles:           cap.styles,
        defaultStyleName: cap.styles[0]?.name || '',
        activeStyleName:  null,
        defaultStyle:     _getDefaultStyleForLayer(cap.name, cfg.geomType || 'unknown'),
        customStyle:      null,
        leafletLayer:     null,
        _debounceTimer:   null,
        _rafId:           null,
      });
      needsRender = true;
    });

    if (needsRender) {
      syncWmsLayersOnMap(wmsState._map || map);
      renderGsLayerPanel(wmsState._map || map);
    }

    showGsPanelMessage('GeoServer conectado (WMS 1.3.0 / WFS 2.0.0).', 'success');
  } catch (err) {
    console.warn('[geoportal] GetCapabilities falló (usando caché local):', err.message);
    showGsPanelMessage('Sin conexión a GetCapabilities; usando capas cacheadas.', 'warning');
  }
}

function _parseCapabilities(xmlText) {
  const parser = new DOMParser();
  const doc    = parser.parseFromString(xmlText, 'text/xml');
  if (doc.querySelector('parsererror')) return [];

  const layers = [];
  doc.querySelectorAll('Layer').forEach(el => {
    const nameEl = el.querySelector(':scope > Name');
    if (!nameEl) return;
    const rawName = nameEl.textContent.trim();
    if (!rawName || rawName === GEOSERVER_CONFIG.workspace) return;

    const fullName = rawName.includes(':') ? rawName : `${GEOSERVER_CONFIG.workspace}:${rawName}`;
    if (layers.some(l => l.name === fullName)) return;

    const title    = el.querySelector(':scope > Title')?.textContent.trim() || fullName;
    const abstract = el.querySelector(':scope > Abstract')?.textContent.trim() || '';
    const crsList  = Array.from(el.querySelectorAll(':scope > CRS')).map(c => c.textContent.trim());

    let bbox = null;
    const ex = el.querySelector(':scope > EX_GeographicBoundingBox');
    if (ex) {
      const w = parseFloat(ex.querySelector('westBoundLongitude')?.textContent);
      const s = parseFloat(ex.querySelector('southBoundLatitude')?.textContent);
      const e = parseFloat(ex.querySelector('eastBoundLongitude')?.textContent);
      const n = parseFloat(ex.querySelector('northBoundLatitude')?.textContent);
      if ([w, s, e, n].every(Number.isFinite)) bbox = [w, s, e, n];
    }

    const styles = Array.from(el.querySelectorAll(':scope > Style')).map(st => ({
      name:  st.querySelector(':scope > Name')?.textContent.trim() || '',
      title: st.querySelector(':scope > Title')?.textContent.trim() || '',
    })).filter(s => s.name);

    layers.push({ name: fullName, title, abstract, crsList, bbox, styles });
  });
  return layers;
}

/* ─────────────────────────────────────────────────────────────
   SINCRONIZACIÓN EN MAPA LEAFLET (Z-INDEX, ESTILO, OPACIDAD)
───────────────────────────────────────────────────────────── */
function syncWmsLayersOnMap(map) {
  const total = wmsState.layers.length;
  wmsState.layers.forEach((entry, idx) => {
    const zIndex = 300 + (total - idx);
    if (!entry.enabled || !entry.visible) {
      if (entry.leafletLayer && map.hasLayer(entry.leafletLayer)) {
        map.removeLayer(entry.leafletLayer);
      }
      return;
    }

    if (!entry.leafletLayer) {
      const wmsOpts = {
        layers:      entry.name,
        format:      GEOSERVER_CONFIG.defaultFormat,
        transparent: true,
        version:     GEOSERVER_CONFIG.wmsVersion,
        opacity:     entry.opacity,
        zIndex,
        attribution: `GeoServer INE — ${entry.title}`,
      };
      if (entry.activeStyleName) {
        wmsOpts.styles = entry.activeStyleName;
      }
      if (entry.customStyle) {
        const sld = _buildSldBody(entry.name, entry.geomType, {
          ...entry.defaultStyle,
          ...entry.customStyle,
        });
        if (sld.length < 1800) {
          wmsOpts.SLD_BODY = sld;
        }
      }
      entry.leafletLayer = L.tileLayer.wms(GEOSERVER_CONFIG.wmsUrl, wmsOpts);
    }

    entry.leafletLayer.setZIndex(zIndex);
    entry.leafletLayer.setOpacity(entry.opacity);
    if (!map.hasLayer(entry.leafletLayer)) {
      entry.leafletLayer.addTo(map);
    }

    if (entry.customStyle?.cssFilter) {
      const cont = entry.leafletLayer.getContainer();
      if (cont) cont.style.filter = entry.customStyle.cssFilter;
    }
  });
}

function _applyWmsOpacity(entry, opacity01) {
  entry.opacity = opacity01;
  if (entry._rafId) cancelAnimationFrame(entry._rafId);
  entry._rafId = requestAnimationFrame(() => {
    if (entry.leafletLayer) {
      entry.leafletLayer.setOpacity(opacity01);
    }
  });
  _persistWmsState();
}

function _applyWmsCustomStyle(entry, stylePatch) {
  entry.customStyle = { ...(entry.customStyle || _cloneObj(entry.defaultStyle)), ...stylePatch };
  clearTimeout(entry._debounceTimer);
  entry._debounceTimer = setTimeout(() => {
    if (!entry.leafletLayer) {
      _persistWmsState();
      return;
    }
    const merged = { ...entry.defaultStyle, ...entry.customStyle };
    const sld = _buildSldBody(entry.name, entry.geomType, merged);
    if (sld.length < 1800) {
      const cont = entry.leafletLayer.getContainer();
      if (cont) cont.style.filter = '';
      entry.leafletLayer.setParams({ SLD_BODY: sld });
    } else {
      // Fallback visual CSS si SLD excede longitud segura de URL
      const cont = entry.leafletLayer.getContainer();
      if (cont) cont.style.filter = 'hue-rotate(90deg) saturate(1.4)';
    }
    _refreshLegendImage(entry);
    _persistWmsState();
  }, 240);
}

function _applyNamedStyle(entry, styleName) {
  entry.activeStyleName = styleName || null;
  entry.customStyle = null;
  if (entry.leafletLayer) {
    delete entry.leafletLayer.wmsParams.SLD_BODY;
    entry.leafletLayer.setParams({ styles: styleName || '' });
  }
  _refreshLegendImage(entry);
  _persistWmsState();
}

function _resetWmsStyle(entry, cardEl) {
  clearTimeout(entry._debounceTimer);
  entry.opacity         = 1;
  entry.customStyle     = null;
  entry.activeStyleName = null;

  if (entry.leafletLayer) {
    entry.leafletLayer.setOpacity(1);
    const cont = entry.leafletLayer.getContainer();
    if (cont) cont.style.filter = '';
    delete entry.leafletLayer.wmsParams.SLD_BODY;
    entry.leafletLayer.setParams({ styles: entry.defaultStyleName || '' });
  }

  // Actualizar inputs de la tarjeta si están abiertos
  if (cardEl) {
    const slider = cardEl.querySelector('.gs-opacity-slider');
    const opVal  = cardEl.querySelector('.gs-opacity-value');
    if (slider) slider.value = '100';
    if (opVal)  opVal.textContent = '100%';

    const def = entry.defaultStyle;
    const strokeVal = def.stroke || def.fill || '#1565C0';
    const colorInp  = cardEl.querySelector('.gs-color-picker');
    const hexInp    = cardEl.querySelector('.gs-hex-input');
    if (colorInp) colorInp.value = strokeVal;
    if (hexInp)   hexInp.value   = strokeVal;

    const fillInp = cardEl.querySelector('.gs-fill-picker');
    if (fillInp && def.fill) fillInp.value = def.fill;

    const fillCheck = cardEl.querySelector('.gs-fill-enabled');
    if (fillCheck) fillCheck.checked = (def.fillOpacity || 0) > 0;

    const widthInp = cardEl.querySelector('.gs-width-slider');
    const widthVal = cardEl.querySelector('.gs-width-value');
    if (widthInp) {
      const w = def.strokeWidth ?? def.size ?? 2;
      widthInp.value = String(w);
      if (widthVal) widthVal.textContent = `${w} px`;
    }

    const styleSel = cardEl.querySelector('.gs-style-select');
    if (styleSel) styleSel.value = '';
  }

  _refreshLegendImage(entry);
  _persistWmsState();
}

function _refreshLegendImage(entry) {
  const safeId = entry.name.replace(/[^a-zA-Z0-9]/g, '_');
  const img = document.querySelector(`#gs-card-${safeId} .gs-legend-img`);
  if (img) {
    img.src = getWmsLegendUrl(entry);
  }
}

/* ─────────────────────────────────────────────────────────────
   RENDERIZADO DEL PANEL GEOSERVER
───────────────────────────────────────────────────────────── */
let _draggedLayerName = null;

function renderGsLayerPanel(map) {
  const list = document.getElementById('gs-layers-list');
  if (!list) return;

  list.textContent = '';
  const enabledLayers = wmsState.layers.filter(l => l.enabled);

  if (enabledLayers.length === 0) {
    const empty = document.createElement('div');
    empty.className = 'gs-empty-state';
    const txt = document.createElement('div');
    txt.textContent = 'No hay capas publicadas en GeoServer.';
    const linkWrap = document.createElement('div');
    linkWrap.style.cssText = 'font-size:11px;margin-top:6px;';
    const a = document.createElement('a');
    a.href = 'admin/';
    a.target = '_blank';
    a.rel = 'noopener';
    a.textContent = 'Abrir Panel de Administración';
    linkWrap.appendChild(a);
    empty.append(txt, linkWrap);
    list.appendChild(empty);
    updateGsBadge();
    return;
  }

  enabledLayers.forEach((entry, index) => {
    list.appendChild(_createLayerCard(entry, index, enabledLayers.length, wmsState._map || map));
  });

  updateGsBadge();
}

function _createLayerCard(entry, index, total, map) {
  const card = document.createElement('div');
  card.className = `layer-card-v2 ${entry.visible ? 'is-visible' : ''}`;
  card.id = `gs-card-${entry.name.replace(/[^a-zA-Z0-9]/g, '_')}`;
  card.setAttribute('role', 'listitem');
  card.setAttribute('draggable', 'true');
  card.dataset.layerName = entry.name;

  // Drag & Drop nativo HTML5
  card.addEventListener('dragstart', (e) => {
    _draggedLayerName = entry.name;
    card.classList.add('is-dragging');
    e.dataTransfer.effectAllowed = 'move';
    e.dataTransfer.setData('text/plain', entry.name);
  });
  card.addEventListener('dragend', () => {
    _draggedLayerName = null;
    card.classList.remove('is-dragging');
    document.querySelectorAll('.layer-card-v2.drag-over').forEach(el => el.classList.remove('drag-over'));
  });
  card.addEventListener('dragover', (e) => {
    e.preventDefault();
    if (_draggedLayerName && _draggedLayerName !== entry.name) {
      card.classList.add('drag-over');
    }
  });
  card.addEventListener('dragleave', () => card.classList.remove('drag-over'));
  card.addEventListener('drop', (e) => {
    e.preventDefault();
    card.classList.remove('drag-over');
    if (!_draggedLayerName || _draggedLayerName === entry.name) return;
    _moveLayerOrder(_draggedLayerName, entry.name, map);
  });

  // ── Fila principal ──
  const topRow = document.createElement('div');
  topRow.className = 'layer-row-top';

  const dragHandle = document.createElement('span');
  dragHandle.className = 'drag-handle';
  dragHandle.title = 'Arrastrar para reordenar capa';
  dragHandle.setAttribute('aria-hidden', 'true');
  dragHandle.textContent = '⋮⋮';

  const cb = document.createElement('input');
  cb.type = 'checkbox';
  cb.className = 'layer-vis-checkbox';
  cb.checked = entry.visible;
  cb.title = entry.visible ? 'Ocultar capa' : 'Mostrar capa';
  cb.setAttribute('aria-label', `Mostrar u ocultar ${entry.title}`);
  cb.addEventListener('change', () => {
    entry.visible = cb.checked;
    card.classList.toggle('is-visible', entry.visible);
    syncWmsLayersOnMap(map);
    _persistWmsState();
    updateGsBadge();
  });

  const geomBadge = document.createElement('span');
  geomBadge.className = `geom-chip geom-${entry.geomType}`;
  const geomMap = { polygon: 'Polígono', line: 'Línea', point: 'Punto', unknown: 'Capa' };
  geomBadge.textContent = geomMap[entry.geomType] || 'Capa';

  const infoWrap = document.createElement('div');
  infoWrap.className = 'layer-title-wrap';
  const titleEl = document.createElement('div');
  titleEl.className = 'layer-title-text';
  titleEl.textContent = entry.title;
  titleEl.title = entry.title;
  const subEl = document.createElement('div');
  subEl.className = 'layer-sub-text';
  subEl.textContent = entry.name;
  infoWrap.append(titleEl, subEl);

  // Botón acercar a la capa
  const btnZoom = document.createElement('button');
  btnZoom.type = 'button';
  btnZoom.className = 'icon-btn';
  btnZoom.title = `Acercar a ${entry.title}`;
  btnZoom.setAttribute('aria-label', `Acercar mapa a ${entry.title}`);
  btnZoom.innerHTML = `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><circle cx="7" cy="7" r="4.5"/><line x1="10.5" y1="10.5" x2="14" y2="14"/><line x1="7" y1="5" x2="7" y2="9"/><line x1="5" y1="7" x2="9" y2="7"/></svg>`;
  btnZoom.addEventListener('click', () => _zoomToWmsLayer(entry, map));

  // Botón engranaje (abre panel de estilo/opacidad/leyenda)
  const drawerId = `gs-drawer-${entry.name.replace(/[^a-zA-Z0-9]/g, '_')}`;
  const btnGear = document.createElement('button');
  btnGear.type = 'button';
  btnGear.className = 'icon-btn gear-btn';
  btnGear.title = `Configurar estilo y opciones de ${entry.title}`;
  btnGear.setAttribute('aria-label', `Configurar ${entry.title}`);
  btnGear.setAttribute('aria-expanded', 'false');
  btnGear.setAttribute('aria-controls', drawerId);
  btnGear.innerHTML = `<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="8" cy="8" r="2.5"/><path d="M13.2 9.8a1.1 1.1 0 00.2 1.2l.04.04a1.3 1.3 0 11-1.84 1.84l-.04-.04a1.1 1.1 0 00-1.2-.2 1.1 1.1 0 00-.66 1v.11a1.3 1.3 0 11-2.6 0v-.06a1.1 1.1 0 00-.72-1 1.1 1.1 0 00-1.2.2l-.04.04a1.3 1.3 0 11-1.84-1.84l.04-.04a1.1 1.1 0 00.2-1.2 1.1 1.1 0 00-1-.66H2.7a1.3 1.3 0 110-2.6h.06a1.1 1.1 0 001-.72 1.1 1.1 0 00-.2-1.2l-.04-.04a1.3 1.3 0 111.84-1.84l.04.04a1.1 1.1 0 001.2.2h.05a1.1 1.1 0 00.66-1V2.7a1.3 1.3 0 112.6 0v.06a1.1 1.1 0 00.66 1 1.1 1.1 0 001.2-.2l.04-.04a1.3 1.3 0 111.84 1.84l-.04.04a1.1 1.1 0 00-.2 1.2v.05a1.1 1.1 0 001 .66h.11a1.3 1.3 0 110 2.6h-.06a1.1 1.1 0 00-1 .66z"/></svg>`;

  topRow.append(dragHandle, cb, infoWrap, geomBadge, btnZoom, btnGear);

  // ── Fila de descargas WFS ──
  const dlRow = document.createElement('div');
  dlRow.className = 'layer-downloads-row';
  const formats = [
    { fmt: 'SHAPE-ZIP',        cls: 'shp',  label: 'SHP',  tip: 'Descargar Shapefile vía WFS (.zip)' },
    { fmt: 'application/json', cls: 'json', label: 'JSON', tip: 'Descargar GeoJSON vía WFS' },
    { fmt: 'geopackage',       cls: 'gpkg', label: 'GPKG', tip: 'Descargar GeoPackage vía WFS' },
  ];
  formats.forEach(f => {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = `btn-download ${f.cls}`;
    b.title = f.tip;
    b.textContent = f.label;
    b.addEventListener('click', () => _downloadWfs(entry.name, entry.title, f.fmt));
    dlRow.appendChild(b);
  });

  // ── Menú desplegable de configuración (engranaje) ──
  const drawer = _createWmsSettingsDrawer(entry, drawerId, card, index, total, map);

  btnGear.addEventListener('click', () => {
    const isOpen = drawer.classList.toggle('open');
    btnGear.setAttribute('aria-expanded', String(isOpen));
    btnGear.classList.toggle('active', isOpen);
    if (isOpen) _refreshLegendImage(entry);
  });

  card.append(topRow, dlRow, drawer);
  return card;
}

function _createWmsSettingsDrawer(entry, drawerId, card, index, total, map) {
  const drawer = document.createElement('div');
  drawer.id = drawerId;
  drawer.className = 'layer-drawer';

  // 1. Opacidad
  const opGroup = document.createElement('div');
  opGroup.className = 'drawer-group';
  const opHeader = document.createElement('div');
  opHeader.className = 'drawer-label-row';
  const opLabel = document.createElement('label');
  opLabel.textContent = 'Transparencia (opacidad)';
  const opVal = document.createElement('span');
  opVal.className = 'gs-opacity-value drawer-val';
  opVal.textContent = `${Math.round(entry.opacity * 100)}%`;
  opHeader.append(opLabel, opVal);

  const opSlider = document.createElement('input');
  opSlider.type = 'range';
  opSlider.className = 'gs-opacity-slider drawer-range';
  opSlider.min = '0';
  opSlider.max = '100';
  opSlider.value = String(Math.round(entry.opacity * 100));
  opSlider.setAttribute('aria-label', `Opacidad de ${entry.title}`);
  opLabel.htmlFor = `${drawerId}-op`;
  opSlider.id = `${drawerId}-op`;

  opSlider.addEventListener('input', () => {
    const pct = Number(opSlider.value);
    opVal.textContent = `${pct}%`;
    _applyWmsOpacity(entry, pct / 100);
  });
  opGroup.append(opHeader, opSlider);

  // 2. Estilos nombrados (si GeoServer ofrece más de uno)
  if (entry.styles && entry.styles.length > 1) {
    const stGroup = document.createElement('div');
    stGroup.className = 'drawer-group';
    const stLabel = document.createElement('label');
    stLabel.textContent = 'Estilo publicado en GeoServer';
    stLabel.htmlFor = `${drawerId}-style`;
    const sel = document.createElement('select');
    sel.id = `${drawerId}-style`;
    sel.className = 'gs-style-select drawer-select';
    const defOpt = document.createElement('option');
    defOpt.value = '';
    defOpt.textContent = '-- Estilo predeterminado --';
    sel.appendChild(defOpt);
    entry.styles.forEach(s => {
      const opt = document.createElement('option');
      opt.value = s.name;
      opt.textContent = s.title || s.name;
      if (entry.activeStyleName === s.name) opt.selected = true;
      sel.appendChild(opt);
    });
    sel.addEventListener('change', () => _applyNamedStyle(entry, sel.value));
    stGroup.append(stLabel, sel);
    drawer.appendChild(stGroup);
  }

  // 3. Color dinámico vía SLD_BODY
  const colorGroup = document.createElement('div');
  colorGroup.className = 'drawer-group';
  const colorTitle = document.createElement('div');
  colorTitle.className = 'drawer-label-row';
  const colorLbl = document.createElement('span');
  colorLbl.textContent = entry.geomType === 'point' ? 'Color de punto (SLD dinámico)' : 'Color de trazo (SLD dinámico)';
  colorTitle.appendChild(colorLbl);

  const activeStyle = { ...entry.defaultStyle, ...(entry.customStyle || {}) };
  const currentHex  = isValidHexColor(entry.geomType === 'point' ? activeStyle.fill : activeStyle.stroke)
    ? (entry.geomType === 'point' ? activeStyle.fill : activeStyle.stroke)
    : '#1565C0';

  const swatchRow = document.createElement('div');
  swatchRow.className = 'swatch-row';

  const colorPicker = document.createElement('input');
  colorPicker.type = 'color';
  colorPicker.className = 'gs-color-picker drawer-color';
  colorPicker.value = currentHex;
  colorPicker.setAttribute('aria-label', `Selector de color de ${entry.title}`);

  const hexInput = document.createElement('input');
  hexInput.type = 'text';
  hexInput.className = 'gs-hex-input drawer-hex';
  hexInput.value = currentHex;
  hexInput.maxLength = 7;
  hexInput.setAttribute('aria-label', `Código hexadecimal de color de ${entry.title}`);

  const updatePrimaryColor = (hex) => {
    if (!isValidHexColor(hex)) return;
    colorPicker.value = hex;
    hexInput.value    = hex;
    hexInput.classList.remove('invalid');
    if (entry.geomType === 'point') {
      _applyWmsCustomStyle(entry, { fill: hex });
    } else {
      _applyWmsCustomStyle(entry, { stroke: hex });
    }
  };

  COLOR_SWATCHES.forEach(c => {
    const sw = document.createElement('button');
    sw.type = 'button';
    sw.className = 'color-swatch';
    sw.style.backgroundColor = c;
    sw.title = `Aplicar color ${c}`;
    sw.setAttribute('aria-label', `Color ${c}`);
    sw.addEventListener('click', () => updatePrimaryColor(c));
    swatchRow.appendChild(sw);
  });

  const pickerRow = document.createElement('div');
  pickerRow.className = 'picker-row';
  colorPicker.addEventListener('input', () => updatePrimaryColor(colorPicker.value));
  hexInput.addEventListener('input', () => {
    const val = hexInput.value.trim();
    if (isValidHexColor(val)) {
      updatePrimaryColor(val);
    } else {
      hexInput.classList.add('invalid');
    }
  });
  pickerRow.append(colorPicker, hexInput);

  colorGroup.append(colorTitle, swatchRow, pickerRow);

  // Relleno opcional para polígonos
  if (entry.geomType === 'polygon') {
    const fillRow = document.createElement('div');
    fillRow.className = 'picker-row';
    fillRow.style.marginTop = '6px';

    const fillChk = document.createElement('input');
    fillChk.type = 'checkbox';
    fillChk.className = 'gs-fill-enabled';
    fillChk.id = `${drawerId}-fill-chk`;
    fillChk.checked = (activeStyle.fillOpacity || 0) > 0;

    const fillLbl = document.createElement('label');
    fillLbl.htmlFor = fillChk.id;
    fillLbl.textContent = 'Relleno';
    fillLbl.style.fontSize = '11px';

    const fillPicker = document.createElement('input');
    fillPicker.type = 'color';
    fillPicker.className = 'gs-fill-picker drawer-color';
    fillPicker.value = isValidHexColor(activeStyle.fill) ? activeStyle.fill : currentHex;
    fillPicker.setAttribute('aria-label', `Color de relleno de ${entry.title}`);

    const applyFill = () => {
      _applyWmsCustomStyle(entry, {
        fill:        fillPicker.value,
        fillOpacity: fillChk.checked ? 0.28 : 0,
      });
    };
    fillChk.addEventListener('change', applyFill);
    fillPicker.addEventListener('input', () => {
      if (!fillChk.checked) fillChk.checked = true;
      applyFill();
    });
    fillRow.append(fillChk, fillLbl, fillPicker);
    colorGroup.appendChild(fillRow);
  }

  // Grosor / Tamaño de punto
  const wRow = document.createElement('div');
  wRow.className = 'drawer-group';
  const wHead = document.createElement('div');
  wHead.className = 'drawer-label-row';
  const wLbl = document.createElement('label');
  wLbl.htmlFor = `${drawerId}-w`;
  wLbl.textContent = entry.geomType === 'point' ? 'Tamaño de punto' : 'Grosor de línea';
  const curW = entry.geomType === 'point' ? (activeStyle.size ?? 5) : (activeStyle.strokeWidth ?? 2);
  const wVal = document.createElement('span');
  wVal.className = 'gs-width-value drawer-val';
  wVal.textContent = `${curW} px`;
  wHead.append(wLbl, wVal);

  const wSlider = document.createElement('input');
  wSlider.type = 'range';
  wSlider.id = `${drawerId}-w`;
  wSlider.className = 'gs-width-slider drawer-range';
  wSlider.min = entry.geomType === 'point' ? '3' : '1';
  wSlider.max = entry.geomType === 'point' ? '14' : '6';
  wSlider.step = '0.5';
  wSlider.value = String(curW);
  wSlider.addEventListener('input', () => {
    const val = Number(wSlider.value);
    wVal.textContent = `${val} px`;
    if (entry.geomType === 'point') {
      _applyWmsCustomStyle(entry, { size: val });
    } else {
      _applyWmsCustomStyle(entry, { strokeWidth: val });
    }
  });
  wRow.append(wHead, wSlider);

  // 4. Orden accesible por teclado + Restablecer
  const actionsRow = document.createElement('div');
  actionsRow.className = 'drawer-actions-row';

  const btnUp = document.createElement('button');
  btnUp.type = 'button';
  btnUp.className = 'drawer-mini-btn';
  btnUp.textContent = '↑ Subir';
  btnUp.disabled = index === 0;
  btnUp.title = 'Subir capa en el orden visual';
  btnUp.addEventListener('click', () => _shiftLayerOrder(entry.name, -1, map));

  const btnDown = document.createElement('button');
  btnDown.type = 'button';
  btnDown.className = 'drawer-mini-btn';
  btnDown.textContent = '↓ Bajar';
  btnDown.disabled = index === total - 1;
  btnDown.title = 'Bajar capa en el orden visual';
  btnDown.addEventListener('click', () => _shiftLayerOrder(entry.name, 1, map));

  const btnReset = document.createElement('button');
  btnReset.type = 'button';
  btnReset.className = 'drawer-mini-btn reset-btn';
  btnReset.textContent = '↺ Restablecer';
  btnReset.title = 'Restablecer estilo original de la capa';
  btnReset.addEventListener('click', () => _resetWmsStyle(entry, card));

  actionsRow.append(btnUp, btnDown, btnReset);

  // 5. Leyenda GetLegendGraphic
  const legendBox = document.createElement('div');
  legendBox.className = 'drawer-legend-box';
  const legendTitle = document.createElement('div');
  legendTitle.className = 'drawer-sub-title';
  legendTitle.textContent = 'Simbología (GetLegendGraphic)';
  const legendImg = document.createElement('img');
  legendImg.className = 'gs-legend-img';
  legendImg.alt = `Leyenda de ${entry.title}`;
  legendImg.loading = 'lazy';
  legendBox.append(legendTitle, legendImg);

  // 6. Metadatos GetCapabilities
  const metaBox = document.createElement('details');
  metaBox.className = 'drawer-meta';
  const metaSum = document.createElement('summary');
  metaSum.textContent = 'Metadatos WMS';
  const metaBody = document.createElement('div');
  metaBody.className = 'drawer-meta-body';
  const bboxTxt = entry.bbox ? entry.bbox.map(n => Number(n).toFixed(3)).join(', ') : 'No disponible';
  metaBody.textContent =
    `Capa: ${entry.name}\n` +
    `CRS: ${(entry.crsList || []).join(', ')}\n` +
    `BBox (WGS84): [${bboxTxt}]` +
    (entry.abstract ? `\nResumen: ${entry.abstract}` : '');
  metaBox.append(metaSum, metaBody);

  drawer.append(opGroup, colorGroup, wRow, actionsRow, legendBox, metaBox);
  return drawer;
}

/* ─────────────────────────────────────────────────────────────
   REORDENAMIENTO Y ACCIONES MASIVAS
───────────────────────────────────────────────────────────── */
function _moveLayerOrder(sourceName, targetName, map) {
  const fromIdx = wmsState.layers.findIndex(l => l.name === sourceName);
  const toIdx   = wmsState.layers.findIndex(l => l.name === targetName);
  if (fromIdx === -1 || toIdx === -1 || fromIdx === toIdx) return;

  const [moved] = wmsState.layers.splice(fromIdx, 1);
  wmsState.layers.splice(toIdx, 0, moved);
  syncWmsLayersOnMap(map);
  renderGsLayerPanel(map);
  _persistWmsState();
}

function _shiftLayerOrder(layerName, delta, map) {
  const idx = wmsState.layers.findIndex(l => l.name === layerName);
  const next = idx + delta;
  if (idx === -1 || next < 0 || next >= wmsState.layers.length) return;
  const [moved] = wmsState.layers.splice(idx, 1);
  wmsState.layers.splice(next, 0, moved);
  syncWmsLayersOnMap(map);
  renderGsLayerPanel(map);
  _persistWmsState();
}

function setAllWmsVisibility(visible, map) {
  const _m = map || wmsState._map;
  wmsState.layers.forEach(l => {
    if (l.enabled) l.visible = visible;
  });
  syncWmsLayersOnMap(_m);
  renderGsLayerPanel(_m);
  _persistWmsState();
}

function _zoomToWmsLayer(entry, map) {
  const bbox = entry.bbox || KNOWN_LAYERS[entry.name]?.bbox;
  if (bbox && bbox.length === 4) {
    const [w, s, e, n] = bbox;
    map.fitBounds([[s, w], [n, e]], { padding: [24, 24], animate: true });
    if (!entry.visible) {
      entry.visible = true;
      syncWmsLayersOnMap(map);
      renderGsLayerPanel(map);
      _persistWmsState();
    }
  } else {
    map.fitBounds(MAP_INITIAL_VIEW.bounds, { padding: [20, 20], animate: true });
  }
}

/* ─────────────────────────────────────────────────────────────
   GETFEATUREINFO (WMS 1.3.0, EPSG:3857, JSON)
───────────────────────────────────────────────────────────── */
async function queryVisibleWmsAt(latlng, map) {
  const visibleLayers = wmsState.layers.filter(l => l.enabled && l.visible);
  if (visibleLayers.length === 0) {
    return { noLayers: true, results: [] };
  }

  const bounds = map.getBounds();
  const size   = map.getSize();
  const crs    = L.CRS.EPSG3857;
  const nw     = crs.project(bounds.getNorthWest());
  const se     = crs.project(bounds.getSouthEast());
  const bbox   = `${nw.x},${se.y},${se.x},${nw.y}`;

  const pt = map.latLngToContainerPoint(latlng);
  const i  = Math.round(pt.x);
  const j  = Math.round(pt.y);

  const requests = visibleLayers.map(async (entry) => {
    const url = new URL(GEOSERVER_CONFIG.wmsUrl, window.location.origin);
    url.searchParams.set('SERVICE', 'WMS');
    url.searchParams.set('VERSION', GEOSERVER_CONFIG.wmsVersion);
    url.searchParams.set('REQUEST', 'GetFeatureInfo');
    url.searchParams.set('LAYERS', entry.name);
    url.searchParams.set('QUERY_LAYERS', entry.name);
    url.searchParams.set('CRS', 'EPSG:3857');
    url.searchParams.set('BBOX', bbox);
    url.searchParams.set('WIDTH', String(size.x));
    url.searchParams.set('HEIGHT', String(size.y));
    url.searchParams.set('I', String(i));
    url.searchParams.set('J', String(j));
    url.searchParams.set('INFO_FORMAT', 'application/json');
    url.searchParams.set('FEATURE_COUNT', '5');

    const resp = await fetch(url.toString(), { signal: AbortSignal.timeout(8000) });
    if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
    const data = await resp.json();
    return {
      layerName:  entry.name,
      layerTitle: entry.title,
      features:   Array.isArray(data.features) ? data.features : [],
    };
  });

  const settled = await Promise.allSettled(requests);
  const results = [];
  settled.forEach(r => {
    if (r.status === 'fulfilled' && r.value.features.length > 0) {
      results.push(r.value);
    }
  });

  return { noLayers: false, results };
}

/* ─────────────────────────────────────────────────────────────
   BUSCADOR WFS CON CQL_FILTER
───────────────────────────────────────────────────────────── */
async function searchGeoServerFeatures(queryText) {
  const clean = String(queryText || '').trim().replace(/'/g, "''");
  if (clean.length < 2) return [];

  const targets = [
    { layer: 'INE:departamentos_16', label: 'Departamento', field: 'departamen' },
    { layer: 'INE:municipios_16',    label: 'Municipio',    field: 'municipio' },
    { layer: 'INE:poblados_16',      label: 'Poblado',      field: 'lugar_pobl' },
  ];

  const searches = targets.map(async (t) => {
    const url = new URL(GEOSERVER_CONFIG.wfsUrl, window.location.origin);
    url.searchParams.set('service', 'WFS');
    url.searchParams.set('version', GEOSERVER_CONFIG.wfsVersion);
    url.searchParams.set('request', 'GetFeature');
    url.searchParams.set('typeNames', t.layer);
    url.searchParams.set('outputFormat', 'application/json');
    url.searchParams.set('srsName', 'EPSG:4326');
    url.searchParams.set('count', '6');
    url.searchParams.set('cql_filter', `${t.field} ILIKE '%${clean}%'`);

    const resp = await fetch(url.toString(), { signal: AbortSignal.timeout(7000) });
    if (!resp.ok) return [];
    const data = await resp.json();
    return (data.features || []).map(f => ({
      layerName:  t.layer,
      layerLabel: t.label,
      name:       f.properties?.[t.field] || 'Sin nombre',
      feature:    f,
    }));
  });

  const all = await Promise.allSettled(searches);
  return all.flatMap(r => (r.status === 'fulfilled' ? r.value : []));
}

/* ─────────────────────────────────────────────────────────────
   DESCARGA WFS BAJO DEMANDA
───────────────────────────────────────────────────────────── */
async function _downloadWfs(layerName, layerTitle, format = 'application/json') {
  showDownloadToast(`Descargando ${layerTitle}...`, 'info');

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
      href:     blobUrl,
      download: `${layerName.replace(':', '_')}.${ext}`,
    });
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(blobUrl);

    showDownloadToast(`${layerTitle} descargada${countMsg}`, 'success');
  } catch (err) {
    showDownloadToast(`Error: ${err.message}`, 'error');
    console.error('[geoportal] _downloadWfs:', err);
  }
}

/* ─────────────────────────────────────────────────────────────
   RECARGA Y UTILIDADES DE UI
───────────────────────────────────────────────────────────── */
function refreshGsPanel(map) {
  const _m = map || wmsState._map;
  if (!_m) return;

  const existing = {};
  wmsState.layers.forEach(e => { existing[e.name] = e.leafletLayer; });
  wmsState.layers.forEach(e => {
    if (e.leafletLayer && _m.hasLayer(e.leafletLayer)) {
      _m.removeLayer(e.leafletLayer);
    }
  });

  wmsState.layers = _buildLayerList(existing);
  syncWmsLayersOnMap(_m);
  renderGsLayerPanel(_m);
}

async function reloadCapabilities(map) {
  const _m = map || wmsState._map;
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

function showGsPanelMessage(msg, type = 'info') {
  const el = document.getElementById('gs-message');
  if (!el) return;
  el.textContent = msg;
  el.className = `gs-message gs-message-${type}`;
  el.style.display = 'block';
  clearTimeout(el._timer);
  el._timer = setTimeout(() => { el.style.display = 'none'; }, 4000);
}

function updateGsBadge() {
  const badge = document.getElementById('gs-layer-badge');
  const activeCount = wmsState.layers.filter(l => l.enabled && l.visible).length;
  const totalCount  = wmsState.layers.filter(l => l.enabled).length;
  if (badge) badge.textContent = `${activeCount}/${totalCount}`;
  if (typeof wmsState._onStateChange === 'function') {
    wmsState._onStateChange();
  }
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
    box-shadow:0 4px 20px rgba(0,0,0,0.3); max-width:90vw; text-align:center;
  `;
  toast.textContent = msg;
  document.body.appendChild(toast);
  setTimeout(() => { toast.parentNode && toast.remove(); }, 4000);
}

/* ─────────────────────────────────────────────────────────────
   EXPORTAR GLOBALES
───────────────────────────────────────────────────────────── */
window.initGeoServerPanel      = initGeoServerPanel;
window.refreshGsPanel          = refreshGsPanel;
window.reloadCapabilities      = reloadCapabilities;
window.setAllWmsVisibility     = setAllWmsVisibility;
window.queryVisibleWmsAt       = queryVisibleWmsAt;
window.searchGeoServerFeatures = searchGeoServerFeatures;
window.showDownloadToast       = showDownloadToast;
window.COLOR_SWATCHES          = COLOR_SWATCHES;
window.wmsState                = wmsState;
