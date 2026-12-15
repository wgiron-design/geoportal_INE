/**
 * geoportal.js — Motor Unificado de Visualización, Consulta y Capas (PortalEngine)
 * ==============================================================================
 * Fuente Única de Verdad compartida entre el Visor Ciudadano y el Modo Supervisor.
 * - Z-index estándar SIG (la capa arriba en la lista se dibuja encima en el mapa).
 * - Click-to-Identify directo sobre PostGIS (/api/identify) con resaltado geométrico.
 * - Omnibox ciudadano con debounce (/api/search) tolerante a tildes y coordenadas.
 * - Mini-leyenda integrada (swatch SVG), acordeones, filtro rápido y descarga CSV/GeoJSON/SHP.
 */

'use strict';

const PortalEngine = (function () {
  let _map = null;
  let _config = null;
  let _leafletLayers = {};
  let _styleOverrides = {};
  let _previewRev = {};
  let _highlightLayer = null;
  let _gotoMarker = null;
  let _geoMarker = null;
  let _toolsBound = false;
  let _collapsedGroups = new Set();
  const _openDrawers = new Set();
  let _layerFilterText = '';
  let _searchDebounce = null;
  let _searchAbort = null;
  let _identifyAbort = null;
  let _searchActiveIdx = -1;
  let _dragLayerId = null;
  let _dragGroupName = null;

  const I = () => window.PortalIcons || {};

  function escapeHtml(str) {
    if (str === null || str === undefined) return '';
    return String(str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function buildLayerSwatchSvg(layer) {
    const st = layer.style || {};
    const g = String(layer.geometry_type || '').toLowerCase();
    const fill = escapeHtml(st.fill_color || '#3B82F6');
    const stroke = escapeHtml(st.stroke_color || '#1E3A8A');
    const fillOp = typeof st.fill_opacity === 'number' ? Math.max(0.25, st.fill_opacity) : 0.6;

    if (st.type === 'categorized' && Array.isArray(st.categories) && st.categories.length > 0) {
      const cols = st.categories.slice(0, 4).map(c => escapeHtml(c.fill_color || fill));
      while (cols.length < 4) cols.push(cols[cols.length - 1]);
      return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
        <rect x="2" y="2" width="7" height="7" rx="1.5" fill="${cols[0]}"/>
        <rect x="11" y="2" width="7" height="7" rx="1.5" fill="${cols[1]}"/>
        <rect x="2" y="11" width="7" height="7" rx="1.5" fill="${cols[2]}"/>
        <rect x="11" y="11" width="7" height="7" rx="1.5" fill="${cols[3]}"/>
      </svg>`;
    }

    if (st.type === 'choropleth' && Array.isArray(st.ranges) && st.ranges.length > 0) {
      const cols = st.ranges.slice(0, 4).map(r => escapeHtml(r.fill_color || fill));
      return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
        ${cols.map((c, idx) => `<rect x="${2 + idx * 4}" y="3" width="4" height="14" fill="${c}"/>`).join('')}
        <rect x="2" y="3" width="${cols.length * 4}" height="14" rx="2" fill="none" stroke="${stroke}" stroke-width="1"/>
      </svg>`;
    }

    if (g.includes('line')) {
      const dash = st.stroke_dash ? `stroke-dasharray="${escapeHtml(st.stroke_dash)}"` : '';
      return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
        <path d="M2 15 L8 7 L13 12 L18 4" fill="none" stroke="${stroke}" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round" ${dash}/>
      </svg>`;
    }

    if (g.includes('point')) {
      const shape = st.point_shape || 'circle';
      if (shape === 'square') {
        return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
          <rect x="5" y="5" width="10" height="10" rx="1.5" fill="${fill}" stroke="${stroke}" stroke-width="1.5"/>
        </svg>`;
      }
      if (shape === 'triangle') {
        return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="10,3 17,16 3,16" fill="${fill}" stroke="${stroke}" stroke-width="1.5"/>
        </svg>`;
      }
      if (shape === 'star') {
        return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
          <polygon points="10,2 12.4,7.2 18,7.8 13.8,11.6 15,17.2 10,14.2 5,17.2 6.2,11.6 2,7.8 7.6,7.2" fill="${fill}" stroke="${stroke}" stroke-width="1.2"/>
        </svg>`;
      }
      return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
        <circle cx="10" cy="10" r="5.5" fill="${fill}" stroke="${stroke}" stroke-width="1.6"/>
      </svg>`;
    }

    return `<svg width="20" height="20" viewBox="0 0 20 20" aria-hidden="true">
      <rect x="2.5" y="3.5" width="15" height="13" rx="2.5" fill="${fill}" fill-opacity="${fillOp}" stroke="${stroke}" stroke-width="1.8"/>
    </svg>`;
  }

  // ─────────────────────────────────────────────────────────────
  // 1. GESTIÓN DE CAPAS WMS EN LEAFLET (Z-INDEX SIG CORRECTO)
  // ─────────────────────────────────────────────────────────────
  function createExternalWfsLayer(layerItem) {
    const group = L.layerGroup();
    let geoLayer = null;
    let loaded = false;
    let loading = false;
    let currentOpacity = typeof layerItem.opacity === 'number' ? layerItem.opacity : 0.85;
    const st = layerItem.style || {};

    const buildStyle = () => ({
      color: st.stroke_color || '#0D47A1',
      weight: st.stroke_width || 1.8,
      opacity: currentOpacity,
      fillColor: st.fill_color || '#1976D2',
      fillOpacity: Math.min(currentOpacity, st.fill_opacity ?? 0.35),
    });

    const pickSmartLabelText = (props) => {
      if (!props || typeof props !== 'object') return '';
      const keys = Object.keys(props);
      const preferred = ['nombre', 'name', 'lugar_pobl', 'servicio', 'estacion', 'titulo', 'title', 'label', 'descripcion'];
      for (const p of preferred) {
        const match = keys.find(k => k.toLowerCase() === p && props[k] !== null && props[k] !== undefined && String(props[k]).trim() !== '');
        if (match) return String(props[match]).trim();
      }
      const fallback = keys.find(k => !['id', 'gid', 'fid', 'objectid'].includes(k.toLowerCase()) && typeof props[k] === 'string' && props[k].trim() !== '');
      return fallback ? props[fallback].trim() : '';
    };

    const syncPointTooltipsForZoom = (zoomVal) => {
      if (!geoLayer) return;
      const smartCfg = _config?.smart_point_labels || { enabled: true, min_zoom: 12 };
      const manualOn = Boolean(layerItem.labels?.enabled && layerItem.labels?.attribute);
      const minZ = manualOn ? (layerItem.labels?.min_zoom ?? 1) : (smartCfg.min_zoom ?? 12);
      const shouldShow = (manualOn || smartCfg.enabled !== false) && zoomVal >= minZ;
      geoLayer.eachLayer((lyr) => {
        if (typeof lyr.getTooltip === 'function' && lyr.getTooltip()) {
          if (shouldShow) lyr.openTooltip();
          else lyr.closeTooltip();
        }
      });
    };

    const loadData = async () => {
      if (loaded || loading) return;
      loading = true;
      try {
        const res = await fetch(`/proxy/external/wfs/${encodeURIComponent(layerItem.id)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const gj = await res.json();
        geoLayer = L.geoJSON(gj, {
          style: buildStyle,
          pointToLayer: (feat, latlng) => {
            const marker = L.circleMarker(latlng, {
              radius: st.point_radius || 6,
              ...buildStyle(),
              fillOpacity: currentOpacity,
            });
            const lblText = pickSmartLabelText(feat?.properties);
            if (lblText) {
              marker.bindTooltip(escapeHtml(lblText), {
                permanent: true,
                direction: 'top',
                offset: [0, -8],
                className: 'smart-point-tooltip'
              });
            }
            return marker;
          },
          onEachFeature: (feat, lyr) => {
            const props = feat?.properties || {};
            const rows = Object.entries(props)
              .filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '')
              .slice(0, 12)
              .map(([k, v]) => `<tr><td style="font-weight:600;color:#475569;padding:2px 6px;">${escapeHtml(k)}</td><td style="padding:2px 6px;">${escapeHtml(v)}</td></tr>`)
              .join('');
            const inst = escapeHtml(layerItem.institution || layerItem.source || '');
            lyr.bindPopup(`
              <div style="font-size:12px;max-width:260px;">
                <div style="font-weight:700;color:#0D47A1;margin-bottom:4px;">${escapeHtml(layerItem.title)}</div>
                ${rows ? `<table style="width:100%;border-collapse:collapse;">${rows}</table>` : '<div style="color:#64748B;">Sin atributos disponibles.</div>'}
                <div style="margin-top:4px;font-size:10.5px;color:#64748B;">Institución: ${inst}</div>
              </div>
            `);
          }
        });
        group.addLayer(geoLayer);
        loaded = true;
        if (_map) syncPointTooltipsForZoom(_map.getZoom());
      } catch (err) {
        window.showToast?.(`No se pudo cargar capa WFS "${layerItem.title}": ${err.message}`, 'warning');
      } finally {
        loading = false;
      }
    };

    group.on('add', () => {
      loadData();
      if (_map && loaded) syncPointTooltipsForZoom(_map.getZoom());
    });
    group.updateSmartLabels = syncPointTooltipsForZoom;
    group.updateStyle = (newStyle) => {
      layerItem = { ...layerItem, style: newStyle || layerItem.style };
      if (geoLayer) geoLayer.setStyle(buildStyle());
    };
    group.setOpacity = (val) => {
      currentOpacity = typeof val === 'number' ? val : 0.85;
      if (geoLayer) geoLayer.setStyle(buildStyle());
    };
    group.setZIndex = () => {};
    group.setParams = () => {};
    return group;
  }

  function getWmsLayer(layerItem, zIndexVal) {
    if (_leafletLayers[layerItem.id]) {
      return _leafletLayers[layerItem.id];
    }

    if (layerItem.source_type === 'external_wfs') {
      const wfsGroup = createExternalWfsLayer(layerItem);
      _leafletLayers[layerItem.id] = wfsGroup;
      return wfsGroup;
    }

    if (layerItem.source_type === 'external_wms' && layerItem.external_config) {
      const ext = layerItem.external_config;
      const extWms = L.tileLayer.wms(`/proxy/external/wms/${encodeURIComponent(layerItem.id)}`, {
        layers: ext.remote_layer,
        styles: '',
        format: 'image/png',
        transparent: true,
        tiled: true,
        version: ext.version || '1.3.0',
        minZoom: typeof layerItem.min_zoom === 'number' ? layerItem.min_zoom : 1,
        maxZoom: typeof layerItem.max_zoom === 'number' ? layerItem.max_zoom : 22,
        opacity: typeof layerItem.opacity === 'number' ? layerItem.opacity : 1.0,
        zIndex: zIndexVal,
        _v: `${_config?.version || 1}_0`
      });
      _leafletLayers[layerItem.id] = extWms;
      return extWms;
    }

    const styleName = _styleOverrides[layerItem.id] || `style_${layerItem.id}`;
    const wmsLayer = L.tileLayer.wms(GEOSERVER_CONFIG.wmsUrl, {
      layers: layerItem.geoserver_layer,
      styles: styleName,
      format: 'image/png',
      transparent: true,
      tiled: true,
      version: GEOSERVER_CONFIG.wmsVersion,
      minZoom: typeof layerItem.min_zoom === 'number' ? layerItem.min_zoom : 1,
      maxZoom: typeof layerItem.max_zoom === 'number' ? layerItem.max_zoom : 22,
      opacity: typeof layerItem.opacity === 'number' ? layerItem.opacity : 1.0,
      zIndex: zIndexVal,
      _v: `${_config?.version || 1}_0`
    });

    _leafletLayers[layerItem.id] = wmsLayer;
    return wmsLayer;
  }

  function syncMapLayers() {
    if (!_map || !_config) return;

    const activeIds = new Set((_config.layers || []).map(l => l.id));
    Object.keys(_leafletLayers).forEach(id => {
      if (!activeIds.has(id)) {
        if (_map.hasLayer(_leafletLayers[id])) {
          _map.removeLayer(_leafletLayers[id]);
        }
        delete _leafletLayers[id];
      }
    });

    // Orden cartográfico: puntos > líneas > polígonos, respetando order dentro de cada geometría
    const orderedLayers = [...(_config.layers || [])].sort((a, b) => (a.order || 0) - (b.order || 0));

    orderedLayers.forEach((l, idx) => {
      const drawTier = typeof getDrawOrder === 'function' ? getDrawOrder(l.geometry_type) : 0;
      const targetZ = 200 + drawTier * 10 + Math.max(0, 100 - idx);
      const leafletLayer = getWmsLayer(l, targetZ);
      const isExternal = l.source_type === 'external_wms' || l.source_type === 'external_wfs';
      const currentStyle = isExternal ? '' : (_styleOverrides[l.id] || `style_${l.id}`);
      const verKey = `${_config.version || 1}_${_previewRev[l.id] || 0}`;

      leafletLayer.options.minZoom = typeof l.min_zoom === 'number' ? l.min_zoom : 1;
      leafletLayer.options.maxZoom = typeof l.max_zoom === 'number' ? l.max_zoom : 22;

      if (l.source_type === 'external_wfs' && typeof leafletLayer.updateStyle === 'function') {
        leafletLayer.updateStyle(l.style);
      } else if (l.source_type !== 'external_wfs' && (leafletLayer.wmsParams?.styles !== currentStyle || leafletLayer.wmsParams?._v !== verKey)) {
        leafletLayer.setParams({
          styles: currentStyle,
          _v: verKey
        });
      }
      leafletLayer.setOpacity(l.opacity ?? 1.0);
      leafletLayer.setZIndex(targetZ);

      if (l.visible) {
        if (!_map.hasLayer(leafletLayer)) {
          _map.addLayer(leafletLayer);
        }
      } else if (_map.hasLayer(leafletLayer)) {
        _map.removeLayer(leafletLayer);
      }
    });

    updateLayerCountBadge();
    window.syncUrlHash?.();
  }

  function updateLayerCountBadge() {
    if (typeof window.updateGlobalLayerBadge === 'function') {
      window.updateGlobalLayerBadge();
      return;
    }
    const activeCount = _config ? (_config.layers || []).filter(l => l.visible).length : 0;
    const totalCount = _config ? (_config.layers || []).length : 0;
    const badge = document.getElementById('layer-count-badge');
    if (badge) badge.textContent = `${activeCount}/${totalCount}`;
  }

  function getOrderedGroups() {
    const layers = _config?.layers || [];
    const groupMap = {};
    layers.forEach(l => {
      const g = l.group || 'Capas Base';
      if (!groupMap[g]) groupMap[g] = [];
      groupMap[g].push(l);
    });

    const configuredOrder = Array.isArray(_config?.group_order) ? _config.group_order : [];
    const orderedEntries = [];
    const seen = new Set();

    configuredOrder.forEach(gName => {
      if (groupMap[gName]) {
        orderedEntries.push([gName, groupMap[gName].sort((a, b) => (a.order || 0) - (b.order || 0))]);
        seen.add(gName);
      }
    });

    Object.keys(groupMap).forEach(gName => {
      if (!seen.has(gName)) {
        orderedEntries.push([gName, groupMap[gName].sort((a, b) => (a.order || 0) - (b.order || 0))]);
      }
    });

    return orderedEntries;
  }

  // ─────────────────────────────────────────────────────────────
  // 2. PANEL CIUDADANO DE CAPAS TEMÁTICAS
  // ─────────────────────────────────────────────────────────────
  function renderUnifiedPanel() {
    const container = document.getElementById('layers-list-unified');
    if (!container || !_config) return;

    container.innerHTML = '';
    const isSupervisor = window.__PORTAL_MODE__ === 'supervisor';
    const filterQ = _layerFilterText.trim().toLowerCase();
    const groups = getOrderedGroups();
    const icons = I();

    let renderedGroups = 0;

    groups.forEach(([groupName, layers]) => {
      const filteredLayers = filterQ
        ? layers.filter(l =>
            l.title.toLowerCase().includes(filterQ) ||
            (l.description || '').toLowerCase().includes(filterQ) ||
            groupName.toLowerCase().includes(filterQ)
          )
        : layers;

      if (!filteredLayers.length) return;
      renderedGroups++;

      const isCollapsed = !filterQ && _collapsedGroups.has(groupName);
      const groupSection = document.createElement('div');
      groupSection.className = `layer-group-box ${isCollapsed ? 'is-collapsed' : ''}`;
      groupSection.setAttribute('data-group-name', groupName);

      const activeInGroup = layers.filter(l => l.visible).length;
      groupSection.innerHTML = `
        <div class="layer-group-header" role="button" tabindex="0" aria-expanded="${!isCollapsed}">
          <div class="layer-group-left">
            ${isSupervisor ? `<span class="drag-handle group-drag-handle" title="Arrastrar grupo">${icons.drag || '⋮⋮'}</span>` : ''}
            <span class="group-chevron">${icons.chevronDown || '▾'}</span>
            <span class="layer-group-title">${escapeHtml(groupName)}</span>
          </div>
          <span class="subgroup-badge">${activeInGroup}/${layers.length}</span>
        </div>
        <div class="layer-group-items"></div>
      `;

      const headerEl = groupSection.querySelector('.layer-group-header');
      headerEl.addEventListener('click', (e) => {
        if (e.target.closest('.group-drag-handle')) return;
        const collapsed = groupSection.classList.toggle('is-collapsed');
        headerEl.setAttribute('aria-expanded', String(!collapsed));
        if (collapsed) _collapsedGroups.add(groupName);
        else _collapsedGroups.delete(groupName);
      });
      headerEl.addEventListener('keydown', (e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          headerEl.click();
        }
      });

      const itemsContainer = groupSection.querySelector('.layer-group-items');

      filteredLayers.forEach(l => {
        const safeId = escapeHtml(l.id);
        const safeTitle = escapeHtml(l.title);
        const card = document.createElement('div');
        card.className = `layer-card ${l.visible ? 'active' : ''}`;
        card.setAttribute('role', 'listitem');
        card.setAttribute('data-layer-id', l.id);
        card.setAttribute('data-group-name', groupName);

        let supControls = '';
        if (isSupervisor) {
          supControls = `
            <div class="admin-layer-actions">
              <button type="button" class="btn-admin-layer" data-move-up="${safeId}" title="Subir orden">${icons.up || '▲'}</button>
              <button type="button" class="btn-admin-layer" data-move-down="${safeId}" title="Bajar orden">${icons.down || '▼'}</button>
              <button type="button" class="btn-admin-layer" data-edit-style="${safeId}" title="Personalizar capa">${icons.edit || '✎'}</button>
              <button type="button" class="btn-admin-layer danger" data-remove="${safeId}" title="Quitar capa">${icons.trash || '✕'}</button>
            </div>
          `;
        }

        let downloadBtns = '';
        if (l.source_type === 'external_wfs' && l.allow_download !== false) {
          downloadBtns = `
            <div class="layer-downloads-bar">
              <span class="layer-downloads-label">Datos abiertos:</span>
              <button type="button" class="btn-download json" data-ext-wfs-dl="${safeId}" title="Descargar GeoJSON">GeoJSON</button>
            </div>
          `;
        } else if ((!l.source_type || l.source_type === 'geoserver') && l.allow_download !== false) {
          downloadBtns = `
            <div class="layer-downloads-bar">
              <span class="layer-downloads-label">Datos abiertos:</span>
              <button type="button" class="btn-download csv" data-dl-fmt="csv" data-dl-id="${safeId}" title="Descargar tabla Excel/CSV">CSV</button>
              <button type="button" class="btn-download json" data-dl-fmt="geojson" data-dl-id="${safeId}" title="Descargar GeoJSON">GeoJSON</button>
              <button type="button" class="btn-download shp" data-dl-fmt="shp" data-dl-id="${safeId}" title="Descargar Shapefile (.zip)">SHP</button>
            </div>
          `;
        }

        const legendVer = `${_config.version || 1}_${_previewRev[l.id] || 0}`;
        let classifiedLegendPreview = '';
        if (l.source_type === 'external_wms' && l.external_config) {
          const extLegendSrc = `/proxy/external/wms/${encodeURIComponent(l.id)}?SERVICE=WMS&VERSION=${encodeURIComponent(l.external_config.version || '1.3.0')}&REQUEST=GetLegendGraphic&FORMAT=image/png&LAYER=${encodeURIComponent(l.external_config.remote_layer)}&_v=${encodeURIComponent(legendVer)}`;
          classifiedLegendPreview = `
            <div style="background:#fff;border:1px solid #E2E8F0;border-radius:6px;padding:6px;">
              <div style="font-size:10px;font-weight:700;color:#64748B;text-transform:uppercase;margin-bottom:4px;">Leyenda</div>
              <img class="layer-legend-img" src="${extLegendSrc}" alt="Leyenda ${safeTitle}" draggable="false" style="max-width:100%;height:auto;display:block;" />
            </div>
          `;
        } else if (l.style?.type === 'categorized' || l.style?.type === 'choropleth') {
          classifiedLegendPreview = `<div style="background:#fff;border:1px solid #E2E8F0;border-radius:6px;padding:6px;">
               <div style="font-size:10px;font-weight:700;color:#64748B;text-transform:uppercase;margin-bottom:4px;">Leyenda</div>
               <img class="layer-legend-img" src="/proxy/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetLegendGraphic&FORMAT=image/png&LAYER=${encodeURIComponent(l.geoserver_layer)}&STYLE=${encodeURIComponent(_styleOverrides[l.id] || `style_${l.id}`)}&_v=${encodeURIComponent(legendVer)}&LEGEND_OPTIONS=fontAntiAliasing:true;forceLabels:on" alt="Leyenda ${safeTitle}" draggable="false" style="max-width:100%;height:auto;display:block;" />
             </div>`;
        }

        const extBadge = l.source_type === 'external_wms'
          ? '<span style="font-size:9.5px;font-weight:700;background:#E0F2FE;color:#0369A1;padding:1px 5px;border-radius:4px;margin-left:4px;">WMS</span>'
          : (l.source_type === 'external_wfs'
            ? '<span style="font-size:9.5px;font-weight:700;background:#EDE9FE;color:#6D28D9;padding:1px 5px;border-radius:4px;margin-left:4px;">WFS</span>'
            : '');

        card.innerHTML = `
          <div class="layer-card-main">
            ${isSupervisor ? `<span class="drag-handle layer-drag-handle" title="Arrastrar para reordenar o mover de grupo">${icons.drag || '⋮⋮'}</span>` : ''}
            <label class="switch-toggle" title="Activar o desactivar ${safeTitle}">
              <input type="checkbox" class="layer-checkbox" data-id="${safeId}" ${l.visible ? 'checked' : ''} aria-label="Mostrar ${safeTitle}" />
              <span class="switch-slider"></span>
            </label>
            <span class="layer-swatch">${buildLayerSwatchSvg(l)}</span>
            <div class="layer-card-info" data-toggle-switch="${safeId}">
              <span class="layer-card-name">${safeTitle}${extBadge}</span>
            </div>
            <div class="layer-card-actions">
              <button type="button" class="layer-action-btn" data-meta="${safeId}" title="Acerca de esta capa">${icons.info || 'i'}</button>
              <button type="button" class="layer-action-btn" data-zoom="${safeId}" title="Acercar a la extensión">${icons.zoomTo || '⊕'}</button>
              <button type="button" class="layer-action-btn" data-drawer="${safeId}" title="Opacidad y descargas">${icons.sliders || '≡'}</button>
            </div>
          </div>
          ${supControls}
          <div class="layer-card-drawer" id="drawer-${safeId}" style="display:${_openDrawers.has(l.id) ? 'flex' : 'none'};">
            <div class="drawer-group">
              <div class="drawer-label-row">
                <span>Opacidad</span>
                <span class="drawer-val" id="op-val-${safeId}">${Math.round((l.opacity ?? 1.0) * 100)}%</span>
              </div>
              <input type="range" class="drawer-range" data-op-id="${safeId}" min="0" max="1" step="0.05" value="${l.opacity ?? 1.0}" draggable="false" aria-label="Opacidad de ${safeTitle}" />
            </div>
            ${classifiedLegendPreview}
            ${downloadBtns}
          </div>
        `;

        itemsContainer.appendChild(card);
      });

      container.appendChild(groupSection);
    });

    if (renderedGroups === 0) {
      container.innerHTML = '<div style="padding:16px;text-align:center;font-size:12.5px;color:#64748B;">No se encontraron capas que coincidan con el filtro.</div>';
    }

    bindPanelEvents();
    if (isSupervisor) bindDragAndDropEvents();
  }

  function openLayerMetadataModal(layer) {
    let modal = document.getElementById('modal-layer-meta');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'modal-layer-meta';
      modal.className = 'admin-modal-backdrop hidden';
      modal.addEventListener('click', (e) => {
        if (e.target === modal) modal.classList.add('hidden');
      });
      document.body.appendChild(modal);
    }

    const isSupervisor = window.__PORTAL_MODE__ === 'supervisor';
    const reqId = String(Date.now()) + '_' + Math.random().toString(36).slice(2);
    modal.dataset.reqId = reqId;

    const desc = layer.description || 'Información geográfica oficial publicada en el Geoportal INE.';
    const inst = layer.institution || layer.source || 'Instituto Nacional de Estadística (INE)';
    const src = layer.source || inst;
    const yr = layer.updated_year || '2024';
    const icons = I();
    const serviceLinks = window.buildLayerServiceLinks ? window.buildLayerServiceLinks(layer) : null;

    const buildServiceRowHtml = (protocolLabel, badgeClass, serviceUrl) => {
      if (!serviceUrl) return '';
      const safeUrl = escapeHtml(serviceUrl);
      const safeProto = escapeHtml(protocolLabel);
      return `
        <div class="meta-service-row">
          <span class="meta-service-badge ${badgeClass}">${safeProto}</span>
          <a class="meta-service-url" href="${safeUrl}" target="_blank" rel="noopener noreferrer" title="Abrir GetCapabilities ${safeProto}">${safeUrl}</a>
          <button type="button" class="meta-service-copy-btn" data-copy-service-url="${safeUrl}" data-copy-service-label="${safeProto}" title="Copiar enlace ${safeProto}" aria-label="Copiar enlace ${safeProto}">
            ${icons.copy || 'Copiar'}
            <span>Copiar</span>
          </button>
        </div>
      `;
    };

    let servicesBlockHtml = '';
    if (serviceLinks) {
      if (isSupervisor && (serviceLinks.wmsUrl || serviceLinks.wfsUrl)) {
        const wmsRow = buildServiceRowHtml('WMS', 'wms', serviceLinks.wmsUrl);
        const wfsRow = buildServiceRowHtml('WFS', 'wfs', serviceLinks.wfsUrl);
        const restrictedNote = serviceLinks.wfsUrl && serviceLinks.wfsRestricted
          ? `<div class="meta-service-note">Descarga WFS (GetFeature) restringida porque la descarga abierta está desactivada en esta capa.</div>`
          : '';
        servicesBlockHtml = `
          <div class="meta-services-box">
            <div class="meta-services-title">Servicios OGC (WMS / WFS)</div>
            ${wmsRow}
            ${wfsRow}
            ${serviceLinks.layerName ? `<div class="meta-service-layer-name"><strong>Capa:</strong> <code>${escapeHtml(serviceLinks.layerName)}</code></div>` : ''}
            ${restrictedNote}
          </div>
        `;
      } else if (!isSupervisor && serviceLinks.wmsUrl) {
        const wmsRow = buildServiceRowHtml('WMS', 'wms', serviceLinks.wmsUrl);
        servicesBlockHtml = `
          <div class="meta-services-box">
            <div class="meta-services-title">Servicio WMS (QGIS / ArcGIS)</div>
            ${wmsRow}
            ${serviceLinks.layerName ? `<div class="meta-service-layer-name"><strong>Capa:</strong> <code>${escapeHtml(serviceLinks.layerName)}</code></div>` : ''}
          </div>
        `;
      }
    }

    const techBlockHtml = isSupervisor
      ? `
          <div id="meta-tech-source" style="background:#EFF6FF;border:1px solid #BFDBFE;border-radius:8px;padding:10px;font-size:12px;display:flex;flex-direction:column;gap:5px;">
            <div style="font-size:11px;font-weight:700;color:#1D4ED8;text-transform:uppercase;letter-spacing:0.3px;">Origen técnico del dato (Administrador)</div>
            <div style="color:#475569;">Consultando fuente técnica de la capa...</div>
          </div>
        `
      : '';

    modal.innerHTML = `
      <div class="admin-modal" role="dialog" aria-modal="true" style="max-width:${isSupervisor ? '540px' : '480px'};">
        <div class="admin-modal-header">
          <h3>${escapeHtml(layer.title)}</h3>
          <button type="button" class="admin-modal-close" id="meta-close-x" aria-label="Cerrar">&times;</button>
        </div>
        <div class="admin-modal-body">
          <div style="display:flex;align-items:center;gap:10px;">
            <span class="layer-swatch">${buildLayerSwatchSvg(layer)}</span>
            <div>
              <div style="font-size:11px;font-weight:700;color:#64748B;text-transform:uppercase;">${escapeHtml(layer.group || 'Capas Base')}</div>
              <div style="font-size:12px;color:#334155;">Geometría: ${escapeHtml(layer.geometry_type)}</div>
            </div>
          </div>
          <p style="font-size:13px;line-height:1.55;color:#1E293B;">${escapeHtml(desc)}</p>
          <div style="background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;padding:10px;font-size:12px;display:flex;flex-direction:column;gap:4px;">
            <div><strong>Institución:</strong> ${escapeHtml(inst)}</div>
            <div><strong>Fuente oficial:</strong> ${escapeHtml(src)}</div>
            <div><strong>Año de referencia:</strong> ${escapeHtml(yr)}</div>
            <div><strong>Descarga abierta:</strong> ${layer.allow_download !== false ? (layer.source_type === 'external_wfs' ? 'Disponible (GeoJSON)' : 'Disponible (CSV, GeoJSON, SHP)') : 'Solo visualización'}</div>
          </div>
          ${servicesBlockHtml}
          ${techBlockHtml}
        </div>
        <div class="admin-modal-footer">
          <button type="button" class="portal-btn portal-btn-primary" id="meta-close-ok">Entendido</button>
        </div>
      </div>
    `;
    modal.querySelectorAll('[data-copy-service-url]').forEach(btn => {
      btn.addEventListener('click', async () => {
        const svcUrl = btn.getAttribute('data-copy-service-url') || '';
        const svcLabel = btn.getAttribute('data-copy-service-label') || 'OGC';
        const copied = window.copyTextToClipboard
          ? await window.copyTextToClipboard(svcUrl)
          : false;
        if (copied) {
          window.showToast?.(`Enlace ${svcLabel} copiado al portapapeles.`, 'success');
        } else {
          window.showToast?.(`Enlace ${svcLabel}: ${svcUrl}`, 'info');
        }
      });
    });
    const close = () => modal.classList.add('hidden');
    document.getElementById('meta-close-x')?.addEventListener('click', close);
    document.getElementById('meta-close-ok')?.addEventListener('click', close);
    modal.classList.remove('hidden');

    if (isSupervisor) {
      const url = `/api/admin/layers/${encodeURIComponent(layer.id)}/source-info?geoserver_layer=${encodeURIComponent(layer.geoserver_layer || '')}`;
      fetch(url, { credentials: 'same-origin' })
        .then(res => (res.ok ? res.json() : Promise.reject(new Error(`HTTP ${res.status}`))))
        .then(info => {
          if (modal.dataset.reqId !== reqId) return;
          const box = document.getElementById('meta-tech-source');
          if (!box) return;

          const storeSuffix = info.datastore ? ` · almacén: ${escapeHtml(info.datastore)}` : '';
          const srsRow = info.srs
            ? `<div><strong>SRS / CRS:</strong> ${escapeHtml(info.srs)}</div>`
            : '';
          const uploadRow = info.upload_origin
            ? `<div><strong>Carga original:</strong> ${escapeHtml(info.upload_origin.label)} (${escapeHtml(info.upload_origin.record_count)} registros · ${escapeHtml(info.upload_origin.uploaded_by || 'supervisor')})</div>`
            : '';
          const pgLocalRow = info.postgis_local
            ? `<div><strong>Motor PostGIS local:</strong> <span style="font-family:monospace;font-size:11.5px;color:#0F172A;">${escapeHtml(info.postgis_local.host)}:${escapeHtml(info.postgis_local.port)} / BD: ${escapeHtml(info.postgis_local.database)} (${escapeHtml(info.postgis_local.schema)}.${escapeHtml(info.postgis_local.table)})</span></div>`
            : '';
          let sldHealthRow = '';
          if (info.sld_valid === true) {
            sldHealthRow = `<div><strong>Salud SLD:</strong> <span style="background:#DCFCE7;color:#166534;padding:1px 7px;border-radius:999px;font-weight:700;font-size:11px;">Válido (OGC SLD 1.0)</span></div>`;
          } else if (info.sld_valid === false) {
            const warnTxt = Array.isArray(info.sld_warnings) ? info.sld_warnings.join('; ') : 'Estructura SLD inválida';
            sldHealthRow = `<div><strong>Salud SLD:</strong> <span style="background:#FEF3C7;color:#92400E;padding:1px 7px;border-radius:999px;font-weight:700;font-size:11px;">Advertencia</span> <span style="color:#B45309;">${escapeHtml(warnTxt)}</span></div>`;
          }

          const instTechRow = info.institution
            ? `<div><strong>Institución:</strong> ${escapeHtml(info.institution)}</div>`
            : '';

          box.innerHTML = `
            <div style="font-size:11px;font-weight:700;color:#1D4ED8;text-transform:uppercase;letter-spacing:0.3px;">Origen técnico del dato (Administrador)</div>
            <div><strong>Naturaleza:</strong> <span style="background:#DBEAFE;color:#1E3A8A;padding:1px 7px;border-radius:999px;font-weight:700;font-size:11px;">${escapeHtml(info.nature || 'No determinada')}</span></div>
            <div><strong>Servicio / Protocolo:</strong> ${escapeHtml(info.protocol || 'WMS')}</div>
            ${instTechRow}
            <div><strong>Fuente del dato:</strong> <span style="font-family:monospace;font-size:11.5px;word-break:break-all;color:#0F172A;">${escapeHtml(info.source_detail || '')}</span></div>
            <div><strong>Capa / Almacén:</strong> ${escapeHtml(info.geoserver_layer || layer.geoserver_layer || '')}${storeSuffix}</div>
            ${srsRow}
            ${uploadRow}
            ${pgLocalRow}
            ${sldHealthRow}
          `;
        })
        .catch(() => {
          if (modal.dataset.reqId !== reqId) return;
          const box = document.getElementById('meta-tech-source');
          if (!box) return;
          box.innerHTML = `
            <div style="font-size:11px;font-weight:700;color:#1D4ED8;text-transform:uppercase;letter-spacing:0.3px;">Origen técnico del dato (Administrador)</div>
            <div><strong>Capa configurada:</strong> ${escapeHtml(layer.geoserver_layer || layer.id)}</div>
            <div style="color:#B45309;">No se pudo consultar el detalle técnico en vivo del servidor.</div>
          `;
        });
    }
  }

  function bindPanelEvents() {
    const container = document.getElementById('layers-list-unified');
    if (!container) return;

    container.querySelectorAll('.layer-legend-img').forEach(img => {
      img.addEventListener('error', () => {
        if (img.parentElement) img.parentElement.style.display = 'none';
      });
    });

    container.querySelectorAll('.layer-checkbox').forEach(chk => {
      chk.addEventListener('change', (e) => {
        const id = e.target.getAttribute('data-id');
        const layer = _config.layers.find(l => l.id === id);
        if (layer) {
          layer.visible = e.target.checked;
          window.SupervisorModule?.syncLayerState?.(id, { visible: layer.visible });
          syncMapLayers();
          const card = container.querySelector(`.layer-card[data-layer-id="${CSS.escape(id)}"]`);
          if (card) {
            card.classList.toggle('active', layer.visible);
            const groupBox = card.closest('.layer-group-box');
            if (groupBox) {
              const badge = groupBox.querySelector('.subgroup-badge');
              const groupLayers = _config.layers.filter(gl => (gl.group || 'Capas Base') === (layer.group || 'Capas Base'));
              if (badge) badge.textContent = `${groupLayers.filter(gl => gl.visible).length}/${groupLayers.length}`;
            }
          }
        }
      });
    });

    container.querySelectorAll('[data-toggle-switch]').forEach(el => {
      el.addEventListener('click', () => {
        const id = el.getAttribute('data-toggle-switch');
        const chk = container.querySelector(`.layer-checkbox[data-id="${CSS.escape(id)}"]`);
        if (chk) {
          chk.checked = !chk.checked;
          chk.dispatchEvent(new Event('change'));
        }
      });
    });

    container.querySelectorAll('[data-meta]').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-meta');
        const layer = _config.layers.find(l => l.id === id);
        if (layer) openLayerMetadataModal(layer);
      });
    });

    container.querySelectorAll('[data-zoom]').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-zoom');
        const layer = _config.layers.find(l => l.id === id);
        if (layer && Array.isArray(layer.bbox) && layer.bbox.length === 4 && _map) {
          if (!layer.visible) {
            layer.visible = true;
            window.SupervisorModule?.syncLayerState?.(id, { visible: true });
            syncMapLayers();
            renderUnifiedPanel();
          }
          const b = layer.bbox;
          _map.fitBounds([[b[1], b[0]], [b[3], b[2]]], { padding: [24, 24] });
        } else {
          window.showToast?.('Esta capa no tiene una extensión geográfica registrada.', 'info');
        }
      });
    });

    container.querySelectorAll('[data-drawer]').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-drawer');
        const d = document.getElementById(`drawer-${id}`);
        if (d) {
          const nextOpen = d.style.display === 'none';
          d.style.display = nextOpen ? 'flex' : 'none';
          if (nextOpen) _openDrawers.add(id);
          else _openDrawers.delete(id);
        }
      });
    });

    container.querySelectorAll('.drawer-range').forEach(rng => {
      rng.addEventListener('input', (e) => {
        const id = e.target.getAttribute('data-op-id');
        const val = parseFloat(e.target.value);
        const layer = _config.layers.find(l => l.id === id);
        if (layer) {
          layer.opacity = val;
          window.SupervisorModule?.syncLayerState?.(id, { opacity: val });
          const leaf = _leafletLayers[id];
          if (leaf) leaf.setOpacity(val);
          const txt = document.getElementById(`op-val-${id}`);
          if (txt) txt.textContent = `${Math.round(val * 100)}%`;
        }
      });
    });

    container.querySelectorAll('[data-dl-fmt]').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-dl-id');
        const fmt = btn.getAttribute('data-dl-fmt');
        const layer = _config.layers.find(l => l.id === id);
        if (layer) {
          window.showToast?.(`Preparando descarga ${fmt.toUpperCase()} de "${layer.title}"...`, 'info', 2500);
          window.open(`/api/layers/${encodeURIComponent(layer.id)}/download?format=${encodeURIComponent(fmt)}`, '_blank');
        }
      });
    });

    container.querySelectorAll('[data-ext-wfs-dl]').forEach(btn => {
      btn.addEventListener('click', () => {
        const id = btn.getAttribute('data-ext-wfs-dl');
        const layer = _config.layers.find(l => l.id === id);
        if (layer) {
          window.showToast?.(`Descargando GeoJSON de "${layer.title}"...`, 'info', 2500);
          window.open(`/proxy/external/wfs/${encodeURIComponent(layer.id)}`, '_blank');
        }
      });
    });

    if (window.__PORTAL_MODE__ === 'supervisor') {
      container.querySelectorAll('[data-edit-style]').forEach(btn => {
        btn.addEventListener('click', () => window.SupervisorModule?.openStyleEditor(btn.getAttribute('data-edit-style')));
      });
      container.querySelectorAll('[data-remove]').forEach(btn => {
        btn.addEventListener('click', () => window.SupervisorModule?.removeLayer(btn.getAttribute('data-remove')));
      });
      container.querySelectorAll('[data-move-up]').forEach(btn => {
        btn.addEventListener('click', () => window.SupervisorModule?.moveLayer(btn.getAttribute('data-move-up'), -1));
      });
      container.querySelectorAll('[data-move-down]').forEach(btn => {
        btn.addEventListener('click', () => window.SupervisorModule?.moveLayer(btn.getAttribute('data-move-down'), 1));
      });
    }
  }

  function bindHandleOnlyDrag(el, handleSelector, onBeforeEnable) {
    el.draggable = false;
    const disable = () => {
      el.draggable = false;
      window.removeEventListener('mouseup', disable);
    };
    const handle = el.querySelector(handleSelector);
    if (handle) {
      handle.addEventListener('mousedown', (e) => {
        e.stopPropagation();
        window.removeEventListener('mouseup', disable);
        if (onBeforeEnable) onBeforeEnable();
        el.draggable = true;
        window.addEventListener('mouseup', disable, { once: true });
      });
    }
    return disable;
  }

  function bindDragAndDropEvents() {
    document.querySelectorAll('.layer-card').forEach(card => {
      const disableCardDrag = bindHandleOnlyDrag(card, '.layer-drag-handle', () => {
        const parentBox = card.closest('.layer-group-box');
        if (parentBox) parentBox.draggable = false;
      });

      card.addEventListener('dragstart', (e) => {
        if (!card.draggable || e.target.closest('input, button, select, textarea, a, .layer-card-drawer')) {
          e.preventDefault();
          return;
        }
        e.stopPropagation();
        _dragLayerId = card.getAttribute('data-layer-id');
        _dragGroupName = null;
        card.classList.add('is-dragging');
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', _dragLayerId);
      });
      card.addEventListener('dragend', () => {
        disableCardDrag();
        card.classList.remove('is-dragging');
        document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
        _dragLayerId = null;
      });
      card.addEventListener('dragover', (e) => {
        if (!_dragLayerId || _dragLayerId === card.getAttribute('data-layer-id')) return;
        e.preventDefault();
        e.stopPropagation();
        card.classList.add('drag-over');
      });
      card.addEventListener('dragleave', () => card.classList.remove('drag-over'));
      card.addEventListener('drop', (e) => {
        if (!_dragLayerId) return;
        e.preventDefault();
        e.stopPropagation();
        card.classList.remove('drag-over');
        const targetId = card.getAttribute('data-layer-id');
        const targetGroup = card.getAttribute('data-group-name');
        if (_dragLayerId !== targetId) {
          window.SupervisorModule?.dropLayerOnTarget?.(_dragLayerId, targetId, targetGroup);
        }
      });
    });

    document.querySelectorAll('.layer-group-box').forEach(box => {
      const disableBoxDrag = bindHandleOnlyDrag(box, '.group-drag-handle');

      box.addEventListener('dragstart', (e) => {
        if (_dragLayerId) return;
        if (!box.draggable || e.target.closest('.layer-card, input, button, select, textarea, a')) {
          e.preventDefault();
          return;
        }
        _dragGroupName = box.getAttribute('data-group-name');
        box.classList.add('is-dragging');
        e.dataTransfer.effectAllowed = 'move';
        e.dataTransfer.setData('text/plain', _dragGroupName);
      });
      box.addEventListener('dragend', () => {
        disableBoxDrag();
        box.classList.remove('is-dragging');
        document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
        _dragGroupName = null;
      });
      box.addEventListener('dragover', (e) => {
        if (_dragLayerId || _dragGroupName) {
          e.preventDefault();
          box.classList.add('drag-over');
        }
      });
      box.addEventListener('dragleave', () => box.classList.remove('drag-over'));
      box.addEventListener('drop', (e) => {
        e.preventDefault();
        box.classList.remove('drag-over');
        const targetGroup = box.getAttribute('data-group-name');
        if (_dragLayerId) {
          window.SupervisorModule?.dropLayerOnTarget?.(_dragLayerId, null, targetGroup);
          _dragLayerId = null;
        } else if (_dragGroupName && _dragGroupName !== targetGroup) {
          window.SupervisorModule?.dropGroupOnTarget?.(_dragGroupName, targetGroup);
          _dragGroupName = null;
        }
      });
    });
  }

  // ─────────────────────────────────────────────────────────────
  // 3. RESALTADO DE GEOMETRÍA Y BUSCADOR OMNIBOX POSTGIS
  // ─────────────────────────────────────────────────────────────
  function clearSearchHighlight() {
    if (_highlightLayer && _map) {
      _map.removeLayer(_highlightLayer);
      _highlightLayer = null;
    }
  }

  function highlightAndZoomFeature(geojsonGeometry, customBbox = null, shouldZoom = true) {
    if (!_map) return;
    clearSearchHighlight();

    if (!geojsonGeometry) {
      if (shouldZoom && Array.isArray(customBbox) && customBbox.length === 4) {
        _map.fitBounds([[customBbox[1], customBbox[0]], [customBbox[3], customBbox[2]]], { maxZoom: 14, padding: [44, 44] });
      }
      return;
    }

    const featureObj = geojsonGeometry.type === 'Feature'
      ? geojsonGeometry
      : { type: 'Feature', geometry: geojsonGeometry, properties: {} };

    _highlightLayer = L.geoJSON(featureObj, {
      style: {
        color: '#F57C00',
        weight: 3.5,
        fillColor: '#FDBA74',
        fillOpacity: 0.35
      },
      pointToLayer: (_feat, latlng) => {
        return L.circleMarker(latlng, {
          radius: 9,
          fillColor: '#F57C00',
          color: '#ffffff',
          weight: 2.5,
          opacity: 1,
          fillOpacity: 0.95
        });
      }
    }).addTo(_map);

    if (shouldZoom) {
      if (Array.isArray(customBbox) && customBbox.length === 4) {
        _map.fitBounds([[customBbox[1], customBbox[0]], [customBbox[3], customBbox[2]]], { maxZoom: 14, padding: [44, 44] });
      } else {
        const b = _highlightLayer.getBounds();
        if (b.isValid()) {
          _map.fitBounds(b, { maxZoom: 14, padding: [44, 44] });
        }
      }
    }
  }

  function renderInfoFeatureCard(title, group, attributes, source, year, geometry, bbox) {
    const rowsHtml = (attributes || []).map(a =>
      `<tr><td>${escapeHtml(a.label)}</td><td>${escapeHtml(window.formatCitizenValue ? window.formatCitizenValue(a.value) : a.value)}</td></tr>`
    ).join('');

    return `
      <div class="info-feature-block">
        <div class="info-layer-header">
          <span class="info-layer-title">${escapeHtml(title)}</span>
          ${bbox ? `<button type="button" class="info-zoom-feature-btn" data-zoom-bbox="${escapeHtml(JSON.stringify(bbox))}" data-geom="${escapeHtml(JSON.stringify(geometry || null))}">Acercar</button>` : ''}
        </div>
        ${rowsHtml ? `<table class="info-table">${rowsHtml}</table>` : '<div style="font-size:12px;color:#64748B;">Sin atributos adicionales.</div>'}
        <div class="info-source-foot">Fuente: ${escapeHtml(source || 'INE')} (${escapeHtml(year || '2024')})</div>
      </div>
    `;
  }

  function bindInfoCardButtons() {
    document.querySelectorAll('.info-zoom-feature-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        try {
          const bbox = JSON.parse(btn.getAttribute('data-zoom-bbox') || 'null');
          const geom = JSON.parse(btn.getAttribute('data-geom') || 'null');
          if (geom) {
            highlightAndZoomFeature(geom, bbox, true);
          } else if (Array.isArray(bbox) && bbox.length === 4 && _map) {
            _map.fitBounds([[bbox[1], bbox[0]], [bbox[3], bbox[2]]], { maxZoom: 14, padding: [44, 44] });
          }
        } catch (_) {}
      });
    });
  }

  async function searchEntities(query) {
    const q = query.trim();
    const searchInput = document.getElementById('wfs-search-input');
    const resultsContainer = document.getElementById('wfs-search-results');
    const clearBtn = document.getElementById('wfs-search-clear');
    if (clearBtn) clearBtn.classList.toggle('visible', q.length > 0);
    if (!resultsContainer) return;

    if (_searchAbort) {
      _searchAbort.abort();
      _searchAbort = null;
    }
    _searchActiveIdx = -1;

    if (!q || q.length < 2) {
      resultsContainer.style.display = 'none';
      resultsContainer.classList.remove('visible');
      resultsContainer.innerHTML = '';
      searchInput?.setAttribute('aria-expanded', 'false');
      if (!q) clearSearchHighlight();
      return;
    }

    resultsContainer.innerHTML = '<div style="padding:10px;font-size:12px;color:#64748B;">Buscando lugares y coordenadas...</div>';
    resultsContainer.style.display = 'flex';
    resultsContainer.classList.add('visible');
    searchInput?.setAttribute('aria-expanded', 'true');

    _searchAbort = new AbortController();
    const signal = _searchAbort.signal;

    try {
      const res = await fetch(`/api/search?q=${encodeURIComponent(q)}&limit=18`, { signal });
      if (!res.ok) throw new Error('Error consultando buscador');
      const data = await res.json();
      if (signal.aborted) return;
      const items = data.results || [];
      const coordMatch = data.coordinate_match;

      if (!items.length && !coordMatch) {
        resultsContainer.innerHTML = '<div style="padding:10px;font-size:12px;color:#64748B;">No se encontraron lugares ni coordenadas coincidentes.</div>';
        return;
      }

      resultsContainer.innerHTML = '';

      if (coordMatch) {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'search-result-item';
        row.setAttribute('role', 'option');
        row.setAttribute('aria-selected', 'false');
        row.innerHTML = `
          <div class="search-result-main">
            <strong>${escapeHtml(coordMatch.label)}</strong>
            <span class="search-result-sub">${escapeHtml(coordMatch.subtitle)}</span>
          </div>
          <span class="search-result-tag">Coordenada</span>
        `;
        row.addEventListener('click', () => {
          resultsContainer.style.display = 'none';
          resultsContainer.classList.remove('visible');
          searchInput?.setAttribute('aria-expanded', 'false');
          if (_map) {
            _map.setView([coordMatch.lat, coordMatch.lng], Math.max(_map.getZoom(), 14), { animate: true });
            highlightAndZoomFeature(coordMatch.geometry, null, false);
          }
        });
        resultsContainer.appendChild(row);
      }

      items.forEach(item => {
        const row = document.createElement('button');
        row.type = 'button';
        row.className = 'search-result-item';
        row.setAttribute('role', 'option');
        row.setAttribute('aria-selected', 'false');
        row.innerHTML = `
          <div class="search-result-main">
            <strong>${escapeHtml(item.label)}</strong>
            ${item.subtitle ? `<span class="search-result-sub">${escapeHtml(item.subtitle)}</span>` : ''}
          </div>
          <span class="search-result-tag">${escapeHtml(item.layer_title)}</span>
        `;
        row.addEventListener('click', () => {
          resultsContainer.style.display = 'none';
          resultsContainer.classList.remove('visible');
          searchInput?.setAttribute('aria-expanded', 'false');
          const layer = (_config.layers || []).find(l => l.id === item.layer_id);
          if (layer && !layer.visible) {
            layer.visible = true;
            window.SupervisorModule?.syncLayerState?.(layer.id, { visible: true });
            syncMapLayers();
            renderUnifiedPanel();
          }
          highlightAndZoomFeature(item.geometry, item.bbox, true);

          const infoPanel = document.getElementById('info-panel');
          const infoBody = document.getElementById('info-panel-body');
          if (infoPanel && infoBody) {
            infoPanel.classList.add('visible');
            infoBody.innerHTML = renderInfoFeatureCard(
              `${item.layer_title}: ${item.label}`,
              item.group,
              item.properties || [],
              layer?.source,
              layer?.updated_year,
              item.geometry,
              item.bbox
            );
            bindInfoCardButtons();
          }
        });
        resultsContainer.appendChild(row);
      });
    } catch (err) {
      if (err?.name === 'AbortError') return;
      resultsContainer.innerHTML = '<div style="padding:10px;font-size:12px;color:#B91C1C;">Error al buscar en el mapa.</div>';
    }
  }

  // ─────────────────────────────────────────────────────────────
  // 4. IDENTIFICACIÓN INSTANTÁNEA (PostGIS /api/identify)
  // ─────────────────────────────────────────────────────────────
  async function identifyAtPoint(latlng) {
    if (!_map || !_config) return;

    const infoBody = document.getElementById('info-panel-body');
    const infoPanel = document.getElementById('info-panel');
    const visibleLayers = (_config.layers || []).filter(l => l.visible);

    if (!visibleLayers.length) {
      if (infoBody && infoPanel) {
        infoPanel.classList.add('visible');
        infoBody.innerHTML = '<p style="color:#C2410C;">Activa al menos una capa en el panel izquierdo para consultar información.</p>';
      }
      return;
    }

    if (infoBody && infoPanel) {
      infoPanel.classList.add('visible');
      infoBody.innerHTML = '<p style="color:#64748B;">Consultando información del lugar...</p>';
    }

    if (_identifyAbort) {
      _identifyAbort.abort();
    }
    _identifyAbort = new AbortController();
    const signal = _identifyAbort.signal;

    const activeIds = visibleLayers.map(l => l.id).join(',');
    try {
      const url = `/api/identify?lat=${latlng.lat.toFixed(6)}&lng=${latlng.lng.toFixed(6)}&z=${_map.getZoom()}&layers=${encodeURIComponent(activeIds)}`;
      const res = await fetch(url, { signal });
      if (!res.ok) throw new Error('Error consultando atributos');
      const data = await res.json();
      if (signal.aborted) return;
      const layerGroups = data.layers || [];

      if (!layerGroups.length) {
        clearSearchHighlight();
        if (infoBody) {
          infoBody.innerHTML = '<p style="color:#64748B;">No se encontraron elementos registrados en este punto.</p>';
        }
        return;
      }

      let html = '';
      let firstGeometry = null;
      layerGroups.forEach(lg => {
        (lg.features || []).forEach(feat => {
          if (!firstGeometry && feat.geometry) {
            firstGeometry = feat.geometry;
          }
          html += renderInfoFeatureCard(
            lg.layer_title,
            lg.group,
            feat.attributes || [],
            lg.source,
            lg.updated_year,
            feat.geometry,
            feat.bbox
          );
        });
      });

      if (firstGeometry) {
        highlightAndZoomFeature(firstGeometry, null, false);
      } else {
        clearSearchHighlight();
      }

      if (infoBody) {
        infoBody.innerHTML = html;
        bindInfoCardButtons();
      }
    } catch (err) {
      if (err?.name === 'AbortError') return;
      if (infoBody) {
        infoBody.innerHTML = '<p style="color:#B91C1C;">No se pudo consultar la información en este momento.</p>';
      }
    }
  }

  // ─────────────────────────────────────────────────────────────
  // 5. HERRAMIENTAS ADICIONALES (Ir a coord, Leyenda, Controles)
  // ─────────────────────────────────────────────────────────────
  function openGotoCoordModal() {
    let modal = document.getElementById('modal-goto-coord');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'modal-goto-coord';
      modal.className = 'admin-modal-backdrop hidden';
      modal.addEventListener('click', (e) => {
        if (e.target === modal) modal.classList.add('hidden');
      });
      document.body.appendChild(modal);
    }

    const c = _map ? _map.getCenter() : { lat: 15.8742, lng: -89.9945 };

    modal.innerHTML = `
      <div class="admin-modal" role="dialog" aria-modal="true" style="max-width:440px;">
        <div class="admin-modal-header">
          <h3>Ir a Coordenadas</h3>
          <button type="button" class="admin-modal-close" id="goto-close-x" aria-label="Cerrar">&times;</button>
        </div>
        <div class="admin-modal-body">
          <div class="portal-field">
            <label for="goto-crs-select">Sistema de Coordenadas</label>
            <select id="goto-crs-select" class="portal-select">
              <option value="wgs84">Geográficas WGS84 (Latitud, Longitud)</option>
              <option value="utm16n">Proyectadas UTM Zona 16N (EPSG:32616)</option>
            </select>
          </div>
          <div style="display:grid;grid-template-columns:1fr 1fr;gap:10px;">
            <div class="portal-field">
              <label for="goto-coord-x" id="goto-lbl-x">Latitud (Y)</label>
              <input type="number" step="any" id="goto-coord-x" class="portal-input" value="${c.lat.toFixed(5)}" />
            </div>
            <div class="portal-field">
              <label for="goto-coord-y" id="goto-lbl-y">Longitud (X)</label>
              <input type="number" step="any" id="goto-coord-y" class="portal-input" value="${c.lng.toFixed(5)}" />
            </div>
          </div>
          <div id="goto-coord-error" style="display:none;color:#B91C1C;font-size:12px;font-weight:600;background:#FEF2F2;border:1px solid #FECACA;padding:7px 10px;border-radius:6px;"></div>
        </div>
        <div class="admin-modal-footer">
          <button type="button" class="portal-btn portal-btn-danger" id="goto-clear-marker" style="${_gotoMarker ? '' : 'display:none;'}margin-right:auto;">Quitar marcador</button>
          <button type="button" class="portal-btn" id="goto-cancel-btn">Cancelar</button>
          <button type="button" class="portal-btn portal-btn-primary" id="goto-submit-btn">Ir al punto</button>
        </div>
      </div>
    `;

    const crsSel = document.getElementById('goto-crs-select');
    const lblX = document.getElementById('goto-lbl-x');
    const lblY = document.getElementById('goto-lbl-y');
    const inpX = document.getElementById('goto-coord-x');
    const inpY = document.getElementById('goto-coord-y');
    const errEl = document.getElementById('goto-coord-error');

    const closeModal = () => modal.classList.add('hidden');
    document.getElementById('goto-close-x')?.addEventListener('click', closeModal);
    document.getElementById('goto-cancel-btn')?.addEventListener('click', closeModal);

    crsSel?.addEventListener('change', () => {
      errEl.style.display = 'none';
      if (crsSel.value === 'utm16n') {
        lblX.textContent = 'Este X (metros)';
        lblY.textContent = 'Norte Y (metros)';
        if (window.proj4 && _map) {
          const center = _map.getCenter();
          const [e, n] = proj4('EPSG:4326', 'EPSG:32616', [center.lng, center.lat]);
          inpX.value = Math.round(e);
          inpY.value = Math.round(n);
        }
      } else {
        lblX.textContent = 'Latitud (Y)';
        lblY.textContent = 'Longitud (X)';
        if (_map) {
          const center = _map.getCenter();
          inpX.value = center.lat.toFixed(5);
          inpY.value = center.lng.toFixed(5);
        }
      }
    });

    document.getElementById('goto-clear-marker')?.addEventListener('click', () => {
      if (_gotoMarker && _map) {
        _map.removeLayer(_gotoMarker);
        _gotoMarker = null;
      }
      window.showToast?.('Marcador eliminado.', 'info');
      closeModal();
    });

    document.getElementById('goto-submit-btn')?.addEventListener('click', () => {
      errEl.style.display = 'none';
      const v1 = parseFloat(inpX.value);
      const v2 = parseFloat(inpY.value);
      if (!Number.isFinite(v1) || !Number.isFinite(v2)) {
        errEl.textContent = 'Ingresa ambos valores numéricos.';
        errEl.style.display = 'block';
        return;
      }

      let lat, lng;
      if (crsSel.value === 'utm16n') {
        if (typeof proj4 === 'undefined') {
          errEl.textContent = 'La librería de proyección UTM (proj4) no está disponible en este momento.';
          errEl.style.display = 'block';
          return;
        }
        if (v1 < 100000 || v1 > 900000 || v2 < 0 || v2 > 10000000) {
          errEl.textContent = 'Coordenadas UTM 16N fuera de rango.';
          errEl.style.display = 'block';
          return;
        }
        const wgs = proj4('EPSG:32616', 'EPSG:4326', [v1, v2]);
        lng = wgs[0];
        lat = wgs[1];
      } else {
        if (v1 < -85 || v1 > 85 || v2 < -180 || v2 > 180) {
          errEl.textContent = 'Coordenadas WGS84 fuera de rango.';
          errEl.style.display = 'block';
          return;
        }
        lat = v1;
        lng = v2;
      }

      if (_map) {
        if (_gotoMarker) _map.removeLayer(_gotoMarker);
        _map.setView([lat, lng], Math.max(_map.getZoom(), 14), { animate: true });
        let utmLine = '';
        if (typeof proj4 !== 'undefined') {
          const [e, n] = proj4('EPSG:4326', 'EPSG:32616', [lng, lat]);
          utmLine = `<br/>UTM 16N: ${Math.round(e).toLocaleString()} E, ${Math.round(n).toLocaleString()} N`;
        }
        _gotoMarker = L.marker([lat, lng]).addTo(_map);
        _gotoMarker.bindPopup(
          `<div style="font-size:12px;"><strong>Coordenada ubicada</strong><br/>WGS84: ${lat.toFixed(5)}, ${lng.toFixed(5)}${utmLine}</div>`
        ).openPopup();
      }
      closeModal();
    });

    modal.classList.remove('hidden');
    inpX?.focus();
  }

  function showConsolidatedLegend() {
    let modal = document.getElementById('modal-legend-float');
    if (!modal) {
      modal = document.createElement('div');
      modal.id = 'modal-legend-float';
      modal.className = 'admin-modal-backdrop hidden';
      modal.addEventListener('click', (e) => {
        if (e.target === modal) modal.classList.add('hidden');
      });
      document.body.appendChild(modal);
    }

    const activeLayers = (_config.layers || []).filter(l => l.visible);
    let legendHtml = '<div style="display:flex;flex-direction:column;gap:12px;">';

    if (!activeLayers.length) {
      legendHtml += '<p style="color:#64748B;">No hay capas activas en el mapa.</p>';
    } else {
      activeLayers.forEach(l => {
        const verKey = `${_config.version || 1}_${_previewRev[l.id] || 0}`;
        let url = '';
        if (l.source_type === 'external_wms' && l.external_config) {
          url = `/proxy/external/wms/${encodeURIComponent(l.id)}?SERVICE=WMS&VERSION=${encodeURIComponent(l.external_config.version || '1.3.0')}&REQUEST=GetLegendGraphic&FORMAT=image/png&LAYER=${encodeURIComponent(l.external_config.remote_layer)}&_v=${encodeURIComponent(verKey)}`;
        } else if (!l.source_type || l.source_type === 'geoserver') {
          const styleName = _styleOverrides[l.id] || `style_${l.id}`;
          url = `/proxy/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetLegendGraphic&FORMAT=image/png&LAYER=${encodeURIComponent(l.geoserver_layer)}&STYLE=${encodeURIComponent(styleName)}&_v=${encodeURIComponent(verKey)}&LEGEND_OPTIONS=fontAntiAliasing:true;forceLabels:on`;
        }
        legendHtml += `
          <div style="border-bottom:1px solid #E2E8F0;padding-bottom:8px;">
            <div style="display:flex;align-items:center;gap:8px;font-weight:700;color:#0D47A1;font-size:12.5px;margin-bottom:4px;">
              ${buildLayerSwatchSvg(l)}
              <span>${escapeHtml(l.title)}</span>
            </div>
            ${url ? `<img class="consolidated-legend-img" src="${url}" alt="Leyenda ${escapeHtml(l.title)}" style="max-width:100%;height:auto;display:block;" />` : ''}
          </div>
        `;
      });
    }
    legendHtml += '</div>';

    modal.innerHTML = `
      <div class="admin-modal" role="dialog" aria-modal="true" aria-label="Leyenda del Mapa" style="max-width:440px;">
        <div class="admin-modal-header">
          <h3>Leyenda del Mapa</h3>
          <button type="button" class="admin-modal-close" id="legend-close-x" aria-label="Cerrar leyenda">&times;</button>
        </div>
        <div class="admin-modal-body" style="max-height:60vh;">
          ${legendHtml}
        </div>
      </div>
    `;
    modal.querySelectorAll('.consolidated-legend-img').forEach(img => {
      img.addEventListener('error', () => { img.style.display = 'none'; });
    });
    document.getElementById('legend-close-x')?.addEventListener('click', () => modal.classList.add('hidden'));
    modal.classList.remove('hidden');
  }

  function setupTools() {
    const tools = _config.tools || {};
    const setBtnVisibility = (id, visible) => {
      const btn = document.getElementById(id);
      if (btn) btn.style.display = visible ? 'inline-flex' : 'none';
    };

    const searchBox = document.querySelector('.omnibox-wrap');
    if (searchBox) searchBox.style.display = tools.search ? '' : 'none';

    setBtnVisibility('btn-measure', tools.measure_distance);
    setBtnVisibility('btn-measure-area', tools.measure_area);
    setBtnVisibility('btn-goto-coord', tools.goto_coordinates);
    setBtnVisibility('btn-print-map', tools.print_map);
    setBtnVisibility('btn-reset-view', tools.reset_view);
    setBtnVisibility('btn-fullscreen', tools.fullscreen);
    setBtnVisibility('btn-geolocation', tools.geolocation);
    setBtnVisibility('btn-legend', tools.show_legend);

    if (_toolsBound) return;
    _toolsBound = true;

    document.getElementById('btn-print-map')?.addEventListener('click', () => {
      window.updatePrintMetadata?.();
      window.print();
    });

    document.getElementById('btn-reset-view')?.addEventListener('click', () => {
      window.centerMap?.();
    });

    document.getElementById('btn-fullscreen')?.addEventListener('click', () => {
      if (!document.fullscreenElement) {
        document.documentElement.requestFullscreen().catch(() => {});
      } else {
        document.exitFullscreen().catch(() => {});
      }
    });

    document.getElementById('btn-geolocation')?.addEventListener('click', () => {
      if (!navigator.geolocation) {
        window.showToast?.('Geolocalización no soportada en este navegador.', 'warning');
        return;
      }
      navigator.geolocation.getCurrentPosition(pos => {
        const lat = pos.coords.latitude;
        const lng = pos.coords.longitude;
        if (_geoMarker && _map) _map.removeLayer(_geoMarker);
        _map.setView([lat, lng], 14, { animate: true });
        _geoMarker = L.circleMarker([lat, lng], {
          radius: 8,
          color: '#0D47A1',
          fillColor: '#42A5F5',
          fillOpacity: 0.85,
          weight: 2
        }).addTo(_map).bindPopup('Mi ubicación actual').openPopup();
        window.showToast?.('Ubicación centrada en el mapa.', 'success');
      }, () => {
        window.showToast?.('No se pudo obtener tu ubicación.', 'error');
      });
    });

    document.getElementById('btn-goto-coord')?.addEventListener('click', openGotoCoordModal);
    document.getElementById('btn-legend')?.addEventListener('click', showConsolidatedLegend);

    // Filtro rápido de capas en sidebar
    document.getElementById('layer-filter-input')?.addEventListener('input', (e) => {
      _layerFilterText = e.target.value || '';
      renderUnifiedPanel();
    });

    // Omnibox ciudadano con debounce (250 ms)
    const searchInput = document.getElementById('wfs-search-input');
    const searchBtn = document.getElementById('wfs-search-btn');
    const clearBtn = document.getElementById('wfs-search-clear');

    if (searchInput) {
      searchInput.addEventListener('focus', () => {
        const rc = document.getElementById('wfs-search-results');
        if (rc && rc.children.length > 0 && searchInput.value.trim().length >= 2) {
          rc.style.display = 'flex';
          rc.classList.add('visible');
        }
      });
      searchInput.addEventListener('keydown', (e) => {
        const rc = document.getElementById('wfs-search-results');
        const options = rc ? Array.from(rc.querySelectorAll('.search-result-item')) : [];
        if (e.key === 'ArrowDown' && options.length) {
          e.preventDefault();
          _searchActiveIdx = (_searchActiveIdx + 1) % options.length;
          options.forEach((opt, i) => {
            const active = i === _searchActiveIdx;
            opt.setAttribute('aria-selected', String(active));
            opt.style.background = active ? '#EFF6FF' : '';
          });
          options[_searchActiveIdx]?.scrollIntoView({ block: 'nearest' });
          return;
        }
        if (e.key === 'ArrowUp' && options.length) {
          e.preventDefault();
          _searchActiveIdx = _searchActiveIdx <= 0 ? options.length - 1 : _searchActiveIdx - 1;
          options.forEach((opt, i) => {
            const active = i === _searchActiveIdx;
            opt.setAttribute('aria-selected', String(active));
            opt.style.background = active ? '#EFF6FF' : '';
          });
          options[_searchActiveIdx]?.scrollIntoView({ block: 'nearest' });
          return;
        }
        if (e.key === 'Escape') {
          if (rc) {
            rc.style.display = 'none';
            rc.classList.remove('visible');
          }
          searchInput.setAttribute('aria-expanded', 'false');
          _searchActiveIdx = -1;
          return;
        }
        if (e.key === 'Enter') {
          e.preventDefault();
          if (_searchActiveIdx >= 0 && options[_searchActiveIdx]) {
            options[_searchActiveIdx].click();
            return;
          }
          clearTimeout(_searchDebounce);
          searchEntities(searchInput.value);
        }
      });
      searchInput.addEventListener('input', () => {
        clearTimeout(_searchDebounce);
        const val = searchInput.value;
        if (clearBtn) clearBtn.classList.toggle('visible', val.trim().length > 0);
        if (val.trim().length < 2) {
          const rc = document.getElementById('wfs-search-results');
          if (rc) {
            rc.style.display = 'none';
            rc.classList.remove('visible');
            rc.innerHTML = '';
          }
          if (!val.trim()) clearSearchHighlight();
          return;
        }
        _searchDebounce = setTimeout(() => searchEntities(val), 250);
      });
    }

    searchBtn?.addEventListener('click', () => {
      if (searchInput) searchEntities(searchInput.value);
    });

    clearBtn?.addEventListener('click', () => {
      if (searchInput) searchInput.value = '';
      clearBtn.classList.remove('visible');
      const rc = document.getElementById('wfs-search-results');
      if (rc) {
        rc.style.display = 'none';
        rc.classList.remove('visible');
        rc.innerHTML = '';
      }
      clearSearchHighlight();
    });

    document.addEventListener('click', (e) => {
      if (!e.target.closest('.omnibox-wrap')) {
        const rc = document.getElementById('wfs-search-results');
        if (rc) {
          rc.style.display = 'none';
          rc.classList.remove('visible');
        }
      }
    });
  }

  return {
    init: function (map) {
      _map = map;
      _config = window.__PORTAL_CONFIG__ || {};

      // Restaurar capas activas si vienen en el enlace compartido (#layers=...)
      const hashView = window.parsePortalHash ? window.parsePortalHash() : null;
      if (hashView && Array.isArray(hashView.layers)) {
        const wanted = new Set(hashView.layers.map(s => s.toLowerCase()));
        (_config.layers || []).forEach(l => {
          l.visible = wanted.has(l.id.toLowerCase());
        });
      }

      // Click-to-Identify por defecto (y también cuando activeTool === 'identify')
      _map.on('click', (e) => {
        const state = window.state || {};
        if (state.isDrawing) return;
        if (state.activeTool === 'measure' || state.activeTool === 'measure-area') return;
        identifyAtPoint(e.latlng);
      });

      _map.on('zoomend', () => {
        const z = _map.getZoom();
        Object.values(_leafletLayers).forEach(lyr => {
          if (lyr && typeof lyr.updateSmartLabels === 'function') {
            lyr.updateSmartLabels(z);
          }
        });
      });

      syncMapLayers();
      renderUnifiedPanel();
      setupTools();
    },

    applyConfig: function (newConfig) {
      _config = JSON.parse(JSON.stringify(newConfig));
      window.__PORTAL_CONFIG__ = _config;
      const titleEl = document.getElementById('portal-brand-title');
      const subEl = document.getElementById('portal-brand-subtitle');
      if (titleEl && _config.portal_title) {
        titleEl.textContent = _config.portal_title;
        document.title = _config.portal_title;
      }
      if (subEl && typeof _config.portal_subtitle === 'string') {
        subEl.textContent = _config.portal_subtitle;
      }
      syncMapLayers();
      renderUnifiedPanel();
      setupTools();
    },

    setLayerStyleOverride: function (layerId, draftStyleName) {
      if (draftStyleName) {
        _styleOverrides[layerId] = draftStyleName;
      } else {
        delete _styleOverrides[layerId];
      }
      _previewRev[layerId] = (_previewRev[layerId] || 0) + 1;
      syncMapLayers();
    },
    refreshPanel: function () {
      renderUnifiedPanel();
    },

    clearStyleOverrides: function () {
      Object.keys(_styleOverrides).forEach(lid => {
        _previewRev[lid] = (_previewRev[lid] || 0) + 1;
      });
      _styleOverrides = {};
      syncMapLayers();
    },
    refreshPanel: function () {
      renderUnifiedPanel();
    },

    escapeHtml: escapeHtml,

    clearHighlight: clearSearchHighlight,
    buildLayerSwatchSvg: buildLayerSwatchSvg,

    getConfig: function () {
      return _config;
    },

    showAll: function () {
      if (!_config) return;
      _config.layers.forEach(l => l.visible = true);
      window.SupervisorModule?.syncAllVisibility?.(true);
      syncMapLayers();
      renderUnifiedPanel();
    },

    hideAll: function () {
      if (!_config) return;
      _config.layers.forEach(l => l.visible = false);
      window.SupervisorModule?.syncAllVisibility?.(false);
      syncMapLayers();
      renderUnifiedPanel();
    }
  };
})();
window.PortalEngine = PortalEngine;
