import { LiveStore } from './stores/liveStore.js';
import { UIStore } from './stores/uiStore.js';
import { Esp32WebSocketBridge } from './ws-client.js';
import { OpticalFeedRenderer } from './optical.js';
import { ThermalMatrixRenderer } from './thermal.js';
import { GeoMapController } from './map.js';
import { TelemetrySimulator } from './simulation.js';

const SEV_ORDER = { Critical: 0, High: 1, Medium: 2, Low: 3 };
const SEV_ICONS = { Critical: '▲', High: '◆', Medium: '●', Low: '○' };
const LS_SERVER_KEY = 'aero_server_url';

function formatDms(deg, isLat) {
  if (deg == null) return '—';
  const dir = isLat ? (deg >= 0 ? 'N' : 'S') : deg >= 0 ? 'E' : 'W';
  const abs = Math.abs(deg);
  const d = Math.floor(abs);
  const mFloat = (abs - d) * 60;
  const m = Math.floor(mFloat);
  const s = ((mFloat - m) * 60).toFixed(1);
  return `${d}°${String(m).padStart(2, '0')}'${String(s).padStart(4, '0')}" ${dir}`;
}

function formatCoords(lat, lon, fmt = 'DD') {
  if (lat == null || lon == null) return 'Not estimated';
  if (fmt === 'DMS') return `${formatDms(lat, true)}, ${formatDms(lon, false)}`;
  return `${lat.toFixed(6)}, ${lon.toFixed(6)}`;
}

function ageString(isoUtc) {
  if (!isoUtc) return '—';
  const sec = Math.max(0, Math.round((Date.now() - Date.parse(isoUtc)) / 1000));
  if (sec < 60) return `${sec}s ago`;
  return `${Math.floor(sec / 60)}m ${sec % 60}s ago`;
}

function apiBaseFromServerUrl(rawUrl) {
  try {
    const u = new URL(rawUrl.trim());
    const proto = u.protocol === 'wss:' || u.protocol === 'https:' ? 'https:' : 'http:';
    return `${proto}//${u.host}`;
  } catch {
    return 'http://localhost:8765';
  }
}

class SarConsoleApp {
  constructor() {
    this.live = new LiveStore();
    this.ui = new UIStore();

    this.frameCount = 0;
    this.lastFpsSample = performance.now();
    this.lastSimTick = performance.now();
    this.activeCamUrl = '';
    this.mjpegLoaded = false;
    this.replayTimer = null;
    this.lastBannerCriticalId = null;
    this.lastAlertsDomKey = '';
    this.simulator = new TelemetrySimulator();

    this.el = {
      sessionPill: document.getElementById('session-state-pill'),
      missionName: document.getElementById('mission-name'),
      missionMet: document.getElementById('mission-met'),
      wsUrlInput: document.getElementById('ws-url-input'),
      btnWsConnect: document.getElementById('btn-ws-connect'),
      btnSimToggle: document.getElementById('btn-sim-toggle'),
      btnTelegramTest: document.getElementById('btn-telegram-test'),
      replaySelect: document.getElementById('replay-mission-select'),
      replaySpeed: document.getElementById('replay-speed'),
      btnReplayToggle: document.getElementById('btn-replay-toggle'),
      chipHumans: document.getElementById('chip-humans'),
      chipBattery: document.getElementById('chip-battery'),
      chipLink: document.getElementById('chip-link'),
      chipGps: document.getElementById('chip-gps'),
      chipAi: document.getElementById('chip-ai'),
      clockUtc: document.getElementById('clock-utc'),
      clockLocal: document.getElementById('clock-local'),

      alertBanner: document.getElementById('alert-banner'),
      bannerSevBadge: document.getElementById('banner-sev-badge'),
      bannerText: document.getElementById('banner-text'),
      btnBannerAck: document.getElementById('btn-banner-ack'),
      btnBannerView: document.getElementById('btn-banner-view'),
      btnMuteToggle: document.getElementById('btn-mute-toggle'),
      btnPulseToggle: document.getElementById('btn-pulse-toggle'),

      navBadgeLive: document.getElementById('nav-badge-live'),
      navBadgePins: document.getElementById('nav-badge-pins'),
      navBadgeAlerts: document.getElementById('nav-badge-alerts'),
      navBadgeSensors: document.getElementById('nav-badge-sensors'),
      navBadgeTimeline: document.getElementById('nav-badge-timeline'),

      sideDate: document.getElementById('side-date'),
      sideHumans: document.getElementById('side-humans'),
      sideTemp: document.getElementById('side-temp'),
      sideLocation: document.getElementById('side-location'),
      sideMapLink: document.getElementById('side-map-link'),
      sideServerLink: document.getElementById('side-server-link'),

      gpsOriginTag: document.getElementById('gps-origin-tag'),
      uavBattery: document.getElementById('uav-battery'),
      uavLink: document.getElementById('uav-link'),
      uavGps: document.getElementById('uav-gps'),
      uavAlt: document.getElementById('uav-alt'),
      uavKinematics: document.getElementById('uav-kinematics'),
      browserGpsStatus: document.getElementById('browser-gps-status'),
      healthCam: document.getElementById('health-cam'),
      healthAmg: document.getElementById('health-amg'),
      healthAi: document.getElementById('health-ai'),

      sevCounts: document.getElementById('sev-counts'),
      filterSev: document.getElementById('filter-severity'),
      filterStatus: document.getElementById('filter-status'),
      filterWindow: document.getElementById('filter-window'),
      alertList: document.getElementById('alert-list'),
      locationPinsList: document.getElementById('location-pins-list'),

      opticalMjpeg: document.getElementById('optical-mjpeg'),
      camStreamStatus: document.getElementById('cam-stream-status'),
      camUrlInput: document.getElementById('cam-url-input'),
      btnCamSet: document.getElementById('btn-cam-set'),
      camErrorMsg: document.getElementById('cam-error-msg'),
      camMeta: document.getElementById('cam-meta'),
      btnCamRotate: document.getElementById('btn-cam-rotate'),
      btnCamRes: document.getElementById('btn-cam-res'),
      btnFlashToggle: document.getElementById('btn-flash-toggle'),
      chkBoxes: document.getElementById('chk-boxes'),
      chkLabels: document.getElementById('chk-labels'),
      chkConf: document.getElementById('chk-conf'),

      irHumanCount: document.getElementById('ir-human-count'),
      btnPaletteToggle: document.getElementById('btn-palette-toggle'),
      legendBar: document.getElementById('legend-bar'),
      legendMin: document.getElementById('legend-min'),
      legendMax: document.getElementById('legend-max'),
      tempMin: document.getElementById('temp-min'),
      tempCenter: document.getElementById('temp-center'),
      tempMax: document.getElementById('temp-max'),

      mapPanelHost: document.getElementById('map-panel-host'),
      viewOverview: document.getElementById('view-OVERVIEW'),
      mapFullSlot: document.getElementById('map-full-slot'),
      mapCursorCoords: document.getElementById('map-cursor-coords'),
      mapHumanSummary: document.getElementById('map-human-summary'),
      chkOfflineTiles: document.getElementById('chk-offline-tiles'),
      btnMapLayer: document.getElementById('btn-map-layer'),
      btnMapRecenter: document.getElementById('btn-map-recenter'),

      btnCoordFormat: document.getElementById('btn-coord-format'),
      btnCopyLkl: document.getElementById('btn-copy-lkl'),
      lklBody: document.getElementById('lkl-body'),
      detailContent: document.getElementById('detail-content'),
      timelineList: document.getElementById('timeline-list'),
      statsContent: document.getElementById('stats-content'),
      btnSummaryModal: document.getElementById('btn-summary-modal'),
      btnExportCsv: document.getElementById('btn-export-csv'),
      btnExportGeojson: document.getElementById('btn-export-geojson'),
      btnExportZip: document.getElementById('btn-export-zip'),

      summaryModal: document.getElementById('summary-modal'),
      summaryBody: document.getElementById('summary-body'),
      btnPrintSummary: document.getElementById('btn-print-summary'),
      btnCloseSummary: document.getElementById('btn-close-summary'),
    };

    const savedServer = localStorage.getItem(LS_SERVER_KEY);
    if (savedServer) this.el.wsUrlInput.value = savedServer;

    this.optical = new OpticalFeedRenderer(document.getElementById('optical-canvas'));
    this.thermal = new ThermalMatrixRenderer(document.getElementById('thermal-canvas'));
    this.map = new GeoMapController('leaflet-map', 'grid-fallback-canvas', {
      onSelectDetection: (id) => {
        this.switchView('ALERTS');
        this.ui.set({ selectedDetectionId: id });
      },
      onCursorMove: (lat, lon) => {
        this.el.mapCursorCoords.textContent = `Cursor: ${formatCoords(lat, lon, this.ui.state.coordFormat)}`;
      },
    });

    this.wsBridge = new Esp32WebSocketBridge({
      onFrame: (f) => this.handleFrame(f),
      onAlertsSync: (p) => this.live.update({ alerts: p.alerts || [], timeline: p.timeline || [] }),
      onActionError: (msg) => alert(`Action rejected: ${msg}`),
      onStatusChange: (s) => this.handleWsStatus(s),
    });

    this.el.legendBar.style.background = this.thermal.getLegendGradientCss();
    this.bindEvents();
    this.live.subscribe(() => this.renderAll());
    this.ui.subscribe(() => this.renderAll());

    this.startClock();
    this.initBrowserGeolocation();
    this.loadMissionList();
    this.connectEndpoint();
    this.loop();
  }

