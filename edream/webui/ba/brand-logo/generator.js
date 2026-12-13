// Adapted from nulla2011/bluearchive-logo src/canvas.ts & settings.ts.
// Copyright (c) 2023 nulla. MIT; see LICENSE.txt.
// Upstream geometry/compositing retained (tilt -0.4, draw order, transparent cut-out).
// Adaptations for this project: the font is the system rounded CJK face declared by
// ba.css ("BA Rounded" -> local Microsoft YaHei / PingFang SC / Noto Sans CJK SC),
// and every coordinate is multiplied by `scale` so the canvas stays sharp on HiDPI.
const FONT_STACK = '"BA Rounded","Noto Sans SC","Microsoft YaHei","PingFang SC",system-ui,sans-serif';

export async function generateLogo(left, right, scale = 1) {
  if (!left.trim() || !right.trim()) throw new Error('两段标题都不能为空');
  const s = Math.max(1, Number(scale) || 1);
  const font = `800 ${84 * s}px ${FONT_STACK}`;
  try { await document.fonts.load(font, left + right); } catch (e) { /* 用回退字体继续绘制 */ }
  const load = async (name) => {
    const img = new Image();
    img.src = new URL(name, import.meta.url);
    await img.decode();
    return img;
  };
  const [halo, cross] = await Promise.all([load('halo.png'), load('cross.png')]);
  const canvas = document.createElement('canvas');
  canvas.height = 250 * s;
  const c = canvas.getContext('2d');
  c.font = font;
  const l = c.measureText(left), r = c.measureText(right), tilt = -0.4, base = 170 * s;
  const wl = l.width - (base + l.fontBoundingBoxDescent) * tilt;
  const wr = r.width + (base - r.fontBoundingBoxAscent) * tilt;
  const middle = Math.max(450 * s, wl + 10 * s);
  canvas.width = Math.ceil(middle + Math.max(450 * s, wr + 10 * s));
  c.font = font;
  c.fillStyle = '#128AFA';
  c.textAlign = 'end';
  c.setTransform(1, 0, tilt, 1, 0, 0);
  c.fillText(left, middle, base);
  c.resetTransform();
  const x = middle - 125 * s - 15 * s;
  c.drawImage(halo, x, 0, 250 * s, 250 * s);
  c.fillStyle = '#2B2B2B';
  c.textAlign = 'start';
  c.globalCompositeOperation = 'destination-out';
  c.strokeStyle = 'white';
  c.lineWidth = 12 * s;
  c.setTransform(1, 0, tilt, 1, 0, 0);
  c.strokeText(right, middle, base);
  c.globalCompositeOperation = 'source-over';
  c.fillText(right, middle, base);
  c.resetTransform();
  c.beginPath();
  [[284, 136], [321, 153], [159, 410], [148, 403]].forEach(([px, py], i) => c[i ? 'lineTo' : 'moveTo'](x + (px / 2) * s, (py / 2) * s));
  c.closePath();
  c.globalCompositeOperation = 'destination-out';
  c.fill();
  c.globalCompositeOperation = 'source-over';
  c.drawImage(cross, x, 0, 250 * s, 250 * s);
  // Trim transparent margins by actual pixels, also covering long asymmetric titles.
  const h = canvas.height, w = canvas.width;
  const pixels = c.getImageData(0, 0, w, h).data;
  let x0 = w, y0 = h, x1 = 0, y1 = 0;
  for (let y = 0; y < h; y += 1) {
    for (let px = 0; px < w; px += 1) {
      if (pixels[(y * w + px) * 4 + 3]) {
        x0 = Math.min(x0, px); x1 = Math.max(x1, px);
        y0 = Math.min(y0, y); y1 = Math.max(y1, y);
      }
    }
  }
  const out = document.createElement('canvas');
  out.width = x1 - x0 + 1 + 20 * s;
  out.height = y1 - y0 + 1 + 20 * s;
  out.getContext('2d').drawImage(canvas, x0, y0, x1 - x0 + 1, y1 - y0 + 1, 10 * s, 10 * s, x1 - x0 + 1, y1 - y0 + 1);
  return out;
}
