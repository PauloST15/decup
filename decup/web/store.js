// Estado da interface: fotos, filtros, pilhas de duplicadas, seleção e edições (com fila para não embaralhar).
import { api } from './api.js';

export const CATS = [
  { key: 'all', nome: 'Todas', ico: 'i-all' },
  { key: 'highlight', nome: 'Destaques', label: 'Blue' },
  { key: 'selected', nome: 'Selecionadas', label: 'Green' },
  { key: 'my_selection', nome: 'Minha seleção', ico: 'i-chosen', cls: 'chosen-ico' },
  { sep: true },
  { key: 'duplicate', nome: 'Duplicadas', label: 'Yellow' },
  { key: 'blurred', nome: 'Desfocadas', label: 'Red' },
  { key: 'closed_eyes', nome: 'Olhos fechados', label: 'Purple' },
  { key: 'unrated', nome: 'Sem nota', label: 'none' },
  { sep: true },
  { key: 'rejected', nome: 'Rejeitadas', ico: 'i-ban' },
  { key: 'unreviewed', nome: 'Não revisadas', ico: 'i-dot' },
];
export const CAT_NOME = {
  highlight: 'Destaque', selected: 'Selecionada', duplicate: 'Duplicada', blurred: 'Desfocada',
  closed_eyes: 'Olhos fechados', unrated: 'Sem nota',
};
export const CAT_LABEL = { highlight: 'Blue', selected: 'Green', duplicate: 'Yellow', blurred: 'Red', closed_eyes: 'Purple', unrated: null };
export const LABELS = [
  { l: 'Red', nome: 'Vermelho', key: '6', cat: 'Desfocada' },
  { l: 'Yellow', nome: 'Amarelo', key: '7', cat: 'Duplicada' },
  { l: 'Green', nome: 'Verde', key: '8', cat: 'Selecionada' },
  { l: 'Blue', nome: 'Azul', key: '9', cat: 'Destaque' },
  { l: 'Purple', nome: 'Roxo', key: '-', cat: 'Olhos fechados' },
];
export const LABEL_NOME = { Red: 'vermelho', Yellow: 'amarelo', Green: 'verde', Blue: 'azul', Purple: 'roxo' };

const MATCH = {
  all: () => true,
  highlight: (p) => p.category === 'highlight',
  selected: (p) => p.category === 'selected',
  my_selection: (p) => p.my_selection === 1,
  duplicate: (p) => p.category === 'duplicate',
  blurred: (p) => p.category === 'blurred',
  closed_eyes: (p) => p.category === 'closed_eyes',
  unrated: (p) => !p.category || p.category === 'unrated',
  rejected: (p) => p.rejected === 1,
  unreviewed: (p) => !p.reviewed,
};

export const S = {
  proj: null, token: '', motor: {}, categorias: {},
  photos: [], byId: new Map(), groups: new Map(),
  filter: { cat: 'all', minStars: 0, labels: new Set(), stacks: true },
  expanded: new Set(), sticky: new Set(),
  visible: [], indexOf: new Map(),
  current: null, selection: new Set(), anchor: null,
  view: 'grid', backView: 'grid', notes: false,
  compareIds: [], compareActive: 0,
  tmin: 0, tmax: 0,
};

const hooks = { changed: () => {} };
export function setHooks(h) { Object.assign(hooks, h); }
const emit = (kind, extra) => hooks.changed(kind, extra);

export function setPhotos(list) {
  S.photos = list;
  S.byId = new Map(list.map((p) => [p.id, p]));
  rebuildGroups();
  const ts = list.map((p) => p.taken_at).filter((t) => t != null);
  S.tmin = ts.length ? Math.min(...ts) : 0;
  S.tmax = ts.length ? Math.max(...ts) : 0;
}

function rebuildGroups() {
  S.groups = new Map();
  for (const p of S.photos) {
    if (p.group_id == null) continue;
    if (!S.groups.has(p.group_id)) S.groups.set(p.group_id, []);
    S.groups.get(p.group_id).push(p);
  }
}

export function groupMembers(gid) { return S.groups.get(gid) || []; }

export function merge(rows) {
  let regroup = false;
  for (const r of rows) {
    const p = S.byId.get(r.id);
    if (!p) continue;
    if (p.group_id !== r.group_id) regroup = true;
    Object.assign(p, r);
  }
  if (regroup) rebuildGroups();
}

export function matches(p) {
  const f = S.filter;
  if (!MATCH[f.cat](p)) return false;
  if ((p.rating || 0) < f.minStars) return false;
  if (f.labels.size && !f.labels.has(p.label || 'none')) return false;
  return true;
}

export function counts() {
  const c = {};
  for (const k of Object.keys(MATCH)) c[k] = 0;
  for (const p of S.photos) for (const k in MATCH) if (MATCH[k](p)) c[k]++;
  return c;
}

