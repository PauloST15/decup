// Decup — interface. Junta os módulos, a barra lateral, a barra de cima e o teclado (atalhos comuns de seleção de fotos).
import { api } from './api.js';
import * as st from './store.js';
import { initGrid, layout, paint, paintSel, ensureVisible, cols, rowsPerPage, setThumbSize, scrollToTop } from './grid.js';
import { initStrip, draw as drawStrip, setRange } from './strip.js';
import { initLoupe, renderLoupe, toggleZoom, isZoomed, unzoom, onLoupeData, onNotes, forgetDetails } from './loupe.js';
import { initCompare, openCompare, renderCompare, moveActive, toggleZoomCompare, isCompareZoomed, unzoomAll, onCompareData } from './compare.js';
import { initHome, showHome, stopHome } from './home.js';
import { initDialogs, openXmp, openCopy, openHelp, anyOpen } from './dialogs.js';

const { S, CATS, CAT_NOME, LABELS, LABEL_NOME, esc, icon, plural, hora } = st;
const $ = (id) => document.getElementById(id);
const app = $('app');

// ---------------------------------------------------------------- preferências (só deste computador)
function pref(k, d) {
  try { const v = localStorage.getItem(`decup.${k}`); return v == null ? d : JSON.parse(v); } catch { return d; }
}
function savePref(k, v) { try { localStorage.setItem(`decup.${k}`, JSON.stringify(v)); } catch { /* sem armazenamento */ } }

// ---------------------------------------------------------------- avisos
function toast(msg, kind = 'info', ms) {
  const box = $('toasts');
  const el = document.createElement('div');
  el.className = `toast ${kind === 'err' ? 'err' : ''}`;
  el.innerHTML = (kind === 'err' ? icon('i-warn') : kind === 'ok' ? icon('i-check') : '') + `<span>${esc(msg)}</span>`;
  box.appendChild(el);
  while (box.children.length > 3) box.firstChild.remove();
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 220); }, ms || (kind === 'err' ? 6000 : 2600));
}

// ---------------------------------------------------------------- visão
function setView(v, force = false) {
  const old = S.view;
  if (!force && v === old && app.dataset.view === v) return;
  if (old === 'loupe' && v !== 'loupe') unzoom();
  if (old === 'compare' && v !== 'compare') unzoomAll();
  if (v !== 'grid' && v !== old && old !== 'compare') S.backView = old;
  S.view = v;
  app.dataset.view = v;
  document.querySelectorAll('[data-view-btn]').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.viewBtn === v)));
  if (v === 'grid') { layout(); ensureVisible(S.current); drawStrip(); }
  else if (v === 'loupe') renderLoupe();
  else if (v === 'compare') renderCompare();
  status();
}

function back() {
  if (S.view === 'compare') {
    const id = S.compareIds[S.compareActive];
    const to = S.backView === 'loupe' ? 'loupe' : 'grid';
    if (id != null) st.goId(id);
    setView(to);
  } else if (S.view === 'loupe') setView('grid');
}

function startCompare() {
  let ids = null;
  let active = 0;
  if (S.selection.size >= 2 && S.view === 'grid') {
    ids = S.visible.map((e) => e.id).filter((id) => S.selection.has(id));
    active = Math.max(0, ids.indexOf(S.current));
  } else {
    const p = S.byId.get(S.current);
    if (p && p.group_id != null) {
      const mem = st.groupMembers(p.group_id).map((m) => m.id);
      const i = mem.indexOf(p.id);
      const start = Math.max(0, Math.min(mem.length - 4, i - 1));
      ids = mem.slice(start, start + 4);
      active = ids.indexOf(p.id);
    }
  }
  if (!ids || ids.length < 2) {
    toast('Para comparar, selecione de 2 a 4 fotos (Shift+setas ou Ctrl+clique) ou fique numa foto de grupo.');
    return;
  }
  if (ids.length > 4) toast(`Comparando as 4 primeiras das ${ids.length} selecionadas.`);
  openCompare(ids);
  S.compareActive = Math.max(0, Math.min(active, Math.min(ids.length, 4) - 1));
  setView('compare', true);
}