  switchView(viewName) {
    this.ui.set({ activeView: viewName });
    document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === viewName));
    document.querySelectorAll('.view-pane').forEach((p) => p.classList.toggle('active', p.id === `view-${viewName}`));

    // Reparent the live Leaflet map panel cleanly between Overview and Map & Locations
    if (viewName === 'MAP') {
      this.el.mapFullSlot.appendChild(this.el.mapPanelHost);
    } else if (viewName === 'OVERVIEW') {
      this.el.viewOverview.appendChild(this.el.mapPanelHost);
    }
    setTimeout(() => this.map.map?.invalidateSize(), 60);
  }

  bindEvents() {
    document.querySelectorAll('.nav-item').forEach((btn) => {
      btn.addEventListener('click', () => this.switchView(btn.dataset.view));
    });

    this.el.wsUrlInput.addEventListener('input', () => {
      localStorage.setItem(LS_SERVER_KEY, this.el.wsUrlInput.value.trim());
    });

    this.el.btnWsConnect.addEventListener('click', () => {
      this.stopReplay();
      localStorage.setItem(LS_SERVER_KEY, this.el.wsUrlInput.value.trim());
      if (this.wsBridge.connected || this.live.state.sessionMode === 'Live') {
        this.wsBridge.disconnect();
        this.handleWsStatus('OFFLINE');
      } else {
        this.connectEndpoint();
      }
    });

    this.el.btnSimToggle.addEventListener('click', () => {
      this.stopReplay();
      this.wsBridge.disconnect();
      if (this.live.state.sessionMode === 'Simulated') {
        this.live.update({ sessionMode: 'Disconnected', thermalMatrix: null, detections: [] });
      } else {
        const bg = this.live.state.browserGps;
        if (bg.lat != null && bg.lon != null) this.simulator.setOrigin(bg.lat, bg.lon, 0.0);
        this.live.update({ sessionMode: 'Simulated', mission: { id: 'SIM', name: 'SIMULATED TRAINING', startedAtMs: Date.now() } });
      }
    });

    this.el.btnTelegramTest.addEventListener('click', () => {
      const ok = this.wsBridge.sendCommand({ cmd: 'TEST_TELEGRAM' });
      if (!ok) alert('Connect to your backend server/tunnel URL first to send a Telegram test.');
    });

    this.el.btnReplayToggle.addEventListener('click', () => {
      if (this.live.state.sessionMode === 'Replay') this.stopReplay();
      else if (this.el.replaySelect.value) this.startReplay(this.el.replaySelect.value);
    });

    this.el.chkBoxes.addEventListener('change', (e) => this.ui.set({ showBoxes: e.target.checked }));
    this.el.chkLabels.addEventListener('change', (e) => this.ui.set({ showLabels: e.target.checked }));
    this.el.chkConf.addEventListener('change', (e) => this.ui.set({ showConf: e.target.checked }));

    this.camRotation = 0;
    this.el.btnCamRotate.addEventListener('click', () => {
      this.camRotation = (this.camRotation + 90) % 360;
      this.el.btnCamRotate.textContent = `Rotate: ${this.camRotation}°`;
      this.wsBridge.sendCommand({ cmd: 'SET_CAM_ROTATION', deg: this.camRotation });
    });

    this.camScale = 2;
    this.el.btnCamRes.addEventListener('click', () => {
      this.camScale = this.camScale === 2 ? 1 : 2;
      this.el.btnCamRes.textContent = this.camScale === 2 ? 'Res: 2× HD' : 'Res: Native';
      this.wsBridge.sendCommand({ cmd: 'SET_CAM_SCALE', scale: this.camScale });
    });

    this.el.btnFlashToggle.addEventListener('click', () => {
      const next = !this.ui.state.flashOn;
      this.ui.set({ flashOn: next });
      this.el.btnFlashToggle.textContent = next ? 'Flash: On' : 'Flash: Off';
      this.wsBridge.sendCommand(next ? 'FLASH_ON' : 'FLASH_OFF');
    });

    this.el.btnCamSet.addEventListener('click', () => {
      let raw = this.el.camUrlInput.value.trim();
      this.el.camErrorMsg.textContent = '';
      if (!raw) {
        this.el.camErrorMsg.textContent = 'Enter a camera IP or URL.';
        return;
      }
      if (!/^https?:\/\//i.test(raw)) {
        raw = raw.includes(':') ? `http://${raw}/stream` : `http://${raw}:81/stream`;
        this.el.camUrlInput.value = raw;
      }
      try {
        new URL(raw);
      } catch {
        this.el.camErrorMsg.textContent = 'Invalid URL format.';
        return;
      }
      this.wsBridge.sendCommand({ cmd: 'SET_CAM_URL', url: raw });
    });

    this.el.opticalMjpeg.addEventListener('load', () => {
      this.mjpegLoaded = true;
      this.el.opticalMjpeg.classList.add('visible');
      this.el.camErrorMsg.textContent = '';
    });

    this.el.opticalMjpeg.addEventListener('error', () => {
      this.mjpegLoaded = false;
      this.el.opticalMjpeg.classList.remove('visible');
      if (this.activeCamUrl) this.el.camErrorMsg.textContent = 'Stream unreachable';
    });

    this.el.btnPaletteToggle.addEventListener('click', () => {
      const order = ['RAINBOW', 'INFERNO', 'IRON'];
      const labels = { RAINBOW: 'Blue–Red', INFERNO: 'Inferno', IRON: 'Iron' };
      const next = order[(order.indexOf(this.ui.state.thermalPalette) + 1) % order.length];
      this.thermal.setPalette(next);
      this.el.legendBar.style.background = this.thermal.getLegendGradientCss();
      this.el.btnPaletteToggle.textContent = `Palette: ${labels[next]}`;
      this.ui.set({ thermalPalette: next });
    });

    this.el.chkOfflineTiles.addEventListener('change', (e) => this.map.setOfflineMode(e.target.checked));

    this.el.btnMapLayer.addEventListener('click', () => {
      const next = this.map.mode === 'TILES' ? 'GRID' : 'TILES';
      this.map.setMode(next);
      this.el.btnMapLayer.textContent = `Layer: ${next === 'TILES' ? 'Map' : 'Grid'}`;
    });

    this.el.btnMapRecenter.addEventListener('click', () => this.map.recenter());
    this.el.filterSev.addEventListener('change', (e) => this.ui.set({ severityFilter: e.target.value }));
    this.el.filterStatus.addEventListener('change', (e) => this.ui.set({ statusFilter: e.target.value }));
    this.el.filterWindow.addEventListener('change', (e) => this.ui.set({ timeWindowMin: Number(e.target.value) }));

    this.el.btnCoordFormat.addEventListener('click', () => {
      const next = this.ui.state.coordFormat === 'DD' ? 'DMS' : 'DD';
      this.el.btnCoordFormat.textContent = next;
      this.ui.set({ coordFormat: next });
    });

    this.el.btnCopyLkl.addEventListener('click', () => {
      const lkl = this.getLastKnownCriticalOrHigh();
      if (lkl && lkl.lat != null && lkl.lon != null) {
        navigator.clipboard?.writeText(formatCoords(lkl.lat, lkl.lon, this.ui.state.coordFormat));
      }
    });

    this.el.btnMuteToggle.addEventListener('click', () => {
      const muted = !this.ui.state.soundMuted;
      this.ui.set({ soundMuted: muted });
      this.el.btnMuteToggle.textContent = muted ? 'Sound: Muted' : 'Sound: On';
    });

    this.el.btnPulseToggle.addEventListener('click', () => {
      const pulse = !this.ui.state.pulseEnabled;
      this.ui.set({ pulseEnabled: pulse });
      this.el.btnPulseToggle.textContent = pulse ? 'Pulse: On' : 'Pulse: Off';
    });

    this.el.btnBannerAck.addEventListener('click', () => {
      const top = this.getTopBannerAlert();
      if (top) this.sendAlertAction(top.detection_id, 'Acknowledged', 'Acknowledged from alert banner');
    });

    this.el.btnBannerView.addEventListener('click', () => {
      const top = this.getTopBannerAlert();
      if (top) {
        this.switchView('ALERTS');
        this.ui.set({ selectedDetectionId: top.detection_id });
      }
    });

    this.el.btnExportCsv.addEventListener('click', () => this.downloadExport('csv'));
    this.el.btnExportGeojson.addEventListener('click', () => this.downloadExport('geojson'));
    this.el.btnExportZip.addEventListener('click', () => this.downloadExport('zip'));

    this.el.btnSummaryModal.addEventListener('click', () => {
      this.renderSummaryModal();
      this.el.summaryModal.classList.remove('hidden');
    });
    this.el.btnCloseSummary.addEventListener('click', () => this.el.summaryModal.classList.add('hidden'));
    this.el.btnPrintSummary.addEventListener('click', () => window.print());
  }

  connectEndpoint() {
    const url = this.el.wsUrlInput.value.trim();
    if (url) {
      this.wsBridge.connect(url);
      this.loadMissionList();
    }
  }

  handleWsStatus(status) {
    if (this.live.state.sessionMode === 'Replay' || this.live.state.sessionMode === 'Simulated') return;
    if (status === 'ONLINE') {
      this.el.btnWsConnect.textContent = 'Disconnect';
      const bg = this.live.state.browserGps;
      if (bg.lat != null && bg.lon != null) {
        this.wsBridge.sendCommand({ cmd: 'SET_OPERATOR_GPS', lat: bg.lat, lon: bg.lon, accuracy_m: bg.accuracy_m || 25 });
      }
      this.live.update({ sessionMode: 'Live', wsStatus: 'ONLINE' });
    } else if (status === 'CONNECTING') {
      this.el.btnWsConnect.textContent = 'Connecting…';
      this.live.update({ wsStatus: 'CONNECTING' });
    } else {
      this.el.btnWsConnect.textContent = 'Connect';
      this.live.update({ sessionMode: 'Disconnected', wsStatus: status });
    }
  }

  handleFrame(frame) {
    this.frameCount++;
    const now = Date.now();
    const baseApi = apiBaseFromServerUrl(this.el.wsUrlInput.value);
    const displayCamUrl = frame.camProxyPath ? `${baseApi}${frame.camProxyPath}` : frame.camProxyUrl || frame.camUrl;
    const camNowConnected = Boolean(frame.sensorHealth?.esp32_cam?.connected);

    if (displayCamUrl && (this.activeCamUrl !== displayCamUrl || (camNowConnected && !this.mjpegLoaded && !this._reloadingCam))) {
      this._reloadingCam = true;
      setTimeout(() => { this._reloadingCam = false; }, 2500);
      this.activeCamUrl = displayCamUrl;
      this.mjpegLoaded = false;
      this.el.opticalMjpeg.src = `${displayCamUrl}?t=${Date.now()}`;
      if (!this.el.camUrlInput.value && frame.camUrl) this.el.camUrlInput.value = frame.camUrl;
    }

    const segments = this.live.state.flightSegments;
    const uav = frame.uavTelemetry || this.live.state.uavTelemetry;
    if (uav && uav.lat != null && uav.lon != null) {
      uav.lastFixMs = now;
      const curSeg = segments[segments.length - 1];
      const lastPt = curSeg[curSeg.length - 1];
      if (!lastPt || lastPt[0] !== uav.lat || lastPt[1] !== uav.lon) curSeg.push([uav.lat, uav.lon]);
    } else if (segments[segments.length - 1].length > 0) {
      segments.push([]);
    }

    const mission = frame.mission
      ? { id: frame.mission.id, name: frame.mission.name, startedAtMs: this.live.state.mission.startedAtMs || now }
      : this.live.state.mission;

    this.live.update({
      sessionMode: this.live.state.sessionMode === 'Simulated' ? 'Simulated' : 'Live',
      lastPacketMs: now,
      latencyMs: frame.latencyMs,
      mission,
      camUrl: frame.camUrl,
      thermalMatrix: frame.matrix,
      thermalStats: { min: frame.min ?? null, max: frame.max ?? null, center: frame.center ?? null, tsUtc: new Date(frame.timestamp || now).toISOString() },
      thermalBlobs: frame.thermalBlobs || [],
      detections: frame.targets || [],
      aiStatus: frame.aiStatus || this.live.state.aiStatus,
      uavTelemetry: uav,
      sensorHealth: frame.sensorHealth || this.live.state.sensorHealth,
      alerts: frame.alerts || this.live.state.alerts,
      timeline: frame.timeline || this.live.state.timeline,
      flightSegments: segments,
    });
  }

  initBrowserGeolocation() {
    if (!('geolocation' in navigator) || !window.isSecureContext) {
      this.live.update({
        browserGps: { lat: null, lon: null, accuracy_m: null, status: 'ERROR', error: 'Unavailable (requires localhost/HTTPS)' },
      });
      return;
    }

    const onSuccess = (pos) => {
      const { latitude, longitude, accuracy } = pos.coords;
      this.live.update({
        browserGps: { lat: latitude, lon: longitude, accuracy_m: Math.round(accuracy), status: 'OK', error: null },
      });
      this.map.updateBrowserGps(latitude, longitude);
      this.wsBridge.sendCommand({ cmd: 'SET_OPERATOR_GPS', lat: latitude, lon: longitude, accuracy_m: Math.round(accuracy) });
    };

    const onErr = (err) => {
      this.live.update({
        browserGps: { lat: null, lon: null, accuracy_m: null, status: 'ERROR', error: err?.message || 'Permission denied / unavailable' },
      });
    };

    navigator.geolocation.getCurrentPosition(onSuccess, onErr, { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 });
    navigator.geolocation.watchPosition(onSuccess, onErr, { enableHighAccuracy: false, timeout: 15000, maximumAge: 60000 });
  }

  async loadMissionList() {
    try {
      const resp = await fetch(`${apiBaseFromServerUrl(this.el.wsUrlInput.value)}/api/missions`);
      if (!resp.ok) return;
      const data = await resp.json();
      const sel = this.el.replaySelect;
      sel.innerHTML = `<option value="">Replay session…</option>`;
      for (const m of data.missions || []) {
        const opt = document.createElement('option');
        opt.value = m.id;
        opt.textContent = `${m.id} (${m.started_at_utc.slice(11, 19)}Z)`;
        sel.appendChild(opt);
      }
    } catch {}
  }

  async startReplay(missionId) {
    this.wsBridge.disconnect();
    try {
      const resp = await fetch(`${apiBaseFromServerUrl(this.el.wsUrlInput.value)}/api/missions/${missionId}/replay`);
      if (!resp.ok) return;
      const data = await resp.json();
      const telemetry = data.telemetry || [];
      let idx = 0;

      this.live.update({
        sessionMode: 'Replay',
        mission: { id: missionId, name: `REPLAY: ${missionId}`, startedAtMs: Date.now() },
        alerts: data.alerts || [],
        timeline: data.timeline || [],
      });
      this.el.btnReplayToggle.textContent = 'Stop Replay';

      const step = () => {
        if (this.live.state.sessionMode !== 'Replay') return;
        if (idx >= telemetry.length) { this.stopReplay(); return; }
        const rec = telemetry[idx++];
        this.live.update({
          uavTelemetry: rec.uav || {},
          thermalStats: { min: rec.min_temp, max: rec.max_temp, center: rec.center_temp, tsUtc: rec.ts_utc },
        });
        const speed = Number(this.el.replaySpeed.value || 1);
        this.replayTimer = setTimeout(step, Math.max(100, 1000 / speed));
      };
      step();
    } catch {
      this.stopReplay();
    }
  }

  stopReplay() {
    if (this.replayTimer) { clearTimeout(this.replayTimer); this.replayTimer = null; }
    this.el.btnReplayToggle.textContent = 'Replay';
    if (this.live.state.sessionMode === 'Replay') this.live.update({ sessionMode: 'Disconnected' });
  }

  sendAlertAction(detectionId, newStatus, note = '', feedback = null) {
    this.wsBridge.sendCommand({ cmd: 'ALERT_ACTION', detection_id: detectionId, new_status: newStatus, operator: 'Operator', note, feedback });
  }

  downloadExport(fmt) {
    const mid = this.live.state.mission.id;
    if (!mid) { alert('No active or replayed mission to export.'); return; }
    window.open(`${apiBaseFromServerUrl(this.el.wsUrlInput.value)}/api/missions/${mid}/export/${fmt}`, '_blank');
  }

  getFilteredAlerts() {
    const { alerts } = this.live.state;
    const { severityFilter, statusFilter, timeWindowMin } = this.ui.state;
    const cutoff = timeWindowMin > 0 ? Date.now() - timeWindowMin * 60000 : 0;

    return alerts
      .filter((a) => {
        if (severityFilter !== 'ALL' && a.severity !== severityFilter) return false;
        if (statusFilter !== 'ALL' && a.status !== statusFilter) return false;
        if (cutoff > 0 && Date.parse(a.ts_utc) < cutoff) return false;
        return true;
      })
      .sort((a, b) => {
        const aPin = a.severity === 'Critical' && a.status !== 'Resolved' && a.status !== 'Dismissed' ? 0 : 1;
        const bPin = b.severity === 'Critical' && b.status !== 'Resolved' && b.status !== 'Dismissed' ? 0 : 1;
        if (aPin !== bPin) return aPin - bPin;
        const so = (SEV_ORDER[a.severity] ?? 9) - (SEV_ORDER[b.severity] ?? 9);
        if (so !== 0) return so;
        return Date.parse(b.ts_utc) - Date.parse(a.ts_utc);
      });
  }

  getTopBannerAlert() {
    return this.live.state.alerts.find((a) => (a.severity === 'Critical' || a.severity === 'High') && a.status === 'New');
  }

  getLastKnownCriticalOrHigh() {
    return this.live.state.alerts.find(
      (a) => (a.severity === 'Critical' || a.severity === 'High') && a.status !== 'Resolved' && a.status !== 'Dismissed'
    );
  }

  renderAll() {
    const s = this.live.state;
    const u = this.ui.state;

    this.el.sessionPill.textContent = s.sessionMode.toUpperCase();
    this.el.sessionPill.className = `session-pill ${s.sessionMode.toLowerCase()}`;
    this.el.missionName.textContent = s.mission.name;

    const pktAge = s.lastPacketMs ? `${Math.round((Date.now() - s.lastPacketMs) / 1000)}s` : '—';
    const metSec = s.mission.startedAtMs ? Math.max(0, Math.floor((Date.now() - s.mission.startedAtMs) / 1000)) : 0;
    const metStr = new Date(metSec * 1000).toISOString().slice(11, 19);
    this.el.missionMet.textContent = `MET ${metStr} · FPS ${s.fps.toFixed(1)} · Packet age: ${pktAge}`;

    const uav = s.uavTelemetry;
    this.el.chipBattery.textContent = uav.battery_pct != null ? `BAT: ${uav.battery_pct}%` : 'BAT: Unavailable';
    this.el.chipLink.textContent = s.sessionMode === 'Live' ? `LINK: Live (${s.latencyMs ?? '—'} ms)` : `LINK: ${s.sessionMode}`;
    this.el.chipLink.className = `chip ${s.sessionMode === 'Live' ? 'ok' : 'warn'}`;
    this.el.chipGps.textContent = uav.lat != null ? `GPS: ${uav.fix_type || 'Fix'}` : 'GPS: No fix';
    this.el.chipAi.textContent = s.aiStatus.loaded ? `AI: ${s.aiStatus.model_name} (${s.aiStatus.inference_ms ?? 0}ms)` : 'AI: Thermal-only';
    this.el.chipAi.className = `chip ${s.aiStatus.loaded ? 'ok' : 'warn'}`;

    const dets = s.detections || [];
    const confirmedHumans = dets.filter((d) => d.severity === 'Critical' || d.severity === 'High').length;
    const thermalCandidates = dets.filter((d) => d.severity === 'Medium').length;
    const totalHumans = confirmedHumans + thermalCandidates;
    const humanLabel =
      totalHumans === 0
        ? 'Est. Humans: 0'
        : confirmedHumans > 0 && thermalCandidates > 0
        ? `Est. Humans: ${totalHumans} (${confirmedHumans} conf, ${thermalCandidates} ir)`
        : `Est. Humans: ${totalHumans}`;

    this.el.chipHumans.textContent = humanLabel;
    this.el.chipHumans.className = `chip ${confirmedHumans > 0 ? 'err' : thermalCandidates > 0 ? 'warn' : ''}`;
    this.el.irHumanCount.textContent = humanLabel;
    this.el.irHumanCount.className = `status-pill ${totalHumans > 0 ? 'live' : ''}`;

    const activeLat = uav.lat ?? s.browserGps.lat;
    const activeLon = uav.lon ?? s.browserGps.lon;
    const locText = activeLat != null ? formatCoords(activeLat, activeLon, u.coordFormat) : 'No GPS fix';
    this.el.mapHumanSummary.textContent = `${humanLabel} · ${locText}`;
    this.el.mapHumanSummary.className = `status-pill ${totalHumans > 0 ? 'live' : ''}`;

    // Left Sidebar Situational Summary & Nav Badges
    this.el.sideHumans.textContent = `${totalHumans} (${confirmedHumans} RGB+IR, ${thermalCandidates} IR)`;
    this.el.sideLocation.textContent = locText;
    const mapLinkKey = activeLat != null ? `${activeLat.toFixed(6)},${activeLon.toFixed(6)}` : 'none';
    if (this.lastSideMapKey !== mapLinkKey) {
      this.lastSideMapKey = mapLinkKey;
      this.el.sideMapLink.innerHTML =
        activeLat != null
          ? `<a href="https://www.google.com/maps?q=${activeLat},${activeLon}" target="_blank" rel="noopener">Open Google Maps ↗</a>`
          : 'Unavailable';
    }
    this.el.sideServerLink.textContent = s.sessionMode === 'Live' ? `${this.el.wsUrlInput.value.trim()} (${s.latencyMs ?? '—'} ms)` : s.sessionMode;

    const camH = s.sensorHealth.esp32_cam;
    const amgH = s.sensorHealth.esp32_s3;
    const sensorCount = (camH.connected ? 1 : 0) + (amgH.connected ? 1 : 0);
    const pinCount = s.alerts.filter((a) => a.lat != null && a.lon != null).length;
    this.el.navBadgeLive.textContent = s.sessionMode.toUpperCase();
    this.el.navBadgePins.textContent = `${pinCount} pins`;
    this.el.navBadgeAlerts.textContent = String(s.alerts.length);
    this.el.navBadgeSensors.textContent = `${sensorCount}/2`;
    this.el.navBadgeTimeline.textContent = String(s.timeline.length);

    // Banner
    const bannerAlert = this.getTopBannerAlert();
    if (bannerAlert) {
      this.el.alertBanner.classList.remove('hidden', 'high', 'pulse');
      if (bannerAlert.severity === 'High') this.el.alertBanner.classList.add('high');
      if (u.pulseEnabled && this.lastBannerCriticalId !== bannerAlert.detection_id) {
        this.el.alertBanner.classList.add('pulse');
        this.lastBannerCriticalId = bannerAlert.detection_id;
      }
      this.el.bannerSevBadge.textContent = `${SEV_ICONS[bannerAlert.severity]} ${bannerAlert.severity.toUpperCase()}`;
      this.el.bannerSevBadge.className = `sev-badge ${bannerAlert.severity}`;
      this.el.bannerText.textContent = `${bannerAlert.detection_id} · ${bannerAlert.category} · ${
        bannerAlert.temp_c != null ? bannerAlert.temp_c.toFixed(1) + '°C' : '—'
      }`;
    } else {
      this.el.alertBanner.classList.add('hidden');
    }

    // Sensors View
    this.el.gpsOriginTag.textContent = uav.lat != null ? 'Source: UAV Telemetry' : 'No UAV GPS';
    this.el.uavBattery.textContent = uav.battery_pct != null ? `${uav.battery_pct}% (${uav.battery_v ?? '—'}V)` : 'Unavailable';
    this.el.uavLink.textContent = uav.rssi_dbm != null ? `${uav.rssi_dbm} dBm (${pktAge})` : s.sessionMode === 'Live' ? `Live (${pktAge})` : 'Offline';
    this.el.uavGps.textContent = uav.lat != null ? `${formatCoords(uav.lat, uav.lon, u.coordFormat)} (${uav.satellites ?? '?'} sat)` : 'No fix';
    this.el.uavAlt.textContent = uav.alt_agl_m != null ? `${uav.alt_agl_m.toFixed(1)} m` : 'Unavailable';
    this.el.uavKinematics.textContent = uav.speed_mps != null || uav.heading_deg != null ? `${uav.speed_mps ?? '—'} m/s · ${uav.heading_deg ?? '—'}°` : 'Unavailable';
    this.el.browserGpsStatus.textContent =
      s.browserGps.status === 'OK' ? `${formatCoords(s.browserGps.lat, s.browserGps.lon, u.coordFormat)} (±${s.browserGps.accuracy_m}m)` : s.browserGps.error || 'Acquiring…';
    this.el.healthCam.textContent = camH.connected ? `Connected (${ageString(camH.last_frame_utc)})` : camH.error || 'Disconnected';
    this.el.healthAmg.textContent = amgH.connected ? `Connected (${ageString(amgH.last_frame_utc)})` : amgH.error || 'Disconnected';
    this.el.healthAi.textContent = s.aiStatus.loaded
      ? `${s.aiStatus.model_name} (${s.aiStatus.model_version}) · ${s.aiStatus.inference_ms ?? 0} ms`
      : `Thermal-only (${s.aiStatus.error || 'Model not loaded'})`;

    this.el.btnFlashToggle.classList.toggle('hidden', uav.flash_supported === false);

    // Feeds
    const mjpegHasPixels = this.mjpegLoaded || this.el.opticalMjpeg.naturalWidth > 0;
    if (mjpegHasPixels && !this.el.opticalMjpeg.classList.contains('visible')) this.el.opticalMjpeg.classList.add('visible');
    const liveMjpeg = Boolean((s.camUrl || this.activeCamUrl) && mjpegHasPixels && s.sessionMode === 'Live');
    this.el.camStreamStatus.textContent = liveMjpeg ? 'Live RGB' : 'Offline';
    this.el.camStreamStatus.className = `status-pill ${liveMjpeg ? 'live' : ''}`;
    const resW = this.el.opticalMjpeg.naturalWidth || camH.width;
    const resH = this.el.opticalMjpeg.naturalHeight || camH.height;
    const resLabel = resW && resH ? `${resW}×${resH}` : '—';
    this.el.camMeta.textContent = `${resLabel} · ${camH.last_frame_utc ? camH.last_frame_utc.slice(11, 19) + 'Z' : '—'}`;
    this.optical.render({ liveMjpeg, targets: dets, showBoxes: u.showBoxes, showLabels: u.showLabels, showConf: u.showConf });

    const tStats = this.thermal.render(s.thermalMatrix, s.thermalBlobs);
    const minT = s.thermalStats.min ?? tStats?.minTemp;
    const ctrT = s.thermalStats.center ?? tStats?.centerTemp;
    const maxT = s.thermalStats.max ?? tStats?.maxTemp;
    this.el.tempMin.textContent = minT != null ? `${minT.toFixed(1)} °C` : '— °C';
    this.el.tempCenter.textContent = ctrT != null ? `${ctrT.toFixed(1)} °C` : '— °C';
    this.el.tempMax.textContent = maxT != null ? `${maxT.toFixed(1)} °C` : '— °C';
    this.el.legendMin.textContent = minT != null ? `${minT.toFixed(1)} °C` : '— °C';
    this.el.legendMax.textContent = maxT != null ? `${maxT.toFixed(1)} °C` : '— °C';
    this.el.sideTemp.textContent = maxT != null ? `${maxT.toFixed(1)} / ${minT != null ? minT.toFixed(1) : '—'} °C` : '— / — °C';

    if (uav.lat != null && uav.lon != null) {
      const fixAgeSec = uav.lastFixMs ? Math.round((Date.now() - uav.lastFixMs) / 1000) : 0;
      this.map.updateUavPosition(uav.lat, uav.lon, uav.heading_deg || 0, fixAgeSec > 5, fixAgeSec);
    }
    this.map.updateFlightSegments(s.flightSegments);
    const lkl = this.getLastKnownCriticalOrHigh();
    this.map.syncAlerts(s.alerts, lkl?.detection_id || null);

    const alertsKey =
      s.alerts.map((a) => `${a.detection_id}:${a.status}:${a.sighting_count}:${a.temp_c}`).join('|') +
      `::${u.selectedDetectionId}:${u.severityFilter}:${u.statusFilter}:${u.timeWindowMin}:${u.coordFormat}:${u.activeView}`;
    if (alertsKey !== this.lastAlertsDomKey) {
      this.lastAlertsDomKey = alertsKey;
      this.renderAlertQueue();
      this.renderLastKnownLocation(lkl);
      this.renderDetailTab();
      this.renderLocationPinsList();
      this.renderTimelineTab();
      this.renderStatsTab();
    }
  }

  renderLocationPinsList() {
    const pinned = this.live.state.alerts.filter((a) => a.lat != null && a.lon != null);
    if (pinned.length === 0) {
      this.el.locationPinsList.innerHTML = `<div class="empty-state">No geolocated detections yet.</div>`;
      return;
    }
    this.el.locationPinsList.innerHTML = pinned
      .map(
        (a) => `
      <div class="pin-card" data-id="${a.detection_id}" data-lat="${a.lat}" data-lon="${a.lon}">
        <div style="display:flex;justify-content:space-between;font-weight:700;">
          <span>${SEV_ICONS[a.severity]} ${a.detection_id}</span>
          <span>${a.temp_c != null ? a.temp_c.toFixed(1) + '°C' : '—'}</span>
        </div>
        <div style="color:var(--text-secondary);margin-top:2px;">${a.category}</div>
        <div style="margin-top:2px;">${formatCoords(a.lat, a.lon, this.ui.state.coordFormat)}</div>
        <div style="color:var(--text-muted);font-size:10px;">Sightings: ${a.sighting_count || 1} · ${new Date(a.ts_utc).toLocaleString()}</div>
      </div>`
      )
      .join('');
    this.el.locationPinsList.querySelectorAll('.pin-card').forEach((card) => {
      card.addEventListener('click', () => {
        this.map.centerOn(Number(card.dataset.lat), Number(card.dataset.lon), 17);
        this.ui.set({ selectedDetectionId: card.dataset.id });
      });
    });
  }

  renderAlertQueue() {
    const alerts = this.live.state.alerts;
    const counts = { Critical: 0, High: 0, Medium: 0, Low: 0 };
    for (const a of alerts) if (counts[a.severity] != null) counts[a.severity]++;
    this.el.sevCounts.innerHTML = `
      <span class="cnt critical">C:${counts.Critical}</span>
      <span class="cnt high">H:${counts.High}</span>
      <span class="cnt medium">M:${counts.Medium}</span>
      <span class="cnt low">L:${counts.Low}</span>`;

    const filtered = this.getFilteredAlerts();
    if (filtered.length === 0) {
      this.el.alertList.innerHTML = `<div class="empty-state">No alerts match the current filters.</div>`;
      return;
    }

    this.el.alertList.innerHTML = filtered
      .map(
        (a) => `
      <div class="alert-row ${a.severity} ${this.ui.state.selectedDetectionId === a.detection_id ? 'selected' : ''}" data-id="${a.detection_id}">
        <div class="alert-row-top">
          <span class="sev-badge ${a.severity}">${SEV_ICONS[a.severity]} ${a.severity}</span>
          <span class="tabular">${a.detection_id} · ${ageString(a.ts_utc)}</span>
        </div>
        <div class="alert-row-sub">
          <span>${a.category}</span>
          <span class="tabular">${Math.round((a.evidence?.combined_score || 0) * 100)}% · ${a.status}</span>
        </div>
      </div>`
      )
      .join('');

    this.el.alertList.querySelectorAll('.alert-row').forEach((row) => {
      row.addEventListener('click', () => {
        this.ui.set({ selectedDetectionId: row.dataset.id });
        const target = this.live.state.alerts.find((a) => a.detection_id === row.dataset.id);
        if (target && target.lat != null && target.lon != null) this.map.centerOn(target.lat, target.lon, 17);
      });
    });
  }

  renderLastKnownLocation(lkl) {
    if (!lkl) {
      this.el.lklBody.innerHTML = `<div class="empty-state">No unresolved Critical or High detections.</div>`;
      return;
    }
    const baseApi = apiBaseFromServerUrl(this.el.wsUrlInput.value);
    const thumb = lkl.rgb_snapshot
      ? `${baseApi}/snapshots/${lkl.rgb_snapshot.split(/[/\\]/).pop()}`
      : lkl.thermal_snapshot
      ? `${baseApi}/snapshots/${lkl.thermal_snapshot.split(/[/\\]/).pop()}`
      : '';

    this.el.lklBody.innerHTML = `
      <div class="lkl-card">
        <div class="tabular">
          <div style="font-size:10px;color:var(--text-muted);text-transform:uppercase;">Estimated location of detection</div>
          <div style="font-weight:700;font-size:11px;margin:2px 0;">${formatCoords(lkl.lat, lkl.lon, this.ui.state.coordFormat)}</div>
          <div style="font-size:10px;color:var(--text-secondary);">
            ${lkl.detection_id} · ${lkl.status}<br/>
            Sightings: ${lkl.sighting_count || 1} · ${lkl.temp_c != null ? lkl.temp_c.toFixed(1) + '°C' : '—'}
          </div>
        </div>
        ${thumb ? `<img class="lkl-thumb" src="${thumb}" alt="Detection snapshot" />` : `<div class="lkl-thumb"></div>`}
      </div>`;
  }

  renderDetailTab() {
    const id = this.ui.state.selectedDetectionId;
    const d = this.live.state.alerts.find((a) => a.detection_id === id);
    if (!d) {
      this.el.detailContent.innerHTML = `<div class="empty-state">Select a detection to view evidence, snapshots, and action controls.</div>`;
      return;
    }

    const baseApi = apiBaseFromServerUrl(this.el.wsUrlInput.value);
    const rgbSrc = d.rgb_snapshot ? `${baseApi}/snapshots/${d.rgb_snapshot.split(/[/\\]/).pop()}` : '';
    const thermSrc = d.thermal_snapshot ? `${baseApi}/snapshots/${d.thermal_snapshot.split(/[/\\]/).pop()}` : '';
    const localTime = new Date(d.ts_utc).toLocaleString();

    this.el.detailContent.innerHTML = `
      <div class="detail-section">
        <div style="display:flex;justify-content:space-between;align-items:center;">
          <strong class="tabular">${d.detection_id}</strong>
          <span class="sev-badge ${d.severity}">${SEV_ICONS[d.severity]} ${d.severity} · ${d.status}</span>
        </div>
        <div style="margin-top:4px;font-weight:600;">${d.category}</div>
        <div style="font-size:11px;color:var(--text-secondary);">Rule: ${d.rule}</div>
        <div style="font-size:11px;color:var(--text-secondary);" class="tabular">UTC: ${d.ts_utc} · Local: ${localTime}</div>
      </div>

      <div class="detail-section tabular">
        <h3>Estimated Location &amp; Temperature</h3>
        <div>Coords: <strong>${formatCoords(d.lat, d.lon, this.ui.state.coordFormat)}</strong></div>
        <div style="font-size:11px;color:var(--text-secondary);">
          Status: ${d.location_status}${d.uncertainty_m != null ? ` (±${d.uncertainty_m} m)` : ''}${d.location_reason ? ` — ${d.location_reason}` : ''}
        </div>
        <div>Temp: <strong>${d.temp_c != null ? d.temp_c.toFixed(1) + ' °C' : 'Unavailable'}</strong> (${d.temp_basis || '—'})</div>
      </div>

      <div class="detail-section tabular">
        <h3>Evidence Scores</h3>
        <div>RGB Person: <strong>${Math.round((d.evidence?.rgb_score || 0) * 100)}%</strong> · Thermal: <strong>${Math.round((d.evidence?.thermal_score || 0) * 100)}%</strong></div>
        <div>Match Quality: <strong>${Math.round((d.evidence?.match_quality || 0) * 100)}%</strong> · Combined: <strong>${Math.round((d.evidence?.combined_score || 0) * 100)}%</strong></div>
      </div>

      <div class="detail-section">
        <h3>Snapshots</h3>
        <div class="snaps-row">
          <div class="snap-box">${rgbSrc ? `<img src="${rgbSrc}" alt="RGB snapshot"/>` : '<div style="height:96px;display:flex;align-items:center;justify-content:center;color:#64748b;">No RGB</div>'}<span>RGB Optical</span></div>
          <div class="snap-box">${thermSrc ? `<img src="${thermSrc}" alt="Thermal snapshot"/>` : '<div style="height:96px;display:flex;align-items:center;justify-content:center;color:#64748b;">No Thermal</div>'}<span>AMG8833 Thermal</span></div>
        </div>
      </div>

      <div class="detail-section">
        <h3>Operator Actions</h3>
        <input id="action-note-input" class="input-ctrl" style="width:100%;" type="text" placeholder="Note / reason (required for Dismiss or Reopen)" />
        <div class="action-btns">
          <button class="btn btn-sm btn-act" data-st="Acknowledged">Acknowledge</button>
          <button class="btn btn-sm btn-act" data-st="Investigating">Investigate</button>
          <button class="btn btn-sm btn-primary btn-act" data-st="Resolved">Resolve</button>
          <button class="btn btn-sm btn-danger btn-act" data-st="Dismissed">Dismiss</button>
          <button class="btn btn-sm btn-fb" data-fb="true_positive">Mark TP</button>
          <button class="btn btn-sm btn-fb" data-fb="false_positive">Mark FP</button>
        </div>
      </div>

      <div class="detail-section">
        <h3>Status History (${d.sighting_count} sightings)</h3>
        ${(d.history || []).map((h) => `<div class="history-item tabular">${h.ts_utc.slice(11, 19)}Z · ${h.operator}: ${h.prev_status || '—'} → <strong>${h.new_status}</strong> ${h.note ? `(${h.note})` : ''}</div>`).join('')}
      </div>`;

    this.el.detailContent.querySelectorAll('.btn-act').forEach((btn) => {
      btn.addEventListener('click', () => {
        const note = document.getElementById('action-note-input')?.value || '';
        this.sendAlertAction(d.detection_id, btn.dataset.st, note);
      });
    });
    this.el.detailContent.querySelectorAll('.btn-fb').forEach((btn) => {
      btn.addEventListener('click', () => {
        const note = document.getElementById('action-note-input')?.value || `Operator marked ${btn.dataset.fb}`;
        this.sendAlertAction(d.detection_id, d.status, note, btn.dataset.fb);
      });
    });
  }

  renderTimelineTab() {
    const tl = this.live.state.timeline;
    if (tl.length === 0) {
      this.el.timelineList.innerHTML = `<div class="empty-state">No mission events recorded yet.</div>`;
      return;
    }
    this.el.timelineList.innerHTML = tl
      .map(
        (ev) => `
      <div class="timeline-item tabular" data-det="${ev.detection_id || ''}">
        <div><strong>${new Date(ev.ts_utc).toLocaleString()}</strong> (${ev.ts_utc.slice(11, 19)}Z) · ${ev.title}</div>
      </div>`
      )
      .join('');
    this.el.timelineList.querySelectorAll('.timeline-item').forEach((el) => {
      el.addEventListener('click', () => {
        if (el.dataset.det) {
          this.switchView('ALERTS');
          this.ui.set({ selectedDetectionId: el.dataset.det });
        }
      });
    });
  }

  renderStatsTab() {
    const alerts = this.live.state.alerts;
    const bySev = { Critical: 0, High: 0, Medium: 0, Low: 0 };
    const bySt = { New: 0, Acknowledged: 0, Investigating: 0, Resolved: 0, Dismissed: 0 };
    let confSum = 0;

    for (const a of alerts) {
      if (bySev[a.severity] != null) bySev[a.severity]++;
      if (bySt[a.status] != null) bySt[a.status]++;
      confSum += a.evidence?.combined_score || 0;
    }
    const avgConf = alerts.length > 0 ? `${Math.round((confSum / alerts.length) * 100)}%` : '—';

    this.el.statsContent.innerHTML = `
      <div class="kv-grid tabular" style="border:1px solid var(--border);">
        <div class="kv"><span>Total Detections</span><strong>${alerts.length}</strong></div>
        <div class="kv"><span>Avg Confidence</span><strong>${avgConf}</strong></div>
        <div class="kv"><span>Critical / High</span><strong>${bySev.Critical} / ${bySev.High}</strong></div>
        <div class="kv"><span>Medium / Low</span><strong>${bySev.Medium} / ${bySev.Low}</strong></div>
        <div class="kv"><span>Unresolved (New/Ack/Inv)</span><strong>${bySt.New + bySt.Acknowledged + bySt.Investigating}</strong></div>
        <div class="kv"><span>Search Coverage</span><strong>Unavailable (no pose model)</strong></div>
      </div>`;
  }

  renderSummaryModal() {
    const s = this.live.state;
    const alerts = s.alerts;
    this.el.summaryBody.innerHTML = `
      <p><strong>Mission:</strong> ${s.mission.name} (${s.mission.id || '—'})</p>
      <p><strong>Total Detections:</strong> ${alerts.length}</p>
      <table class="summary-table tabular">
        <thead><tr><th>ID</th><th>Time (UTC)</th><th>Severity</th><th>Category</th><th>Coords</th><th>Temp</th><th>Status</th></tr></thead>
        <tbody>
          ${alerts
            .map(
              (a) => `<tr><td>${a.detection_id}</td><td>${a.ts_utc}</td><td>${a.severity}</td><td>${a.category}</td><td>${formatCoords(a.lat, a.lon, 'DD')}</td><td>${a.temp_c != null ? a.temp_c.toFixed(1) + '°C' : '—'}</td><td>${a.status}</td></tr>`
            )
            .join('')}
        </tbody>
      </table>`;
  }

  startClock() {
    const tick = () => {
      const now = new Date();
      this.el.clockUtc.textContent = `${now.toISOString().slice(11, 19)} UTC`;
      const dayDate = now.toLocaleDateString(undefined, { weekday: 'short', year: 'numeric', month: 'short', day: 'numeric' });
      this.el.clockLocal.textContent = `${dayDate} · ${now.toTimeString().slice(0, 8)}`;
      this.el.sideDate.textContent = dayDate;
    };
    tick();
    setInterval(tick, 1000);
  }

  loop() {
    const now = performance.now();
    const elapsed = now - this.lastFpsSample;
    if (elapsed >= 500) {
      const fps = (this.frameCount / elapsed) * 1000;
      this.live.update({ fps });
      this.frameCount = 0;
      this.lastFpsSample = now;
    }

    if (this.live.state.sessionMode === 'Simulated') {
      const dt = now - this.lastSimTick;
      if (dt >= 80) {
        this.lastSimTick = now;
        this.handleFrame(this.simulator.step(dt));
      }
    }

    requestAnimationFrame(() => this.loop());
  }
}

window.addEventListener('DOMContentLoaded', () => {
  new SarConsoleApp();
});