/** A capa da pilha: a que o usuário escolheu (ou a melhor da IA), nunca uma rejeitada se houver outra. */
export function coverOf(members) {
  let best = null, bs = -Infinity;
  for (const m of members) {
    let s = 0;
    if (m.my_selection) s += 1000;
    if (m.category === 'highlight') s += 500;
    else if (m.category === 'selected') s += 400;
    s += (m.rating || 0) * 20;
    if (m.rejected) s -= 2000;
    if (m.category === 'duplicate') s -= 50;
    s -= (m.group_rank || 50) * 0.5;
    if (s > bs) { bs = s; best = m; }
  }
  return best;
}

export function computeVisible() {
  const pass = S.photos.filter((p) => S.sticky.has(p.id) || matches(p));
  const out = [];
  if (!S.filter.stacks) {
    for (const p of pass) out.push({ id: p.id });
  } else {
    const byG = new Map();
    for (const p of pass) {
      if (p.group_id == null) continue;
      if (!byG.has(p.group_id)) byG.set(p.group_id, []);
      byG.get(p.group_id).push(p);
    }
    const seen = new Set();
    for (const p of pass) {
      const mem = p.group_id == null ? null : byG.get(p.group_id);
      if (!mem || mem.length < 2) { out.push({ id: p.id }); continue; }
      if (seen.has(p.group_id)) continue;
      seen.add(p.group_id);
      if (S.expanded.has(p.group_id)) {
        mem.forEach((m, i) => out.push({ id: m.id, gid: p.group_id, pos: i + 1, n: mem.length, open: true }));
      } else {
        // a foto que acabou de ser editada (ou a atual) continua sendo a capa, para não "pular" de lugar
        const presa = mem.find((m) => m.id === S.current && S.sticky.has(m.id)) || mem.find((m) => S.sticky.has(m.id));
        const c = presa || coverOf(mem);
        out.push({ id: c.id, gid: p.group_id, n: mem.length, stack: true });
      }
    }
  }
  S.visible = out;
  S.indexOf = new Map(out.map((e, i) => [e.id, i]));
  return out;
}

export function curIndex() {
  const i = S.indexOf.get(S.current);
  return i == null ? -1 : i;
}

function clamp(v, a, b) { return Math.max(a, Math.min(b, v)); }

/** Solta as fotos "presas" (editadas e que já não passam no filtro), mantendo a que vai virar atual. */
export function releaseSticky(keepId) {
  if (!S.sticky.size) return false;
  const keep = keepId != null && S.sticky.has(keepId) && !matches(S.byId.get(keepId));
  S.sticky = new Set(keep ? [keepId] : []);
  computeVisible();
  return true;
}

export function setCurrent(id, { extend = false, toggle = false, keepSel = false } = {}) {
  if (id == null) return;
  const prev = S.current;
  S.current = id;
  if (extend) {
    const a = S.indexOf.get(S.anchor ?? prev ?? id);
    const b = S.indexOf.get(id);
    if (a == null || b == null) { S.selection = new Set([id]); S.anchor = id; }
    else {
      const [lo, hi] = a < b ? [a, b] : [b, a];
      S.selection = new Set(S.visible.slice(lo, hi + 1).map((e) => e.id));
    }
  } else if (toggle) {
    if (S.selection.has(id) && S.selection.size > 1) S.selection.delete(id);
    else S.selection.add(id);
    S.anchor = id;
  } else if (!keepSel) {
    S.selection = new Set([id]);
    S.anchor = id;
  }
  emit('current', prev);
}

export function stepTo(delta, opts = {}) {
  const n = S.visible.length;
  if (!n) return;
  let i = curIndex();
  i = i < 0 ? 0 : clamp(i + delta, 0, n - 1);
  const id = S.visible[i].id;
  if (releaseSticky(id)) emit('visible');
  setCurrent(id, opts);
}

export function goIndex(i, opts = {}) {
  const n = S.visible.length;
  if (!n) return;
  const id = S.visible[clamp(i, 0, n - 1)].id;
  if (releaseSticky(id)) emit('visible');
  setCurrent(id, opts);
}

export function goId(id, opts = {}) {
  if (!S.indexOf.has(id)) reveal(id);
  if (releaseSticky(id)) emit('visible');
  setCurrent(id, opts);
}

/** Garante que a foto aparece na lista: abre a pilha e, se o filtro a esconde, deixa presa. */
export function reveal(id) {
  const p = S.byId.get(id);
  if (!p) return;
  if (p.group_id != null && S.filter.stacks) S.expanded.add(p.group_id);
  if (!matches(p)) S.sticky.add(id);
  computeVisible();
  emit('visible');
}

