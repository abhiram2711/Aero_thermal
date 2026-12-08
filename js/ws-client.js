/**
 * Esp32WebSocketBridge
 * Connects to the AI Fusion & Persistence Server (ws://localhost:8765).
 * Preserves legacy fields and forwards additive SAR intelligence telemetry.
 */
export class Esp32WebSocketBridge {
  constructor({ onFrame, onAlertsSync, onActionError, onStatusChange }) {
    this.ws = null;
    this.url = '';
    this.onFrame = onFrame;
    this.onAlertsSync = onAlertsSync;
    this.onActionError = onActionError;
    this.onStatusChange = onStatusChange;
    this.connected = false;
  }

  connect(url) {
    this.disconnect();
    let wsUrl = url.trim();
    if (/^https:\/\//i.test(wsUrl)) wsUrl = wsUrl.replace(/^https:\/\//i, 'wss://');
    else if (/^http:\/\//i.test(wsUrl)) wsUrl = wsUrl.replace(/^http:\/\//i, 'ws://');
    this.url = wsUrl;
    this.onStatusChange('CONNECTING');

    try {
      this.ws = new WebSocket(wsUrl);

      this.ws.onopen = () => {
        this.connected = true;
        this.onStatusChange('ONLINE');
      };

      this.ws.onmessage = (event) => {
        const recvTime = performance.now();
        try {
          const payload = JSON.parse(event.data);

          if (payload.type === 'alerts_sync') {
            this.onAlertsSync?.(payload);
            return;
          }
          if (payload.type === 'action_error') {
            this.onActionError?.(payload.error || 'Action failed');
            return;
          }

          const rawDetections = payload.detections || payload.targets || [];
          const targets = rawDetections.map((d) => {
            const [x, y, w, h] = Array.isArray(d.bbox)
              ? d.bbox
              : [d.x ?? 0, d.y ?? 0, d.w ?? 0.1, d.h ?? 0.1];
            return {
              label: d.category || d.label || 'Detection',
              severity: d.severity || 'Low',
              x,
              y,
              w,
              h,
              confidence: d.confidence ?? 0,
              peakTemp: d.peakTemp ?? null,
              evidence: d.evidence || null,
            };
          });

          const latencyMs = payload.timestamp
            ? Math.max(1, Math.round(Date.now() - payload.timestamp))
            : Math.round(performance.now() - recvTime + 10);

          this.onFrame({
            camUrl: payload.cam_url || null,
            camProxyPath: payload.cam_proxy_path || null,
            camProxyUrl: payload.cam_proxy_url || null,
            matrix: payload.thermal || null,
            min: payload.min,
            max: payload.max,
            center: payload.center,
            targets,
            thermalBlobs: payload.thermal_blobs || [],
            aiStatus: payload.ai_status || null,
            uavTelemetry: payload.uav_telemetry || null,
            sensorHealth: payload.sensor_health || null,
            alerts: payload.alerts || null,
            timeline: payload.timeline || null,
            mission: payload.mission || null,
            timestamp: payload.timestamp || Date.now(),
            latencyMs,
          });
        } catch (err) {
          console.warn('[WS Bridge] Malformed telemetry frame:', err);
        }
      };

      this.ws.onerror = () => {
        this.connected = false;
        this.onStatusChange('ERROR');
      };

      this.ws.onclose = () => {
        this.connected = false;
        this.onStatusChange('OFFLINE');
      };
    } catch {
      this.connected = false;
      this.onStatusChange('ERROR');
    }
  }

  sendCommand(cmd) {
    if (this.ws && this.connected && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(typeof cmd === 'string' ? cmd : JSON.stringify(cmd));
      return true;
    }
    return false;
  }

  disconnect() {
    if (this.ws) {
      this.ws.onopen = null;
      this.ws.onmessage = null;
      this.ws.onerror = null;
      this.ws.onclose = null;
      this.ws.close();
      this.ws = null;
    }
    this.connected = false;
  }
}