// ---------------------------------------------------------------- barra lateral
function renderSidebar() {
  const c = st.counts();
  $('cats').innerHTML = CATS.map((k) => {
    if (k.sep) return '<li class="cat-sep" aria-hidden="true"></li>';
    const ico = k.label ? `<span class="chip" data-l="${k.label}"></span>` : icon(k.ico, k.cls || '');
    const n = c[k.key] || 0;
    return `<li><button class="cat ${n ? '' : 'zero'}" data-cat="${k.key}" aria-pressed="${S.filter.cat === k.key}" aria-label="${k.nome}: ${plural(n, 'foto', 'fotos')}">` +
      `<span class="cat-ico">${ico}</span><span class="cat-name">${k.nome}</span><span class="cat-n">${n}</span></button></li>`;
  }).join('');
  $('stars-filter').innerHTML = [1, 2, 3, 4, 5].map((n) =>
    `<button class="star-btn ${n <= S.filter.minStars ? 'on' : ''}" data-min="${n}" title="${n} estrela${n > 1 ? 's' : ''} ou mais" aria-pressed="${n <= S.filter.minStars}">${icon('i-star')}</button>`).join('');
  $('label-filter').innerHTML = [...LABELS.map((L) => ({ l: L.l, nome: `${L.nome} (${L.cat})` })), { l: 'none', nome: 'Sem cor' }].map((L) =>
    `<button class="lab-btn ${S.filter.labels.has(L.l) ? 'on' : ''}" data-lab="${L.l}" title="${L.nome}" aria-pressed="${S.filter.labels.has(L.l)}"><span class="chip" data-l="${L.l}"></span></button>`).join('');
  $('btn-clear-filters').hidden = !(S.filter.minStars || S.filter.labels.size || S.filter.cat !== 'all');
}

function updateCounts() {
  const c = st.counts();
  document.querySelectorAll('.cat[data-cat]').forEach((b) => {
    const n = c[b.dataset.cat] || 0;
    b.querySelector('.cat-n').textContent = n;
    b.classList.toggle('zero', !n);
    b.setAttribute('aria-label', `${b.querySelector('.cat-name').textContent}: ${plural(n, 'foto', 'fotos')}`);
  });
}

function wireSidebar() {
  $('cats').addEventListener('click', (e) => {
    const b = e.target.closest('[data-cat]');
    if (b) { st.setFilter({ cat: b.dataset.cat }); scrollToTop(); }
  });
  $('stars-filter').addEventListener('click', (e) => {
    const b = e.target.closest('[data-min]');
    if (!b) return;
    const n = +b.dataset.min;
    st.setFilter({ minStars: S.filter.minStars === n ? 0 : n });
  });
  $('label-filter').addEventListener('click', (e) => {
    const b = e.target.closest('[data-lab]');
    if (!b) return;
    const s = new Set(S.filter.labels);
    if (s.has(b.dataset.lab)) s.delete(b.dataset.lab); else s.add(b.dataset.lab);
    st.setFilter({ labels: s });
  });
  $('btn-clear-filters').addEventListener('click', clearFilters);
  $('grid-empty').addEventListener('click', (e) => { if (e.target.closest('[data-clear]')) clearFilters(); });
  const stacks = $('opt-stacks');
  stacks.checked = pref('stacks', true);
  S.filter.stacks = stacks.checked;
  stacks.addEventListener('change', () => { savePref('stacks', stacks.checked); st.setFilter({ stacks: stacks.checked }); });
  const size = $('opt-size');
  size.value = pref('thumb', 200);
  setThumbSize(+size.value);
  size.addEventListener('input', () => { setThumbSize(+size.value); savePref('thumb', +size.value); ensureVisible(S.current); });
}

function clearFilters() { st.setFilter({ cat: 'all', minStars: 0, labels: new Set() }); }

function emptyMessage() {
  const cat = CATS.find((c) => c.key === S.filter.cat);
  const extra = S.filter.minStars || S.filter.labels.size;
  return `<strong>Nenhuma foto em ${esc(cat ? cat.nome : 'esta vista')}</strong>` +
    `<span>${extra ? 'Os filtros de estrela e cor também estão valendo.' : 'Escolha outra categoria na barra ao lado.'}</span>` +
    (S.filter.cat !== 'all' || extra ? '<span><button class="btn" data-clear>Mostrar todas</button></span>' : '');
}

