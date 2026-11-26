// Tela inicial: abrir pasta de fotos (caminho, Procurar… ou recentes) e analisar com progresso.
import { api } from './api.js';
import { esc, icon, plural } from './store.js';

let els = {};
let cb = {};
let inspectTimer = 0;
let lastInspect = null;
let pollTimer = 0;
let state = null;

export function initHome(callbacks) {
  cb = callbacks;
  const $ = (id) => document.getElementById(id);
  els = {
    form: $('form-open'), path: $('inp-path'), pick: $('btn-pick'), info: $('open-info'),
    review: $('btn-review'), analyze: $('btn-analyze'), reanalyze: $('btn-reanalyze'),
    progress: $('progress'), stage: $('prog-stage'), pct: $('prog-pct'), bar: $('prog-bar'), fill: $('prog-fill'),
    time: $('prog-time'), cancel: $('btn-cancel'), log: $('prog-log'),
    recentsWrap: $('recents-wrap'), recents: $('recents'), note: $('home-note'), logo: $('home-logo'),
  };
  els.logo.addEventListener('error', () => { els.logo.hidden = true; });
  els.path.addEventListener('input', () => {
    clearTimeout(inspectTimer);
    inspectTimer = setTimeout(() => inspect(els.path.value), 350);
  });
  els.form.addEventListener('submit', (e) => { e.preventDefault(); review(); });
  els.pick.addEventListener('click', pick);
  els.analyze.addEventListener('click', () => analyze());
  els.reanalyze.addEventListener('click', () => analyze());
  els.cancel.addEventListener('click', cancel);
  els.recents.addEventListener('click', (e) => {
    const b = e.target.closest('[data-wd]');
    if (!b) return;
    const path = b.dataset.pd || b.dataset.wd;
    els.path.value = path;
    openPath(b.dataset.pd ? { photos_dir: b.dataset.pd, work_dir: b.dataset.wd } : { work_dir: b.dataset.wd });
  });
}

export function showHome(st) {
  state = st;
  renderRecents(st.recentes || []);
  const p = st.projeto;
  // banco fora do lugar padrão (<projeto>\Trabalho\Decup), como os de teste: mostra a pasta do banco
  const padrao = p && /[\\/]Decup$/i.test(p.work_dir || '');
  if (p && !els.path.value) els.path.value = (padrao ? p.photos_dir : p.work_dir) || p.photos_dir || '';
  const semMotor = !st.motor?.analyze;
  els.note.hidden = !semMotor;
  els.note.textContent = semMotor
    ? 'O motor de análise ainda não está instalado neste computador. Dá para abrir e revisar pastas que já foram analisadas.'
    : '';
  if (els.path.value) inspect(els.path.value);
  else renderInfo(null);
  if (st.analise?.rodando) startPolling();
  setTimeout(() => els.path.focus(), 50);
}

function renderRecents(list) {
  els.recentsWrap.hidden = !list.length;
  els.recents.innerHTML = list.map((r) => {
    const quando = r.aberto_em ? new Date(r.aberto_em * 1000).toLocaleDateString('pt-BR', { day: '2-digit', month: '2-digit' }) : '';
    const fotos = r.n_fotos ? plural(r.n_fotos, 'foto', 'fotos') : 'não analisada';
    const banco = (r.work_dir || '').split(/[\\/]/).pop();
    const extra = banco && banco !== 'Decup' ? ` <span>· banco ${esc(banco)}</span>` : '';
    return `<li><button class="recent" data-wd="${esc(r.work_dir)}" data-pd="${esc(r.photos_dir || '')}" title="Banco: ${esc(r.work_dir)}">` +
      `<span class="r-name">${esc(r.nome)}${r.cliente ? ` <span>· ${esc(r.cliente)}</span>` : ''}${extra}</span>` +
      `<span class="r-meta">${fotos} · ${quando}</span>` +
      `<span class="r-path" title="${esc(r.photos_dir || r.work_dir)}"><bdi>${esc(r.photos_dir || r.work_dir)}</bdi></span></button></li>`;
  }).join('');
}

async function inspect(path) {
  path = (path || '').trim().replace(/^"|"$/g, '');
  if (!path) { renderInfo(null); return; }
  try {
    const r = await api.get(`/api/inspect?path=${encodeURIComponent(path)}`);
    if ((els.path.value || '').trim().replace(/^"|"$/g, '') !== path) return;
    lastInspect = { ...r, path };
    renderInfo(lastInspect);
  } catch (e) {
    renderInfo({ ok: false, mensagem: e.message });
  }
}

