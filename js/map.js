/**
 * GeoMapController
 * Clean light-theme Leaflet map with Cache API offline tile support,
 * vector grid fallback, distinct UAV/Browser GPS/Detection markers,
 * flight path segments, scale bar, and cursor coordinates.
 */
const SEV_MARKER_STYLE = {
  Critical: { color: '#DC2626', shape: 'triangle' },
  High: { color: '#EA580C', shape: 'diamond' },
  Medium: { color: '#D97706', shape: 'circle' },
  Low: { color: '#2563EB', shape: 'square' },
};

function detectionIconHtml(severity, isLastKnown = false) {
  const { color, shape } = SEV_MARKER_STYLE[severity] || SEV_MARKER_STYLE.Low;
  const ring = isLastKnown ? 'box-shadow: 0 0 0 3px rgba(220,38,38,0.35);' : '';
  if (shape === 'triangle') {
    return `<svg width="18" height="18" viewBox="0 0 18 18" style="${ring}"><polygon points="9,2 16,15 2,15" fill="${color}" stroke="#FFFFFF" stroke-width="1.5"/></svg>`;
  }
  if (shape === 'diamond') {
    return `<svg width="16" height="16" viewBox="0 0 16 16" style="${ring}"><polygon points="8,1 15,8 8,15 1,8" fill="${color}" stroke="#FFFFFF" stroke-width="1.5"/></svg>`;
  }
  if (shape === 'circle') {
    return `<svg width="14" height="14" viewBox="0 0 14 14" style="${ring}"><circle cx="7" cy="7" r="5.5" fill="${color}" stroke="#FFFFFF" stroke-width="1.5"/></svg>`;
  }
  return `<svg width="14" height="14" viewBox="0 0 14 14" style="${ring}"><rect x="2" y="2" width="10" height="10" fill="${color}" stroke="#FFFFFF" stroke-width="1.5"/></svg>`;
}

export class GeoMapController {
  constructor(leafletContainerId, gridCanvasId, { onSelectDetection, onCursorMove } = {}) {
    this.leafletEl = document.getElementById(leafletContainerId);
    this.gridCanvas = document.getElementById(gridCanvasId);
    this.gridCtx = this.gridCanvas.getContext('2d');
    this.onSelectDetection = onSelectDetection;
    this.onCursorMove = onCursorMove;

    this.mode = 'TILES';
    this.offlineCacheOnly = false;
    this.map = null;
    this.uavMarker = null;
    this.browserMarker = null;
    this.pathPolylines = [];
    this.detectionMarkers = new Map();

    this.uavPos = null;
    this.browserPos = null;
    this.defaultCenter = [16.706451, 81.071665];

    this.initLeaflet();
    this.resizeGrid();
    window.addEventListener('resize', () => this.resizeGrid());
  }

  initLeaflet() {
    if (typeof window.L === 'undefined') {
      this.setMode('GRID');
      return;
    }

    const L = window.L;
    this.map = L.map(this.leafletEl, {
      center: this.defaultCenter,
      zoom: 16,
      zoomControl: true,
      attributionControl: true,
    });

    const CachedOsmLayer = L.TileLayer.extend({
      createTile: (coords, done) => {
        const img = document.createElement('img');
        img.alt = '';
        const url = this.tileLayer.getTileUrl(coords);

        if ('caches' in window) {
          caches
            .open('aero-thermal-tiles-v1')
            .then(async (cache) => {
              const cached = await cache.match(url);
              if (cached) {
                const blob = await cached.blob();
                img.src = URL.createObjectURL(blob);
                done(null, img);
                return;
              }
              if (this.offlineCacheOnly) {
                done(new Error('Offline cache miss'), img);
                return;
              }
              const resp = await fetch(url, { mode: 'cors' });
              if (resp.ok) {
                cache.put(url, resp.clone());
                const blob = await resp.blob();
                img.src = URL.createObjectURL(blob);
                done(null, img);
              } else {
                img.src = url;
                img.onload = () => done(null, img);
                img.onerror = (e) => done(e, img);
              }
            })
            .catch(() => {
              img.src = url;
              img.onload = () => done(null, img);
              img.onerror = (e) => done(e, img);
            });
        } else {
          img.src = url;
          img.onload = () => done(null, img);
          img.onerror = (e) => done(e, img);
        }
        return img;
      },
    });

    this.tileLayer = new CachedOsmLayer('https://tile.openstreetmap.org/{z}/{x}/{y}.png', {
      attribution: '&copy; OpenStreetMap contributors',
      maxZoom: 19,
    });
    this.tileLayer.addTo(this.map);

    L.control.scale({ imperial: false, position: 'bottomleft' }).addTo(this.map);

    this.map.on('mousemove', (e) => {
      this.onCursorMove?.(e.latlng.lat, e.latlng.lng);
    });
  }