// ---------------------------------------------------------------- barra de status
function status() {
  const p = S.view === 'compare' ? S.byId.get(S.compareIds[S.compareActive]) : S.byId.get(S.current);
  const sel = S.selection.size > 1 && S.view === 'grid' ? ` · <b>${S.selection.size}</b> selecionadas` : '';
  const nVista = S.visible.reduce((a, e) => a + (e.stack ? e.n : 1), 0);
  const pilhas = nVista !== S.visible.length ? ` (${plural(S.visible.length, 'item', 'itens')} com as pilhas)` : '';
  $('status-left').innerHTML = `<b>${nVista}</b> na vista${pilhas} · ${S.photos.length} no total${sel}` +
    (p ? ` · ${esc(p.name)} · ${hora(p.taken_at)}` : '');
  const k = (keys, txt) => `<span>${keys.map((x) => `<kbd>${x}</kbd>`).join('')}${txt}</span>`;
  const hints = {
    grid: [k(['Enter'], 'lupa'), k(['C'], 'comparar'), k(['0', '5'], 'estrelas'), k(['6', '9'], 'cores'), k(['?'], 'atalhos')],
    loupe: [k(['Espaço'], 'zoom 100%'), k(['I'], 'notas'), k(['Z'], 'manter esta'), k(['S'], 'trocar'), k(['Esc'], 'grade')],
    compare: [k(['←', '→'], 'foto ativa'), k(['Espaço'], 'zoom em todas'), k(['Z'], 'manter a ativa'), k(['Esc'], 'volta')],
  };
  $('status-right').innerHTML = (hints[S.view] || []).join('');
}

// ---------------------------------------------------------------- ações
function descr(acao, valor) {
  if (acao === 'rating') return valor ? plural(valor, 'estrela', 'estrelas') : 'sem estrelas';
  if (acao === 'label') return valor ? `cor ${LABEL_NOME[valor]}` : 'sem cor';
  if (acao === 'clear') return 'sem estrela e sem cor';
  if (acao === 'my_selection') return 'minha seleção';
  if (acao === 'rejected') return 'rejeitar';
  return acao;
}

async function doEdit(acao, valor) {
  const ids = st.targets();
  if (!ids.length) return;
  try {
    const r = await st.edit(acao, valor, ids);
    if (ids.length > 1) toast(`${ids.length} fotos: ${descr(acao, valor)}.`);
    else if (acao === 'my_selection' || acao === 'rejected') {
      const p = S.byId.get(ids[0]);
      if (acao === 'my_selection') toast(p.my_selection ? 'Na minha seleção.' : 'Fora da minha seleção.');
      else toast(p.rejected ? 'Rejeitada.' : 'Não está mais rejeitada.');
    }
    return r;
  } catch (e) { toast(e.message, 'err'); }
}

async function doKeep() {
  const id = S.view === 'compare' ? S.compareIds[S.compareActive] : S.current;
  const p = S.byId.get(id);
  if (!p) return;
  if (p.group_id == null) { toast('Esta foto não está em um grupo de duplicadas.'); return; }
  try {
    const r = await st.keepInGroup(p.group_id, id);
    const n = st.groupMembers(p.group_id).length - 1;
    toast(`Mantida ${p.name}; ${plural(n, 'outra virou duplicada', 'outras viraram duplicadas')}.`);
    return r;
  } catch (e) { toast(e.message, 'err'); }
}

async function doSwap() {
  const id = S.view === 'compare' ? S.compareIds[S.compareActive] : S.current;
  const p = S.byId.get(id);
  if (!p) return;
  if (p.group_id == null) { toast('Esta foto não está em um grupo de duplicadas.'); return; }
  try {
    const r = await st.swapInGroup(p.group_id, id);
    const antiga = r.trocada != null ? S.byId.get(r.trocada) : null;
    toast(antiga ? `${p.name} agora é a escolhida; ${antiga.name} virou duplicada.` : `${p.name} agora é a escolhida do grupo.`);
    return r;
  } catch (e) { toast(e.message, e.status === 409 ? 'info' : 'err'); }
}

async function doUndo() {
  try {
    const r = await st.undo();
    if (r.recarregar) {
      if (r.target_percent != null) {
        $('inp-target').value = r.target_percent;
        if (S.proj) S.proj.target_percent = r.target_percent;
      }
      await reload();
    }
    if (!r.desfeitas) toast('Nada para desfazer.');
    else toast(`Desfeito: ${r.acao}${r.n_fotos > 1 ? ` (${r.n_fotos} fotos)` : ''}.`);
  } catch (e) { toast(e.message, 'err'); }
}

