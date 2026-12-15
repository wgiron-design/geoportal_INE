/**
 * admin.js — Modo Supervisor / CMS Cartográfico y Gobernanza (Geoportal INE)
 * ==============================================================================
 * - Barra superior administrativa con estado de cambios y publicación.
 * - Drag & Drop de capas (dentro y entre grupos) y reordenamiento de grupos.
 * - Editor de 4 pestañas: Simbología (paletas ColorBrewer, Cuantiles/Intervalos,
 *   zoom min/max), Etiquetas, Popups y Búsqueda (visibilidad + alias), Metadatos y
 *   borrado seguro de capas subidas.
 * - Subida asíncrona de Shapefile (.zip) y GeoJSON (.geojson/.json).
 * - Panel de Gobernanza: Historial de versiones con Rollback, Usuarios/Roles y Auditoría.
 */

'use strict';

(function initSupervisorModule() {
  if (window.__PORTAL_MODE__ !== 'supervisor') return;

  let localConfig = JSON.parse(JSON.stringify(window.__PORTAL_CONFIG__ || {}));
  let isDirty = false;
  let currentEditingLayerId = null;
  const appliedDraftLayers = new Map();
  let _editingPrevDraft = null;
  const userObj = window.__PORTAL_USER__ || {};
  const isAdmin = userObj.role === 'admin';
  const uploadedSet = new Set(window.__UPLOADED_LAYERS__ || []);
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

  function notify(message, type = 'info') {
    if (typeof window.showToast === 'function') window.showToast(message, type);
    else alert(message);
  }

  function formatApiDetail(detail, fallback) {
    if (!detail) return fallback;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
      return detail.map(d => (d && typeof d === 'object' ? (d.msg || JSON.stringify(d)) : String(d))).join('; ');
    }
    return String(detail);
  }

  async function adminFetch(url, options = {}) {
    const res = await fetch(url, options);
    const ct = (res.headers.get('content-type') || '').toLowerCase();
    let data = {};
    if (ct.includes('application/json')) {
      try {
        data = await res.json();
      } catch (_) {
        data = {};
      }
    }
    if (res.status === 401) {
      if (isDirty) {
        try {
          sessionStorage.setItem('ine_admin_draft_backup', JSON.stringify(localConfig));
        } catch (_) {}
      }
      notify('Tu sesión de supervisor expiró. Recargando para iniciar sesión...', 'warning', 4500);
      setTimeout(() => { window.location.href = '/admin/'; }, 1600);
      throw new Error(data.detail || 'Sesión expirada (401).');
    }
    return { res, data };
  }

  function updateTopBarsHeightVar() {
    const supH = document.getElementById('supervisor-bar')?.offsetHeight || 0;
    const navH = document.getElementById('navbar')?.offsetHeight || 56;
    document.documentElement.style.setProperty('--top-bars-height', `${supH + navH}px`);
  }

  function confirmDiscardDirtyIfNeeded(actionLabel) {
    if (!isDirty) return true;
    return confirm(`Tienes cambios en borrador sin publicar. ${actionLabel} reemplazará tu borrador local actual. ¿Continuar?`);
  }

  function resetDraftOverrides() {
    appliedDraftLayers.clear();
    window.PortalEngine?.clearStyleOverrides?.();
  }

  // ─────────────────────────────────────────────────────────────
  // 1. BARRA SUPERIOR DE SUPERVISOR / ADMIN
  // ─────────────────────────────────────────────────────────────
  function injectSupervisorBar() {
    const icons = I();
    const bar = document.createElement('div');
    bar.id = 'supervisor-bar';
    bar.innerHTML = `
      <div class="sup-left">
        <span class="sup-badge">Modo Supervisor</span>
        <span class="sup-role-pill">${escapeHtml(userObj.full_name || userObj.username || 'Supervisor')} (${escapeHtml(userObj.role || 'supervisor')})</span>
        <div class="sup-status">
          <span class="sup-status-dot" id="sup-dot"></span>
          <span id="sup-status-text">Sincronizado (v${localConfig.version || 1})</span>
        </div>
      </div>
      <div class="sup-right">
        <button type="button" class="sup-btn sup-btn-primary" id="btn-sup-save">
          ${icons.save || ''}<span>Publicar Cambios</span>
        </button>
        <button type="button" class="sup-btn" id="btn-sup-discard" disabled title="Descartar cambios no publicados">
          ${icons.reset || ''}<span>Descartar</span>
        </button>
        <button type="button" class="sup-btn" id="btn-sup-add-layer">
          ${icons.plus || ''}<span>Capa GeoServer</span>
        </button>
        <button type="button" class="sup-btn" id="btn-sup-external-ogc">
          ${icons.globe || icons.layers || ''}<span>Servicios WMS / WFS</span>
        </button>
        <button type="button" class="sup-btn" id="btn-sup-upload-shp">
          ${icons.upload || ''}<span>Subir SHP / GeoJSON</span>
        </button>
        <button type="button" class="sup-btn" id="btn-sup-map-tools">
          ${icons.settings || ''}<span>Mapa y Herramientas</span>
        </button>
        <button type="button" class="sup-btn" id="btn-sup-governance">
          ${icons.shield || ''}<span>Gobernanza</span>
        </button>
        <button type="button" class="sup-btn sup-btn-danger" id="btn-sup-logout">
          ${icons.logout || ''}<span>Salir</span>
        </button>
      </div>
    `;

    const app = document.getElementById('app');
    if (app) app.insertBefore(bar, app.firstChild);

    if (typeof ResizeObserver !== 'undefined') {
      const ro = new ResizeObserver(updateTopBarsHeightVar);
      ro.observe(bar);
      const nav = document.getElementById('navbar');
      if (nav) ro.observe(nav);
    }
    updateTopBarsHeightVar();

    try {
      const backupRaw = sessionStorage.getItem('ine_admin_draft_backup');
      if (backupRaw) {
        sessionStorage.removeItem('ine_admin_draft_backup');
        if (confirm('Se encontró un borrador local guardado antes de expirar tu sesión. ¿Deseas restaurarlo?')) {
          localConfig = JSON.parse(backupRaw);
          setDirty(true);
          window.PortalEngine?.applyConfig?.(localConfig);
        }
      }
    } catch (_) {}
  }

  function setDirty(dirty = true) {
    isDirty = dirty;
    const dot = document.getElementById('sup-dot');
    const text = document.getElementById('sup-status-text');
    const discardBtn = document.getElementById('btn-sup-discard');
    if (discardBtn) discardBtn.disabled = !dirty;
    if (dot && text) {
      if (dirty) {
        dot.classList.add('dirty');
        text.textContent = 'Cambios sin publicar';
        text.style.color = '#FCD34D';
      } else {
        dot.classList.remove('dirty');
        text.textContent = `Sincronizado (v${localConfig.version || 1})`;
        text.style.color = '#93C5FD';
      }
    }
  }

  window.addEventListener('beforeunload', (e) => {
    if (isDirty) {
      e.preventDefault();
      e.returnValue = 'Tienes cambios no guardados en la configuración del Geoportal.';
    }
  });

  // ─────────────────────────────────────────────────────────────
  // 2. GUARDADO, DESCARTE Y PUBLICACIÓN DE CONFIGURACIÓN
  // ─────────────────────────────────────────────────────────────
  async function discardDraft() {
    if (!isDirty) return;
    if (!confirm('¿Descartar todos los cambios locales no publicados y volver a la versión publicada?')) return;
    const btn = document.getElementById('btn-sup-discard');
    if (btn) btn.disabled = true;
    try {
      await adminFetch('/api/admin/preview-style/cleanup', {
        method: 'POST',
        headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
      }).catch(() => {});
      const { res, data } = await adminFetch('/api/config');
      if (!res.ok) throw new Error(formatApiDetail(data.detail, 'No se pudo recargar la configuración publicada.'));
      window.__PORTAL_CONFIG__ = data;
      localConfig = JSON.parse(JSON.stringify(data));
      resetDraftOverrides();
      setDirty(false);
      window.PortalEngine?.applyConfig?.(localConfig);
      notify('Borrador descartado. Se restauró la configuración publicada.', 'info');
    } catch (err) {
      notify(err.message, 'error');
      setDirty(isDirty);
    }
  }

  async function saveConfig() {
    const summaryInput = prompt('Descripción breve del cambio para el historial (opcional):', 'Publicación desde Modo Supervisor');
    if (summaryInput === null) return;
    const summary = summaryInput.trim() || 'Publicación desde Modo Supervisor';

    const btn = document.getElementById('btn-sup-save');
    if (btn) btn.disabled = true;

    try {
      const { res, data } = await adminFetch('/api/admin/config', {
        method: 'PUT',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
        },
        body: JSON.stringify({ ...localConfig, summary })
      });
      if (res.status === 409) {
        if (confirm(`${formatApiDetail(data.detail, 'Conflicto de versión.')}\n\n¿Recargar ahora la última configuración publicada (perderás tus cambios locales)?`)) {
          const { res: r2, data: d2 } = await adminFetch('/api/config');
          if (r2.ok) {
            window.__PORTAL_CONFIG__ = d2;
            localConfig = JSON.parse(JSON.stringify(d2));
            resetDraftOverrides();
            setDirty(false);
            window.PortalEngine?.applyConfig?.(localConfig);
          }
        }
        return;
      }
      if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error al guardar la configuración.'));

      window.__PORTAL_CONFIG__ = data.config;
      localConfig = JSON.parse(JSON.stringify(data.config));
      resetDraftOverrides();
      setDirty(false);
      if (data.geoserver_sync && !data.geoserver_sync.ok) {
        const failedList = (data.geoserver_sync.failed || []).join(', ');
        notify(`Configuración guardada (v${localConfig.version}), pero GeoServer no sincronizó estilos de: ${failedList}.`, 'warning');
      } else {
        notify('Configuración publicada exitosamente para el visor ciudadano.', 'success');
      }
      window.PortalEngine?.applyConfig?.(localConfig);
    } catch (err) {
      notify(err.message, 'error');
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // ─────────────────────────────────────────────────────────────
  // 3. HELPERS DE MODALES Y SECCIONES
  // ─────────────────────────────────────────────────────────────
  function createModal(id, title, bodyHtml, footerHtml, maxWidth = '720px') {
    let backdrop = document.getElementById(id);
    if (!backdrop) {
      backdrop = document.createElement('div');
      backdrop.id = id;
      backdrop.className = 'admin-modal-backdrop hidden';
      backdrop.addEventListener('click', (e) => {
        if (e.target === backdrop) {
          backdrop.classList.add('hidden');
          if (id === 'modal-style-editor') {
            window.SupervisorModule?.cancelStyleEditor?.();
          }
        }
      });
      document.body.appendChild(backdrop);
    }

    backdrop.innerHTML = `
      <div class="admin-modal" role="dialog" aria-modal="true" aria-labelledby="${id}-title" style="max-width:${maxWidth};">
        <div class="admin-modal-header">
          <h3 id="${id}-title">${escapeHtml(title)}</h3>
          <button type="button" class="admin-modal-close" aria-label="Cerrar" data-close="${id}">&times;</button>
        </div>
        <div class="admin-modal-body">${bodyHtml}</div>
        <div class="admin-modal-footer">${footerHtml}</div>
      </div>
    `;

    backdrop.querySelectorAll(`[data-close="${id}"]`).forEach(btn => {
      btn.addEventListener('click', () => backdrop.classList.add('hidden'));
    });

    return backdrop;
  }

  function showModal(id) {
    document.getElementById(id)?.classList.remove('hidden');
  }

  function hideModal(id) {
    document.getElementById(id)?.classList.add('hidden');
  }

  function getAvailableSections() {
    const baseSections = [
      'Límites Administrativos',
      'Asentamientos Humanos',
      'Equipamiento Social',
      'Infraestructura',
      'Recursos Hídricos',
      'Capas Cargadas'
    ];
    const current = (localConfig.layers || []).map(l => l.group).filter(Boolean);
    return Array.from(new Set([...(localConfig.group_order || []), ...current, ...baseSections]));
  }

  function buildSectionPickerHtml(selectId, customInputId, defaultGroup) {
    const sections = getAvailableSections();
    const opts = sections.map(s => `<option value="${escapeHtml(s)}" ${s === defaultGroup ? 'selected' : ''}>${escapeHtml(s)}</option>`).join('');
    return `
      <div class="form-group">
        <label for="${selectId}">Grupo temático</label>
        <select id="${selectId}" class="form-control">
          ${opts}
          <option value="__new__">+ Crear nuevo grupo...</option>
        </select>
        <input type="text" id="${customInputId}" class="form-control" style="display:none;margin-top:6px;" placeholder="Nombre del nuevo grupo (ej: Censos, Riesgos)" />
      </div>
    `;
  }

  function bindSectionPicker(selectId, customInputId) {
    const sel = document.getElementById(selectId);
    const inp = document.getElementById(customInputId);
    if (!sel || !inp) return;
    sel.addEventListener('change', () => {
      inp.style.display = sel.value === '__new__' ? 'block' : 'none';
      if (sel.value === '__new__') inp.focus();
    });
  }

  function getSelectedSection(selectId, customInputId) {
    const sel = document.getElementById(selectId);
    const inp = document.getElementById(customInputId);
    if (!sel) return 'Capas Base';
    if (sel.value === '__new__') {
      const custom = (inp?.value || '').trim();
      if (!custom) throw new Error('Ingresa el nombre del nuevo grupo.');
      if (!Array.isArray(localConfig.group_order)) localConfig.group_order = [];
      if (!localConfig.group_order.includes(custom)) localConfig.group_order.push(custom);
      return custom;
    }
    return sel.value || 'Capas Base';
  }

  function buildDefaultStyleForGeom(geomType) {
    const g = String(geomType || '').toLowerCase();
    if (g.includes('point')) {
      return {
        type: 'simple', stroke_color: '#FFFFFF', stroke_width: 1.5, stroke_opacity: 1.0,
        fill_color: '#E65100', fill_opacity: 1.0, point_radius: 6.0, point_shape: 'circle'
      };
    }
    if (g.includes('line')) {
      return {
        type: 'simple', stroke_color: '#0369A1', stroke_width: 1.8, stroke_opacity: 1.0,
        fill_color: '#0369A1', fill_opacity: 0.0
      };
    }
    return {
      type: 'simple', stroke_color: '#0D47A1', stroke_width: 1.5, stroke_opacity: 1.0,
      fill_color: '#1976D2', fill_opacity: 0.4
    };
  }

  // ─────────────────────────────────────────────────────────────
  // 4. AJUSTES DEL MAPA Y HERRAMIENTAS
  // ─────────────────────────────────────────────────────────────
  function openMapToolsModal() {
    const cfg = localConfig;
    const bmAlias = { esri_sat: 'satellite', carto_dark: 'dark', carto_light: 'osm' };
    const rawBm = cfg.map?.default_basemap || 'osm';
    const curBm = bmAlias[rawBm] || (['osm', 'satellite', 'dark', 'topo'].includes(rawBm) ? rawBm : 'osm');
    const boundsStr = Array.isArray(cfg.map?.bounds) && cfg.map.bounds.length === 2
      ? `${cfg.map.bounds[0][0]}, ${cfg.map.bounds[0][1]}, ${cfg.map.bounds[1][0]}, ${cfg.map.bounds[1][1]}`
      : '';

    const bodyHtml = `
      <div style="font-weight:700;color:#0D47A1;">Identidad del Portal</div>
      <div class="form-row">
        <div class="form-group">
          <label>Título del Geoportal</label>
          <input type="text" id="cfg-portal-title" class="form-control" value="${escapeHtml(cfg.portal_title || 'Geoportal INE')}" />
        </div>
        <div class="form-group">
          <label>Subtítulo ciudadano</label>
          <input type="text" id="cfg-portal-subtitle" class="form-control" value="${escapeHtml(cfg.portal_subtitle || '')}" />
        </div>
      </div>

      <hr style="border:0;border-top:1px solid #E2E8F0;" />

      <div style="font-weight:700;color:#0D47A1;">Vista Predeterminada del Mapa</div>
      <div class="form-row">
        <div class="form-group">
          <label>Centro (Latitud, Longitud)</label>
          <input type="text" id="cfg-map-center" class="form-control" value="${cfg.map.center.join(', ')}" />
        </div>
        <div class="form-group" style="max-width:100px;">
          <label>Zoom Inicial</label>
          <input type="number" id="cfg-map-zoom" class="form-control" min="1" max="20" value="${cfg.map.zoom}" />
        </div>
        <div class="form-group" style="max-width:95px;">
          <label>Zoom Mín.</label>
          <input type="number" id="cfg-map-min-zoom" class="form-control" min="1" max="20" value="${cfg.map.min_zoom ?? 5}" />
        </div>
        <div class="form-group" style="max-width:95px;">
          <label>Zoom Máx.</label>
          <input type="number" id="cfg-map-max-zoom" class="form-control" min="1" max="22" value="${cfg.map.max_zoom ?? 19}" />
        </div>
      </div>
      <div class="form-row">
        <div class="form-group" style="max-width:210px;">
          <label>Mapa Base Predeterminado</label>
          <select id="cfg-default-basemap" class="form-control">
            <option value="osm" ${curBm === 'osm' ? 'selected' : ''}>OpenStreetMap (Calles)</option>
            <option value="satellite" ${curBm === 'satellite' ? 'selected' : ''}>Satélite (Esri)</option>
            <option value="dark" ${curBm === 'dark' ? 'selected' : ''}>Oscuro (CARTO)</option>
            <option value="topo" ${curBm === 'topo' ? 'selected' : ''}>Topográfico (Esri)</option>
          </select>
        </div>
        <div class="form-group">
          <label>Extensión / Bounds (minLat, minLng, maxLat, maxLng — opcional)</label>
          <input type="text" id="cfg-map-bounds" class="form-control" value="${escapeHtml(boundsStr)}" placeholder="Ej: 13.70, -92.35, 18.50, -88.06" />
        </div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <button type="button" class="sup-btn" id="btn-use-current-view">Capturar Centro y Zoom</button>
        <button type="button" class="sup-btn" id="btn-use-current-bounds">Capturar Extensión Visible</button>
      </div>

      <hr style="border:0;border-top:1px solid #E2E8F0;" />

      <div style="font-weight:700;color:#0D47A1;">Herramientas Habilitadas para el Ciudadano</div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:8px;">
        <label><input type="checkbox" id="tool-search" ${cfg.tools.search ? 'checked' : ''}> Buscador de lugares</label>
        <label><input type="checkbox" id="tool-measure-dist" ${cfg.tools.measure_distance ? 'checked' : ''}> Medir distancia</label>
        <label><input type="checkbox" id="tool-measure-area" ${cfg.tools.measure_area ? 'checked' : ''}> Medir área</label>
        <label><input type="checkbox" id="tool-goto-coord" ${cfg.tools.goto_coordinates ? 'checked' : ''}> Ir a coordenadas</label>
        <label><input type="checkbox" id="tool-print" ${cfg.tools.print_map ? 'checked' : ''}> Imprimir mapa</label>
        <label><input type="checkbox" id="tool-reset" ${cfg.tools.reset_view ? 'checked' : ''}> Restablecer vista</label>
        <label><input type="checkbox" id="tool-fullscreen" ${cfg.tools.fullscreen ? 'checked' : ''}> Pantalla completa</label>
        <label><input type="checkbox" id="tool-geo" ${cfg.tools.geolocation ? 'checked' : ''}> Mi ubicación GPS</label>
        <label><input type="checkbox" id="tool-legend" ${cfg.tools.show_legend ? 'checked' : ''}> Leyenda del mapa</label>
      </div>

      <hr style="border:0;border-top:1px solid #E2E8F0;" />

      <div style="font-weight:700;color:#0D47A1;">Etiquetado Inteligente de Capas de Puntos</div>
      <p style="margin:0;font-size:12px;color:#475569;">
        Activa automáticamente etiquetas en capas de puntos sin rótulos manuales únicamente a partir de un zoom cercano para no saturar la vista general.
      </p>
      <label style="display:flex;align-items:center;gap:8px;font-weight:600;">
        <input type="checkbox" id="cfg-smart-pt-enabled" ${(cfg.smart_point_labels?.enabled ?? true) ? 'checked' : ''} />
        Habilitar etiquetado inteligente en capas de tipo punto
      </label>
      <div class="form-row">
        <div class="form-group">
          <label for="cfg-smart-pt-zoom">Zoom cercano mínimo</label>
          <select id="cfg-smart-pt-zoom" class="form-control">
            ${[12, 13, 14, 15, 16, 17, 18].map(z => {
              const curZ = cfg.smart_point_labels?.min_zoom ?? 12;
              const desc = z === 12 ? 'Regional (~1:136k)' : z === 13 ? 'Municipal (~1:68k)' : z === 14 ? 'Urbano / Comunidad (~1:34k)' : z === 15 ? 'Calle (~1:17k)' : z === 16 ? 'Manzana (~1:8.5k)' : z === 17 ? 'Predio (~1:4.2k)' : 'Detalle (~1:2.1k)';
              return `<option value="${z}" ${curZ === z ? 'selected' : ''}>Zoom ${z} — ${desc}</option>`;
            }).join('')}
          </select>
        </div>
        <div class="form-group" style="max-width:110px;">
          <label for="cfg-smart-pt-size">Tamaño</label>
          <input type="number" id="cfg-smart-pt-size" class="form-control" min="8" max="18" value="${cfg.smart_point_labels?.font_size ?? 10}" />
        </div>
        <div class="form-group" style="max-width:95px;">
          <label for="cfg-smart-pt-color">Texto</label>
          <input type="color" id="cfg-smart-pt-color" class="form-control" value="${escapeHtml(cfg.smart_point_labels?.font_color || '#1E293B')}" />
        </div>
        <div class="form-group" style="max-width:95px;">
          <label for="cfg-smart-pt-halo">Halo</label>
          <input type="color" id="cfg-smart-pt-halo" class="form-control" value="${escapeHtml(cfg.smart_point_labels?.halo_color || '#FFFFFF')}" />
        </div>
      </div>
    `;

    const footerHtml = `
      <button type="button" class="sup-btn" data-close="modal-map-tools">Cancelar</button>
      <button type="button" class="sup-btn sup-btn-primary" id="btn-save-map-tools">Aplicar Ajustes</button>
    `;

    createModal('modal-map-tools', 'Ajustes del Mapa y Herramientas', bodyHtml, footerHtml, '620px');

    document.getElementById('btn-use-current-view')?.addEventListener('click', () => {
      if (window.map) {
        const c = window.map.getCenter();
        document.getElementById('cfg-map-center').value = `${c.lat.toFixed(5)}, ${c.lng.toFixed(5)}`;
        document.getElementById('cfg-map-zoom').value = window.map.getZoom();
      }
    });

    document.getElementById('btn-use-current-bounds')?.addEventListener('click', () => {
      if (window.map) {
        const b = window.map.getBounds();
        document.getElementById('cfg-map-bounds').value = `${b.getSouth().toFixed(4)}, ${b.getWest().toFixed(4)}, ${b.getNorth().toFixed(4)}, ${b.getEast().toFixed(4)}`;
      }
    });

    document.getElementById('btn-save-map-tools')?.addEventListener('click', () => {
      const centerStr = document.getElementById('cfg-map-center').value.split(',').map(s => parseFloat(s.trim()));
      const zoomVal = parseInt(document.getElementById('cfg-map-zoom').value, 10);
      const minZoomVal = parseInt(document.getElementById('cfg-map-min-zoom').value, 10);
      const maxZoomVal = parseInt(document.getElementById('cfg-map-max-zoom').value, 10);

      if (centerStr.length !== 2 || !Number.isFinite(centerStr[0]) || !Number.isFinite(centerStr[1]) || centerStr[0] < -85 || centerStr[0] > 85 || centerStr[1] < -180 || centerStr[1] > 180) {
        notify('Centro inválido. Usa formato "lat, lng" con latitud [-85, 85] y longitud [-180, 180].', 'warning');
        return;
      }
      if (!Number.isFinite(zoomVal) || zoomVal < 1 || zoomVal > 20 || !Number.isFinite(minZoomVal) || minZoomVal < 1 || minZoomVal > 20 || !Number.isFinite(maxZoomVal) || maxZoomVal < 1 || maxZoomVal > 22) {
        notify('Niveles de zoom fuera de rango permitido.', 'warning');
        return;
      }
      if (minZoomVal > maxZoomVal) {
        notify('El zoom mínimo no puede ser mayor que el zoom máximo.', 'warning');
        return;
      }

      const boundsRaw = document.getElementById('cfg-map-bounds').value.trim();
      let parsedBounds = null;
      if (boundsRaw) {
        const parts = boundsRaw.split(',').map(s => parseFloat(s.trim()));
        if (parts.length !== 4 || parts.some(n => !Number.isFinite(n)) || parts[0] >= parts[2] || parts[1] >= parts[3]) {
          notify('Extensión (bounds) inválida. Formato: minLat, minLng, maxLat, maxLng.', 'warning');
          return;
        }
        parsedBounds = [[parts[0], parts[1]], [parts[2], parts[3]]];
      }

      localConfig.portal_title = document.getElementById('cfg-portal-title').value.trim() || 'Geoportal INE';
      localConfig.portal_subtitle = document.getElementById('cfg-portal-subtitle').value.trim();
      localConfig.map.center = centerStr;
      localConfig.map.zoom = zoomVal;
      localConfig.map.min_zoom = minZoomVal;
      localConfig.map.max_zoom = maxZoomVal;
      localConfig.map.bounds = parsedBounds;
      const nextBm = document.getElementById('cfg-default-basemap').value || 'osm';
      localConfig.map.default_basemap = nextBm;
      window.selectBasemap?.(nextBm, false);

      localConfig.tools = {
        search: document.getElementById('tool-search').checked,
        measure_distance: document.getElementById('tool-measure-dist').checked,
        measure_area: document.getElementById('tool-measure-area').checked,
        goto_coordinates: document.getElementById('tool-goto-coord').checked,
        print_map: document.getElementById('tool-print').checked,
        reset_view: document.getElementById('tool-reset').checked,
        fullscreen: document.getElementById('tool-fullscreen').checked,
        geolocation: document.getElementById('tool-geo').checked,
        show_legend: document.getElementById('tool-legend').checked
      };

      const prevSmart = localConfig.smart_point_labels || {};
      const parsedSmartSize = parseInt(document.getElementById('cfg-smart-pt-size')?.value || '10', 10);
      localConfig.smart_point_labels = {
        enabled: Boolean(document.getElementById('cfg-smart-pt-enabled')?.checked),
        min_zoom: parseInt(document.getElementById('cfg-smart-pt-zoom')?.value || '12', 10),
        font_size: Number.isFinite(parsedSmartSize) ? Math.max(8, Math.min(18, parsedSmartSize)) : 10,
        font_color: document.getElementById('cfg-smart-pt-color')?.value || prevSmart.font_color || '#1E293B',
        halo_color: document.getElementById('cfg-smart-pt-halo')?.value || prevSmart.halo_color || '#FFFFFF',
        halo_radius: prevSmart.halo_radius ?? 1.5
      };

      setDirty(true);
      hideModal('modal-map-tools');
      window.PortalEngine?.applyConfig?.(localConfig);
      notify('Ajustes aplicados al borrador. Pulsa "Publicar Cambios" para guardar.', 'success');
    });

    showModal('modal-map-tools');
  }

  // ─────────────────────────────────────────────────────────────
  // 5. AGREGAR CAPA DESDE GEOSERVER
  // ─────────────────────────────────────────────────────────────
  async function openAddLayerModal() {
    createModal(
      'modal-add-layer',
      'Agregar Capa desde GeoServer',
      '<p style="color:#64748B;">Consultando capas disponibles en GeoServer...</p>',
      '<button type="button" class="sup-btn" data-close="modal-add-layer">Cerrar</button>',
      '560px'
    );
    showModal('modal-add-layer');

    try {
      const { res, data } = await adminFetch('/api/admin/geoserver/layers');
      if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error consultando capas de GeoServer.'));
      const available = data.layers || [];
      const existing = new Set(localConfig.layers.map(l => l.id));
      const notAdded = available.filter(l => !existing.has(l.name.toLowerCase()));

      let listHtml = '';
      if (notAdded.length === 0) {
        listHtml = '<p style="color:#64748B;">Todas las capas del workspace GeoServer ya están agregadas.</p>';
      } else {
        listHtml = `
          ${buildSectionPickerHtml('add-gs-section', 'add-gs-section-custom', 'Límites Administrativos')}
          <div style="display:flex;flex-direction:column;gap:8px;max-height:280px;overflow-y:auto;">
            ${notAdded.map(l => `
              <div style="display:flex;align-items:center;justify-content:space-between;padding:8px 12px;background:#F8FAFC;border:1px solid #E2E8F0;border-radius:7px;gap:8px;">
                <strong>${escapeHtml(l.name)}</strong>
                <button type="button" class="sup-btn sup-btn-primary" data-add-gs="${escapeHtml(l.name)}">Agregar</button>
              </div>
            `).join('')}
          </div>
        `;
      }

      const body = document.querySelector('#modal-add-layer .admin-modal-body');
      if (body) {
        body.innerHTML = listHtml;
        bindSectionPicker('add-gs-section', 'add-gs-section-custom');

        body.querySelectorAll('[data-add-gs]').forEach(btn => {
          btn.addEventListener('click', async () => {
            let targetGroup;
            try {
              targetGroup = getSelectedSection('add-gs-section', 'add-gs-section-custom');
            } catch (e) {
              notify(e.message, 'warning');
              return;
            }
            const name = btn.getAttribute('data-add-gs');
            btn.disabled = true;
            btn.textContent = 'Detectando...';

            try {
              const infoRes = await fetch(`/api/admin/geoserver/layer-info/${encodeURIComponent(name)}`);
              const meta = infoRes.ok ? await infoRes.json() : {};
              const geomType = meta.geometry_type || 'Polygon';
              const fields = (meta.fields || []).map(f => f.name).filter(fn => fn !== 'id' && fn !== 'gid');

              const newLayer = {
                id: name.toLowerCase(),
                title: meta.title || name.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase()),
                group: targetGroup,
                description: '',
                source: 'Instituto Nacional de Estadística (INE)',
                updated_year: String(new Date().getFullYear()),
                geoserver_layer: meta.geoserver_layer || `INE:${name}`,
                geometry_type: geomType,
                visible: true,
                opacity: 0.85,
                order: localConfig.layers.length + 1,
                search_fields: fields.slice(0, 2),
                bbox: meta.bbox || null,
                style: buildDefaultStyleForGeom(geomType),
                labels: { enabled: false, attribute: '' },
                popup_fields: {},
                hidden_popup_fields: ['id', 'gid'],
                allow_download: true
              };

              const { res: prepRes, data: prepData } = await adminFetch('/api/admin/geoserver/prepare-layer', {
                method: 'POST',
                headers: {
                  'Content-Type': 'application/json',
                  'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
                },
                body: JSON.stringify({ layer: newLayer })
              });
              if (!prepRes.ok) {
                throw new Error(formatApiDetail(prepData.detail, 'No se pudo preparar el estilo en GeoServer.'));
              }

              localConfig.layers.push(newLayer);
              setDirty(true);
              hideModal('modal-add-layer');
              window.PortalEngine?.applyConfig?.(localConfig);
              notify(`Capa "${newLayer.title}" agregada. Pulsa "Publicar Cambios" para confirmar.`, 'success');
            } catch (err) {
              notify(`Error agregando capa: ${err.message}`, 'error');
              btn.disabled = false;
              btn.textContent = 'Agregar';
            }
          });
        });
      }
    } catch (err) {
      const body = document.querySelector('#modal-add-layer .admin-modal-body');
      if (body) body.innerHTML = `<p style="color:#B91C1C;">Error consultando GeoServer: ${escapeHtml(err.message)}</p>`;
      notify(`Error consultando GeoServer: ${err.message}`, 'error');
    }
  }

  // ─────────────────────────────────────────────────────────────
  // 5B. SERVICIOS EXTERNOS WMS / WFS (EXPLORAR Y CONECTAR)
  // ─────────────────────────────────────────────────────────────
  async function openExternalServicesModal() {
    let lastCatalog = null;

    const bodyHtml = `
      <div class="style-tabs">
        <button type="button" class="style-tab-btn active" data-tab="ext-tab-explore">Conectar y Explorar</button>
        <button type="button" class="style-tab-btn" data-tab="ext-tab-connected">Servicios y Capas Conectadas</button>
      </div>

      <div id="ext-tab-explore" class="style-tab-content">
        <div style="display:flex;flex-direction:column;gap:10px;">
          <p style="margin:0;color:#475569;font-size:12.5px;">
            Conecta servicios <strong>WMS</strong> o <strong>WFS</strong> locales o externos, explora su catálogo de capas y selecciona cuáles publicar.
            Las capas conectadas se guardan de forma <strong>permanente</strong> hasta que se den de baja.
          </p>
          <div class="form-row">
            <div class="form-group" style="max-width:140px;">
              <label for="ext-service-type">Tipo de servicio</label>
              <select id="ext-service-type" class="form-control">
                <option value="wms">WMS (Mapa)</option>
                <option value="wfs">WFS (Vector)</option>
              </select>
            </div>
            <div class="form-group">
              <label for="ext-institution">Institución a la que pertenece *</label>
              <input type="text" id="ext-institution" class="form-control" placeholder="Ej: INSIVUMEH, IGN, MARN, MSPAS..." />
            </div>
          </div>
          <div class="form-row">
            <div class="form-group">
              <label for="ext-service-name">Nombre descriptivo del servicio</label>
              <input type="text" id="ext-service-name" class="form-control" placeholder="Ej: Cartografía Oficial IGN" />
            </div>
            <div class="form-group" style="flex:1.6;">
              <label for="ext-service-url">URL del servicio WMS / WFS *</label>
              <input type="url" id="ext-service-url" class="form-control" placeholder="https://servidor.gob.gt/geoserver/wms" />
            </div>
          </div>
          <div style="display:flex;align-items:center;gap:10px;">
            <button type="button" class="sup-btn sup-btn-primary" id="btn-ext-explore">Explorar capas</button>
            <span id="ext-explore-status" style="font-size:12px;color:#64748B;"></span>
          </div>
          <div id="ext-explore-results" style="display:none;flex-direction:column;gap:8px;border-top:1px solid #E2E8F0;padding-top:10px;"></div>
        </div>
      </div>

      <div id="ext-tab-connected" class="style-tab-content" style="display:none;">
        <div id="ext-connected-list" style="color:#64748B;font-size:12.5px;">Cargando servicios conectados...</div>
      </div>
    `;

    createModal(
      'modal-external-ogc',
      'Servicios Externos WMS y WFS',
      bodyHtml,
      '<button type="button" class="sup-btn" data-close="modal-external-ogc">Cerrar</button>',
      '740px'
    );
    showModal('modal-external-ogc');

    const modalEl = document.getElementById('modal-external-ogc');
    const switchTab = (tabId) => {
      modalEl.querySelectorAll('.style-tab-btn').forEach(b => b.classList.toggle('active', b.getAttribute('data-tab') === tabId));
      modalEl.querySelectorAll('.style-tab-content').forEach(p => {
        p.style.display = p.id === tabId ? 'block' : 'none';
      });
    };

    modalEl.querySelectorAll('.style-tab-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        const tid = btn.getAttribute('data-tab');
        switchTab(tid);
        if (tid === 'ext-tab-connected') loadConnectedServices();
      });
    });

    async function runExplore() {
      const stype = document.getElementById('ext-service-type').value;
      const url = document.getElementById('ext-service-url').value.trim();
      const statusEl = document.getElementById('ext-explore-status');
      const resBox = document.getElementById('ext-explore-results');
      const exploreBtn = document.getElementById('btn-ext-explore');

      if (!url) {
        notify('Ingresa la URL del servicio WMS o WFS.', 'warning');
        return;
      }

      exploreBtn.disabled = true;
      statusEl.textContent = `Consultando GetCapabilities ${stype.toUpperCase()}...`;
      resBox.style.display = 'none';

      try {
        const res = await fetch('/api/admin/external-services/explore', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
          },
          body: JSON.stringify({ url, service_type: stype })
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'No se pudo explorar el servicio.');

        lastCatalog = data;
        const nameInp = document.getElementById('ext-service-name');
        if (!nameInp.value.trim() && data.service_title) {
          nameInp.value = data.service_title;
        }

        const remoteLayers = data.layers || [];
        statusEl.textContent = `${remoteLayers.length} capa(s) disponibles · ${stype.toUpperCase()} v${data.version || ''}`;
        if (!remoteLayers.length) {
          resBox.innerHTML = '<p style="color:#64748B;">El servicio respondió correctamente pero no anunció capas publicables.</p>';
          resBox.style.display = 'flex';
          return;
        }

        resBox.innerHTML = `
          ${buildSectionPickerHtml('ext-ogc-section', 'ext-ogc-section-custom', 'Servicios Externos')}
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <input type="text" id="ext-layer-filter" class="form-control" style="max-width:280px;" placeholder="Filtrar capas disponibles..." />
            <div style="display:flex;gap:6px;align-items:center;">
              <button type="button" class="sup-btn" id="btn-ext-select-all">Marcar visibles</button>
              <button type="button" class="sup-btn sup-btn-primary" id="btn-ext-connect-selected">Conectar capas seleccionadas</button>
            </div>
          </div>
          <div id="ext-remote-layers-list" style="display:flex;flex-direction:column;gap:6px;max-height:260px;overflow-y:auto;padding-right:4px;">
            ${remoteLayers.map((lyr, idx) => `
              <label class="ext-remote-item" data-search="${escapeHtml((lyr.name + ' ' + (lyr.title || '')).toLowerCase())}" style="display:flex;align-items:flex-start;gap:10px;padding:8px 10px;background:#F8FAFC;border:1px solid #E2E8F0;border-radius:7px;cursor:pointer;">
                <input type="checkbox" class="ext-layer-chk" data-idx="${idx}" ${lyr.already_connected ? 'disabled' : ''} style="margin-top:3px;" />
                <div style="flex:1;min-width:0;">
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <strong style="font-size:12.5px;color:#0F172A;">${escapeHtml(lyr.title || lyr.name)}</strong>
                    <code style="font-size:11px;color:#475569;">${escapeHtml(lyr.name)}</code>
                    ${lyr.already_connected ? '<span style="background:#DCFCE7;color:#166534;padding:1px 6px;border-radius:999px;font-size:10.5px;font-weight:700;">Ya conectada</span>' : ''}
                  </div>
                  ${lyr.abstract ? `<div style="font-size:11.5px;color:#64748B;margin-top:2px;">${escapeHtml(lyr.abstract.slice(0, 160))}</div>` : ''}
                </div>
              </label>
            `).join('')}
          </div>
        `;
        resBox.style.display = 'flex';
        bindSectionPicker('ext-ogc-section', 'ext-ogc-section-custom');

        document.getElementById('ext-layer-filter')?.addEventListener('input', (e) => {
          const q = (e.target.value || '').trim().toLowerCase();
          resBox.querySelectorAll('.ext-remote-item').forEach(el => {
            const txt = el.getAttribute('data-search') || '';
            el.style.display = (!q || txt.includes(q)) ? 'flex' : 'none';
          });
        });

        document.getElementById('btn-ext-select-all')?.addEventListener('click', () => {
          resBox.querySelectorAll('.ext-remote-item').forEach(row => {
            if (row.style.display === 'none') return;
            const chk = row.querySelector('.ext-layer-chk');
            if (chk && !chk.disabled) chk.checked = true;
          });
        });

        document.getElementById('btn-ext-connect-selected')?.addEventListener('click', async () => {
          const institution = document.getElementById('ext-institution').value.trim();
          if (!institution) {
            notify('Ingresa la institución a la que pertenece el servicio.', 'warning');
            document.getElementById('ext-institution').focus();
            return;
          }

          let targetGroup;
          try {
            targetGroup = getSelectedSection('ext-ogc-section', 'ext-ogc-section-custom');
          } catch (e) {
            notify(e.message, 'warning');
            return;
          }

          const chosen = [];
          resBox.querySelectorAll('.ext-layer-chk:checked').forEach(chk => {
            const idx = parseInt(chk.getAttribute('data-idx'), 10);
            if (Number.isFinite(idx) && remoteLayers[idx]) {
              chosen.push({
                ...remoteLayers[idx],
                version: data.version || ''
              });
            }
          });
          if (!chosen.length) {
            notify('Selecciona al menos una capa para conectar.', 'warning');
            return;
          }

          if (!confirmDiscardDirtyIfNeeded('Conectar capas externas')) return;
          const connBtn = document.getElementById('btn-ext-connect-selected');
          connBtn.disabled = true;
          connBtn.textContent = 'Conectando...';

          try {
            const { res: svcRes, data: svcData } = await adminFetch('/api/admin/external-services', {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
              },
              body: JSON.stringify({
                name: document.getElementById('ext-service-name').value.trim() || data.service_title || `${stype.toUpperCase()} ${institution}`,
                institution,
                service_type: stype,
                url: data.url || url,
                version: data.version || '',
                description: data.service_abstract || ''
              })
            });
            if (!svcRes.ok) throw new Error(formatApiDetail(svcData.detail, 'Error registrando servicio externo.'));

            const { res: addRes, data: addData } = await adminFetch(`/api/admin/external-services/${svcData.service.id}/connect-layers`, {
              method: 'POST',
              headers: {
                'Content-Type': 'application/json',
                'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
              },
              body: JSON.stringify({
                group: targetGroup,
                layers: chosen
              })
            });
            if (!addRes.ok) throw new Error(formatApiDetail(addData.detail, 'Error conectando capas.'));

            if (addData.config) {
              window.__PORTAL_CONFIG__ = addData.config;
              localConfig = JSON.parse(JSON.stringify(addData.config));
              resetDraftOverrides();
              setDirty(false);
              window.PortalEngine?.applyConfig?.(localConfig);
            }
            notify(`${(addData.added || []).length} capa(s) de "${institution}" conectadas permanentemente.`, 'success');
            switchTab('ext-tab-connected');
            await loadConnectedServices();
          } catch (err) {
            notify(err.message, 'error');
          } finally {
            connBtn.disabled = false;
            connBtn.textContent = 'Conectar capas seleccionadas';
          }
        });
      } catch (err) {
        statusEl.textContent = '';
        notify(err.message, 'error');
      } finally {
        exploreBtn.disabled = false;
      }
    }

    async function loadConnectedServices() {
      const container = document.getElementById('ext-connected-list');
      if (!container) return;
      container.innerHTML = 'Cargando servicios externos registrados...';
      try {
        const res = await fetch('/api/admin/external-services');
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Error listando servicios externos.');
        const services = data.services || [];
        if (!services.length) {
          container.innerHTML = '<p style="color:#64748B;">No hay servicios externos WMS o WFS conectados todavía.</p>';
          return;
        }

        container.innerHTML = services.map(svc => {
          const layers = svc.connected_layers || [];
          const layersHtml = layers.length
            ? layers.map(l => `
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 8px;background:#fff;border:1px solid #E2E8F0;border-radius:6px;">
                  <div>
                    <strong style="font-size:12px;">${escapeHtml(l.title)}</strong>
                    <span style="font-size:11px;color:#64748B;"> · <code>${escapeHtml(l.remote_layer)}</code> · Grupo: ${escapeHtml(l.group)}</span>
                  </div>
                  <button type="button" class="sup-btn sup-btn-danger btn-ext-drop-layer" data-layer-id="${escapeHtml(l.id)}" style="padding:3px 8px;font-size:11px;">Dar de baja</button>
                </div>
              `).join('')
            : '<div style="font-size:11.5px;color:#64748B;">Sin capas activas en el visor (puedes explorar para agregar).</div>';

          return `
            <div style="border:1px solid #CBD5E1;border-radius:8px;padding:10px 12px;margin-bottom:10px;background:#F8FAFC;">
              <div style="display:flex;align-items:flex-start;justify-content:space-between;gap:10px;flex-wrap:wrap;">
                <div>
                  <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                    <span style="background:#DBEAFE;color:#1E3A8A;padding:1px 7px;border-radius:999px;font-size:10.5px;font-weight:700;">${escapeHtml(svc.service_type.toUpperCase())}</span>
                    <strong style="font-size:13px;color:#0F172A;">${escapeHtml(svc.name)}</strong>
                  </div>
                  <div style="font-size:12px;color:#1E293B;margin-top:2px;"><strong>Institución:</strong> ${escapeHtml(svc.institution)}</div>
                  <div style="font-size:11px;color:#475569;font-family:monospace;word-break:break-all;">${escapeHtml(svc.url)}</div>
                </div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;">
                  <button type="button" class="sup-btn btn-ext-edit-svc" data-svc-type="${escapeHtml(svc.service_type)}" data-svc-inst="${escapeHtml(svc.institution)}" data-svc-name="${escapeHtml(svc.name)}" data-svc-url="${escapeHtml(svc.url)}" data-svc-ver="${escapeHtml(svc.version || '')}" data-svc-desc="${escapeHtml(svc.description || '')}" style="font-size:11px;">Editar</button>
                  <button type="button" class="sup-btn btn-ext-reexplore" data-svc-type="${escapeHtml(svc.service_type)}" data-svc-inst="${escapeHtml(svc.institution)}" data-svc-name="${escapeHtml(svc.name)}" data-svc-url="${escapeHtml(svc.url)}" style="font-size:11px;">Explorar capas</button>
                  <button type="button" class="sup-btn sup-btn-danger btn-ext-drop-svc" data-svc-id="${svc.id}" data-svc-name="${escapeHtml(svc.name)}" style="font-size:11px;">Dar de baja servicio</button>
                </div>
              </div>
              <div style="display:flex;flex-direction:column;gap:5px;margin-top:8px;">
                ${layersHtml}
              </div>
            </div>
          `;
        }).join('');

        container.querySelectorAll('.btn-ext-edit-svc').forEach(btn => {
          btn.addEventListener('click', async () => {
            const curName = btn.getAttribute('data-svc-name') || '';
            const curInst = btn.getAttribute('data-svc-inst') || '';
            const nextName = prompt('Nuevo nombre del servicio:', curName);
            if (nextName === null) return;
            const nextInst = prompt('Nueva institución responsable:', curInst);
            if (nextInst === null) return;
            if (!nextName.trim() || !nextInst.trim()) {
              notify('Nombre e institución son obligatorios.', 'warning');
              return;
            }
            try {
              const { res: r, data: d } = await adminFetch('/api/admin/external-services', {
                method: 'POST',
                headers: {
                  'Content-Type': 'application/json',
                  'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
                },
                body: JSON.stringify({
                  name: nextName.trim(),
                  institution: nextInst.trim(),
                  service_type: btn.getAttribute('data-svc-type'),
                  url: btn.getAttribute('data-svc-url'),
                  version: btn.getAttribute('data-svc-ver') || '',
                  description: btn.getAttribute('data-svc-desc') || ''
                })
              });
              if (!r.ok) throw new Error(formatApiDetail(d.detail, 'No se pudo actualizar el servicio.'));
              notify('Metadatos del servicio actualizados.', 'success');
              await loadConnectedServices();
            } catch (e) {
              notify(e.message, 'error');
            }
          });
        });

        container.querySelectorAll('.btn-ext-reexplore').forEach(btn => {
          btn.addEventListener('click', () => {
            document.getElementById('ext-service-type').value = btn.getAttribute('data-svc-type');
            document.getElementById('ext-institution').value = btn.getAttribute('data-svc-inst');
            document.getElementById('ext-service-name').value = btn.getAttribute('data-svc-name');
            document.getElementById('ext-service-url').value = btn.getAttribute('data-svc-url');
            switchTab('ext-tab-explore');
            runExplore();
          });
        });

        container.querySelectorAll('.btn-ext-drop-layer').forEach(btn => {
          btn.addEventListener('click', async () => {
            const lid = btn.getAttribute('data-layer-id');
            if (!confirm('¿Dar de baja permanentemente esta capa externa del Geoportal?')) return;
            if (!confirmDiscardDirtyIfNeeded('Dar de baja esta capa externa')) return;
            try {
              const { res: r, data: d } = await adminFetch(`/api/admin/external-services/layers/${encodeURIComponent(lid)}`, {
                method: 'DELETE',
                headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
              });
              if (!r.ok) throw new Error(formatApiDetail(d.detail, 'No se pudo dar de baja la capa.'));
              if (d.config) {
                window.__PORTAL_CONFIG__ = d.config;
                localConfig = JSON.parse(JSON.stringify(d.config));
                resetDraftOverrides();
                setDirty(false);
                window.PortalEngine?.applyConfig?.(localConfig);
              }
              notify('Capa externa dada de baja permanentemente.', 'warning');
              await loadConnectedServices();
            } catch (e) {
              notify(e.message, 'error');
            }
          });
        });

        container.querySelectorAll('.btn-ext-drop-svc').forEach(btn => {
          btn.addEventListener('click', async () => {
            const sid = btn.getAttribute('data-svc-id');
            const sname = btn.getAttribute('data-svc-name');
            if (!confirm(`¿Dar de baja el servicio "${sname}" y todas sus capas conectadas de forma permanente?`)) return;
            if (!confirmDiscardDirtyIfNeeded('Dar de baja este servicio externo')) return;
            try {
              const { res: r, data: d } = await adminFetch(`/api/admin/external-services/${encodeURIComponent(sid)}`, {
                method: 'DELETE',
                headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
              });
              if (!r.ok) throw new Error(formatApiDetail(d.detail, 'No se pudo dar de baja el servicio.'));
              if (d.config) {
                window.__PORTAL_CONFIG__ = d.config;
                localConfig = JSON.parse(JSON.stringify(d.config));
                resetDraftOverrides();
                setDirty(false);
                window.PortalEngine?.applyConfig?.(localConfig);
              }
              notify(`Servicio "${sname}" dado de baja permanentemente.`, 'warning');
              await loadConnectedServices();
            } catch (e) {
              notify(e.message, 'error');
            }
          });
        });
      } catch (err) {
        container.innerHTML = `<div style="color:#B91C1C;">${escapeHtml(err.message)}</div>`;
      }
    }

    document.getElementById('btn-ext-explore')?.addEventListener('click', runExplore);
    loadConnectedServices();
  }

  // ─────────────────────────────────────────────────────────────
  // 6. SUBIR SHAPEFILE (.ZIP) O GEOJSON (.GEOJSON/.JSON)
  // ─────────────────────────────────────────────────────────────
  function openUploadShapefileModal() {
    const bodyHtml = `
      <form id="upload-shp-form" style="display:flex;flex-direction:column;gap:12px;">
        <p style="color:#475569;font-size:12.5px;">
          Sube un <strong>Shapefile empaquetado en .zip</strong> (.shp, .shx, .dbf, .prj) o un archivo <strong>.geojson</strong> (WGS84).
          Los campos numéricos se preservarán automáticamente para mapas coropléticos. Límite: 100 MB.
        </p>
        <div class="form-group">
          <label for="upload-title">Título visible para la ciudadanía</label>
          <input type="text" id="upload-title" class="form-control" placeholder="Ej: Centros de Acopio Municipal" />
        </div>
        ${buildSectionPickerHtml('upload-section', 'upload-section-custom', 'Capas Cargadas')}
        <div class="form-group">
          <label for="upload-file">Archivo (.zip o .geojson)</label>
          <input type="file" id="upload-file" class="form-control" accept=".zip,.geojson,.json" required />
        </div>
        <div id="upload-progress-box" style="display:none;color:#0D47A1;font-weight:600;padding:8px;background:#EFF6FF;border-radius:7px;">
          Procesando geometrías, tipando columnas e indexando en PostGIS...
        </div>
      </form>
    `;

    const footerHtml = `
      <button type="button" class="sup-btn" data-close="modal-upload-shp">Cancelar</button>
      <button type="button" class="sup-btn sup-btn-primary" id="btn-submit-upload">Subir y Publicar</button>
    `;

    createModal('modal-upload-shp', 'Subir Capa Vectorial (.zip / .geojson)', bodyHtml, footerHtml, '560px');
    bindSectionPicker('upload-section', 'upload-section-custom');

    document.getElementById('btn-submit-upload')?.addEventListener('click', async () => {
      let targetGroup;
      try {
        targetGroup = getSelectedSection('upload-section', 'upload-section-custom');
      } catch (e) {
        notify(e.message, 'warning');
        return;
      }

      const fileInput = document.getElementById('upload-file');
      const titleInput = document.getElementById('upload-title');
      const progressBox = document.getElementById('upload-progress-box');
      const submitBtn = document.getElementById('btn-submit-upload');

      if (!fileInput.files.length) {
        notify('Selecciona un archivo .zip o .geojson.', 'warning');
        return;
      }

      const file = fileInput.files[0];
      const lowerName = (file.name || '').toLowerCase();
      if (!lowerName.endsWith('.zip') && !lowerName.endsWith('.geojson') && !lowerName.endsWith('.json')) {
        notify('Formato inválido. Selecciona un archivo .zip (Shapefile) o .geojson/.json.', 'warning');
        return;
      }
      if (file.size > 100 * 1024 * 1024) {
        notify('El archivo supera el límite máximo permitido de 100 MB.', 'warning');
        return;
      }
      submitBtn.disabled = true;
      progressBox.style.display = 'block';

      try {
        const { res, data } = await adminFetch('/api/admin/layers/upload', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/octet-stream',
            'X-CSRF-Token': window.__CSRF_TOKEN__ || '',
            'X-Layer-Title': encodeURIComponent(titleInput.value.trim() || ''),
            'X-File-Name': encodeURIComponent(file.name || 'capa.zip')
          },
          body: file
        });
        if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Fallo al procesar la capa.'));

        uploadedSet.add(data.layer_id);
        notify(`Capa publicada con éxito (${data.record_count} registros).`, 'success');

        const newLayer = {
          id: data.layer_id,
          title: data.title,
          group: targetGroup,
          description: '',
          source: 'Instituto Nacional de Estadística (INE)',
          updated_year: String(new Date().getFullYear()),
          geoserver_layer: data.geoserver_layer,
          geometry_type: data.geometry_type,
          visible: true,
          opacity: 0.85,
          order: localConfig.layers.length + 1,
          search_fields: (data.fields || []).slice(0, 3),
          bbox: data.bbox || null,
          style: buildDefaultStyleForGeom(data.geometry_type),
          labels: { enabled: false, attribute: '' },
          popup_fields: {},
          hidden_popup_fields: ['id', 'gid'],
          allow_download: true
        };

        const existingIdx = localConfig.layers.findIndex(l => l.id === newLayer.id);
        if (existingIdx >= 0) localConfig.layers[existingIdx] = newLayer;
        else localConfig.layers.push(newLayer);

        setDirty(true);
        hideModal('modal-upload-shp');
        window.PortalEngine?.applyConfig?.(localConfig);
      } catch (err) {
        notify(err.message, 'error');
      } finally {
        submitBtn.disabled = false;
        progressBox.style.display = 'none';
      }
    });

    showModal('modal-upload-shp');
  }

  // ─────────────────────────────────────────────────────────────
  // 7. EDITOR VISUAL AVANZADO DE CAPAS (4 PESTAÑAS)
  // ─────────────────────────────────────────────────────────────
  function renderClassificationTable(type, items) {
    const container = document.getElementById('classes-container');
    if (!container) return;

    if (!items || !items.length) {
      container.innerHTML = '<div style="font-size:12px;color:#64748B;padding:6px 0;">Presiona "Calcular Clases" para generar automáticamente desde PostGIS.</div>';
      return;
    }

    if (type === 'categorized') {
      const palette = window.sampleColorRamp ? window.sampleColorRamp('categorical_ine', items.length) : ['#1d4ed8', '#059669', '#d97706', '#dc2626', '#7c3aed'];
      let tbl = '<table class="classification-table"><tr><th>Color</th><th>Valor</th><th>Etiqueta</th></tr>';
      items.forEach((v, idx) => {
        const col = v.fill_color || palette[idx % palette.length];
        const val = v.value !== undefined && v.value !== null ? String(v.value) : '';
        const lbl = v.label !== undefined && v.label !== null ? String(v.label) : val;
        const countBadge = v.count !== undefined ? ` (${v.count})` : '';
        tbl += `
          <tr class="cat-row" data-val="${escapeHtml(val)}">
            <td><input type="color" class="classification-color-input" value="${escapeHtml(col)}" /></td>
            <td><strong>${escapeHtml(val)}</strong>${countBadge}</td>
            <td><input type="text" class="form-control" style="padding:3px 6px;font-size:11.5px;" value="${escapeHtml(lbl)}" /></td>
          </tr>
        `;
      });
      tbl += '</table>';
      container.innerHTML = tbl;
    } else if (type === 'choropleth') {
      const ramp = window.sampleColorRamp ? window.sampleColorRamp('blues', items.length) : ['#eff3ff', '#bdd7e7', '#6baed6', '#3182bd', '#08519c'];
      let tbl = '<table class="classification-table"><tr><th>Color</th><th>Rango</th><th>Etiqueta</th></tr>';
      items.forEach((r, idx) => {
        const col = r.fill_color || ramp[idx % ramp.length];
        const rMin = r.min ?? 0;
        const rMax = r.max ?? 0;
        const lbl = r.label !== undefined && r.label !== null ? String(r.label) : `${rMin} – ${rMax}`;
        tbl += `
          <tr class="range-row" data-min="${escapeHtml(rMin)}" data-max="${escapeHtml(rMax)}">
            <td><input type="color" class="classification-color-input" value="${escapeHtml(col)}" /></td>
            <td>${escapeHtml(rMin)} – ${escapeHtml(rMax)}</td>
            <td><input type="text" class="form-control" style="padding:3px 6px;font-size:11.5px;" value="${escapeHtml(lbl)}" /></td>
          </tr>
        `;
      });
      tbl += '</table>';
      container.innerHTML = tbl;
    }
  }

  async function cleanupLayerDraft(layerId) {
    if (!layerId) return;
    if (_editingPrevDraft && _editingPrevDraft.layerId === layerId) {
      const prevLayer = _editingPrevDraft.layerSnapshot;
      _editingPrevDraft = null;
      try {
        const { res, data } = await adminFetch('/api/admin/preview-style', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
          },
          body: JSON.stringify({ layer: prevLayer })
        });
        if (res.ok && data.style_name) {
          appliedDraftLayers.set(layerId, data.style_name);
          window.PortalEngine?.setLayerStyleOverride?.(layerId, data.style_name);
          window.PortalEngine?.refreshPanel?.();
        }
      } catch (_) {}
      return;
    }
    _editingPrevDraft = null;
    if (!appliedDraftLayers.has(layerId)) {
      window.PortalEngine?.setLayerStyleOverride?.(layerId, null);
      window.PortalEngine?.refreshPanel?.();
      fetch('/api/admin/preview-style/cleanup', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
        },
        body: JSON.stringify({ layer_id: layerId })
      }).catch(() => {});
    }
  }

  async function openStyleEditorModal(layerId) {
    const layer = localConfig.layers.find(l => l.id === layerId);
    if (!layer) return;
    currentEditingLayerId = layer.id;
    _editingPrevDraft = appliedDraftLayers.has(layer.id)
      ? { layerId: layer.id, layerSnapshot: JSON.parse(JSON.stringify(layer)) }
      : null;

    const isExternalWms = layer.source_type === 'external_wms';
    const isExternalWfs = layer.source_type === 'external_wfs';
    const style = layer.style || { type: 'simple' };
    const labels = layer.labels || { enabled: false, attribute: '' };
    const isPointGeom = String(layer.geometry_type || '').toLowerCase().includes('point');
    const dashVal = style.stroke_dash || '';
    const ramps = window.COLOR_RAMPS || {};
    const selectedRamp = style.color_ramp || 'blues';
    const rampOptionsHtml = Object.entries(ramps).map(([k, r]) =>
      `<option value="${escapeHtml(k)}" ${selectedRamp === k ? 'selected' : ''}>${escapeHtml(r.label)}</option>`
    ).join('');

    const canDeleteStorage = isAdmin && uploadedSet.has(layer.id);

    const bodyHtml = `
      <div class="style-tabs">
        ${!isExternalWms ? '<button type="button" class="style-tab-btn active" data-tab="tab-symbology">Simbología</button>' : ''}
        ${!isExternalWms ? '<button type="button" class="style-tab-btn" data-tab="tab-labels">Etiquetas</button>' : ''}
        <button type="button" class="style-tab-btn ${isExternalWms ? 'active' : ''}" data-tab="tab-fields">Popups y Búsqueda</button>
        <button type="button" class="style-tab-btn" data-tab="tab-meta">Metadatos y Datos</button>
      </div>

      <!-- PESTAÑA 1: SIMBOLOGÍA -->
      <div id="tab-symbology" class="style-tab-content" style="display:${isExternalWms ? 'none' : 'block'};">
        <div class="form-row" style="margin-bottom:10px;">
          <div class="form-group">
            <label>Tipo de Simbología</label>
            <select id="style-type" class="form-control">
              <option value="simple" ${style.type === 'simple' ? 'selected' : ''}>Símbolo Único</option>
              <option value="categorized" ${style.type === 'categorized' ? 'selected' : ''}>Categorizada (Valores Únicos)</option>
              <option value="choropleth" ${style.type === 'choropleth' ? 'selected' : ''}>Coroplética / Graduada (Rangos)</option>
            </select>
          </div>
          <div class="form-group" style="max-width:130px;">
            <label>Zoom Mínimo</label>
            <input type="number" id="layer-min-zoom" class="form-control" min="1" max="22" value="${layer.min_zoom ?? ''}" placeholder="Todos" />
          </div>
          <div class="form-group" style="max-width:130px;">
            <label>Zoom Máximo</label>
            <input type="number" id="layer-max-zoom" class="form-control" min="1" max="22" value="${layer.max_zoom ?? ''}" placeholder="Todos" />
          </div>
        </div>

        <div id="common-style-fields" style="display:flex;flex-direction:column;gap:10px;">
          <div class="form-row">
            <div class="form-group">
              <label>Color de Relleno</label>
              <input type="color" id="style-fill-color" class="form-control" value="${escapeHtml(style.fill_color || '#1976D2')}" />
            </div>
            <div class="form-group">
              <label>Opacidad Relleno (<span id="style-fill-op-val">${Math.round((style.fill_opacity ?? 0.4) * 100)}%</span>)</label>
              <input type="range" id="style-fill-opacity" min="0" max="1" step="0.05" value="${style.fill_opacity ?? 0.4}" />
            </div>
          </div>
          <div class="form-row">
            <div class="form-group">
              <label>Color de Borde / Línea</label>
              <input type="color" id="style-stroke-color" class="form-control" value="${escapeHtml(style.stroke_color || '#0D47A1')}" />
            </div>
            <div class="form-group">
              <label>Grosor de Línea (px)</label>
              <input type="number" id="style-stroke-width" class="form-control" min="0.5" max="20" step="0.5" value="${style.stroke_width || 1.5}" />
            </div>
          </div>
          <div class="form-row">
            <div class="form-group">
              <label>Opacidad Borde (<span id="style-stroke-op-val">${Math.round((style.stroke_opacity ?? 1.0) * 100)}%</span>)</label>
              <input type="range" id="style-stroke-opacity" min="0" max="1" step="0.05" value="${style.stroke_opacity ?? 1.0}" />
            </div>
            <div class="form-group">
              <label>Estilo de Trazo</label>
              <select id="style-stroke-dash" class="form-control">
                <option value="" ${dashVal === '' ? 'selected' : ''}>Línea Sólida</option>
                <option value="4 4" ${dashVal === '4 4' ? 'selected' : ''}>Punteada (4 4)</option>
                <option value="8 4" ${dashVal === '8 4' ? 'selected' : ''}>Discontinua (8 4)</option>
                <option value="8 4 2 4" ${dashVal === '8 4 2 4' ? 'selected' : ''}>Punto y Raya (8 4 2 4)</option>
              </select>
            </div>
          </div>
          ${isPointGeom ? `
          <div class="form-row">
            <div class="form-group">
              <label>Radio del Punto (px)</label>
              <input type="number" id="style-point-radius" class="form-control" min="1" max="50" step="0.5" value="${style.point_radius ?? 6.0}" />
            </div>
            <div class="form-group">
              <label>Forma del Marcador</label>
              <select id="style-point-shape" class="form-control">
                <option value="circle" ${(style.point_shape || 'circle') === 'circle' ? 'selected' : ''}>Círculo</option>
                <option value="square" ${style.point_shape === 'square' ? 'selected' : ''}>Cuadrado</option>
                <option value="triangle" ${style.point_shape === 'triangle' ? 'selected' : ''}>Triángulo</option>
                <option value="star" ${style.point_shape === 'star' ? 'selected' : ''}>Estrella</option>
              </select>
            </div>
          </div>` : ''}
        </div>

        <div id="classification-section" style="display:none;margin-top:12px;border-top:1px solid #E2E8F0;padding-top:12px;">
          <div class="form-row">
            <div class="form-group">
              <label>Campo Clasificador</label>
              <select id="class-attribute" class="form-control"><option value="">Seleccione un campo...</option></select>
            </div>
            <div class="form-group" id="class-method-wrap">
              <label>Método Estadístico</label>
              <select id="class-method" class="form-control">
                <option value="quantile" ${(style.classification_method || 'equal_interval') === 'quantile' ? 'selected' : ''}>Cuantiles (Distribución equilibrada)</option>
                <option value="equal_interval" ${(style.classification_method || 'equal_interval') === 'equal_interval' ? 'selected' : ''}>Intervalos Iguales</option>
              </select>
            </div>
            <div class="form-group" id="class-count-wrap" style="max-width:105px;">
              <label>Clases</label>
              <select id="class-count" class="form-control">
                ${[3, 4, 5, 6, 7].map(n => `<option value="${n}" ${(style.num_classes || 5) === n ? 'selected' : ''}>${n}</option>`).join('')}
              </select>
            </div>
          </div>

          <div class="form-row" style="margin-top:8px;align-items:flex-end;">
            <div class="form-group">
              <label>Paleta ColorBrewer / INE</label>
              <select id="class-ramp" class="form-control">${rampOptionsHtml}</select>
              <div id="class-ramp-preview" class="ramp-preview-bar"></div>
            </div>
            <div class="form-group" style="max-width:130px;">
              <label style="display:flex;align-items:center;gap:6px;cursor:pointer;">
                <input type="checkbox" id="class-invert-ramp" ${style.invert_ramp ? 'checked' : ''} /> Invertir paleta
              </label>
            </div>
            <div>
              <button type="button" class="sup-btn" id="btn-calc-classes">Calcular Clases</button>
            </div>
          </div>
          <div id="classes-container" style="max-height:210px;overflow-y:auto;margin-top:10px;"></div>
        </div>
      </div>

      <!-- PESTAÑA 2: ETIQUETAS -->
      <div id="tab-labels" class="style-tab-content" style="display:none;">
        ${(isPointGeom && !labels.enabled && (localConfig.smart_point_labels?.enabled ?? true)) ? `
          <div style="background:#EFF6FF;border:1px solid #BFDBFE;color:#1E40AF;border-radius:7px;padding:8px 10px;font-size:12px;margin-bottom:10px;">
            <strong>Etiquetado inteligente activo:</strong> esta capa de puntos mostrará sus etiquetas automáticamente al acercar el mapa a partir del <strong>Zoom ${localConfig.smart_point_labels?.min_zoom ?? 12}</strong> (configurable en <em>Mapa y Herramientas</em>).
          </div>
        ` : ''}
        <label style="margin-bottom:12px;display:flex;align-items:center;gap:8px;font-weight:600;">
          <input type="checkbox" id="label-enabled" ${labels.enabled ? 'checked' : ''} />
          Habilitar etiquetas de texto sobre el mapa (configuración manual)
        </label>
        <div id="label-fields-wrap" style="display:${labels.enabled ? 'flex' : 'none'};flex-direction:column;gap:12px;">
          <div class="form-row">
            <div class="form-group">
              <label>Campo para Etiqueta</label>
              <select id="label-attribute" class="form-control"><option value="">-- Seleccionar campo --</option></select>
            </div>
            <div class="form-group" style="max-width:110px;">
              <label>Tamaño Fuente</label>
              <input type="number" id="label-size" class="form-control" min="8" max="24" value="${labels.font_size || 11}" />
            </div>
            <div class="form-group" style="max-width:140px;">
              <label>Zoom mínimo</label>
              <input type="number" id="label-min-zoom" class="form-control" min="5" max="20" placeholder="Siempre" value="${labels.min_zoom ?? ''}" />
            </div>
          </div>
          <div class="form-row">
            <div class="form-group">
              <label>Color de Texto</label>
              <input type="color" id="label-color" class="form-control" value="${escapeHtml(labels.font_color || '#000000')}" />
            </div>
            <div class="form-group">
              <label>Color de Halo</label>
              <input type="color" id="label-halo-color" class="form-control" value="${escapeHtml(labels.halo_color || '#FFFFFF')}" />
            </div>
          </div>
        </div>
      </div>

      <!-- PESTAÑA 3: POPUPS Y BÚSQUEDA -->
      <div id="tab-fields" class="style-tab-content" style="display:${isExternalWms ? 'block' : 'none'};">
        <div style="display:flex;flex-direction:column;gap:12px;">
          <div class="form-group">
            <label>Texto sugerido en buscador (Placeholder)</label>
            <input type="text" id="layer-search-placeholder" class="form-control" value="${escapeHtml(layer.search_placeholder || '')}" placeholder="Ej: Buscar municipio..." />
          </div>
          <div class="form-group">
            <label>Campos habilitados para el Buscador Ciudadano</label>
            <div id="search-fields-list" class="fields-check-grid"><span style="font-size:11px;color:#64748B;">Cargando campos...</span></div>
          </div>
          <div class="form-group">
            <label>Campos visibles y Alias en la Ficha Ciudadana (Popup)</label>
            <div id="popup-fields-list" class="alias-table-wrap"><div style="padding:8px;font-size:11px;color:#64748B;">Cargando campos...</div></div>
          </div>
        </div>
      </div>

      <!-- PESTAÑA 4: METADATOS Y DATOS ABIERTOS -->
      <div id="tab-meta" class="style-tab-content" style="display:none;">
        <div style="display:flex;flex-direction:column;gap:12px;">
          <div class="form-row">
            <div class="form-group">
              <label>Título amigable de la capa</label>
              <input type="text" id="layer-title-input" class="form-control" value="${escapeHtml(layer.title)}" />
            </div>
            ${buildSectionPickerHtml('layer-group-select', 'layer-group-custom', layer.group || 'Capas Base')}
          </div>
          <div class="form-group">
            <label>Descripción ciudadana (visible al pulsar i)</label>
            <textarea id="layer-desc-input" class="form-control" rows="2" placeholder="Explica qué muestra esta capa para personas no expertas...">${escapeHtml(layer.description || '')}</textarea>
          </div>
          <div class="form-row">
            <div class="form-group">
              <label>Institución</label>
              <input type="text" id="layer-institution-input" class="form-control" value="${escapeHtml(layer.institution || layer.source || 'Instituto Nacional de Estadística (INE)')}" />
            </div>
            <div class="form-group">
              <label>Fuente oficial</label>
              <input type="text" id="layer-source-input" class="form-control" value="${escapeHtml(layer.source || 'Instituto Nacional de Estadística (INE)')}" />
            </div>
            <div class="form-group" style="max-width:130px;">
              <label>Año de referencia</label>
              <input type="text" id="layer-year-input" class="form-control" value="${escapeHtml(layer.updated_year || '2024')}" />
            </div>
          </div>
          <label style="display:flex;align-items:center;gap:8px;font-weight:600;">
            <input type="checkbox" id="layer-allow-download" ${layer.allow_download !== false ? 'checked' : ''} />
            Permitir descarga de Datos Abiertos (CSV, GeoJSON, SHP)
          </label>
          ${canDeleteStorage ? `
          <div style="margin-top:8px;padding:10px;background:#FEF2F2;border:1px solid #FECACA;border-radius:8px;display:flex;align-items:center;justify-content:space-between;gap:10px;">
            <span style="font-size:12px;color:#991B1B;">Esta capa fue subida manualmente. Puedes eliminar su tabla de PostGIS y GeoServer.</span>
            <button type="button" class="sup-btn sup-btn-danger" id="btn-delete-storage-layer">Eliminar Permanentemente</button>
          </div>` : ''}
        </div>
      </div>
    `;

    const footerHtml = `
      ${(!isExternalWms && !isExternalWfs) ? '<button type="button" class="sup-btn sup-btn-info" id="btn-preview-style">Previsualizar en Mapa</button>' : ''}
      <button type="button" class="sup-btn" data-close="modal-style-editor">Cancelar</button>
      <button type="button" class="sup-btn sup-btn-primary" id="btn-apply-style">Aplicar Cambios</button>
    `;

    const styleBackdrop = createModal('modal-style-editor', `Personalizar Capa: ${layer.title}`, bodyHtml, footerHtml, '740px');
    bindSectionPicker('layer-group-select', 'layer-group-custom');
    styleBackdrop.querySelectorAll('[data-close="modal-style-editor"]').forEach(btn => {
      btn.addEventListener('click', () => {
        cleanupLayerDraft(layer.id);
        currentEditingLayerId = null;
      });
    });

    document.getElementById('style-fill-opacity')?.addEventListener('input', (e) => {
      document.getElementById('style-fill-op-val').textContent = `${Math.round(parseFloat(e.target.value) * 100)}%`;
    });
    document.getElementById('style-stroke-opacity')?.addEventListener('input', (e) => {
      document.getElementById('style-stroke-op-val').textContent = `${Math.round(parseFloat(e.target.value) * 100)}%`;
    });

    const tabBtns = document.querySelectorAll('#modal-style-editor .style-tab-btn');
    tabBtns.forEach(btn => {
      btn.addEventListener('click', () => {
        tabBtns.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const target = btn.getAttribute('data-tab');
        document.querySelectorAll('#modal-style-editor .style-tab-content').forEach(c => c.style.display = 'none');
        document.getElementById(target).style.display = 'block';
      });
    });

    document.getElementById('label-enabled')?.addEventListener('change', (e) => {
      document.getElementById('label-fields-wrap').style.display = e.target.checked ? 'flex' : 'none';
    });

    function updateRampPreview() {
      const rampKey = document.getElementById('class-ramp')?.value || 'blues';
      const invert = document.getElementById('class-invert-ramp')?.checked || false;
      const count = parseInt(document.getElementById('class-count')?.value || '5', 10);
      const colors = window.sampleColorRamp ? window.sampleColorRamp(rampKey, count, invert) : ['#eff3ff', '#08519c'];
      const bar = document.getElementById('class-ramp-preview');
      if (bar) bar.innerHTML = colors.map(c => `<span style="background:${c}"></span>`).join('');
    }
    document.getElementById('class-ramp')?.addEventListener('change', updateRampPreview);
    document.getElementById('class-invert-ramp')?.addEventListener('change', updateRampPreview);
    document.getElementById('class-count')?.addEventListener('change', updateRampPreview);
    updateRampPreview();

    const styleTypeSel = document.getElementById('style-type');
    const classSec = document.getElementById('classification-section');
    const methodWrap = document.getElementById('class-method-wrap');
    const countWrap = document.getElementById('class-count-wrap');
    let draftCategories = Array.isArray(style.categories) ? JSON.parse(JSON.stringify(style.categories)) : [];
    let draftRanges = Array.isArray(style.ranges) ? JSON.parse(JSON.stringify(style.ranges)) : [];

    function snapshotCurrentClassificationRows() {
      const catRows = document.querySelectorAll('.cat-row');
      if (catRows.length) {
        draftCategories = Array.from(catRows).map(r => ({
          value: r.getAttribute('data-val'),
          fill_color: r.querySelector('input[type="color"]').value,
          label: r.querySelector('input[type="text"]').value
        }));
      }
      const rangeRows = document.querySelectorAll('.range-row');
      if (rangeRows.length) {
        draftRanges = Array.from(rangeRows).map(r => ({
          min: parseFloat(r.getAttribute('data-min')),
          max: parseFloat(r.getAttribute('data-max')),
          fill_color: r.querySelector('input[type="color"]').value,
          label: r.querySelector('input[type="text"]').value
        }));
      }
    }

    function updateStyleTypeView() {
      snapshotCurrentClassificationRows();
      const val = styleTypeSel.value;
      classSec.style.display = (val === 'categorized' || val === 'choropleth') ? 'block' : 'none';
      if (methodWrap) methodWrap.style.display = val === 'choropleth' ? 'flex' : 'none';
      if (countWrap) countWrap.style.display = val === 'choropleth' ? 'flex' : 'none';
      if (val === 'categorized') renderClassificationTable('categorized', draftCategories);
      else if (val === 'choropleth') renderClassificationTable('choropleth', draftRanges);
    }
    styleTypeSel.addEventListener('change', updateStyleTypeView);
    updateStyleTypeView();

    // Cargar campos reales usando geoserver_layer (con fallback a layer.id)
    const targetLayerRef = layer.geoserver_layer || layer.id;
    let fieldsLoaded = false;
    if (layer.source_type && layer.source_type !== 'geoserver') {
      const searchList = document.getElementById('search-fields-list');
      const popupList = document.getElementById('popup-fields-list');
      if (searchList) searchList.innerHTML = '<span style="font-size:11px;color:#64748B;">Los atributos de servicios externos se consultan directamente en el servicio origen.</span>';
      if (popupList) popupList.innerHTML = '<div style="padding:8px;font-size:11px;color:#64748B;">Ficha dinámica según respuesta del servicio externo.</div>';
    } else try {
      const { res: descRes, data: descData } = await adminFetch(`/api/admin/geoserver/describe/${encodeURIComponent(targetLayerRef)}`);
      if (!descRes.ok) throw new Error(formatApiDetail(descData.detail, 'Error describiendo atributos de la capa.'));
      const fields = (descData.fields || []).filter(f => f.name && f.name !== 'gid' && f.name !== 'geom');

      const attrSel = document.getElementById('class-attribute');
      const labelSel = document.getElementById('label-attribute');
      const searchList = document.getElementById('search-fields-list');
      const popupList = document.getElementById('popup-fields-list');

      const existingSearch = new Set(layer.search_fields || []);
      const existingAliases = layer.popup_fields || {};
      const existingHidden = new Set((Array.isArray(layer.hidden_popup_fields) ? layer.hidden_popup_fields : ['id', 'gid']).map(s => s.toLowerCase()));

      if (fields.length > 0) fieldsLoaded = true;

      fields.forEach(f => {
        const opt1 = document.createElement('option');
        opt1.value = f.name;
        opt1.textContent = `${f.name} (${f.type})`;
        if (style.attribute === f.name) opt1.selected = true;
        attrSel.appendChild(opt1);

        const opt2 = document.createElement('option');
        opt2.value = f.name;
        opt2.textContent = `${f.name} (${f.type})`;
        if (labels.attribute === f.name) opt2.selected = true;
        labelSel.appendChild(opt2);
      });

      if (searchList) {
        searchList.innerHTML = fields.length
          ? fields.map(f => `
              <label class="fields-check-item">
                <input type="checkbox" class="search-field-chk" value="${escapeHtml(f.name)}" ${existingSearch.has(f.name) ? 'checked' : ''} />
                <span>${escapeHtml(f.name)}</span>
              </label>
            `).join('')
          : '<span style="font-size:11px;color:#64748B;">No se detectaron campos.</span>';
      }

      if (popupList) {
        if (!fields.length) {
          popupList.innerHTML = '<div style="padding:8px;font-size:11px;color:#64748B;">Sin campos detectados.</div>';
        } else {
          let aliasTbl = '<table class="classification-table" style="margin-top:0;"><tr><th>Visible</th><th>Campo Técnico</th><th>Alias en Ficha Ciudadana</th></tr>';
          fields.forEach(f => {
            const alias = existingAliases[f.name] || '';
            const isVisible = !existingHidden.has(f.name.toLowerCase());
            aliasTbl += `
              <tr>
                <td style="text-align:center;"><input type="checkbox" class="popup-vis-chk" data-field="${escapeHtml(f.name)}" ${isVisible ? 'checked' : ''} /></td>
                <td><code>${escapeHtml(f.name)}</code> <span style="font-size:10px;color:#64748B;">(${escapeHtml(f.type)})</span></td>
                <td><input type="text" class="form-control popup-alias-input" data-field="${escapeHtml(f.name)}" style="padding:3px 6px;font-size:11.5px;" value="${escapeHtml(alias)}" placeholder="Opcional" /></td>
              </tr>
            `;
          });
          aliasTbl += '</table>';
          popupList.innerHTML = aliasTbl;
        }
      }
    } catch (e) {
      console.warn('Error cargando campos:', e);
    }

    document.getElementById('btn-calc-classes')?.addEventListener('click', async () => {
      const field = document.getElementById('class-attribute').value;
      if (!field) {
        notify('Selecciona un campo clasificador.', 'warning');
        return;
      }

      const method = document.getElementById('class-method')?.value || 'equal_interval';
      const classes = parseInt(document.getElementById('class-count')?.value || '5', 10);
      const rampKey = document.getElementById('class-ramp')?.value || 'blues';
      const invert = document.getElementById('class-invert-ramp')?.checked || false;

      const container = document.getElementById('classes-container');
      container.innerHTML = 'Calculando clases en PostGIS...';

      try {
        const { res, data } = await adminFetch(
          `/api/admin/geoserver/field-stats?layer=${encodeURIComponent(targetLayerRef)}&field=${encodeURIComponent(field)}&method=${encodeURIComponent(method)}&classes=${classes}`
        );
        if (!res.ok || data.type === 'unknown') throw new Error(formatApiDetail(data.error || data.detail, 'Error calculando clases.'));

        if (styleTypeSel.value === 'categorized') {
          const rawValues = data.values || [];
          if (!rawValues.length) throw new Error('El campo no tiene valores disponibles para categorizar.');
          if (rawValues.length > 25) {
            notify(`Se mostraron las 25 categorías principales de ${rawValues.length} encontradas; el resto aparecerá como "Otros".`, 'info');
          }
          const values = rawValues.slice(0, 25);
          const palette = window.sampleColorRamp(rampKey === 'blues' ? 'categorical_ine' : rampKey, values.length, invert);
          const items = values.map((v, idx) => ({
            value: v.value,
            count: v.count,
            fill_color: palette[idx % palette.length],
            label: v.value
          }));
          draftCategories = items;
          renderClassificationTable('categorized', items);
        } else {
          if (data.type !== 'numeric' || !Array.isArray(data.ranges)) {
            throw new Error('Para mapas coropléticos selecciona un campo numérico.');
          }
          const colors = window.sampleColorRamp(rampKey, data.ranges.length, invert);
          const items = data.ranges.map((r, idx) => ({
            min: r.min,
            max: r.max,
            fill_color: colors[idx % colors.length],
            label: r.label
          }));
          draftRanges = items;
          renderClassificationTable('choropleth', items);
        }
      } catch (err) {
        container.innerHTML = `<div style="color:#B91C1C;font-size:12px;">${escapeHtml(err.message)}</div>`;
      }
    });

    function validateLayerDraftBeforeSync(draftLayer) {
      if (draftLayer.min_zoom !== null && (draftLayer.min_zoom < 1 || draftLayer.min_zoom > 22)) {
        return 'El zoom mínimo de la capa debe estar entre 1 y 22.';
      }
      if (draftLayer.max_zoom !== null && (draftLayer.max_zoom < 1 || draftLayer.max_zoom > 22)) {
        return 'El zoom máximo de la capa debe estar entre 1 y 22.';
      }
      if (draftLayer.min_zoom !== null && draftLayer.max_zoom !== null && draftLayer.min_zoom > draftLayer.max_zoom) {
        return 'El zoom mínimo de la capa no puede ser mayor que el zoom máximo.';
      }
      if (draftLayer.labels?.enabled && !draftLayer.labels.attribute) {
        return 'Selecciona un campo para las etiquetas o desactiva el etiquetado manual.';
      }
      if (draftLayer.style?.type === 'categorized' && (!draftLayer.style.attribute || !(draftLayer.style.categories || []).length)) {
        return 'Para simbología categorizada debes seleccionar un campo y pulsar "Calcular Clases".';
      }
      if (draftLayer.style?.type === 'choropleth' && (!draftLayer.style.attribute || !(draftLayer.style.ranges || []).length)) {
        return 'Para simbología coroplética debes seleccionar un campo numérico y pulsar "Calcular Clases".';
      }
      return null;
    }

    document.getElementById('btn-preview-style')?.addEventListener('click', async () => {
      try {
        const draftLayer = buildCurrentModalLayerObj(layer, fieldsLoaded);
        const validationErr = validateLayerDraftBeforeSync(draftLayer);
        if (validationErr) {
          notify(validationErr, 'warning');
          return;
        }
        const { res, data } = await adminFetch('/api/admin/preview-style', {
          method: 'POST',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
          },
          body: JSON.stringify({ layer: draftLayer })
        });
        if (!res.ok) throw new Error(formatApiDetail(data.detail, 'No se pudo generar estilo de borrador.'));
        if (data.success) {
          window.PortalEngine?.setLayerStyleOverride?.(layer.id, data.style_name);
          window.PortalEngine?.refreshPanel?.();
          notify('Vista previa aplicada en el mapa.', 'info');
        }
      } catch (e) {
        notify(`Error en vista previa: ${e.message}`, 'error');
      }
    });

    document.getElementById('btn-apply-style')?.addEventListener('click', async () => {
      const applyBtn = document.getElementById('btn-apply-style');
      if (applyBtn) applyBtn.disabled = true;
      try {
        const updatedLayer = buildCurrentModalLayerObj(layer, fieldsLoaded);
        const validationErr = validateLayerDraftBeforeSync(updatedLayer);
        if (validationErr) {
          notify(validationErr, 'warning');
          return;
        }
        if (!updatedLayer.source_type || updatedLayer.source_type === 'geoserver') {
          const { res, data } = await adminFetch('/api/admin/preview-style', {
            method: 'POST',
            headers: {
              'Content-Type': 'application/json',
              'X-CSRF-Token': window.__CSRF_TOKEN__ || ''
            },
            body: JSON.stringify({ layer: updatedLayer })
          });
          if (!res.ok) throw new Error(formatApiDetail(data.detail, 'No se pudo aplicar el estilo en el mapa.'));
          appliedDraftLayers.set(layer.id, data.style_name);
          window.PortalEngine?.setLayerStyleOverride?.(layer.id, data.style_name);
        }

        const idx = localConfig.layers.findIndex(l => l.id === layer.id);
        if (idx !== -1) localConfig.layers[idx] = updatedLayer;
        _editingPrevDraft = null;
        currentEditingLayerId = null;
        setDirty(true);
        hideModal('modal-style-editor');
        window.PortalEngine?.applyConfig?.(localConfig);
        notify(`Cambios aplicados a "${updatedLayer.title}". Pulsa "Publicar Cambios" para confirmar.`, 'success');
      } catch (err) {
        notify(`Error aplicando estilo: ${err.message}`, 'error');
      } finally {
        if (applyBtn) applyBtn.disabled = false;
      }
    });

    document.getElementById('btn-delete-storage-layer')?.addEventListener('click', async () => {
      if (!confirm(`¿Eliminar PERMANENTEMENTE la capa "${layer.title}" y su tabla en PostGIS/GeoServer? Esta acción no se puede deshacer.`)) {
        return;
      }
      if (!confirmDiscardDirtyIfNeeded('Eliminar esta capa')) return;
      try {
        const { res, data } = await adminFetch(`/api/admin/layers/${encodeURIComponent(layer.id)}/storage`, {
          method: 'DELETE',
          headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
        });
        if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error eliminando capa.'));
        uploadedSet.delete(layer.id);
        _editingPrevDraft = null;
        currentEditingLayerId = null;
        if (data.config) {
          window.__PORTAL_CONFIG__ = data.config;
          localConfig = JSON.parse(JSON.stringify(data.config));
          resetDraftOverrides();
          setDirty(false);
        } else {
          localConfig.layers = localConfig.layers.filter(l => l.id !== layer.id);
        }
        hideModal('modal-style-editor');
        window.PortalEngine?.applyConfig?.(localConfig);
        notify(`Capa "${layer.title}" eliminada de PostGIS y GeoServer.`, 'warning');
      } catch (err) {
        notify(err.message, 'error');
      }
    });

    showModal('modal-style-editor');
  }

  function buildCurrentModalLayerObj(originalLayer, fieldsLoaded = false) {
    const l = JSON.parse(JSON.stringify(originalLayer));
    const origStyle = originalLayer.style || {};
    const stType = document.getElementById('style-type').value;

    l.title = document.getElementById('layer-title-input').value.trim() || l.title;
    l.group = getSelectedSection('layer-group-select', 'layer-group-custom') || l.group;
    l.description = document.getElementById('layer-desc-input')?.value.trim() || '';
    l.institution = document.getElementById('layer-institution-input')?.value.trim() || l.institution || 'Instituto Nacional de Estadística (INE)';
    l.source = document.getElementById('layer-source-input')?.value.trim() || 'Instituto Nacional de Estadística (INE)';
    l.updated_year = document.getElementById('layer-year-input')?.value.trim() || '2024';
    l.allow_download = document.getElementById('layer-allow-download').checked;

    const minZRaw = document.getElementById('layer-min-zoom')?.value;
    const maxZRaw = document.getElementById('layer-max-zoom')?.value;
    l.min_zoom = minZRaw ? parseInt(minZRaw, 10) : null;
    l.max_zoom = maxZRaw ? parseInt(maxZRaw, 10) : null;

    const searchPhInp = document.getElementById('layer-search-placeholder');
    if (searchPhInp) l.search_placeholder = searchPhInp.value.trim() || null;

    if (fieldsLoaded) {
      l.search_fields = Array.from(document.querySelectorAll('.search-field-chk:checked')).map(cb => cb.value);
      const aliases = {};
      document.querySelectorAll('.popup-alias-input').forEach(inp => {
        const val = inp.value.trim();
        const fn = inp.getAttribute('data-field');
        if (fn && val) aliases[fn] = val;
      });
      l.popup_fields = aliases;

      const hidden = [];
      document.querySelectorAll('.popup-vis-chk').forEach(chk => {
        const fn = chk.getAttribute('data-field');
        if (fn && !chk.checked) {
          hidden.push(fn);
        }
      });
      l.hidden_popup_fields = hidden;
    }

    const strokeOpacityEl = document.getElementById('style-stroke-opacity');
    const strokeDashEl = document.getElementById('style-stroke-dash');
    const pointRadiusEl = document.getElementById('style-point-radius');
    const pointShapeEl = document.getElementById('style-point-shape');

    const safeFloat = (raw, fallback, minVal, maxVal) => {
      const n = parseFloat(raw);
      if (!Number.isFinite(n)) return fallback;
      return Math.max(minVal, Math.min(maxVal, n));
    };
    const safeInt = (raw, fallback, minVal, maxVal) => {
      const n = parseInt(raw, 10);
      if (!Number.isFinite(n)) return fallback;
      return Math.max(minVal, Math.min(maxVal, n));
    };

    l.style = {
      type: stType,
      fill_color: document.getElementById('style-fill-color').value || origStyle.fill_color || '#1976D2',
      fill_opacity: safeFloat(document.getElementById('style-fill-opacity').value, origStyle.fill_opacity ?? 0.4, 0, 1),
      stroke_color: document.getElementById('style-stroke-color').value || origStyle.stroke_color || '#0D47A1',
      stroke_width: safeFloat(document.getElementById('style-stroke-width').value, origStyle.stroke_width ?? 1.5, 0.1, 20),
      stroke_opacity: strokeOpacityEl ? safeFloat(strokeOpacityEl.value, origStyle.stroke_opacity ?? 1.0, 0, 1) : (origStyle.stroke_opacity ?? 1.0),
      stroke_dash: strokeDashEl ? (strokeDashEl.value || null) : (origStyle.stroke_dash ?? null),
      point_radius: pointRadiusEl ? safeFloat(pointRadiusEl.value, origStyle.point_radius ?? 6.0, 1, 50) : (origStyle.point_radius ?? 6.0),
      point_shape: pointShapeEl ? pointShapeEl.value : (origStyle.point_shape || 'circle'),
      attribute: document.getElementById('class-attribute').value || null,
      classification_method: document.getElementById('class-method')?.value || 'equal_interval',
      color_ramp: document.getElementById('class-ramp')?.value || 'blues',
      num_classes: safeInt(document.getElementById('class-count')?.value, origStyle.num_classes ?? 5, 2, 9),
      invert_ramp: Boolean(document.getElementById('class-invert-ramp')?.checked)
    };

    if (stType === 'categorized') {
      const cats = [];
      document.querySelectorAll('.cat-row').forEach(r => {
        cats.push({
          value: r.getAttribute('data-val'),
          fill_color: r.querySelector('input[type="color"]').value,
          label: r.querySelector('input[type="text"]').value
        });
      });
      l.style.categories = cats.length ? cats : (origStyle.categories || null);
    } else if (stType === 'choropleth') {
      const ranges = [];
      document.querySelectorAll('.range-row').forEach(r => {
        ranges.push({
          min: parseFloat(r.getAttribute('data-min')),
          max: parseFloat(r.getAttribute('data-max')),
          fill_color: r.querySelector('input[type="color"]').value,
          label: r.querySelector('input[type="text"]').value
        });
      });
      l.style.ranges = ranges.length ? ranges : (origStyle.ranges || null);
    }

    const origLabels = originalLayer.labels || {};
    const labelEnabled = document.getElementById('label-enabled').checked;
    const labelMinZRaw = document.getElementById('label-min-zoom')?.value;
    const parsedLabelMinZ = labelMinZRaw ? parseInt(labelMinZRaw, 10) : null;
    l.labels = {
      enabled: labelEnabled,
      attribute: labelEnabled ? document.getElementById('label-attribute').value : '',
      font_size: safeInt(document.getElementById('label-size').value, origLabels.font_size || 11, 6, 36),
      font_color: document.getElementById('label-color').value || origLabels.font_color || '#000000',
      halo_color: document.getElementById('label-halo-color').value || origLabels.halo_color || '#FFFFFF',
      halo_radius: origLabels.halo_radius ?? 1.5,
      min_zoom: (parsedLabelMinZ && Number.isFinite(parsedLabelMinZ)) ? Math.max(1, Math.min(22, parsedLabelMinZ)) : null,
      min_scale: origLabels.min_scale ?? null,
      max_scale: origLabels.max_scale ?? null
    };

    return l;
  }

  // ─────────────────────────────────────────────────────────────
  // 8. MODAL DE GOBERNANZA (HISTORIAL, USUARIOS Y AUDITORÍA)
  // ─────────────────────────────────────────────────────────────
  async function openGovernanceModal() {
    const bodyHtml = `
      <div class="style-tabs">
        <button type="button" class="style-tab-btn active" data-tab="gov-history">Historial de Versiones</button>
        ${isAdmin ? '<button type="button" class="style-tab-btn" data-tab="gov-users">Usuarios y Roles</button>' : ''}
        ${isAdmin ? '<button type="button" class="style-tab-btn" data-tab="gov-audit">Auditoría</button>' : ''}
      </div>
      <div id="gov-history" class="style-tab-content">Cargando historial...</div>
      ${isAdmin ? '<div id="gov-users" class="style-tab-content" style="display:none;">Cargando usuarios...</div>' : ''}
      ${isAdmin ? '<div id="gov-audit" class="style-tab-content" style="display:none;">Cargando auditoría...</div>' : ''}
    `;

    createModal(
      'modal-governance',
      'Gobernanza y Control del Geoportal',
      bodyHtml,
      '<button type="button" class="sup-btn" data-close="modal-governance">Cerrar</button>',
      '780px'
    );

    const tabBtns = document.querySelectorAll('#modal-governance .style-tab-btn');
    tabBtns.forEach(btn => {
      btn.addEventListener('click', () => {
        tabBtns.forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        const target = btn.getAttribute('data-tab');
        document.querySelectorAll('#modal-governance .style-tab-content').forEach(c => c.style.display = 'none');
        document.getElementById(target).style.display = 'block';
        if (target === 'gov-users') loadUsersTab();
        if (target === 'gov-audit') loadAuditTab();
      });
    });

    showModal('modal-governance');
    loadHistoryTab();
  }

  async function loadHistoryTab() {
    const container = document.getElementById('gov-history');
    if (!container) return;
    try {
      const { res, data } = await adminFetch('/api/admin/config/history');
      if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error consultando historial.'));
      const rows = data.history || [];
      if (!rows.length) {
        container.innerHTML = '<p style="color:#64748B;">No hay versiones registradas aún.</p>';
        return;
      }
      container.innerHTML = `
        <div class="gov-table-wrap">
          <table class="classification-table">
            <tr><th>Versión</th><th>Resumen</th><th>Autor</th><th>Capas</th><th>Fecha</th><th>Acción</th></tr>
            ${rows.map(r => `
              <tr>
                <td><strong>v${r.version}</strong>${r.version === localConfig.version ? ' <span class="gov-badge active">Actual</span>' : ''}</td>
                <td>${escapeHtml(r.summary)}</td>
                <td>${escapeHtml(r.created_by)}</td>
                <td>${r.layers_count ?? '—'}</td>
                <td>${r.created_at ? new Date(r.created_at).toLocaleString('es-GT') : '—'}</td>
                <td>
                  ${isAdmin && r.version !== localConfig.version
                    ? `<button type="button" class="sup-btn" data-rollback="${r.version}">Restaurar</button>`
                    : '—'}
                </td>
              </tr>
            `).join('')}
          </table>
        </div>
      `;

      container.querySelectorAll('[data-rollback]').forEach(btn => {
        btn.addEventListener('click', async () => {
          const ver = btn.getAttribute('data-rollback');
          if (!confirm(`¿Restaurar la configuración publicada a la versión v${ver}?`)) return;
          if (!confirmDiscardDirtyIfNeeded(`Restaurar la versión v${ver}`)) return;
          btn.disabled = true;
          try {
            const { res: rRes, data: rData } = await adminFetch(`/api/admin/config/rollback/${ver}`, {
              method: 'POST',
              headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
            });
            if (!rRes.ok) {
              notify(formatApiDetail(rData.detail, 'Error restaurando versión.'), 'error');
              return;
            }
            window.__PORTAL_CONFIG__ = rData.config;
            localConfig = JSON.parse(JSON.stringify(rData.config));
            resetDraftOverrides();
            setDirty(false);
            window.PortalEngine?.applyConfig?.(localConfig);
            notify(`Configuración restaurada desde v${ver} (ahora v${localConfig.version}).`, 'success');
            loadHistoryTab();
          } catch (err) {
            notify(err.message, 'error');
          } finally {
            btn.disabled = false;
          }
        });
      });
    } catch (err) {
      container.innerHTML = `<p style="color:#B91C1C;">Error: ${escapeHtml(err.message)}</p>`;
    }
  }

  async function loadUsersTab() {
    const container = document.getElementById('gov-users');
    if (!container) return;
    try {
      const { res, data } = await adminFetch('/api/admin/users');
      if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error consultando usuarios.'));
      const users = data.users || [];

      container.innerHTML = `
        <div style="background:#F8FAFC;border:1px solid #E2E8F0;border-radius:8px;padding:10px;margin-bottom:12px;">
          <div style="font-weight:700;font-size:12.5px;margin-bottom:8px;color:#0D47A1;">Crear Nuevo Usuario</div>
          <div class="form-row">
            <div class="form-group"><input type="text" id="new-u-name" class="form-control" placeholder="Usuario (mín 3 chars)" /></div>
            <div class="form-group"><input type="text" id="new-u-fullname" class="form-control" placeholder="Nombre completo (opcional)" /></div>
            <div class="form-group"><input type="email" id="new-u-email" class="form-control" placeholder="Correo (opcional)" /></div>
          </div>
          <div class="form-row" style="margin-top:8px;">
            <div class="form-group"><input type="password" id="new-u-pass" class="form-control" placeholder="Contraseña (mín 8 chars)" /></div>
            <div class="form-group" style="max-width:140px;">
              <select id="new-u-role" class="form-control">
                <option value="supervisor">Supervisor</option>
                <option value="admin">Admin</option>
              </select>
            </div>
            <div><button type="button" class="sup-btn sup-btn-primary" id="btn-create-user">Crear</button></div>
          </div>
        </div>
        <div class="gov-table-wrap">
          <table class="classification-table">
            <tr><th>Usuario</th><th>Nombre</th><th>Rol</th><th>Estado</th><th>Acciones</th></tr>
            ${users.map(u => `
              <tr>
                <td><strong>${escapeHtml(u.username)}</strong></td>
                <td>${escapeHtml(u.full_name)}</td>
                <td>${escapeHtml(u.role)}</td>
                <td>
                  <span class="gov-badge ${u.is_active ? 'active' : 'inactive'}">${u.is_active ? 'Activo' : 'Inactivo'}</span>
                  ${u.is_locked ? '<span class="gov-badge locked">Bloqueado</span>' : ''}
                </td>
                <td style="display:flex;gap:4px;flex-wrap:wrap;">
                  <button type="button" class="sup-btn" data-edit-u="${u.id}" data-u-name="${escapeHtml(u.username)}" data-u-full="${escapeHtml(u.full_name || '')}" data-u-email="${escapeHtml(u.email || '')}" data-u-role="${escapeHtml(u.role)}">Editar</button>
                  ${u.is_locked ? `<button type="button" class="sup-btn" data-unlock-u="${u.id}">Desbloquear</button>` : ''}
                  ${u.username !== userObj.username ? `<button type="button" class="sup-btn" data-toggle-u="${u.id}" data-next="${!u.is_active}">${u.is_active ? 'Desactivar' : 'Activar'}</button>` : ''}
                </td>
              </tr>
            `).join('')}
          </table>
        </div>
      `;

      document.getElementById('btn-create-user')?.addEventListener('click', async () => {
        const createBtn = document.getElementById('btn-create-user');
        const username = document.getElementById('new-u-name').value.trim();
        const fullName = document.getElementById('new-u-fullname').value.trim();
        const email = document.getElementById('new-u-email').value.trim();
        const password = document.getElementById('new-u-pass').value;
        const role = document.getElementById('new-u-role').value;
        if (username.length < 3 || username.length > 64) {
          notify('El nombre de usuario debe tener entre 3 y 64 caracteres.', 'warning');
          return;
        }
        if (password.length < 8) {
          notify('La contraseña debe tener al menos 8 caracteres.', 'warning');
          return;
        }
        if (createBtn) createBtn.disabled = true;
        try {
          const { res: cRes, data: cData } = await adminFetch('/api/admin/users', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' },
            body: JSON.stringify({ username, password, role, full_name: fullName || null, email: email || null })
          });
          if (!cRes.ok) { notify(formatApiDetail(cData.detail, 'Error creando usuario'), 'error'); return; }
          notify(`Usuario "${username}" creado.`, 'success');
          loadUsersTab();
        } catch (err) {
          notify(err.message, 'error');
        } finally {
          if (createBtn) createBtn.disabled = false;
        }
      });

      container.querySelectorAll('[data-edit-u]').forEach(btn => {
        btn.addEventListener('click', async () => {
          const uid = btn.getAttribute('data-edit-u');
          const uname = btn.getAttribute('data-u-name');
          const curFull = btn.getAttribute('data-u-full') || '';
          const curRole = btn.getAttribute('data-u-role') || 'supervisor';
          const nextFull = prompt(`Nombre completo para "${uname}":`, curFull);
          if (nextFull === null) return;
          const nextRole = uname === userObj.username
            ? curRole
            : prompt(`Rol para "${uname}" (supervisor o admin):`, curRole);
          if (nextRole === null) return;
          const cleanRole = nextRole.trim().toLowerCase();
          if (cleanRole !== 'supervisor' && cleanRole !== 'admin') {
            notify('Rol inválido. Usa "supervisor" o "admin".', 'warning');
            return;
          }
          const nextPwd = prompt('Nueva contraseña (dejar vacío para mantener la actual, mín 8 chars):', '');
          if (nextPwd === null) return;
          if (nextPwd && nextPwd.length < 8) {
            notify('La nueva contraseña debe tener al menos 8 caracteres.', 'warning');
            return;
          }
          btn.disabled = true;
          try {
            const payload = { full_name: nextFull.trim(), role: cleanRole };
            if (nextPwd) payload.new_password = nextPwd;
            const { res: eRes, data: eData } = await adminFetch(`/api/admin/users/${uid}`, {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' },
              body: JSON.stringify(payload)
            });
            if (!eRes.ok) { notify(formatApiDetail(eData.detail, 'Error actualizando usuario.'), 'error'); return; }
            notify(`Usuario "${uname}" actualizado.`, 'success');
            loadUsersTab();
          } catch (err) {
            notify(err.message, 'error');
          } finally {
            btn.disabled = false;
          }
        });
      });

      container.querySelectorAll('[data-unlock-u]').forEach(btn => {
        btn.addEventListener('click', async () => {
          const uid = btn.getAttribute('data-unlock-u');
          btn.disabled = true;
          try {
            const { res: uRes, data: uData } = await adminFetch(`/api/admin/users/${uid}`, {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' },
              body: JSON.stringify({ unlock: true })
            });
            if (!uRes.ok) { notify(formatApiDetail(uData.detail, 'Error desbloqueando usuario.'), 'error'); return; }
            notify('Usuario desbloqueado.', 'success');
            loadUsersTab();
          } catch (err) {
            notify(err.message, 'error');
          } finally {
            btn.disabled = false;
          }
        });
      });

      container.querySelectorAll('[data-toggle-u]').forEach(btn => {
        btn.addEventListener('click', async () => {
          const uid = btn.getAttribute('data-toggle-u');
          const next = btn.getAttribute('data-next') === 'true';
          btn.disabled = true;
          try {
            const { res: tRes, data: tData } = await adminFetch(`/api/admin/users/${uid}`, {
              method: 'PATCH',
              headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' },
              body: JSON.stringify({ is_active: next })
            });
            if (!tRes.ok) { notify(formatApiDetail(tData.detail, 'Error actualizando usuario.'), 'error'); return; }
            notify('Estado actualizado.', 'info');
            loadUsersTab();
          } catch (err) {
            notify(err.message, 'error');
          } finally {
            btn.disabled = false;
          }
        });
      });
    } catch (err) {
      container.innerHTML = `<p style="color:#B91C1C;">Error: ${escapeHtml(err.message)}</p>`;
    }
  }

  async function loadAuditTab(actionFilter = '') {
    const container = document.getElementById('gov-audit');
    if (!container) return;
    try {
      const url = actionFilter
        ? `/api/admin/audit-log?limit=80&action=${encodeURIComponent(actionFilter)}`
        : '/api/admin/audit-log?limit=80';
      const { res, data } = await adminFetch(url);
      if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error consultando auditoría.'));
      const logs = data.logs || [];
      const actions = ['', 'LOGIN_SUCCESS', 'LOGIN_FAILED_PASSWORD', 'LOGIN_LOCKED', 'LOGOUT', 'CONFIG_SAVE', 'CONFIG_ROLLBACK', 'LAYER_UPLOAD', 'LAYER_STORAGE_DELETE', 'USER_CREATE', 'USER_UPDATE', 'EXTERNAL_SERVICE_REGISTER', 'EXTERNAL_LAYER_REMOVE', 'EXTERNAL_SERVICE_REMOVE'];
      container.innerHTML = `
        <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;flex-wrap:wrap;">
          <label for="audit-action-filter" style="font-size:12px;font-weight:600;color:#334155;">Filtrar por acción:</label>
          <select id="audit-action-filter" class="form-control" style="max-width:260px;padding:4px 8px;font-size:12px;">
            ${actions.map(a => `<option value="${a}" ${a === actionFilter ? 'selected' : ''}>${a || 'Todas las acciones'}</option>`).join('')}
          </select>
        </div>
        <div class="gov-table-wrap" style="max-height:340px;overflow-y:auto;">
          <table class="classification-table">
            <tr><th>Fecha</th><th>Usuario</th><th>Acción</th><th>IP</th><th>Detalles</th></tr>
            ${logs.length ? logs.map(l => `
              <tr>
                <td>${l.created_at ? new Date(l.created_at).toLocaleString('es-GT') : '—'}</td>
                <td>${escapeHtml(l.username)}</td>
                <td><code>${escapeHtml(l.action)}</code></td>
                <td>${escapeHtml(l.ip_address)}</td>
                <td style="font-size:11px;max-width:220px;word-break:break-word;">${escapeHtml(l.details ? JSON.stringify(l.details) : '—')}</td>
              </tr>
            `).join('') : '<tr><td colspan="5" style="text-align:center;color:#64748B;">Sin registros para este filtro.</td></tr>'}
          </table>
        </div>
      `;
      document.getElementById('audit-action-filter')?.addEventListener('change', (e) => {
        loadAuditTab(e.target.value);
      });
    } catch (err) {
      container.innerHTML = `<p style="color:#B91C1C;">Error: ${escapeHtml(err.message)}</p>`;
    }
  }

  // ─────────────────────────────────────────────────────────────
  // 9. LOGOUT CON CSRF Y REORDENAMIENTO DRAG & DROP
  // ─────────────────────────────────────────────────────────────
  async function doLogout() {
    if (isDirty && !confirm('Tienes cambios sin publicar. ¿Deseas salir de todas formas?')) return;
    try {
      await fetch('/api/admin/preview-style/cleanup', {
        method: 'POST',
        headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
      }).catch(() => {});
      const res = await fetch('/api/auth/logout', {
        method: 'POST',
        headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
      });
      if (!res.ok) {
        notify('No se pudo cerrar sesión limpiamente en el servidor.', 'warning');
      }
    } finally {
      window.location.href = '/';
    }
  }

  function bootstrapSupervisorUI() {
    if (document.getElementById('supervisor-bar')) return;
    injectSupervisorBar();

    document.getElementById('btn-sup-save')?.addEventListener('click', saveConfig);
    document.getElementById('btn-sup-discard')?.addEventListener('click', discardDraft);
    document.getElementById('btn-sup-add-layer')?.addEventListener('click', openAddLayerModal);
    document.getElementById('btn-sup-external-ogc')?.addEventListener('click', openExternalServicesModal);
    document.getElementById('btn-sup-upload-shp')?.addEventListener('click', openUploadShapefileModal);
    document.getElementById('btn-sup-map-tools')?.addEventListener('click', openMapToolsModal);
    document.getElementById('btn-sup-governance')?.addEventListener('click', openGovernanceModal);
    document.getElementById('btn-sup-logout')?.addEventListener('click', doLogout);
  }

  if (document.readyState === 'loading') window.addEventListener('DOMContentLoaded', bootstrapSupervisorUI);
  else bootstrapSupervisorUI();

  window.SupervisorModule = {
    openStyleEditor: openStyleEditorModal,
    cancelStyleEditor: () => {
      if (currentEditingLayerId) {
        cleanupLayerDraft(currentEditingLayerId);
        currentEditingLayerId = null;
      }
    },
    syncLayerState: (layerId, patch) => {
      const target = (localConfig.layers || []).find(l => l.id === layerId);
      if (!target || !patch) return;
      if (typeof patch.visible === 'boolean') target.visible = patch.visible;
      if (typeof patch.opacity === 'number' && Number.isFinite(patch.opacity)) target.opacity = patch.opacity;
      setDirty(true);
    },
    syncAllVisibility: (visible) => {
      (localConfig.layers || []).forEach(l => { l.visible = Boolean(visible); });
      setDirty(true);
    },
    removeLayer: async (layerId) => {
      const layer = localConfig.layers.find(l => l.id === layerId);
      if (!layer) return;
      const isExt = layer.source_type === 'external_wms' || layer.source_type === 'external_wfs';
      const msg = isExt
        ? `¿Dar de baja PERMANENTEMENTE la capa externa "${layer.title}" (${layer.institution || layer.source || ''})?`
        : `¿Quitar la capa "${layer.title}" del visor ciudadano?`;
      if (!confirm(msg)) return;
      if (isExt) {
        if (!confirmDiscardDirtyIfNeeded('Dar de baja esta capa externa')) return;
        try {
          const { res, data } = await adminFetch(`/api/admin/external-services/layers/${encodeURIComponent(layerId)}`, {
            method: 'DELETE',
            headers: { 'X-CSRF-Token': window.__CSRF_TOKEN__ || '' }
          });
          if (!res.ok) throw new Error(formatApiDetail(data.detail, 'Error dando de baja la capa externa.'));
          if (data.config) {
            window.__PORTAL_CONFIG__ = data.config;
            localConfig = JSON.parse(JSON.stringify(data.config));
            resetDraftOverrides();
            setDirty(false);
          } else {
            localConfig.layers = localConfig.layers.filter(l => l.id !== layerId);
          }
          window.PortalEngine?.applyConfig?.(localConfig);
          notify(`Capa externa "${layer.title}" dada de baja permanentemente.`, 'warning');
        } catch (err) {
          notify(err.message, 'error');
        }
        return;
      }
      localConfig.layers = localConfig.layers.filter(l => l.id !== layerId);
      localConfig.layers.forEach((l, i) => l.order = i + 1);
      setDirty(true);
      window.PortalEngine?.applyConfig?.(localConfig);
      notify(`Capa "${layer.title}" quitada del borrador.`, 'warning');
    },
    moveLayer: (layerId, delta) => {
      const idx = localConfig.layers.findIndex(l => l.id === layerId);
      if (idx === -1) return;
      const groupName = localConfig.layers[idx].group || 'Capas Base';
      const groupIndices = [];
      localConfig.layers.forEach((l, i) => {
        if ((l.group || 'Capas Base') === groupName) groupIndices.push(i);
      });
      const pos = groupIndices.indexOf(idx);
      const target = pos + delta;
      if (pos === -1 || target < 0 || target >= groupIndices.length) return;

      const swapIdx = groupIndices[target];
      const temp = localConfig.layers[idx];
      localConfig.layers[idx] = localConfig.layers[swapIdx];
      localConfig.layers[swapIdx] = temp;
      localConfig.layers.forEach((l, i) => l.order = i + 1);
      setDirty(true);
      window.PortalEngine?.applyConfig?.(localConfig);
    },
    dropLayerOnTarget: (sourceLayerId, targetLayerId, targetGroup) => {
      const srcIdx = localConfig.layers.findIndex(l => l.id === sourceLayerId);
      if (srcIdx === -1) return;
      const [moved] = localConfig.layers.splice(srcIdx, 1);
      if (targetGroup) moved.group = targetGroup;

      if (targetLayerId) {
        const tgtIdx = localConfig.layers.findIndex(l => l.id === targetLayerId);
        if (tgtIdx !== -1) localConfig.layers.splice(tgtIdx, 0, moved);
        else localConfig.layers.push(moved);
      } else {
        localConfig.layers.push(moved);
      }

      localConfig.layers.forEach((l, i) => l.order = i + 1);
      setDirty(true);
      window.PortalEngine?.applyConfig?.(localConfig);
    },
    dropGroupOnTarget: (sourceGroup, targetGroup) => {
      if (!Array.isArray(localConfig.group_order) || !localConfig.group_order.length) {
        localConfig.group_order = getAvailableSections();
      }
      if (!localConfig.group_order.includes(sourceGroup)) localConfig.group_order.push(sourceGroup);
      if (!localConfig.group_order.includes(targetGroup)) localConfig.group_order.push(targetGroup);

      const sIdx = localConfig.group_order.indexOf(sourceGroup);
      localConfig.group_order.splice(sIdx, 1);
      const tIdx = localConfig.group_order.indexOf(targetGroup);
      localConfig.group_order.splice(tIdx, 0, sourceGroup);

      setDirty(true);
      window.PortalEngine?.applyConfig?.(localConfig);
    }
  };
})();
