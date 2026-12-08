/**
 * ThermalMatrixRenderer
 * Displays interpolated AMG8833 8x8 thermal data using Inferno or Iron colour
 * palettes, overlays candidate thermal blobs, and exposes matching CSS gradients.
 */
const PALETTE_STOPS = {
  RAINBOW: [
    { p: 0.0, c: [15, 35, 165] },    // Deep Blue (coldest)
    { p: 0.25, c: [0, 180, 235] },   // Cyan
    { p: 0.5, c: [35, 200, 75] },    // Green
    { p: 0.72, c: [250, 215, 20] },  // Yellow
    { p: 0.88, c: [245, 70, 15] },   // Orange-Red
    { p: 1.0, c: [220, 15, 25] },    // Hot Red
  ],
  INFERNO: [
    { p: 0.0, c: [10, 8, 32] },
    { p: 0.25, c: [88, 16, 110] },
    { p: 0.5, c: [188, 55, 84] },
    { p: 0.75, c: [249, 142, 9] },
    { p: 1.0, c: [252, 255, 164] },
  ],
  IRON: [
    { p: 0.0, c: [12, 18, 48] },
    { p: 0.25, c: [102, 12, 120] },
    { p: 0.55, c: [216, 68, 24] },
    { p: 0.82, c: [252, 212, 48] },
    { p: 1.0, c: [255, 255, 255] },
  ],
};

export class ThermalMatrixRenderer {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d', { willReadFrequently: false });
    this.palette = 'RAINBOW';
    this.gridSize = 8;
    this.renderSize = 160;
    this.smoothed = null;
    this.offscreen = document.createElement('canvas');
    this.offscreen.width = this.renderSize;
    this.offscreen.height = this.renderSize;
    this.offCtx = this.offscreen.getContext('2d');
    this.imageData = this.offCtx.createImageData(this.renderSize, this.renderSize);
  }

  _cubic(p0, p1, p2, p3, t) {
    const t2 = t * t;
    const t3 = t2 * t;
    return (
      0.5 *
      (2 * p1 +
        (-p0 + p2) * t +
        (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2 +
        (-p0 + 3 * p1 - 3 * p2 + p3) * t3)
    );
  }

  _sampleBicubic(mat, gx, gy) {
    const x1 = Math.floor(gx);
    const y1 = Math.floor(gy);
    const tx = gx - x1;
    const ty = gy - y1;
    const clamp = (v) => Math.max(0, Math.min(7, v));

    const rows = [0, 0, 0, 0];
    for (let j = -1; j <= 2; j++) {
      const r = clamp(y1 + j) * 8;
      rows[j + 1] = this._cubic(
        mat[r + clamp(x1 - 1)],
        mat[r + clamp(x1)],
        mat[r + clamp(x1 + 1)],
        mat[r + clamp(x1 + 2)],
        tx
      );
    }
    return this._cubic(rows[0], rows[1], rows[2], rows[3], ty);
  }

  setPalette(palette) {
    this.palette = PALETTE_STOPS[palette] ? palette : 'RAINBOW';
  }

  getLegendGradientCss() {
    const stops = PALETTE_STOPS[this.palette];
    const reversed = [...stops].reverse().map((s) => {
      const pct = Math.round((1 - s.p) * 100);
      return `rgb(${s.c[0]}, ${s.c[1]}, ${s.c[2]}) ${pct}%`;
    });
    return `linear-gradient(to bottom, ${reversed.join(', ')})`;
  }

  sampleColor(t) {
    const clamped = Math.max(0, Math.min(1, t));
    const stops = PALETTE_STOPS[this.palette];
    for (let i = 0; i < stops.length - 1; i++) {
      const a = stops[i];
      const b = stops[i + 1];
      if (clamped >= a.p && clamped <= b.p) {
        const f = (clamped - a.p) / (b.p - a.p);
        return [
          Math.round(a.c[0] + (b.c[0] - a.c[0]) * f),
          Math.round(a.c[1] + (b.c[1] - a.c[1]) * f),
          Math.round(a.c[2] + (b.c[2] - a.c[2]) * f),
        ];
      }
    }
    return stops[stops.length - 1].c;
  }

  renderStandby() {
    const { width, height } = this.canvas;
    const ctx = this.ctx;
    ctx.fillStyle = '#F1F5F9';
    ctx.fillRect(0, 0, width, height);
    ctx.font = '600 13px Inter, sans-serif';
    ctx.fillStyle = '#64748B';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('AMG8833 thermal sensor unavailable', width / 2, height / 2);
    ctx.textAlign = 'start';
  }

  render(matrix, blobs = []) {
    if (!matrix || matrix.length !== 64) {
      this.smoothed = null;
      this.renderStandby();
      return null;
    }

    // Gentle temporal smoothing (EMA) for display fluidity without delaying detection
    if (!this.smoothed) {
      this.smoothed = Float32Array.from(matrix);
    } else {
      for (let i = 0; i < 64; i++) {
        this.smoothed[i] = this.smoothed[i] * 0.35 + matrix[i] * 0.65;
      }
    }
    const disp = this.smoothed;

    let minTemp = Infinity;
    let maxTemp = -Infinity;
    for (let i = 0; i < 64; i++) {
      const val = matrix[i];
      if (val < minTemp) minTemp = val;
      if (val > maxTemp) maxTemp = val;
    }

    const centerTemp =
      (matrix[3 * 8 + 3] + matrix[3 * 8 + 4] + matrix[4 * 8 + 3] + matrix[4 * 8 + 4]) / 4;

    const span = Math.max(2.0, maxTemp - minTemp);
    const data = this.imageData.data;
    const size = this.renderSize;
    const maxIdx = this.gridSize - 1;

    for (let py = 0; py < size; py++) {
      const gy = (py / (size - 1)) * maxIdx;
      for (let px = 0; px < size; px++) {
        const gx = (px / (size - 1)) * maxIdx;
        const temp = this._sampleBicubic(disp, gx, gy);

        const norm = (temp - minTemp) / span;
        const [r, g, b] = this.sampleColor(norm);
        const idx = (py * size + px) * 4;
        data[idx] = r;
        data[idx + 1] = g;
        data[idx + 2] = b;
        data[idx + 3] = 255;
      }
    }

    this.offCtx.putImageData(this.imageData, 0, 0);

    const { width, height } = this.canvas;
    this.ctx.imageSmoothingEnabled = true;
    this.ctx.imageSmoothingQuality = 'high';
    this.ctx.drawImage(this.offscreen, 0, 0, width, height);

    if (blobs.length > 0) {
      this.ctx.font = '600 10px Inter, sans-serif';
      this.ctx.textBaseline = 'bottom';
      for (const b of blobs) {
        const [bx, by, bw, bh] = b.bbox;
        const x = Math.round(bx * width);
        const y = Math.round(by * height);
        const w = Math.round(bw * width);
        const h = Math.round(bh * height);

        this.ctx.strokeStyle = b.in_filter ? '#FFFFFF' : '#F59E0B';
        this.ctx.lineWidth = 2;
        this.ctx.strokeRect(x, y, w, h);

        const label = `${b.peak_c.toFixed(1)}°C (μ ${b.mean_c.toFixed(1)}°C)`;
        const tw = this.ctx.measureText(label).width;
        const ly = Math.max(15, y);
        this.ctx.fillStyle = 'rgba(17, 24, 39, 0.82)';
        this.ctx.fillRect(x, ly - 15, tw + 8, 15);
        this.ctx.fillStyle = '#FFFFFF';
        this.ctx.fillText(label, x + 4, ly - 2);
      }
    }

    return { minTemp, maxTemp, centerTemp };
  }
}
