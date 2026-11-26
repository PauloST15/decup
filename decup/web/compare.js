// Comparar lado a lado (2 a 4 fotos). O zoom 100% anda junto em todas, para ver foco e olhos da rajada.
import { S, esc, icon, starsHTML, CAT_NOME } from './store.js';
import { img } from './api.js';
import { detail } from './loupe.js';

let root;
let zoom = { on: false, nx: 0.5, ny: 0.5 };
let drag = null;
let cb = {};
const fullLoaded = new Map(); // id -> {w,h,src}

export function initCompare(callbacks) {
  cb = callbacks;
  root = document.getElementById('cmp');
  new ResizeObserver(() => { if (S.view === 'compare' && zoom.on) placeAll(); }).observe(root);
  root.addEventListener('pointerdown', (e) => {
    const pane = e.target.closest('.pane');
    if (!pane || e.button !== 0) return;
    drag = { x: e.clientX, y: e.clientY, nx: zoom.nx, ny: zoom.ny, moved: false, pane, w: 0, h: 0 };
    const z = zoomDims(+pane.dataset.id, pane);
    drag.w = z.dw; drag.h = z.dh;
    root.setPointerCapture(e.pointerId);
  });
  root.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
    if (zoom.on && drag.moved) {
      zoom.nx = drag.nx - dx / drag.w;
      zoom.ny = drag.ny - dy / drag.h;
      placeAll();
    }
  });
  root.addEventListener('pointerup', (e) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    if (d.moved) return;
    const k = +d.pane.dataset.k;
    if (k !== S.compareActive) { S.compareActive = k; cb.activeChanged(); paintActive(); return; }
    if (zoom.on) { unzoomAll(); return; }
    const im = d.pane.querySelector('img.pimg');
    const r = fittedRect(im);
    if (!r) return;
    zoomAll((e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
  });
}

export function openCompare(ids) {
  S.compareIds = ids.slice(0, 4);
  S.compareActive = 0;
  zoom = { on: false, nx: 0.5, ny: 0.5 };
}

function head(p) {
  const lab = p.label ? `<span class="chip" data-l="${p.label}"></span>` : '';
  let b = '';
  if (p.my_selection) b += `<span class="badge b-chosen" title="Minha seleção">${icon('i-chosen')}</span>`;
  if (p.category === 'closed_eyes') b += `<span class="badge b-eyes" title="Olhos fechados">${icon('i-eye-closed')}</span>`;
  if (p.category === 'blurred') b += `<span class="badge b-blur" title="Desfocada">${icon('i-blur')}</span>`;
  if (p.rejected) b += `<span class="badge b-rej" title="Rejeitada">${icon('i-ban')}</span>`;
  const best = p.group_rank === 1 ? ' · melhor do grupo' : '';
  return `<span class="nm">${esc(p.name)}</span><span class="stars">${starsHTML(p.rating || 0)}</span>` +
    `<span class="cat-t">${b}${lab}${CAT_NOME[p.category] || 'Sem nota'}${best}</span>`;
}

export function renderCompare() {
  if (S.view !== 'compare') return;
  const ids = S.compareIds;
  const n = ids.length;
  root.style.gridTemplateColumns = n === 4 ? 'repeat(2, minmax(0, 1fr))' : `repeat(${n}, minmax(0, 1fr))`;
  root.style.gridTemplateRows = n === 4 ? 'repeat(2, minmax(0, 1fr))' : '1fr';
  root.innerHTML = ids.map((id, k) => {
    const p = S.byId.get(id);
    return `<div class="pane ${k === S.compareActive ? 'vf act' : ''} ${p?.rejected ? 'rej' : ''}" data-id="${id}" data-k="${k}">` +
      `<div class="pane-head">${p ? head(p) : ''}</div>` +
      `<img class="pimg" src="${img.preview(id, S.token)}" alt="${esc(p?.name || '')}" draggable="false">` +
      '<div class="pz" hidden><img alt="" draggable="false"></div></div>';
  }).join('');
  ids.forEach((id) => detail(id).catch(() => {}));
  if (zoom.on) zoomAll(zoom.nx, zoom.ny);
}

export function paintActive() {
  root.querySelectorAll('.pane').forEach((el) => {
    const on = +el.dataset.k === S.compareActive;
    el.classList.toggle('vf', on);
    el.classList.toggle('act', on);
  });
}

export function onCompareData(ids) {
  if (S.view !== 'compare') return;
  root.querySelectorAll('.pane').forEach((el) => {
    const id = +el.dataset.id;
    if (!ids.includes(id)) return;
    const p = S.byId.get(id);
    el.querySelector('.pane-head').innerHTML = head(p);
    el.classList.toggle('rej', !!p.rejected);
  });
}