async function doTarget(e) {
  e?.preventDefault();
  const inp = $('inp-target');
  const pct = Math.max(1, Math.min(100, Math.round(+inp.value || 25)));
  inp.value = pct;
  const btn = $('btn-target');
  btn.classList.add('busy');
  btn.textContent = 'Calculando…';
  try {
    const r = await api.post('/api/target', { percent: pct });
    if (S.proj) S.proj.target_percent = r.percent;
    // devolve o teclado ao Decup: senão o próximo atalho (8, Ctrl+Z...) cai dentro do campo
    inp.blur();
    await reload();
    const c = r.contagens || {};
    toast(`Meta de ${r.percent}%: ${(c.selected || 0) + (c.highlight || 0)} escolhidas (${c.highlight || 0} destaques). Ctrl+Z desfaz.`, 'ok', 4200);
  } catch (err) {
    inp.value = S.proj?.target_percent ?? 25;
    inp.blur();
    if (err.status === 503) toast(`Meta de ${pct}% guardada. ${err.message}`, 'info', 6000);
    else toast(err.message, 'err');
  } finally {
    btn.classList.remove('busy');
    btn.textContent = 'Aplicar';
  }
}

function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
  else document.documentElement.requestFullscreen().catch(() => toast('Não consegui entrar em tela cheia.'));
}

function toggleNotes() {
  S.notes = !S.notes;
  savePref('notes', S.notes);
  onNotes();
  toast(S.notes ? 'Notas dos rostos visíveis.' : 'Notas dos rostos escondidas.');
}

function nav(delta, shift) {
  if (S.view === 'compare') { moveActive(delta > 0 ? 1 : -1); status(); return; }
  st.stepTo(delta, shift && S.view === 'grid' ? { extend: true } : {});
}

// ---------------------------------------------------------------- teclado
const LABEL_KEY = { 6: 'Red', 7: 'Yellow', 8: 'Green', 9: 'Blue', '-': 'Purple', '=': null };

function onKey(e) {
  const v = app.dataset.view;
  if (v === 'home' || v === 'boot') return;
  if (anyOpen()) return;
  const t = e.target;
  if (t && t.closest && t.closest('input:not([type=range]):not([type=checkbox]), textarea, select, [contenteditable="true"]')) {
    if (e.key === 'Escape') t.blur();
    return;
  }
  let k = e.key;
  if (k === 'Dead' && (e.code === 'Quote' || e.code === 'Backquote')) k = "'";
  if (e.ctrlKey || e.metaKey) {
    const kl = k.toLowerCase();
    if (kl === 'z' && !e.shiftKey) { e.preventDefault(); doUndo(); }
    else if (kl === 'a') {
      e.preventDefault();
      if (S.view === 'grid') {
        st.selectAll();
        const dentro = S.visible.reduce((a, v) => a + (v.stack ? v.n - 1 : 0), 0);
        if (dentro) toast(`${plural(S.selection.size, 'item selecionado', 'itens selecionados')}. As teclas valem para as capas das pilhas; ${plural(dentro, 'foto dentro das pilhas não muda', 'fotos dentro das pilhas não mudam')} (desligue “Pilhas” para pegar todas).`, 'info', 6000);
      }
    }
    else if (kl === 'd') { e.preventDefault(); st.selectNone(); }
    return;
  }
  if (e.altKey) return;
  if (handleKey(k, e)) e.preventDefault();
}

