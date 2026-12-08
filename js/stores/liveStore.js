/**
 * Live & Replay Telemetry Data Store
 * Strictly separates raw/backend state from UI state.
 */
export class LiveStore {
  constructor() {
    this.listeners = new Set();
    this.state = {
      sessionMode: 'Disconnected', // 'Live' | 'Replay' | 'Disconnected'
      wsStatus: 'OFFLINE',
      mission: { id: null, name: 'No Active Mission', startedAtMs: null },
      lastPacketMs: null,
      fps: 0,
      latencyMs: null,
      camUrl: null,
      thermalMatrix: null,
      thermalStats: { min: null, max: null, center: null, tsUtc: null },
      thermalBlobs: [],
      detections: [],
      aiStatus: {
        loaded: false,
        mode: 'THERMAL_ONLY',
        model_name: null,
        model_version: null,
        error: 'Backend disconnected',
        inference_ms: null,
        backlog: 0,
      },
      sensorHealth: {
        esp32_s3: { connected: false, last_frame_utc: null, error: 'Disconnected' },
        esp32_cam: { connected: false, last_frame_utc: null, url: null, error: 'Disconnected' },
      },
      uavTelemetry: {
        lat: null,
        lon: null,
        alt_agl_m: null,
        heading_deg: null,
        tilt_deg: null,
        speed_mps: null,
        fix_type: null,
        satellites: null,
        hdop: null,
        battery_pct: null,
        battery_v: null,
        rssi_dbm: null,
        flash_supported: true,
        lastFixMs: null,
      },
      browserGps: {
        lat: null,
        lon: null,
        accuracy_m: null,
        status: 'ACQUIRING', // 'OK' | 'ACQUIRING' | 'ERROR'
        error: null,
      },
      flightSegments: [[]], // array of [lat, lon] arrays; broken on GPS gap
      alerts: [],
      timeline: [],
    };
  }

  subscribe(fn) {
    this.listeners.add(fn);
    return () => this.listeners.delete(fn);
  }

  emit() {
    for (const fn of this.listeners) fn(this.state);
  }

  update(partial) {
    Object.assign(this.state, partial);
    this.emit();
  }
}