  resizeGrid() {
    const rect = this.gridCanvas.parentElement.getBoundingClientRect();
    if (rect.width > 0 && rect.height > 0) {
      this.gridCanvas.width = rect.width;
      this.gridCanvas.height = rect.height;
    }
  }

  setMode(mode) {
    this.mode = mode;
    if (mode === 'GRID') {
      this.gridCanvas.classList.add('visible');
      this.resizeGrid();
      this.renderGrid();
    } else {
      this.gridCanvas.classList.remove('visible');
      if (this.map) setTimeout(() => this.map.invalidateSize(), 50);
    }
    return this.mode;
  }

  setOfflineMode(offlineOnly) {
    this.offlineCacheOnly = offlineOnly;
    if (this.tileLayer) this.tileLayer.redraw();
  }

  recenter() {
    const target = this.uavPos || this.browserPos;
    if (this.map && target) {
      this.map.setView([target.lat, target.lon], 16, { animate: true });
    }
  }

  centerOn(lat, lon, zoom = 17) {
    if (this.map && lat != null && lon != null) {
      this.map.setView([lat, lon], zoom, { animate: true });
    }
  }

  updateBrowserGps(lat, lon) {
    if (lat == null || lon == null) return;
    const isFirst = !this.browserPos;
    this.browserPos = { lat, lon };

    if (this.map && typeof window.L !== 'undefined') {
      const icon = window.L.divIcon({
        className: 'hud-browser-icon',
        html: `<div title="Operator Browser GPS" style="width:12px;height:12px;border-radius:50%;border:2px solid #1D4ED8;background:rgba(29,78,216,0.18);"></div>`,
        iconSize: [12, 12],
        iconAnchor: [6, 6],
      });
      if (!this.browserMarker) {
        this.browserMarker = window.L.marker([lat, lon], { icon })
          .addTo(this.map)
          .bindTooltip('Operator Browser GPS (not UAV)', { direction: 'top' });
      } else {
        this.browserMarker.setLatLng([lat, lon]);
      }
      if (isFirst && !this.uavPos) {
        this.map.setView([lat, lon], 16);
      }
    }
    if (this.mode === 'GRID') this.renderGrid();
  }

  updateUavPosition(lat, lon, headingDeg = 0, isStale = false, ageSec = 0) {
    if (lat == null || lon == null) return;
    const isFirst = !this.uavPos;
    this.uavPos = { lat, lon, headingDeg, isStale, ageSec };

    if (this.map && typeof window.L !== 'undefined') {
      const color = isStale ? '#64748B' : '#111827';
      const svg = `<svg width="24" height="24" viewBox="0 0 24 24" style="transform:rotate(${headingDeg || 0}deg)"><polygon points="12,2 20,20 12,16 4,20" fill="${color}" stroke="#FFFFFF" stroke-width="1.5"/></svg>`;
      const icon = window.L.divIcon({
        className: 'hud-uav-icon',
        html: svg,
        iconSize: [24, 24],
        iconAnchor: [12, 12],
      });
      if (!this.uavMarker) {
        this.uavMarker = window.L.marker([lat, lon], { icon }).addTo(this.map);
      } else {
        this.uavMarker.setLatLng([lat, lon]);
        this.uavMarker.setIcon(icon);
      }
      const label = isStale ? `UAV (STALE ${ageSec}s)` : 'UAV Live Position';
      this.uavMarker.bindTooltip(label, { direction: 'top' });

      if (isFirst) this.map.setView([lat, lon], 16);
    }
    if (this.mode === 'GRID') this.renderGrid();
  }