export function dupStep(delta) {
  const p = S.byId.get(S.current);
  if (!p || p.group_id == null) return 'sem-grupo';
  const mem = groupMembers(p.group_id);
  const i = mem.findIndex((m) => m.id === p.id);
  const j = i + delta;
  if (j < 0 || j >= mem.length) return 'fim';
  const id = mem[j].id;
  if (!S.indexOf.has(id)) reveal(id);
  setCurrent(id);
  return 'ok';
}

export function groupStep(delta) {
  const n = S.visible.length;
  const i = curIndex();
  const g = S.byId.get(S.current)?.group_id ?? null;
  for (let k = i + delta; k >= 0 && k < n; k += delta) {
    const p = S.byId.get(S.visible[k].id);
    if (p.group_id != null && p.group_id !== g) {
      let first = k;
      while (first - 1 >= 0 && S.byId.get(S.visible[first - 1].id).group_id === p.group_id) first--;
      goIndex(first);
      return true;
    }
  }
  return false;
}

export function toggleStack(gid) {
  if (S.expanded.has(gid)) S.expanded.delete(gid); else S.expanded.add(gid);
  computeVisible();
  // a atual pode ter sumido dentro da pilha fechada: passa a ser a capa
  if (!S.indexOf.has(S.current)) {
    const e = S.visible.find((v) => v.gid === gid);
    if (e) { S.current = e.id; S.selection = new Set([e.id]); S.anchor = e.id; }
  }
  emit('visible');
}

export function setFilter(patch) {
  Object.assign(S.filter, patch);
  S.sticky.clear();
  computeVisible();
  if (!S.indexOf.has(S.current)) {
    const p = S.byId.get(S.current);
    // se a atual está escondida dentro de uma pilha visível, fica a capa
    const e = p && p.group_id != null ? S.visible.find((v) => v.gid === p.group_id) : null;
    const id = e ? e.id : (S.visible[0]?.id ?? null);
    S.current = id;
    S.selection = new Set(id != null ? [id] : []);
    S.anchor = id;
  }
  emit('filter');
}

export function selectAll() { S.selection = new Set(S.visible.map((e) => e.id)); emit('selection'); }
export function selectNone() { S.selection = new Set(S.current != null ? [S.current] : []); S.anchor = S.current; emit('selection'); }

export function targets() {
  if (S.view === 'compare') { const id = S.compareIds[S.compareActive]; return id != null ? [id] : []; }
  if (S.view === 'loupe') return S.current != null ? [S.current] : [];
  if (S.selection.size > 1) return [...S.selection];
  return S.current != null ? [S.current] : [];
}

// ---------------------------------------------------------------- servidor
let fila = Promise.resolve();
export function enqueue(fn) {
  const p = fila.then(fn);
  fila = p.catch(() => {});
  return p;
}

export function applyRows(rows) {
  for (const r of rows) if (S.indexOf.has(r.id)) S.sticky.add(r.id);
  merge(rows);
  computeVisible();
  emit('data', rows.map((r) => r.id));
}

export function edit(acao, valor, ids) {
  return enqueue(async () => {
    const r = await api.post('/api/edit', { ids, acao, valor });
    applyRows(r.photos);
    return r;
  });
}

export function keepInGroup(gid, keepId) {
  return enqueue(async () => {
    const r = await api.post(`/api/group/${gid}/reject-others`, { keep_id: keepId });
    applyRows(r.photos);
    return r;
  });
}

export function swapInGroup(gid, keepId) {
  return enqueue(async () => {
    const r = await api.post(`/api/group/${gid}/swap`, { keep_id: keepId });
    applyRows(r.photos);
    return r;
  });
}

export function undo() {
  return enqueue(async () => {
    const r = await api.post('/api/undo');
    if (r.photos && r.photos.length) applyRows(r.photos);
    return r;
  });
}

export async function loadPhotos() {
  const r = await api.get('/api/photos');
  S.token = r.token;
  setPhotos(r.photos);
  S.sticky.clear();
  computeVisible();
  if (!S.byId.has(S.current)) {
    S.current = S.visible[0]?.id ?? null;
    S.selection = new Set(S.current != null ? [S.current] : []);
    S.anchor = S.current;
  }
  return r;
}

// ---------------------------------------------------------------- formatos
export function hora(t) {
  if (t == null) return '';
  return new Date(t * 1000).toLocaleTimeString('pt-BR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}
export function data(t) {
  if (t == null) return '';
  return new Date(t * 1000).toLocaleDateString('pt-BR');
}
export function plural(n, um, varios) { return `${n} ${n === 1 ? um : varios}`; }
export function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
export function icon(id, cls = '') { return `<svg class="${cls}" aria-hidden="true"><use href="#${id}"/></svg>`; }
export function starsHTML(n) {
  let s = '';
  for (let i = 0; i < n; i++) s += icon('i-star');
  return s;
}
