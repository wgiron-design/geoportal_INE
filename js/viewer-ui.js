/**
 * viewer-ui.js — Inicialización del Mapa Leaflet, Herramientas, Impresión y Responsive
 * ====================================================================================
 */

'use strict';

(function initViewerUI() {
  if (typeof proj4 !== 'undefined') {
    proj4.defs('EPSG:32616', '+proj=utm +zone=16 +datum=WGS84 +units=m +no_defs');
  }

  const icons = window.PortalIcons || {};

  // Rellenar íconos SVG estáticos en el DOM
  document.querySelectorAll('[data-icon]').forEach(el => {
    const key = el.getAttribute('data-icon');
    if (icons[key]) {
      el.innerHTML = icons[key];
    }
  });

  window.showToast = function showToast(message, type = 'info', duration = 3500) {
    const container = document.getElementById('toast-container');
    if (!container) return;

    const toast = document.createElement('div');
    toast.className = `portal-toast toast-${type}`;
    toast.setAttribute('role', 'status');

    const span = document.createElement('span');
    span.textContent = String(message || '');

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'portal-toast-close';
    closeBtn.setAttribute('aria-label', 'Cerrar notificación');
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', () => toast.remove());

    toast.append(span, closeBtn);
    container.appendChild(toast);

    if (duration > 0) {
      setTimeout(() => {
        if (toast.parentNode) toast.remove();
      }, duration);
    }
  };
  window.showDownloadToast = window.showToast;

  const portalStateInit = loadPortalState();
  const _bmAlias = { esri_sat: 'satellite', carto_dark: 'dark', carto_light: 'osm' };
  const _cfgBasemap = window.__PORTAL_CONFIG__?.map?.default_basemap;
  const _defaultBasemap = _bmAlias[_cfgBasemap] || (['osm', 'satellite', 'dark', 'topo'].includes(_cfgBasemap) ? _cfgBasemap : 'osm');

  const hashView = window.parsePortalHash ? window.parsePortalHash() : null;

  const state = {
    activeTool:         null, // 'identify' | 'measure' | 'measure-area' | null
    isDrawing:          false,
    measurePoints:      [],
    measurePolyline:    null,
    measureTempLine:    null,
    measureMarkerLayer: null,
    activeBasemapKey:   hashView?.bm || portalStateInit.basemap || _defaultBasemap,
    basemapOpacity:     portalStateInit.basemapOpacity ?? 1,
    drawnLayers:        [],
    _basemapRaf:        null,
  };
  window.state = state;

  const BASEMAPS = {
    osm: L.tileLayer(
      'https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png',
      {
        maxZoom: 19,
        attribution: '© <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">OpenStreetMap</a>',
      }
    ),
    satellite: L.tileLayer(
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
      {
        maxZoom: 19,
        attribution: '© Esri, Maxar, Earthstar Geographics',
      }
    ),
    dark: L.tileLayer(
      'https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png',
      {
        maxZoom: 19,
        subdomains: 'abcd',
        attribution: '© OpenStreetMap © CARTO',
      }
    ),
    topo: L.tileLayer(
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}',
      {
        maxZoom: 19,
        attribution: '© Esri, HERE, Garmin, USGS',
      }
    ),
  };

  const map = L.map('map', {
    center:             hashView?.center || MAP_INITIAL_VIEW.center,
    zoom:               hashView?.zoom ?? MAP_INITIAL_VIEW.zoom,
    minZoom:            MAP_INITIAL_VIEW.minZoom,
    maxZoom:            MAP_INITIAL_VIEW.maxZoom,
    zoomControl:        false,
    attributionControl: true,
    preferCanvas:       true,
  });
  window.map = map;
  let _userInteracted = false;
  map.on('movestart zoomstart', () => { _userInteracted = true; });

  const initialBasemap = BASEMAPS[state.activeBasemapKey] || BASEMAPS.osm;
  initialBasemap.setOpacity(state.basemapOpacity);
  initialBasemap.addTo(map);

  // Control propio: Acercar, Alejar y Centrar
  const ZoomAndCenterControl = L.Control.extend({
    options: { position: 'topleft' },
    onAdd: function (m) {
      const container = L.DomUtil.create('div', 'ine-zoom-control leaflet-control');
      L.DomEvent.disableClickPropagation(container);
      L.DomEvent.disableScrollPropagation(container);

      const mkBtn = (label, title, svgHtml, onClick) => {
        const btn = L.DomUtil.create('button', 'ine-zoom-btn', container);
        btn.type = 'button';
        btn.title = title;
        btn.setAttribute('aria-label', label);
        btn.innerHTML = svgHtml;
        btn.addEventListener('click', (ev) => {
          ev.preventDefault();
          onClick();
        });
        return btn;
      };

      mkBtn('Acercar', 'Acercar', '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/></svg>', () => m.zoomIn(1));
      mkBtn('Alejar', 'Alejar', '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><line x1="5" y1="12" x2="19" y2="12"/></svg>', () => m.zoomOut(1));
      mkBtn('Centrar vista', 'Centrar vista inicial', icons.target || '⌖', () => centerMap());
      return container;
    },
  });
  new ZoomAndCenterControl().addTo(map);

  L.control.scale({ position: 'bottomleft', metric: true, imperial: false }).addTo(map);

  // Parche Leaflet.draw readableArea
  if (window.L && L.GeometryUtil) {
    L.GeometryUtil.readableArea = function (area, isMetric, precision) {
      const prec = L.extend({ km: 2, ha: 2, m: 0 }, precision || {});
      if (isMetric !== false) {
        if (area >= 1000000) return (area / 1000000).toFixed(prec.km) + ' km²';
        if (area >= 10000) return (area / 10000).toFixed(prec.ha) + ' ha';
        return area.toFixed(prec.m) + ' m²';
      }
      const yards = area * 1.19599;
      return yards >= 4840 ? (yards / 4840).toFixed(2) + ' acres' : yards.toFixed(0) + ' yd²';
    };
  }

  const drawnItems = new L.FeatureGroup().addTo(map);
  const drawControl = new L.Control.Draw({
    position: 'topright',
    edit: { featureGroup: drawnItems, remove: true },
    draw: {
      polyline:  { shapeOptions: { color: '#15803D', weight: 3, opacity: 0.9 }, metric: true, feet: false },
      polygon:   { allowIntersection: false, showArea: true, metric: true, shapeOptions: { color: '#1565C0', fillColor: '#60A5FA', fillOpacity: 0.25, weight: 2 } },
      rectangle: { showArea: true, metric: true, shapeOptions: { color: '#EA580C', fillColor: '#FDBA74', fillOpacity: 0.25, weight: 2 } },
      circle:    { metric: true, shapeOptions: { color: '#7C3AED', fillColor: '#DDD6FE', fillOpacity: 0.25, weight: 2 } },
      marker:    true,
      circlemarker: false,
    },
  });
  map.addControl(drawControl);

  const DOM = {
    sidebar:         document.getElementById('sidebar'),
    sidebarBackdrop: document.getElementById('sidebar-backdrop'),
    btnToggleSide:   document.getElementById('btn-toggle-sidebar'),
    btnCloseMobile:  document.getElementById('btn-close-sidebar-mobile'),
    btnIdentify:     document.getElementById('btn-identify'),
    btnMeasure:      document.getElementById('btn-measure'),
    btnMeasureArea:  document.getElementById('btn-measure-area'),
    btnToggleDraw:   document.getElementById('btn-toggle-draw'),
    btnMeasureMenu:  document.getElementById('btn-measure-menu'),
    measureMenu:     document.getElementById('measure-dropdown-menu'),
    btnShareView:    document.getElementById('btn-share-view'),
    toolStatus:      document.getElementById('tool-status'),
    layerCountBadge: document.getElementById('layer-count-badge'),
    drawnSection:    document.getElementById('drawn-layers-section'),
    drawnBadge:      document.getElementById('drawn-layer-badge'),
    drawnList:       document.getElementById('drawn-layers-list'),
    mapEl:           document.getElementById('map'),
    coordBar:        document.getElementById('coord-bar'),
    btnCopyCoords:   document.getElementById('btn-copy-coords'),
    infoPanel:       document.getElementById('info-panel'),
    infoPanelClose:  document.getElementById('info-panel-close'),
    measurePanel:    document.getElementById('measure-panel'),
    measureDistance: document.getElementById('measure-distance'),
    measureUnit:     document.getElementById('measure-unit'),
    bmOpacitySlider: document.getElementById('basemap-opacity-slider'),
    bmOpacityVal:    document.getElementById('basemap-opacity-val'),
  };

  function centerMap() {
    const mapCfg = window.PortalEngine?.getConfig()?.map || MAP_INITIAL_VIEW;
    const targetCenter = Array.isArray(mapCfg.center) && mapCfg.center.length === 2 ? mapCfg.center : MAP_INITIAL_VIEW.center;
    const targetZoom = typeof mapCfg.zoom === 'number' ? mapCfg.zoom : MAP_INITIAL_VIEW.zoom;
    map.setView(targetCenter, targetZoom, { animate: true });
  }
  window.centerMap = centerMap;

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function updatePrintMetadata() {
    const dateEl = document.getElementById('print-date');
    const coordsEl = document.getElementById('print-coords-info');
    const legendBox = document.getElementById('print-legend-box');
    const compassEl = document.getElementById('print-compass');

    if (dateEl) {
      dateEl.textContent = new Date().toLocaleString('es-GT', { dateStyle: 'medium', timeStyle: 'short' });
    }
    if (coordsEl && map) {
      const c = map.getCenter();
      coordsEl.textContent = `Centro: ${c.lat.toFixed(4)}, ${c.lng.toFixed(4)} | Zoom: ${map.getZoom()} | Base: ${state.activeBasemapKey.toUpperCase()}`;
    }
    if (compassEl && icons.compass) {
      compassEl.innerHTML = icons.compass;
    }
    if (legendBox) {
      const cfgLayers = window.PortalEngine?.getConfig()?.layers || [];
      const activeLayers = cfgLayers.filter(l => l.visible);
      if (!activeLayers.length) {
        legendBox.innerHTML = '<span>Sin capas temáticas activas.</span>';
      } else {
        legendBox.innerHTML = activeLayers.map(l => {
          const sw = window.PortalEngine?.buildLayerSwatchSvg ? window.PortalEngine.buildLayerSwatchSvg(l) : '';
          return `<div class="print-legend-item">${sw}<span>${escapeHtml(l.title)}</span></div>`;
        }).join('');
      }
    }
    map.invalidateSize();
  }
  window.updatePrintMetadata = updatePrintMetadata;
  window.addEventListener('beforeprint', updatePrintMetadata);

  function updateGlobalLayerBadge() {
    const cfgLayers = (window.PortalEngine?.getConfig()?.layers) || (window.__PORTAL_CONFIG__?.layers) || [];
    const activeCount = cfgLayers.filter(l => l.visible).length;
    if (DOM.layerCountBadge) {
      DOM.layerCountBadge.textContent = `${activeCount}/${cfgLayers.length}`;
    }
  }
  window.updateGlobalLayerBadge = updateGlobalLayerBadge;

  let _hashTimer = null;
  function syncUrlHash() {
    if (!window.PortalEngine?.getConfig()) return;
    clearTimeout(_hashTimer);
    _hashTimer = setTimeout(() => {
      if (!window.buildPortalHash || !window.PortalEngine?.getConfig()) return;
      const cfgLayers = window.PortalEngine.getConfig().layers || [];
      const activeIds = cfgLayers.filter(l => l.visible).map(l => l.id);
      const hash = window.buildPortalHash({
        center: map.getCenter(),
        zoom: map.getZoom(),
        basemap: state.activeBasemapKey,
        activeLayerIds: activeIds,
      });
      history.replaceState(null, '', hash);
    }, 280);
  }
  window.syncUrlHash = syncUrlHash;
  map.on('moveend', syncUrlHash);

  DOM.btnShareView?.addEventListener('click', async () => {
    const cfgLayers = (window.PortalEngine?.getConfig()?.layers) || [];
    const activeIds = cfgLayers.filter(l => l.visible).map(l => l.id);
    const hash = window.buildPortalHash({
      center: map.getCenter(),
      zoom: map.getZoom(),
      basemap: state.activeBasemapKey,
      activeLayerIds: activeIds,
    });
    history.replaceState(null, '', hash);
    const fullUrl = `${window.location.origin}${window.location.pathname}${hash}`;
    try {
      await navigator.clipboard.writeText(fullUrl);
      window.showToast('Enlace con vista y capas activas copiado al portapapeles.', 'success');
    } catch (_) {
      window.showToast(`Enlace: ${fullUrl}`, 'info');
    }
  });

  // Sidebar colapsable + móvil
  function isMobileView() {
    return window.matchMedia('(max-width: 768px)').matches;
  }

  function setSidebarOpen(open) {
    if (isMobileView()) {
      if (open) DOM.infoPanel?.classList.remove('visible');
      DOM.sidebar.classList.toggle('mobile-open', open);
      DOM.sidebarBackdrop.classList.toggle('visible', open);
    } else {
      DOM.sidebar.classList.toggle('collapsed', !open);
    }
    DOM.btnToggleSide?.setAttribute('aria-expanded', String(open));
    setTimeout(() => map.invalidateSize(), 220);
  }
  if (DOM.btnToggleSide) {
    DOM.btnToggleSide.setAttribute('aria-expanded', String(!isMobileView()));
  }

  const btnMobileTools = document.getElementById('btn-mobile-tools');
  const mapToolGroup = document.getElementById('map-tool-group');
  btnMobileTools?.addEventListener('click', (e) => {
    e.stopPropagation();
    const open = mapToolGroup?.classList.toggle('mobile-open');
    btnMobileTools.setAttribute('aria-expanded', String(Boolean(open)));
    btnMobileTools.classList.toggle('active', Boolean(open));
  });

  DOM.btnToggleSide?.addEventListener('click', () => {
    if (isMobileView()) setSidebarOpen(!DOM.sidebar.classList.contains('mobile-open'));
    else setSidebarOpen(DOM.sidebar.classList.contains('collapsed'));
  });
  DOM.btnCloseMobile?.addEventListener('click', () => setSidebarOpen(false));
  DOM.sidebarBackdrop?.addEventListener('click', () => setSidebarOpen(false));

  // Tabs del Sidebar
  const tabs = Array.from(document.querySelectorAll('.sidebar-tab'));
  function activateTab(tab) {
    tabs.forEach(t => {
      t.classList.remove('active');
      t.setAttribute('aria-selected', 'false');
    });
    document.querySelectorAll('.tab-panel').forEach(p => p.classList.remove('active'));
    tab.classList.add('active');
    tab.setAttribute('aria-selected', 'true');
    document.getElementById(tab.getAttribute('aria-controls'))?.classList.add('active');
  }
  tabs.forEach(tab => tab.addEventListener('click', () => activateTab(tab)));

  // Basemaps
  function selectBasemap(key, persist = true) {
    if (!BASEMAPS[key]) key = 'osm';
    Object.values(BASEMAPS).forEach(bm => {
      if (map.hasLayer(bm)) map.removeLayer(bm);
    });
    state.activeBasemapKey = key;
    BASEMAPS[key].setOpacity(state.basemapOpacity);
    BASEMAPS[key].addTo(map);
    BASEMAPS[key].bringToBack();

    document.querySelectorAll('.basemap-card').forEach(card => {
      const isSel = card.dataset.bm === key;
      card.classList.toggle('selected', isSel);
      const r = card.querySelector('input[type="radio"]');
      if (r) r.checked = isSel;
    });

    syncUrlHash();
    if (persist) {
      const ps = loadPortalState();
      ps.basemap = key;
      ps.basemapOpacity = state.basemapOpacity;
      savePortalState(ps);
    }
  }

  window.selectBasemap = selectBasemap;

  document.querySelectorAll('input[name="basemap"]').forEach(radio => {
    radio.addEventListener('change', (e) => selectBasemap(e.target.value, true));
  });

  if (DOM.bmOpacitySlider) {
    DOM.bmOpacitySlider.value = String(Math.round(state.basemapOpacity * 100));
    DOM.bmOpacityVal.textContent = `${Math.round(state.basemapOpacity * 100)}%`;
    DOM.bmOpacitySlider.addEventListener('input', () => {
      const pct = Number(DOM.bmOpacitySlider.value);
      state.basemapOpacity = pct / 100;
      DOM.bmOpacityVal.textContent = `${pct}%`;
      if (state._basemapRaf) cancelAnimationFrame(state._basemapRaf);
      state._basemapRaf = requestAnimationFrame(() => {
        BASEMAPS[state.activeBasemapKey]?.setOpacity(state.basemapOpacity);
      });
      const ps = loadPortalState();
      ps.basemap = state.activeBasemapKey;
      ps.basemapOpacity = state.basemapOpacity;
      savePortalState(ps);
    });
  }

  // Dropdown "Medir y Dibujar"
  DOM.btnMeasureMenu?.addEventListener('click', (e) => {
    e.stopPropagation();
    const isOpen = DOM.measureMenu?.classList.toggle('open');
    DOM.btnMeasureMenu.setAttribute('aria-expanded', String(Boolean(isOpen)));
  });
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.tool-dropdown-wrap')) {
      DOM.measureMenu?.classList.remove('open');
      DOM.btnMeasureMenu?.setAttribute('aria-expanded', 'false');
    }
    if (mapToolGroup && !e.target.closest('#map-tool-group') && !e.target.closest('#btn-mobile-tools')) {
      mapToolGroup.classList.remove('mobile-open');
      btnMobileTools?.setAttribute('aria-expanded', 'false');
      btnMobileTools?.classList.remove('active');
    }
  });

  DOM.btnToggleDraw?.addEventListener('click', () => {
    const active = document.body.classList.toggle('draw-toolbar-visible');
    DOM.btnToggleDraw.classList.toggle('active', active);
    DOM.measureMenu?.classList.remove('open');
    window.showToast(
      active ? 'Herramientas de dibujo activadas en la esquina derecha del mapa.' : 'Herramientas de dibujo ocultas.',
      'info'
    );
  });

  // Herramientas de medición e identificación
  let polygonDrawer = null;

  function updateToolStatus(text, cssClass) {
    if (!DOM.toolStatus) return;
    DOM.toolStatus.textContent = text;
    DOM.toolStatus.className = cssClass || '';
  }

  function deactivateCurrentTool() {
    const prev = state.activeTool;
    state.activeTool = null;
    DOM.btnIdentify?.classList.remove('active');
    DOM.btnMeasure?.classList.remove('active');
    DOM.btnMeasureArea?.classList.remove('active');
    DOM.mapEl.classList.remove('cursor-identify', 'cursor-measure');
    if (prev === 'measure') {
      finalizeMeasure(true);
      DOM.measurePanel?.classList.remove('visible');
      map.doubleClickZoom?.enable();
    } else if (prev === 'measure-area' && polygonDrawer?.enabled?.()) {
      polygonDrawer.disable();
    }
    updateToolStatus('Clic en mapa para consultar', '');
  }

  function toggleTool(tool) {
    const wasActive = state.activeTool === tool;
    deactivateCurrentTool();
    DOM.measureMenu?.classList.remove('open');
    if (wasActive) return;

    state.activeTool = tool;
    if (tool === 'identify') {
      DOM.btnIdentify?.classList.add('active');
      DOM.mapEl.classList.add('cursor-identify');
      updateToolStatus('Consultar atributos activo', 'active-identify');
    } else if (tool === 'measure') {
      map.doubleClickZoom?.disable();
      DOM.btnMeasure?.classList.add('active');
      DOM.mapEl.classList.add('cursor-measure');
      DOM.measurePanel?.classList.add('visible');
      updateToolStatus('Midiendo distancia', 'active-measure');
    } else if (tool === 'measure-area') {
      if (!polygonDrawer) {
        polygonDrawer = new L.Draw.Polygon(map, {
          allowIntersection: false,
          showArea: true,
          metric: true,
          shapeOptions: { color: '#15803D', weight: 2, fillColor: '#4ADE80', fillOpacity: 0.3 }
        });
      }
      DOM.btnMeasureArea?.classList.add('active');
      DOM.mapEl.classList.add('cursor-measure');
      updateToolStatus('Midiendo área — dibuja polígono', 'active-measure');
      polygonDrawer.enable();
    }
  }

  DOM.btnIdentify?.addEventListener('click', () => toggleTool('identify'));
  DOM.btnMeasure?.addEventListener('click', () => toggleTool('measure'));
  DOM.btnMeasureArea?.addEventListener('click', () => toggleTool('measure-area'));
  DOM.infoPanelClose?.addEventListener('click', () => {
    DOM.infoPanel?.classList.remove('visible');
    window.PortalEngine?.clearHighlight?.();
  });

  function formatDistance(meters) {
    if (meters >= 1000) return { value: (meters / 1000).toFixed(3), unit: 'km' };
    return { value: meters.toFixed(1), unit: 'm' };
  }

  function calcTotalDistance(points) {
    let total = 0;
    for (let i = 1; i < points.length; i++) total += points[i - 1].distanceTo(points[i]);
    return total;
  }

  function handleMeasureClick(e) {
    state.measurePoints.push(e.latlng);
    if (state.measurePolyline) map.removeLayer(state.measurePolyline);
    if (state.measurePoints.length > 1) {
      state.measurePolyline = L.polyline(state.measurePoints, {
        color: '#15803D', weight: 3, opacity: 0.9, dashArray: '8, 4',
      }).addTo(map);
    }
    L.circleMarker(e.latlng, {
      radius: 5, color: '#15803D', fillColor: '#ffffff', fillOpacity: 1, weight: 2,
    }).addTo(state.measureMarkerLayer);

    if (state.measurePoints.length >= 2) {
      const { value, unit } = formatDistance(calcTotalDistance(state.measurePoints));
      DOM.measureDistance.textContent = value;
      DOM.measureUnit.textContent = ' ' + unit;
    }
  }

  function handleMeasureMouseMove(e) {
    if (state.measurePoints.length === 0) return;
    const last = state.measurePoints[state.measurePoints.length - 1];
    if (state.measureTempLine) map.removeLayer(state.measureTempLine);
    state.measureTempLine = L.polyline([last, e.latlng], {
      color: '#15803D', weight: 2, opacity: 0.55, dashArray: '4, 4',
    }).addTo(map);
    const { value, unit } = formatDistance(calcTotalDistance([...state.measurePoints, e.latlng]));
    DOM.measureDistance.textContent = value;
    DOM.measureUnit.textContent = ' ' + unit;
  }

  function finalizeMeasure(cancel = false) {
    if (state.measureTempLine) { map.removeLayer(state.measureTempLine); state.measureTempLine = null; }
    if (state.measureMarkerLayer) state.measureMarkerLayer.clearLayers();
    if (!cancel && state.measurePoints.length > 1 && state.measurePolyline) {
      const { value, unit } = formatDistance(calcTotalDistance(state.measurePoints));
      const poly = state.measurePolyline;
      map.removeLayer(poly);
      poly.bindPopup(`<div style="font-size:12px;"><strong>Distancia total:</strong> ${value} ${unit}</div>`);
      drawnItems.addLayer(poly);
      state.drawnLayers.push({
        id: `measure_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
        title: 'Medición de distancia',
        subtitle: `Distancia: ${value} ${unit}`,
        layer: poly,
        type: 'polyline',
        visible: true,
        opacity: 1,
      });
      renderDrawnLayers();
      updateGlobalLayerBadge();
      poly.openPopup();
    } else if (cancel && state.measurePolyline) {
      map.removeLayer(state.measurePolyline);
    }
    state.measurePoints = [];
    state.measurePolyline = null;
    if (DOM.measureDistance) DOM.measureDistance.textContent = '0.00';
    if (DOM.measureUnit) DOM.measureUnit.textContent = ' m';
  }

  let _lastCoordText = '';
  function updateCoordBar(latlng) {
    let utmTxt = '—';
    try {
      const [east, north] = proj4('EPSG:4326', 'EPSG:32616', [latlng.lng, latlng.lat]);
      if (Number.isFinite(east) && Number.isFinite(north)) {
        utmTxt = `${Math.round(east).toLocaleString()} E, ${Math.round(north).toLocaleString()} N`;
      }
    } catch (_) {}
    _lastCoordText = `${latlng.lat.toFixed(5)}, ${latlng.lng.toFixed(5)}`;
    if (DOM.coordBar) {
      DOM.coordBar.textContent = `WGS84: ${_lastCoordText}  |  UTM 16N: ${utmTxt}  |  Zoom: ${map.getZoom()}`;
    }
  }

  DOM.btnCopyCoords?.addEventListener('click', async () => {
    const txt = DOM.coordBar?.textContent || _lastCoordText;
    try {
      await navigator.clipboard.writeText(txt);
      window.showToast('Coordenadas copiadas al portapapeles.', 'success', 2000);
    } catch (_) {
      window.showToast(txt, 'info');
    }
  });

  map.on('click', (e) => {
    if (state.activeTool === 'measure') handleMeasureClick(e);
  });

  map.on('mousemove', (e) => {
    if (state.activeTool === 'measure') handleMeasureMouseMove(e);
    updateCoordBar(e.latlng);
  });

  map.on('zoomend moveend', () => updateCoordBar(map.getCenter()));

  map.on('dblclick', (e) => {
    if (state.activeTool === 'measure') {
      state.measurePoints.pop();
      finalizeMeasure(false);
      L.DomEvent.stopPropagation(e);
    }
  });

  // Dibujos del usuario
  function _describeDrawnGeometry(layer, layerType) {
    if (layerType === 'polyline') {
      const { value, unit } = formatDistance(calcTotalDistance(layer.getLatLngs()));
      return `Distancia: ${value} ${unit}`;
    }
    if (layerType === 'polygon' || layerType === 'rectangle') {
      const ring = layer.getLatLngs()[0] || [];
      const area = L.GeometryUtil.geodesicArea(ring);
      return `Área: ${L.GeometryUtil.readableArea(area, true)}`;
    }
    if (layerType === 'circle') {
      const r = layer.getRadius();
      const area = Math.PI * r * r;
      return `Radio: ${r.toFixed(1)} m | Área: ${L.GeometryUtil.readableArea(area, true)}`;
    }
    if (layerType === 'marker') {
      const c = layer.getLatLng();
      return `Punto (${c.lat.toFixed(4)}, ${c.lng.toFixed(4)})`;
    }
    return 'Dibujo';
  }

  map.on(L.Draw.Event.DRAWSTART, () => {
    state.isDrawing = true;
    if (state.activeTool && state.activeTool !== 'measure-area') {
      deactivateCurrentTool();
    }
  });

  map.on(L.Draw.Event.DRAWSTOP, () => {
    setTimeout(() => { state.isDrawing = false; }, 120);
    if (state.activeTool === 'measure-area') {
      deactivateCurrentTool();
    }
  });

  map.on(L.Draw.Event.CREATED, (e) => {
    const layer = e.layer;
    const type = e.layerType;
    const info = _describeDrawnGeometry(layer, type);

    layer.bindPopup(`<div style="font-size:12px;">${info}</div>`);
    drawnItems.addLayer(layer);

    const origStyle = layer.options ? {
      color: layer.options.color || '#1565C0',
      fillColor: layer.options.fillColor || '#60A5FA',
      fillOpacity: layer.options.fillOpacity ?? 0.25,
      opacity: layer.options.opacity ?? 0.9,
      weight: layer.options.weight ?? 2,
    } : null;

    state.drawnLayers.push({
      id: `draw_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`,
      title: `Dibujo (${type})`,
      subtitle: info,
      layer,
      type,
      visible: true,
      opacity: 1,
      origStyle,
    });

    renderDrawnLayers();
    updateGlobalLayerBadge();
    if (type !== 'marker') layer.openPopup();
    if (state.activeTool === 'measure-area') deactivateCurrentTool();
  });

  map.on(L.Draw.Event.EDITED, (e) => {
    e.layers.eachLayer(editedLayer => {
      const entry = state.drawnLayers.find(d => d.layer === editedLayer);
      if (entry) {
        const info = _describeDrawnGeometry(editedLayer, entry.type);
        entry.subtitle = info;
        editedLayer.setPopupContent?.(`<div style="font-size:12px;">${info}</div>`);
      }
    });
    renderDrawnLayers();
  });

  map.on(L.Draw.Event.DELETED, (e) => {
    e.layers.eachLayer(removed => {
      state.drawnLayers = state.drawnLayers.filter(d => d.layer !== removed);
    });
    renderDrawnLayers();
    updateGlobalLayerBadge();
  });

  function renderDrawnLayers() {
    if (!DOM.drawnBadge || !DOM.drawnSection || !DOM.drawnList) return;
    DOM.drawnBadge.textContent = String(state.drawnLayers.length);
    DOM.drawnSection.style.display = state.drawnLayers.length > 0 ? '' : 'none';
    DOM.drawnList.textContent = '';

    state.drawnLayers.forEach(d => {
      const card = document.createElement('div');
      card.className = `layer-card-v2 ${d.visible ? 'is-visible' : ''}`;
      card.setAttribute('role', 'listitem');
      const row = document.createElement('div');
      row.className = 'layer-row-top';

      const cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = d.visible;
      cb.addEventListener('change', () => {
        d.visible = cb.checked;
        if (d.visible) drawnItems.addLayer(d.layer);
        else drawnItems.removeLayer(d.layer);
        updateGlobalLayerBadge();
      });

      const info = document.createElement('div');
      info.className = 'layer-title-wrap';
      info.innerHTML = `<div class="layer-title-text">${d.title}</div><div class="layer-sub-text">${d.subtitle}</div>`;

      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      btnDel.className = 'icon-btn';
      btnDel.innerHTML = icons.trash || '✕';
      btnDel.addEventListener('click', () => {
        drawnItems.removeLayer(d.layer);
        state.drawnLayers = state.drawnLayers.filter(x => x.id !== d.id);
        renderDrawnLayers();
        updateGlobalLayerBadge();
      });

      row.append(cb, info, btnDel);
      card.appendChild(row);
      DOM.drawnList.appendChild(card);
    });
  }

  document.getElementById('btn-clear-drawn')?.addEventListener('click', () => {
    drawnItems.clearLayers();
    state.drawnLayers = [];
    renderDrawnLayers();
    updateGlobalLayerBadge();
  });

  document.getElementById('btn-show-all-unified')?.addEventListener('click', () => window.PortalEngine?.showAll());
  document.getElementById('btn-hide-all-unified')?.addEventListener('click', () => window.PortalEngine?.hideAll());

  // Atajos de teclado
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') {
      if (state.activeTool) deactivateCurrentTool();
      DOM.measureMenu?.classList.remove('open');
      DOM.btnMeasureMenu?.setAttribute('aria-expanded', 'false');
      mapToolGroup?.classList.remove('mobile-open');
      btnMobileTools?.setAttribute('aria-expanded', 'false');
      btnMobileTools?.classList.remove('active');
      DOM.infoPanel?.classList.remove('visible');
      window.PortalEngine?.clearHighlight?.();
      document.querySelectorAll('.admin-modal-backdrop:not(.hidden)').forEach(m => {
        m.classList.add('hidden');
        if (m.id === 'modal-style-editor') {
          window.SupervisorModule?.cancelStyleEditor?.();
        }
      });
      return;
    }
    if (e.target.matches('input, select, textarea')) return;
    switch (e.key) {
      case '+':
      case '=':
        e.preventDefault(); map.zoomIn(1); break;
      case '-':
        e.preventDefault(); map.zoomOut(1); break;
      case 'Home':
        e.preventDefault(); centerMap(); break;
      case 'i':
      case 'I':
        e.preventDefault(); toggleTool('identify'); break;
      case 'm':
      case 'M':
        e.preventDefault(); toggleTool('measure'); break;
    }
  });

  state.measureMarkerLayer = L.layerGroup().addTo(map);
  const resizeObserver = new ResizeObserver(() => map.invalidateSize());
  resizeObserver.observe(document.getElementById('map-container'));

  window.addEventListener('load', () => {
    map.invalidateSize();
    if (!hashView?.center && !_userInteracted) {
      map.setView(MAP_INITIAL_VIEW.center, MAP_INITIAL_VIEW.zoom, { animate: false });
      updateCoordBar(map.getCenter());
    }
  });

  window.PortalEngine?.init(map);
  selectBasemap(state.activeBasemapKey, false);
  updateCoordBar(map.getCenter());
})();
