// Linha do tempo da sessão: cada foto da vista é um traço na hora em que foi feita, na cor da categoria.
// Mostra as rajadas e os intervalos da cerimônia; os cantos de visor marcam o trecho que está na tela.
import { S, hora } from './store.js';

let canvas, ctx, tip, wrap;
let W = 0, H = 0, dpr = 1;
let xs = [];            // x de cada entrada visível
let range = [0, 0];
let colors = {};
let onJump = () => {};
const PX = 16;

export function initStrip(cb) {
  onJump = cb.onJump;
  wrap = document.getElementById('strip');
  canvas = document.getElementById('strip-canvas');
  tip = document.getElementById('strip-tip');
  ctx = canvas.getContext('2d');
  const cs = getComputedStyle(document.documentElement);
  const v = (n) => cs.getPropertyValue(n).trim();
  colors = {
    Red: v('--red'), Yellow: v('--yellow'), Green: v('--green'), Blue: v('--blue'), Purple: v('--purple'),
    none: v('--ink-4'), ink: v('--ink'), ink3: v('--ink-3'), ink4: v('--ink-4'), line: v('--line-2'),
  };
  new ResizeObserver(() => { resize(); draw(); }).observe(wrap);
  wrap.addEventListener('mousemove', (e) => hover(e));
  wrap.addEventListener('mouseleave', () => { tip.hidden = true; });
  wrap.addEventListener('click', (e) => {
    const k = nearest(e.offsetX);
    if (k >= 0) onJump(S.visible[k].id);
  });
}

function resize() {
  dpr = window.devicePixelRatio || 1;
  W = wrap.clientWidth;
  H = wrap.clientHeight;
  canvas.width = Math.round(W * dpr);
  canvas.height = Math.round(H * dpr);
}

function xOf(t) {
  const span = Math.max(1, S.tmax - S.tmin);
  return PX + ((t - S.tmin) / span) * (W - PX * 2);
}

export function setRange(i0, i1) { range = [i0, i1]; draw(); }

export function draw() {
  if (!ctx || !W) return;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, W, H);
  const vis = S.visible;
  xs = new Array(vis.length);
  const yMid = 14;
  // marcas de horário
  const span = Math.max(1, S.tmax - S.tmin);
  const steps = [60, 120, 300, 600, 900, 1800, 3600, 7200];
  const pxPerS = (W - PX * 2) / span;
  const step = steps.find((s) => s * pxPerS >= 80) || 7200;
  ctx.font = '10.5px "Segoe UI Variable Text", "Segoe UI", sans-serif';
  ctx.textBaseline = 'alphabetic';
  ctx.fillStyle = colors.ink4;
  const first = Math.ceil(S.tmin / step) * step;
  ctx.textAlign = 'center';
  for (let t = first; t <= S.tmax; t += step) {
    const x = xOf(t);
    if (x < PX + 14 || x > W - PX - 14) continue;
    const s = new Date(t * 1000).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit' });
    ctx.fillText(s, Math.round(x), 34);
  }
  ctx.textAlign = 'start';
  // traços
  for (let k = 0; k < vis.length; k++) {
    const p = S.byId.get(vis[k].id);
    if (!p || p.taken_at == null) { xs[k] = -999; continue; }
    const x = xOf(p.taken_at);
    xs[k] = x;
    ctx.globalAlpha = p.rejected ? 0.3 : (p.label ? 0.95 : 0.55);
    ctx.fillStyle = colors[p.label] || colors.none;
    const hh = vis[k].stack ? 14 : 10;
    ctx.fillRect(Math.round(x), yMid - hh / 2, 1.5, hh);
  }
  ctx.globalAlpha = 1;
  // trecho na tela: cantos de visor
  const [i0, i1] = range;
  if (S.view === 'grid' && i1 > i0 && vis.length) {
    let a = Infinity, b = -Infinity;
    for (let k = i0; k < i1 && k < xs.length; k++) { if (xs[k] > -999) { a = Math.min(a, xs[k]); b = Math.max(b, xs[k]); } }
    if (a < Infinity) {
      const meio = (a + b) / 2;
      const half = Math.max((b - a) / 2 + 5, 9);
      const x0 = Math.max(2, meio - half), x1 = Math.min(W - 2, meio + half), y0 = 4, y1 = 24, s = 5;
      ctx.strokeStyle = colors.ink3;
      ctx.lineWidth = 1.5;
      ctx.lineCap = 'round';
      ctx.beginPath();
      ctx.moveTo(x0, y0 + s); ctx.lineTo(x0, y0); ctx.lineTo(x0 + s, y0);
      ctx.moveTo(x1 - s, y0); ctx.lineTo(x1, y0); ctx.lineTo(x1, y0 + s);
      ctx.moveTo(x1, y1 - s); ctx.lineTo(x1, y1); ctx.lineTo(x1 - s, y1);
      ctx.moveTo(x0 + s, y1); ctx.lineTo(x0, y1); ctx.lineTo(x0, y1 - s);
      ctx.stroke();
    }
  }
  // foto atual
  const ci = S.indexOf.get(S.current);
  if (ci != null && xs[ci] > -999) {
    ctx.fillStyle = colors.ink;
    ctx.fillRect(Math.round(xs[ci]) - 0.5, 2, 2.5, 24);
  }
}

function nearest(x) {
  let best = -1, bd = Infinity;
  for (let k = 0; k < xs.length; k++) {
    const d = Math.abs(xs[k] - x);
    if (d < bd) { bd = d; best = k; }
  }
  return bd < 40 ? best : -1;
}

function hover(e) {
  const k = nearest(e.offsetX);
  if (k < 0) { tip.hidden = true; return; }
  const p = S.byId.get(S.visible[k].id);
  tip.textContent = `${hora(p.taken_at)} · ${p.name}`;
  tip.style.left = `${Math.min(W - 80, Math.max(80, xs[k]))}px`;
  tip.hidden = false;
}