  updateFlightSegments(segments) {
    if (!this.map || typeof window.L === 'undefined') return;
    for (const pl of this.pathPolylines) this.map.removeLayer(pl);
    this.pathPolylines = [];

    for (const seg of segments) {
      if (seg.length < 2) continue;
      const pl = window.L.polyline(seg, { color: '#1D4ED8', weight: 2.5, opacity: 0.75 }).addTo(this.map);
      this.pathPolylines.push(pl);
    }
  }

  syncAlerts(alerts, lastKnownId = null) {
    if (!this.map || typeof window.L === 'undefined') return;
    const activeIds = new Set();

    for (const a of alerts) {
      if (a.lat == null || a.lon == null) continue;
      activeIds.add(a.detection_id);
      const isLast = a.detection_id === lastKnownId;
      const icon = window.L.divIcon({
        className: 'hud-det-icon',
        html: detectionIconHtml(a.severity, isLast),
        iconSize: [18, 18],
        iconAnchor: [9, 9],
      });

      let marker = this.detectionMarkers.get(a.detection_id);
      if (!marker) {
        marker = window.L.marker([a.lat, a.lon], { icon })
          .addTo(this.map)
          .on('click', () => this.onSelectDetection?.(a.detection_id));
        this.detectionMarkers.set(a.detection_id, marker);
      } else {
        marker.setLatLng([a.lat, a.lon]);
        marker.setIcon(icon);
      }

      const tempTxt = a.temp_c != null ? `${a.temp_c.toFixed(1)}°C` : '—';
      const confTxt = `${Math.round((a.evidence?.combined_score || 0) * 100)}%`;
      const uncTxt = a.uncertainty_m != null ? `±${a.uncertainty_m}m` : '';
      const localTs = new Date(a.ts_utc).toLocaleTimeString();

      marker.bindTooltip(
        `${a.detection_id} · ${a.severity} · ${tempTxt} (${confTxt})`,
        { direction: 'top' }
      );
      marker.bindPopup(
        `<div style="font-family:Inter,sans-serif;font-size:12px;line-height:1.45;min-width:200px;">
          <div style="font-weight:700;margin-bottom:2px;">${a.detection_id} · ${a.severity}</div>
          <div><strong>Category:</strong> ${a.category}</div>
          <div><strong>Coords:</strong> ${a.lat.toFixed(6)}, ${a.lon.toFixed(6)} ${uncTxt}</div>
          <div><strong>Temp:</strong> ${tempTxt} · <strong>Conf:</strong> ${confTxt}</div>
          <div><strong>Sightings:</strong> ${a.sighting_count || 1} · <strong>Status:</strong> ${a.status}</div>
          <div style="color:#64748B;font-size:11px;">${a.ts_utc.slice(11, 19)}Z (${localTs})</div>
        </div>`
      );
    }

    for (const [id, marker] of this.detectionMarkers.entries()) {
      if (!activeIds.has(id)) {
        this.map.removeLayer(marker);
        this.detectionMarkers.delete(id);
      }
    }
  }

  renderGrid() {
    const ctx = this.gridCtx;
    const w = this.gridCanvas.width;
    const h = this.gridCanvas.height;
    if (!w || !h) return;

    ctx.fillStyle = '#F8FAFC';
    ctx.fillRect(0, 0, w, h);
    ctx.strokeStyle = '#E2E8F0';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 0; x < w; x += 32) {
      ctx.moveTo(x, 0);
      ctx.lineTo(x, h);
    }
    for (let y = 0; y < h; y += 32) {
      ctx.moveTo(0, y);
      ctx.lineTo(w, y);
    }
    ctx.stroke();

    ctx.font = '600 12px Inter, sans-serif';
    ctx.fillStyle = '#64748B';
    ctx.fillText('LOCAL VECTOR GRID (OFFLINE FALLBACK)', 12, 22);
  }
}