export function moveActive(d) {
  const n = S.compareIds.length;
  S.compareActive = (S.compareActive + d + n) % n;
  paintActive();
}

function fittedRect(im) {
  if (!im || !im.naturalWidth) return null;
  const r = im.getBoundingClientRect();
  const cs = getComputedStyle(im);
  const pl = parseFloat(cs.paddingLeft), pr = parseFloat(cs.paddingRight), pt = parseFloat(cs.paddingTop), pb = parseFloat(cs.paddingBottom);
  const cw = r.width - pl - pr, ch = r.height - pt - pb;
  const s = Math.min(cw / im.naturalWidth, ch / im.naturalHeight);
  const w = im.naturalWidth * s, h = im.naturalHeight * s;
  return { left: r.left + pl + (cw - w) / 2, top: r.top + pt + (ch - h) / 2, width: w, height: h };
}

function zoomDims(id, pane) {
  const dpr = window.devicePixelRatio || 1;
  const f = fullLoaded.get(id);
  let fw, fh;
  if (f) { fw = f.w; fh = f.h; }
  else {
    const im = pane.querySelector('img.pimg');
    const fs = detailSize(id);
    if (fs) { fw = fs[0]; fh = fs[1]; }
    else { fw = (im?.naturalWidth || 1600) * 3.7; fh = (im?.naturalHeight || 1067) * 3.7; }
  }
  return { dw: fw / dpr, dh: fh / dpr };
}

let sizes = new Map();
function detailSize(id) { return sizes.get(id) || null; }

/** Espaço no comparar: zoom no rosto principal da foto ativa (ou no centro), igual em todas. */
export async function toggleZoomCompare() {
  if (zoom.on) { unzoomAll(); return; }
  const id = S.compareIds[S.compareActive];
  let nx = 0.5, ny = 0.5;
  try {
    const d = await detail(id);
    const rel = (d.faces || []).filter((f) => f.relevant !== 0);
    const pool = rel.length ? rel : (d.faces || []);
    const f = pool.find((x) => x.eyes_closed) || pool.slice().sort((a, b) => b.w * b.h - a.w * a.h)[0];
    if (f) { nx = f.x + f.w / 2; ny = f.y + f.h / 2; }
  } catch { /* sem detalhes: centro */ }
  zoomAll(nx, ny);
}

function zoomAll(nx, ny) {
  zoom = { on: true, nx, ny };
  root.querySelectorAll('.pane').forEach((pane) => {
    const id = +pane.dataset.id;
    const pz = pane.querySelector('.pz');
    const zi = pz.querySelector('img');
    pane.classList.add('zoomed');
    pz.hidden = false;
    pane.querySelector('img.pimg').style.visibility = 'hidden';
    detail(id).then((d) => { if (d?.full_size) sizes.set(id, d.full_size); placeAll(); }).catch(() => {});
    const f = fullLoaded.get(id);
    if (f) zi.src = f.src;
    else {
      zi.src = img.preview(id, S.token);
      const full = new Image();
      full.decoding = 'async';
      full.src = img.full(id, S.token);
      full.decode().then(() => {
        fullLoaded.set(id, { w: full.naturalWidth, h: full.naturalHeight, src: full.src });
        if (fullLoaded.size > 8) fullLoaded.delete(fullLoaded.keys().next().value);
        if (zoom.on && pz.isConnected) { zi.src = full.src; placeAll(); }
      }).catch(() => {});
    }
  });
  placeAll();
}

function placeAll() {
  root.querySelectorAll('.pane').forEach((pane) => {
    const pz = pane.querySelector('.pz');
    if (pz.hidden) return;
    const zi = pz.querySelector('img');
    const r = pz.getBoundingClientRect();
    const { dw, dh } = zoomDims(+pane.dataset.id, pane);
    let tx = r.width / 2 - zoom.nx * dw, ty = r.height / 2 - zoom.ny * dh;
    if (dw > r.width) tx = Math.min(0, Math.max(r.width - dw, tx)); else tx = (r.width - dw) / 2;
    if (dh > r.height) ty = Math.min(0, Math.max(r.height - dh, ty)); else ty = (r.height - dh) / 2;
    zi.style.width = `${dw}px`;
    zi.style.height = `${dh}px`;
    zi.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
  });
}

export function unzoomAll() {
  zoom.on = false;
  root.querySelectorAll('.pane').forEach((pane) => {
    pane.classList.remove('zoomed');
    pane.querySelector('.pz').hidden = true;
    pane.querySelector('img.pimg').style.visibility = '';
  });
}
export function isCompareZoomed() { return zoom.on; }