function handleKey(k, e) {
  if (/^[0-5]$/.test(k)) { doEdit('rating', +k); return true; }
  if (k in LABEL_KEY) { doEdit('label', LABEL_KEY[k]); return true; }
  switch (k) {
    case 'x': case 'X': doEdit('clear'); return true;
    case 'd': case 'D': doEdit('my_selection', null); return true;
    case 'r': case 'R': doEdit('rejected', null); return true;
    case 'z': case 'Z': doKeep(); return true;
    case 's': case 'S': doSwap(); return true;
    case ',': case '.': {
      if (S.view === 'compare') { moveActive(k === '.' ? 1 : -1); status(); return true; }
      const r = st.dupStep(k === '.' ? 1 : -1);
      if (r === 'sem-grupo') toast('Esta foto não tem duplicadas.');
      else if (r === 'fim') toast(k === '.' ? 'Esta é a última foto do grupo.' : 'Esta é a primeira foto do grupo.');
      return true;
    }
    case ';': case "'": {
      if (S.view === 'compare') { toast('No comparar, use ← → (ou , .) para trocar a foto ativa. Esc volta.'); return true; }
      if (!st.groupStep(k === "'" ? 1 : -1)) toast(k === "'" ? 'Não há mais grupos à frente.' : 'Não há grupos antes desta.');
      return true;
    }
    case 'ArrowLeft': nav(-1, e.shiftKey); return true;
    case 'ArrowRight': nav(1, e.shiftKey); return true;
    case 'ArrowUp': if (S.view === 'grid') nav(-cols(), e.shiftKey); else if (S.view === 'loupe') nav(-1); return true;
    case 'ArrowDown': if (S.view === 'grid') nav(cols(), e.shiftKey); else if (S.view === 'loupe') nav(1); return true;
    case 'Home': if (S.view !== 'compare') st.goIndex(0, e.shiftKey && S.view === 'grid' ? { extend: true } : {}); return true;
    case 'End': if (S.view !== 'compare') st.goIndex(S.visible.length - 1, e.shiftKey && S.view === 'grid' ? { extend: true } : {}); return true;
    case 'PageDown': if (S.view === 'grid') nav(cols() * rowsPerPage(), e.shiftKey); return true;
    case 'PageUp': if (S.view === 'grid') nav(-cols() * rowsPerPage(), e.shiftKey); return true;
    case 'Enter': case 'l': case 'L':
      if (S.view === 'compare') { const id = S.compareIds[S.compareActive]; if (id != null) st.goId(id); }
      if (S.current != null) setView('loupe');
      return true;
    case 'c': case 'C': startCompare(); return true;
    case 'g': case 'G': if (S.view === 'compare') back(); else setView('grid'); return true;
    case ' ':
      if (S.view === 'loupe') toggleZoom();
      else if (S.view === 'compare') toggleZoomCompare();
      else if (S.current != null) setView('loupe');
      return true;
    case 'f': case 'F': toggleFullscreen(); return true;
    case 'i': case 'I': case 'q': case 'Q': toggleNotes(); return true;
    case '?': openHelp(); return true;
    case 'Escape':
      if (S.view === 'loupe' && isZoomed()) unzoom();
      else if (S.view === 'compare' && isCompareZoomed()) unzoomAll();
      else if (S.view !== 'grid') back();
      else if (S.selection.size > 1) st.selectNone();
      return true;
    default: return false;
  }
}

// ---------------------------------------------------------------- mudanças do estado
st.setHooks({
  changed(kind, extra) {
    if (kind === 'current' || kind === 'selection') {
      if (S.view === 'grid') { paintSel(); ensureVisible(S.current); drawStrip(); }
      else if (S.view === 'loupe') renderLoupe();
      status();
      return;
    }
    if (kind === 'visible' || kind === 'filter') {
      if (kind === 'filter') renderSidebar();
      if (S.view === 'grid') { layout(); ensureVisible(S.current); drawStrip(); }
      else if (S.view === 'loupe') renderLoupe();
      status();
      return;
    }
    if (kind === 'data') {
      updateCounts();
      if (S.view === 'grid') { layout(); paint(extra); drawStrip(); }
      else if (S.view === 'loupe') onLoupeData(extra);
      else if (S.view === 'compare') onCompareData(extra);
      status();
    }
  },
});

// ---------------------------------------------------------------- projeto
function setLogo(logo) {
  const src = logo?.pequeno ? '/assets/logo-pequeno.svg' : logo?.svg ? '/assets/logo.svg' : logo?.png ? '/assets/logo.png' : null;
  const im = document.querySelector('.brand-logo');
  if (src) { im.src = src; im.hidden = false; } else im.hidden = true;
  const big = $('home-logo');
  const bsrc = logo?.svg ? '/assets/logo.svg' : logo?.png ? '/assets/logo.png' : null;
  if (bsrc) { big.src = bsrc; big.hidden = false; } else big.hidden = true;
}

async function reload() {
  await st.loadPhotos();
  forgetDetails();
  renderSidebar();
  setView(S.view, true);
}

