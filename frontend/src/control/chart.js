// static/observe.js 에서 옮김. 막대 차트를 캔버스에 직접 그린다.
export function chart(canvas, labels, series, {stacked = false, yLabel = ''} = {}) {
  const ratio = window.devicePixelRatio || 1, w = canvas.clientWidth || 600, h = canvas.clientHeight || 200;
  canvas.width = w * ratio; canvas.height = h * ratio;
  const g = canvas.getContext('2d'); g.setTransform(ratio, 0, 0, ratio, 0, 0); g.clearRect(0, 0, w, h);
  const pad = {l: 44, r: 10, t: 12, b: 24}, pw = w - pad.l - pad.r, ph = h - pad.t - pad.b, n = labels.length;
  const totals = labels.map((_, i) => stacked ? series.reduce((a, s) => a + (s.values[i] || 0), 0) : Math.max(...series.map(s => s.values[i] || 0)));
  const max = Math.max(1e-9, ...totals), top = max <= 1 ? 1 : Math.ceil(max * 1.1);
  g.font = '11px system-ui, sans-serif'; g.fillStyle = '#667580'; g.strokeStyle = '#d5dce1'; g.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = pad.t + ph * (1 - i / 4);
    g.beginPath(); g.moveTo(pad.l, y); g.lineTo(w - pad.r, y); g.stroke();
    g.textAlign = 'right'; g.fillText((top * i / 4).toFixed(top <= 4 ? 1 : 0), pad.l - 6, y + 4);
  }
  g.textAlign = 'center';
  const every = Math.max(1, Math.ceil(n / 12));
  labels.forEach((text, i) => { if (i % every === 0) g.fillText(text, pad.l + pw * (i + .5) / n, h - 7); });
  if (yLabel) { g.textAlign = 'left'; g.fillText(yLabel, pad.l + 4, pad.t + 10); }
  const bw = pw / n * .7;
  labels.forEach((_, i) => {
    let base = 0;
    series.forEach((s, k) => {
      const v = s.values[i] || 0; if (!v) return;
      const x = pad.l + pw * (i + .5) / n - bw / 2 + (stacked ? 0 : k * bw / series.length);
      const bh = ph * v / top, y = pad.t + ph - bh - (stacked ? ph * base / top : 0);
      g.fillStyle = s.color; g.fillRect(x, y, stacked ? bw : bw / series.length - 1, bh);
      if (stacked) base += v;
    });
  });
}
