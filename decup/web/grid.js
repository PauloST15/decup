// Grade virtualizada: só as linhas visíveis (e duas de folga) existem no DOM, então 800+ fotos rolam lisas.
import { S, setCurrent, toggleStack, esc, icon, starsHTML, CAT_NOME } from './store.js';
import { img } from './api.js';

const PAD = 14;     // margem de cima/baixo
const GAP = 10;     // espaço entre células
const INSET = 8;    // folga da foto dentro da célula
const FOOT = 30;    // rodapé com estrelas/nome/cor

let scroller, sizer, emptyEl;
let geo = { cols: 1, cw: 200, ch: 200, rowH: 210 };
const cells = new Map(); // índice -> elemento
let raf = 0;
let cb = { open: () => {}, range: () => {}, empty: () => '' };
export let thumbSize = 200;

export function initGrid(callbacks) {
  cb = { ...cb, ...callbacks };
  scroller = document.getElementById('grid-scroll');
  sizer = document.getElementById('grid-sizer');
  emptyEl = document.getElementById('grid-empty');
  scroller.addEventListener('scroll', schedule, { passive: true });
  new ResizeObserver(() => { if (S.view === 'grid') layout(); }).observe(scroller);

  sizer.addEventListener('click', (e) => {
    const cell = e.target.closest('.cell');
    if (!cell) return;
    const chip = e.target.closest('.stack-chip');
    if (chip) { toggleStack(+chip.dataset.gid); return; }
    const id = +cell.dataset.id;
    if (e.shiftKey) setCurrent(id, { extend: true });
    else if (e.ctrlKey || e.metaKey) setCurrent(id, { toggle: true });
    else setCurrent(id);
  });
  sizer.addEventListener('dblclick', (e) => {
    const cell = e.target.closest('.cell');
    if (cell && !e.target.closest('.stack-chip')) cb.open(+cell.dataset.id);
  });
}

export function setThumbSize(px) { thumbSize = px; layout(); }
export function cols() { return geo.cols; }
export function rowsPerPage() { return Math.max(1, Math.floor(scroller.clientHeight / geo.rowH)); }

function computeGeo() {
  const W = Math.max(100, scroller.clientWidth - PAD * 2);
  const cols = Math.max(1, Math.floor((W + GAP) / (thumbSize + GAP)));
  const cw = (W - GAP * (cols - 1)) / cols;
  const imgH = (cw - INSET * 2) * 0.8;
  const ch = Math.round(imgH + INSET + FOOT);
  geo = { cols, cw, ch, rowH: ch + GAP, W };
}

/** Recalcula tudo (lista nova, filtro, tamanho ou janela). */
export function layout() {
  if (!scroller) return;
  computeGeo();
  const n = S.visible.length;
  const rows = Math.ceil(n / geo.cols);
  sizer.style.height = `${rows * geo.rowH - (rows ? GAP : 0) + PAD * 2}px`;
  // reaproveita as células que continuam no mesmo lugar (evita piscar as miniaturas a cada edição)
  for (const [i, el] of cells) {
    const e = S.visible[i];
    if (!e || e.id !== el._id) { el.remove(); cells.delete(i); continue; }
    place(el, i);
    paintCell(el, e, S.byId.get(e.id));
  }
  emptyEl.hidden = n > 0;
  if (!n) emptyEl.innerHTML = cb.empty();
  render();
}

function schedule() {
  if (raf) return;
  raf = requestAnimationFrame(() => { raf = 0; render(); });
}

function render() {
  const n = S.visible.length;
  const top = scroller.scrollTop;
  const h = scroller.clientHeight;
  const totalRows = Math.ceil(n / geo.cols);
  const r0 = Math.max(0, Math.floor((top - PAD) / geo.rowH) - 2);
  const r1 = Math.min(totalRows, Math.ceil((top + h - PAD) / geo.rowH) + 2);
  const i0 = r0 * geo.cols;
  const i1 = Math.min(n, r1 * geo.cols);
  for (const [i, el] of cells) {
    if (i < i0 || i >= i1 || el._id !== S.visible[i]?.id) { el.remove(); cells.delete(i); }
  }
  const frag = document.createDocumentFragment();
  for (let i = i0; i < i1; i++) {
    if (cells.has(i)) continue;
    const el = makeCell(i);
    cells.set(i, el);
    frag.appendChild(el);
  }
  sizer.appendChild(frag);
  // faixa realmente na tela (sem a folga), para a linha do tempo
  const v0 = Math.max(0, Math.floor((top - PAD) / geo.rowH)) * geo.cols;
  const v1 = Math.min(n, Math.ceil((top + h - PAD) / geo.rowH) * geo.cols);
  cb.range(v0, v1);
}

