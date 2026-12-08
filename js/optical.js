/**
 * OpticalFeedRenderer
 * Draws severity-coded bounding box overlays over the colour RGB MJPEG stream
 * (or clean light standby grid when disconnected), respecting UI toggles.
 */
const SEVERITY_COLORS = {
  Critical: '#DC2626',
  High: '#EA580C',
  Medium: '#D97706',
  Low: '#2563EB',
};

export class OpticalFeedRenderer {
  constructor(canvas) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
  }

  render({ liveMjpeg = false, targets = [], showBoxes = true, showLabels = true, showConf = true } = {}) {
    const { width, height } = this.canvas;
    const ctx = this.ctx;

    if (liveMjpeg) {
      ctx.clearRect(0, 0, width, height);
    } else {
      ctx.fillStyle = '#F1F5F9';
      ctx.fillRect(0, 0, width, height);
      this.renderStandbyGrid(ctx, width, height);
    }

    if (showBoxes && targets.length > 0) {
      this.drawBoundingBoxes(ctx, width, height, targets, { showLabels, showConf });
    }
  }

  renderStandbyGrid(ctx, width, height) {
    ctx.strokeStyle = '#E2E8F0';
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = 0; x <= width; x += 40) {
      ctx.moveTo(x, 0);
      ctx.lineTo(x, height);
    }
    for (let y = 0; y <= height; y += 40) {
      ctx.moveTo(0, y);
      ctx.lineTo(width, y);
    }
    ctx.stroke();

    ctx.font = '600 13px Inter, sans-serif';
    ctx.fillStyle = '#64748B';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('Camera stream unavailable', width / 2, height / 2);
    ctx.textAlign = 'start';
  }

  drawBoundingBoxes(ctx, width, height, targets, { showLabels, showConf }) {
    ctx.font = '600 11px Inter, sans-serif';
    ctx.textBaseline = 'bottom';

    for (const t of targets) {
      const sev = t.severity || 'Low';
      const color = SEVERITY_COLORS[sev] || '#2563EB';
      const x = Math.round(t.x * width);
      const y = Math.round(t.y * height);
      const w = Math.round(t.w * width);
      const h = Math.round(t.h * height);

      ctx.strokeStyle = color;
      ctx.lineWidth = 2;
      ctx.strokeRect(x, y, w, h);

      if (!showLabels && !showConf) continue;

      const parts = [];
      if (showLabels) parts.push(`${sev.toUpperCase()}: ${t.label}`);
      if (showConf) parts.push(`${Math.round((t.confidence || 0) * 100)}%`);
      if (typeof t.peakTemp === 'number') parts.push(`${t.peakTemp.toFixed(1)}°C`);

      const text = parts.join(' · ');
      const textWidth = ctx.measureText(text).width;
      const boxY = Math.max(18, y);

      ctx.fillStyle = color;
      ctx.fillRect(x, boxY - 18, textWidth + 10, 18);

      ctx.fillStyle = '#FFFFFF';
      ctx.fillText(text, x + 5, boxY - 3);
    }
  }
}
