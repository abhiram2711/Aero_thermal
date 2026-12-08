/**
 * TelemetrySimulator
 * Local demo mode anchored around the user's acquired coordinates.
 */
export class TelemetrySimulator {
  constructor() {
    this.t = 0;
    this.baseLat = 12.9716;
    this.baseLon = 77.5946;
    this.baseAlt = 0.0;

    this.hotspots = [
      {
        id: 'TGT-01',
        label: 'THERMAL_ANOMALY',
        gx: 2.5,
        gy: 3.5,
        vx: 0.025,
        vy: 0.018,
        peak: 36.4,
        sigma: 1.4,
      },
      {
        id: 'TGT-02',
        label: 'HEAT_SOURCE',
        gx: 5.5,
        gy: 2.0,
        vx: -0.018,
        vy: 0.022,
        peak: 30.8,
        sigma: 1.25,
      },
    ];
  }

  setOrigin(lat, lon, alt = 0.0) {
    this.baseLat = lat;
    this.baseLon = lon;
    this.baseAlt = alt;
  }

  step(dtMs) {
    this.t += dtMs * 0.001;
    const matrix = new Float32Array(64);
    const ambient = 24.5 + Math.sin(this.t * 0.5) * 0.3;

    for (const h of this.hotspots) {
      h.gx += h.vx;
      h.gy += h.vy;
      if (h.gx < 1.0 || h.gx > 6.0) h.vx *= -1;
      if (h.gy < 1.0 || h.gy > 6.0) h.vy *= -1;
      h.currentPeak = h.peak + Math.sin(this.t * 2.1 + h.gx) * 2.2;
    }

    for (let y = 0; y < 8; y++) {
      for (let x = 0; x < 8; x++) {
        let temp = ambient + (Math.random() - 0.5) * 0.35;
        for (const h of this.hotspots) {
          const dx = x - h.gx;
          const dy = y - h.gy;
          const distSq = dx * dx + dy * dy;
          temp += (h.currentPeak - ambient) * Math.exp(-distSq / (2 * h.sigma * h.sigma));
        }
        matrix[y * 8 + x] = temp;
      }
    }

    const targets = this.hotspots.map((h) => {
      const cx = (h.gx + 0.5) / 8;
      const cy = (h.gy + 0.5) / 8;
      const w = 0.16;
      const height = 0.22;
      return {
        id: h.id,
        label: h.label,
        x: Math.max(0.02, Math.min(0.82, cx - w / 2)),
        y: Math.max(0.04, Math.min(0.74, cy - height / 2)),
        w,
        h: height,
        confidence: Math.min(0.99, 0.84 + (h.currentPeak - 30) * 0.01),
        peakTemp: h.currentPeak,
      };
    });

    const gps = {
      lat: this.baseLat + Math.sin(this.t * 0.08) * 0.00025,
      lon: this.baseLon + Math.sin(this.t * 0.04) * 0.0003,
      alt: this.baseAlt,
    };

    return {
      matrix,
      targets,
      gps,
      latencyMs: Math.round(10 + Math.random() * 5),
    };
  }
}