function makeCell(i) {
  const e = S.visible[i];
  const p = S.byId.get(e.id);
  const el = document.createElement('div');
  el.className = 'cell';
  el._id = e.id;
  el.dataset.id = e.id;
  place(el, i);
  el.innerHTML = '<div class="ph"><img decoding="async" draggable="false" alt=""></div><div class="badges"></div><div class="meta"></div>';
  const im = el.querySelector('img');
  im.onload = () => im.classList.add('ok');
  im.onerror = () => { im.classList.add('fail'); im.alt = 'sem miniatura'; };
  im.src = img.thumb(e.id, S.token);
  if (im.complete && im.naturalWidth) im.classList.add('ok');
  paintCell(el, e, p);
  return el;
}

function place(el, i) {
  const col = i % geo.cols;
  const row = Math.floor(i / geo.cols);
  el.style.cssText = `left:${col * (geo.cw + GAP)}px;top:${PAD + row * geo.rowH}px;width:${geo.cw}px;height:${geo.ch}px`;
}

function paintCell(el, e, p) {
  const cur = e.id === S.current;
  el.classList.toggle('cur', cur);
  el.classList.toggle('vf', cur);
  el.classList.toggle('sel', S.selection.size > 1 && S.selection.has(e.id));
  el.classList.toggle('rej', !!p.rejected);
  el.classList.toggle('grp', !!e.open);
  el.classList.toggle('open', !!e.open);
  el.classList.toggle('stacked', !!e.stack);
  let b = '';
  if (p.my_selection) b += `<span class="badge b-chosen" title="Minha seleção">${icon('i-chosen')}</span>`;
  // eyes_closed_any: 1 = piscada (defeito), 2 = olhos fechados de propósito (oração, bênção): só informação
  if (p.category === 'closed_eyes' || (p.eyes_closed_any === 1 && p.category !== 'duplicate')) b += `<span class="badge b-eyes" title="Olhos fechados">${icon('i-eye-closed')}</span>`;
  else if (p.eyes_closed_any === 2 && p.category !== 'duplicate') b += `<span class="badge b-moment" title="Olhos fechados de propósito (oração, bênção): não é defeito">${icon('i-eye-closed')}</span>`;
  if (p.category === 'blurred') b += `<span class="badge b-blur" title="Desfocada">${icon('i-blur')}</span>`;
  if (p.rejected) b += `<span class="badge b-rej" title="Rejeitada">${icon('i-ban')}</span>`;
  if (p.error) b += `<span class="badge b-warn" title="${esc(p.error)}">${icon('i-warn')}</span>`;
  el.querySelector('.badges').innerHTML = b;
  let chip = el.querySelector('.stack-chip');
  if (e.stack || e.open) {
    const txt = e.open ? `${e.pos}/${e.n}` : `${e.n}`;
    const tip = e.open ? 'Fechar a pilha' : `Abrir a pilha (${e.n} fotos parecidas)`;
    if (!chip) {
      chip = document.createElement('button');
      chip.className = 'stack-chip';
      el.appendChild(chip);
    }
    chip.dataset.gid = e.gid;
    chip.title = tip;
    chip.innerHTML = `${icon('i-stack')}<span>${txt}</span>`;
  } else if (chip) chip.remove();
  const lab = p.label ? `<span class="chip" data-l="${p.label}" title="${CAT_NOME[p.category] || ''}"></span>` : '';
  const showName = geo.cw >= 150;
  el.querySelector('.meta').innerHTML =
    `<span class="stars">${starsHTML(p.rating || 0)}</span>` +
    `<span class="nm">${showName ? esc(p.name.replace(/\.[^.]+$/, '')) : ''}</span>${lab}`;
}

/** Repinta as células visíveis (depois de editar, trocar a atual ou a seleção). */
export function paint(ids) {
  const only = ids ? new Set(ids) : null;
  for (const [i, el] of cells) {
    const e = S.visible[i];
    if (!e || e.id !== el._id) continue;
    if (only && !only.has(e.id) && !el.classList.contains('cur') && e.id !== S.current && !el.classList.contains('sel')) continue;
    paintCell(el, e, S.byId.get(e.id));
  }
}

/** Só as marcas de atual/seleção (rápido, a cada seta). */
export function paintSel() {
  const multi = S.selection.size > 1;
  for (const el of cells.values()) {
    const cur = el._id === S.current;
    el.classList.toggle('cur', cur);
    el.classList.toggle('vf', cur);
    el.classList.toggle('sel', multi && S.selection.has(el._id));
  }
}

export function ensureVisible(id) {
  const i = S.indexOf.get(id);
  if (i == null || !scroller) return;
  const row = Math.floor(i / geo.cols);
  const top = PAD + row * geo.rowH;
  const bottom = top + geo.ch;
  const st = scroller.scrollTop;
  const h = scroller.clientHeight;
  if (top < st + 4) scroller.scrollTop = Math.max(0, top - PAD);
  else if (bottom > st + h - 4) scroller.scrollTop = bottom - h + PAD;
}

export function scrollToTop() { if (scroller) scroller.scrollTop = 0; }
export function focusGrid() { scroller?.focus({ preventScroll: true }); }