async function enterProject() {
  const r = await api.get('/api/project');
  S.proj = r.projeto;
  $('proj-name').innerHTML = `${S.proj.cliente ? `<b>${esc(S.proj.cliente)}</b> · ` : ''}${esc(S.proj.nome)}`;
  $('proj-name').title = S.proj.photos_dir || S.proj.work_dir;
  $('tag-fixture').hidden = !S.proj.fixture;
  const pastaBanco = (S.proj.work_dir || '').split(/[\\/]/).pop();
  $('tag-fixture').textContent = pastaBanco && pastaBanco !== 'Decup' ? `banco de teste · ${pastaBanco}` : 'banco de teste';
  $('tag-fixture').title = S.proj.work_dir || '';
  $('inp-target').value = S.proj.target_percent ?? 25;
  document.title = `Decup · ${S.proj.nome}`;
  S.current = null;
  S.expanded.clear();
  await st.loadPhotos();
  forgetDetails();
  stopHome();
  shellInert(false);
  renderSidebar();
  setView('grid', true);
  scrollToTop();
}

/** Com a tela inicial por cima, o resto da janela não recebe foco nem leitor de tela. */
function shellInert(on) {
  for (const sel of ['.topbar', '.sidebar', '.stage', '.statusbar']) {
    const el = document.querySelector(sel);
    if (on) el.setAttribute('inert', ''); else el.removeAttribute('inert');
  }
}

async function showHomeScreen() {
  let s;
  try { s = await api.get('/api/state'); } catch (e) { toast(e.message, 'err'); return; }
  S.motor = s.motor;
  if (S.view === 'loupe') unzoom();
  if (S.view === 'compare') unzoomAll();
  app.dataset.view = 'home';
  shellInert(true);
  document.title = 'Decup';
  showHome(s);
}

async function boot() {
  initGrid({ open: (id) => { st.setCurrent(id); setView('loupe'); }, range: (a, b) => setRange(a, b), empty: emptyMessage });
  initStrip({ onJump: (id) => { st.goId(id); } });
  initLoupe({ edit: doEdit, keep: doKeep, swap: doSwap, compareGroup: startCompare });
  initCompare({ activeChanged: status });
  initHome({ opened: () => enterProject().catch((e) => toast(e.message, 'err')), toast });
  initDialogs({ closed: () => {}, toast });
  wireSidebar();
  S.notes = pref('notes', false);

  document.addEventListener('keydown', onKey);
  document.querySelectorAll('[data-view-btn]').forEach((b) => b.addEventListener('click', () => {
    const v = b.dataset.viewBtn;
    if (v === 'compare') startCompare(); else if (S.view === 'compare' && v === 'grid') back(); else setView(v);
  }));
  $('form-target').addEventListener('submit', doTarget);
  // texto inválido no campo da meta (vazio, 0, 308...): ao sair dele volta a mostrar a meta que está valendo
  $('inp-target').addEventListener('blur', () => {
    const inp = $('inp-target');
    const v = Number(inp.value);
    if (inp.value === '' || !Number.isFinite(v) || v < 1 || v > 100) inp.value = S.proj?.target_percent ?? 25;
  });
  $('inp-target').addEventListener('keydown', (e) => {
    if (e.key === 'Escape') { e.target.value = S.proj?.target_percent ?? 25; }
  });
  $('btn-undo').addEventListener('click', doUndo);
  $('btn-xmp').addEventListener('click', () => openXmp());
  $('btn-copy').addEventListener('click', () => openCopy());
  $('btn-help').addEventListener('click', openHelp);
  $('btn-home').addEventListener('click', showHomeScreen);
  document.querySelector('.brand-logo').addEventListener('error', (e) => { e.target.hidden = true; });

  let s;
  try { s = await api.get('/api/state'); } catch (e) {
    app.dataset.view = 'home';
    toast(e.message, 'err', 10000);
    return;
  }
  S.motor = s.motor;
  S.categorias = s.categorias;
  setLogo(s.logo);
  if (s.projeto?.analisado) {
    try { await enterProject(); return; } catch (e) { toast(e.message, 'err'); }
  }
  app.dataset.view = 'home';
  shellInert(true);
  showHome(s);
}

window.decup = { S }; // para conferência no console (somente leitura na prática)
boot();