function renderInfo(r) {
  const motorOk = !!state?.motor?.analyze;
  els.review.hidden = els.analyze.hidden = els.reanalyze.hidden = true;
  if (!r) { els.info.textContent = 'Cole o caminho da pasta dos RAW ou use Procurar…'; return; }
  if (!r.ok) { els.info.innerHTML = `<span class="warn">${esc(r.mensagem)}</span>`; return; }
  if (r.tipo === 'trabalho') {
    els.info.innerHTML = `Banco do Decup com <b>${plural(r.n_banco || 0, 'foto', 'fotos')}</b>.`;
    els.review.hidden = !r.analisado;
    return;
  }
  const n = (r.n_raw || 0) + (r.n_img || 0);
  if (!n) { els.info.innerHTML = '<span class="warn">Nenhuma foto RAW ou JPG nesta pasta.</span>'; return; }
  const tipo = r.n_raw ? `${plural(r.n_raw, 'foto RAW', 'fotos RAW')}${r.n_img ? ` e ${r.n_img} JPG` : ''}` : plural(r.n_img, 'foto JPG', 'fotos JPG');
  if (r.analisado) {
    els.info.innerHTML = `${tipo} · <b>já analisada</b> (${plural(r.n_banco, 'foto', 'fotos')} no banco).`;
    els.review.hidden = false;
    els.reanalyze.hidden = false;
    els.reanalyze.disabled = !motorOk;
  } else {
    els.info.innerHTML = `${tipo} · ainda não analisada. O banco vai ficar em <bdi>${esc(r.work_dir)}</bdi>.`;
    els.analyze.hidden = false;
    els.analyze.disabled = !motorOk;
    els.analyze.title = motorOk ? '' : 'O motor de análise ainda não está instalado';
  }
}

async function pick() {
  els.pick.classList.add('busy');
  try {
    const r = await api.post('/api/pick-folder', { initial: els.path.value || null });
    if (r.path) { els.path.value = r.path; inspect(r.path); }
  } catch (e) {
    cb.toast(e.message, 'err');
  } finally {
    els.pick.classList.remove('busy');
  }
}

function currentBody() {
  const path = (els.path.value || '').trim().replace(/^"|"$/g, '');
  return path ? { path } : null;
}

async function openPath(body) {
  try {
    const r = await api.post('/api/open', body);
    if (r.projeto.analisado) cb.opened();
    else { els.path.value = r.projeto.photos_dir || els.path.value; inspect(els.path.value); }
  } catch (e) {
    cb.toast(e.message, 'err');
  }
}

async function review() {
  const b = currentBody();
  if (!b) { els.path.focus(); return; }
  if (lastInspect && lastInspect.ok && !lastInspect.analisado && lastInspect.tipo === 'fotos') {
    cb.toast('Esta pasta ainda não foi analisada. Use Analisar.', 'info');
    return;
  }
  await openPath(b);
}

async function analyze() {
  const b = currentBody();
  if (!b) { els.path.focus(); return; }
  try {
    await api.post('/api/open', b);
    await api.post('/api/analyze', {});
    els.log.hidden = true;
    startPolling();
  } catch (e) {
    cb.toast(e.message, 'err');
  }
}

let cancelArmed = 0;
async function cancel() {
  // dois cliques: o primeiro só pede confirmação, sem janela no meio do caminho
  if (!cancelArmed) {
    els.cancel.textContent = 'Clique de novo para parar';
    cancelArmed = setTimeout(() => { cancelArmed = 0; els.cancel.textContent = 'Cancelar análise'; }, 3500);
    return;
  }
  clearTimeout(cancelArmed);
  cancelArmed = 0;
  els.cancel.textContent = 'Cancelar análise';
  try { await api.post('/api/analyze/cancel'); } catch (e) { cb.toast(e.message, 'err'); }
}

function dur(s) {
  if (s == null || !isFinite(s)) return '';
  s = Math.max(0, Math.round(s));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60), r = s % 60;
  if (m < 60) return r ? `${m} min ${r} s` : `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

function startPolling() {
  els.progress.hidden = false;
  els.form.querySelectorAll('button').forEach((b) => { b.disabled = true; });
  clearInterval(pollTimer);
  const tick = async () => {
    let r;
    try { r = await api.get('/api/progress'); } catch { return; }
    renderProgress(r);
    if (!r.rodando) {
      clearInterval(pollTimer);
      els.form.querySelectorAll('button').forEach((b) => { b.disabled = false; });
      const ok = r.iniciada_aqui ? r.codigo_saida === 0 : !r.erro;
      if (ok) {
        cb.toast('Análise concluída.', 'ok');
        cb.opened();
      } else {
        els.stage.textContent = r.erro || 'A análise parou';
        els.cancel.hidden = true;
        if (r.log) { els.log.hidden = false; els.log.textContent = r.log; }
        inspect(els.path.value);
      }
    }
  };
  tick();
  pollTimer = setInterval(tick, 1000);
}

function renderProgress(r) {
  const p = r.pct;
  els.stage.textContent = r.erro && !r.rodando ? r.erro : (r.etapa || (r.rodando ? 'Preparando…' : '—'));
  els.pct.textContent = p != null ? `${Math.round(p)}%` : '';
  els.bar.classList.toggle('indet', p == null && r.rodando);
  els.fill.style.width = p != null ? `${p}%` : '';
  els.bar.setAttribute('aria-valuenow', p != null ? Math.round(p) : 0);
  const partes = [];
  if (r.feitas != null && r.total) partes.push(`${r.feitas} de ${r.total}`);
  if (r.decorrido_s != null) partes.push(`${dur(r.decorrido_s)} decorridos`);
  if (r.rodando && r.restante_s != null) partes.push(`cerca de ${dur(r.restante_s)} restantes`);
  if (r.mensagem && r.rodando) partes.push(r.mensagem);
  if (r.fora) partes.push('rodando fora desta janela');
  els.time.textContent = partes.join(' · ');
  els.cancel.hidden = !r.rodando || !!r.fora;
}

export function stopHome() { clearInterval(pollTimer); }
