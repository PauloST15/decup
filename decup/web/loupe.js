// Lupa: foto grande, painel de rostos/decisão, tira de miniaturas e zoom 100% (RAW revelado na hora).
import { S, goId, stepTo, curIndex, esc, icon, CAT_NOME, LABELS, groupMembers, hora, data, plural } from './store.js';
import { api, img } from './api.js';

const details = new Map();
let els = {};
let nat = { w: 0, h: 0, id: null };
let loadSeq = 0;
let zoom = { on: false, nx: 0.5, ny: 0.5, id: null, fw: 0, fh: 0, full: false };
let drag = null;
let hotFace = null;
let fundoAberto = false;
let cb = {};

function posText() {
  const i = curIndex();
  if (i < 0) return '';
  let t = `${i + 1} de ${S.visible.length}`;
  const p = S.byId.get(S.current);
  if (p && p.group_id != null) {
    const mem = groupMembers(p.group_id);
    if (mem.length > 1) t += ` · foto ${mem.findIndex((m) => m.id === p.id) + 1} de ${mem.length} do grupo`;
  }
  return t;
}

export function initLoupe(callbacks) {
  cb = callbacks;
  els = {
    main: document.getElementById('lp-main'), frame: document.getElementById('lp-frame'),
    img: document.getElementById('lp-img'), faces: document.getElementById('lp-faces'),
    zoom: document.getElementById('lp-zoom'), zimg: document.getElementById('lp-zimg'),
    zchip: document.getElementById('lp-zchip'), pos: document.getElementById('lp-pos'),
    side: document.getElementById('lp-side'), film: document.getElementById('film'),
  };
  new ResizeObserver(() => { if (S.view === 'loupe') { layoutFrame(); if (zoom.on) placeZoom(); renderFilm(); } }).observe(els.main);
  document.getElementById('lp-prev').addEventListener('click', (e) => { e.stopPropagation(); stepTo(-1); });
  document.getElementById('lp-next').addEventListener('click', (e) => { e.stopPropagation(); stepTo(1); });

  els.main.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || e.target.closest('.lp-nav')) return;
    drag = { x: e.clientX, y: e.clientY, nx: zoom.nx, ny: zoom.ny, moved: false };
    els.main.setPointerCapture(e.pointerId);
  });
  els.main.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 4) drag.moved = true;
    if (zoom.on && drag.moved) {
      els.main.classList.add('panning');
      const { dw, dh } = dispSize();
      zoom.nx = drag.nx - dx / dw;
      zoom.ny = drag.ny - dy / dh;
      placeZoom();
    }
  });
  els.main.addEventListener('pointerup', (e) => {
    if (!drag) return;
    const d = drag;
    drag = null;
    els.main.classList.remove('panning');
    if (d.moved) return;
    if (zoom.on) { unzoom(); return; }
    const r = els.frame.getBoundingClientRect();
    if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) return;
    zoomTo((e.clientX - r.left) / r.width, (e.clientY - r.top) / r.height);
  });

  els.side.addEventListener('click', (e) => {
    const t = e.target.closest('[data-rate],[data-label],[data-act],[data-mem],[data-face]');
    if (!t) return;
    if (t.dataset.rate != null) cb.edit('rating', +t.dataset.rate);
    else if (t.dataset.label != null) cb.edit('label', t.dataset.label === 'none' ? null : t.dataset.label);
    else if (t.dataset.act === 'my') cb.edit('my_selection', null);
    else if (t.dataset.act === 'rej') cb.edit('rejected', null);
    else if (t.dataset.act === 'keep') cb.keep();
    else if (t.dataset.act === 'swap') cb.swap();
    else if (t.dataset.act === 'cmpgroup') cb.compareGroup();
    else if (t.dataset.mem != null) goId(+t.dataset.mem);
    else if (t.dataset.face != null) {
      const f = (details.get(S.current)?.value?.faces || []).find((x) => x.id === +t.dataset.face);
      if (f) zoomTo(f.x + f.w / 2, f.y + f.h / 2);
    }
  });
  els.side.addEventListener('mouseover', (e) => {
    const t = e.target.closest('[data-face]');
    const id = t ? +t.dataset.face : null;
    if (id !== hotFace) { hotFace = id; drawFaces(); markHotCard(); }
  });
  els.side.addEventListener('toggle', (e) => {
    if (e.target.classList?.contains('faces-more')) fundoAberto = e.target.open;
  }, true);
  els.side.addEventListener('mouseleave', () => { if (hotFace != null) { hotFace = null; drawFaces(); markHotCard(); } });
  els.film.addEventListener('click', (e) => {
    const t = e.target.closest('[data-id]');
    if (t) goId(+t.dataset.id);
  });
}

// ---------------------------------------------------------------- detalhes (rostos, grupo, tamanho do RAW)
export function detail(id) {
  let d = details.get(id);
  if (!d) {
    d = { promise: null, value: null };
    d.promise = api.get(`/api/photo/${id}`).then((v) => { d.value = v; return v; })
      .catch((err) => { details.delete(id); throw err; });
    details.set(id, d);
  }
  return d.promise;
}
export function forgetDetails() { details.clear(); }

// ---------------------------------------------------------------- imagem
export function renderLoupe() {
  if (S.view !== 'loupe') return;
  const id = S.current;
  const i = curIndex();
  els.pos.textContent = posText();
  if (id == null) {
    els.frame.hidden = true;
    els.side.innerHTML = '<p class="muted">Nenhuma foto nesta vista.</p>';
    els.film.innerHTML = '';
    return;
  }
  els.frame.hidden = false;
  showImage(id);
  renderSide();
  renderFilm();
  detail(id).then(() => { if (S.current === id && S.view === 'loupe') { renderSide(); drawFaces(); if (zoom.on && zoom.id !== id) zoomFor(id); } }).catch(() => {});
  // pré-carrega vizinhas
  for (const d of [1, -1, 2]) {
    const e = S.visible[i + d];
    if (e) { const im = new Image(); im.decoding = 'async'; im.src = img.preview(e.id, S.token); detail(e.id).catch(() => {}); }
  }
}

function showImage(id) {
  if (nat.id === id && els.img.getAttribute('src')) { layoutFrame(); drawFaces(); if (zoom.on && zoom.id !== id) zoomFor(id); return; }
  const url = img.preview(id, S.token);
  const seq = ++loadSeq;
  els.faces.innerHTML = '';
  const pre = new Image();
  pre.decoding = 'async';
  pre.src = url;
  pre.decode().then(() => {
    if (seq !== loadSeq) return;
    els.img.src = url;
    els.img.alt = S.byId.get(id)?.name || '';
    nat = { w: pre.naturalWidth, h: pre.naturalHeight, id };
    layoutFrame();
    drawFaces();
    if (zoom.on) zoomFor(id);
  }).catch(() => {
    if (seq !== loadSeq) return;
    nat = { w: 3, h: 2, id };
    els.img.removeAttribute('src');
    els.img.alt = 'Não consegui abrir a prévia desta foto';
    layoutFrame();
  });
}

function layoutFrame() {
  if (!nat.w) return;
  const r = els.main.getBoundingClientRect();
  const pad = 14;
  const cw = Math.max(50, r.width - pad * 2), ch = Math.max(50, r.height - pad * 2);
  const s = Math.min(cw / nat.w, ch / nat.h, 2.5);
  const w = Math.round(nat.w * s), h = Math.round(nat.h * s);
  Object.assign(els.frame.style, { width: `${w}px`, height: `${h}px`, left: `${Math.round((r.width - w) / 2)}px`, top: `${Math.round((r.height - h) / 2)}px` });
}

/** Etiqueta CURTA em cima da foto (o texto longo fica no painel). Sem olhos medidos: só o contorno. */
function faceTag(f, hot) {
  if (f.eyes_closed) return 'olhos fechados';
  if (f.blurred) return 'fora de foco';
  const semOlhos = f.eye_open_l == null && f.eye_open_r == null;
  if (semOlhos) return hot ? (f.olhos_motivo_curto || 'sem olhos') : null;
  if (f.olhando_baixo) return 'olhando p/ baixo';
  if (f.meio_fechado) return 'meio fechado';
  const o = Math.min(f.eye_open_l ?? 1, f.eye_open_r ?? 1);
  return `olhos ${Math.round(o * 100)}%`;
}

function drawFaces() {
  const d = details.get(S.current)?.value;
  if (!d || nat.id !== S.current) { els.faces.innerHTML = ''; return; }
  const list = d.faces.filter((f) => S.notes || f.id === hotFace);
  // com muita gente as etiquetas se atropelam: escreve só nos rostos que decidem (chave), nos com defeito e no
  // rosto sob o mouse; os outros ficam só com o contorno
  const muitos = list.filter((f) => f.relevant !== 0).length > 4;
  els.faces.innerHTML = list.map((f) => {
    const irr = f.relevant === 0;
    const cls = irr ? 'irr' : (f.eyes_closed ? 'closed' : (f.blurred ? 'blur' : ''));
    const isHot = f.id === hotFace;
    const mostra = S.notes && (isHot || (!irr && (!muitos || f.chave || f.eyes_closed || f.blurred)));
    const txt = mostra ? faceTag(f, isHot) : null;
    const tag = txt ? `<span class="ftag">${esc(txt)}</span>` : '';
    return `<div class="fbox ${cls}${isHot ? ' hot' : ''}" style="left:${f.x * 100}%;top:${f.y * 100}%;width:${f.w * 100}%;height:${f.h * 100}%">${tag}</div>`;
  }).join('');
}

function markHotCard() {
  els.side.querySelectorAll('.face-card').forEach((c) => c.classList.toggle('hot', +c.dataset.face === hotFace));
}

// ---------------------------------------------------------------- zoom 100%
function dispSize() {
  const dpr = window.devicePixelRatio || 1;
  return { dw: zoom.fw / dpr, dh: zoom.fh / dpr };
}

function mainFace(d) {
  if (!d || !d.faces || !d.faces.length) return null;
  const rel = d.faces.filter((f) => f.relevant !== 0);
  const pool = rel.length ? rel : d.faces;
  return pool.find((f) => f.eyes_closed) || pool.slice().sort((a, b) => b.w * b.h - a.w * a.h)[0];
}

/** Espaço: zoom no rosto (o que está sob o mouse no painel, o de olhos fechados ou o maior); sem rosto, no centro. */
export function toggleZoom() {
  if (S.view !== 'loupe') return;
  if (zoom.on) { unzoom(); return; }
  const d = details.get(S.current)?.value;
  const f = (hotFace != null && d?.faces.find((x) => x.id === hotFace)) || mainFace(d);
  if (f) zoomTo(f.x + f.w / 2, f.y + f.h / 2);
  else zoomTo(0.5, 0.5);
}

function zoomFor(id) {
  const d = details.get(id)?.value;
  const f = mainFace(d);
  if (f) { zoom.nx = f.x + f.w / 2; zoom.ny = f.y + f.h / 2; }
  zoomTo(zoom.nx, zoom.ny);
}

export function zoomTo(nx, ny) {
  const id = S.current;
  if (id == null || nat.id !== id) return;
  const d = details.get(id)?.value;
  let fw = d?.full_size?.[0], fh = d?.full_size?.[1];
  if (!fw || !fh) {
    const p = S.byId.get(id);
    const k = p && p.width > nat.w ? p.width / nat.w : 3.7;
    fw = nat.w * k; fh = nat.h * k;
  }
  const same = zoom.on && zoom.id === id;
  zoom = { on: true, nx, ny, id, fw, fh, full: same ? zoom.full : false };
  els.zoom.hidden = false;
  els.main.classList.add('zoomed');
  els.frame.style.visibility = 'hidden';
  els.zchip.hidden = false;
  if (!same) {
    els.zimg.src = els.img.src;
    els.zchip.textContent = '100% · revelando o RAW…';
    const full = new Image();
    full.decoding = 'async';
    full.src = img.full(id, S.token);
    full.decode().then(() => {
      if (!zoom.on || zoom.id !== id) return;
      zoom.fw = full.naturalWidth; zoom.fh = full.naturalHeight; zoom.full = true;
      els.zimg.src = full.src;
      els.zchip.textContent = '100%';
      placeZoom();
    }).catch(() => {
      if (zoom.on && zoom.id === id) els.zchip.textContent = '100% · prévia (o RAW não abriu)';
    });
  } else if (zoom.full) els.zchip.textContent = '100%';
  placeZoom();
}

function placeZoom() {
  const r = els.main.getBoundingClientRect();
  const { dw, dh } = dispSize();
  let tx = r.width / 2 - zoom.nx * dw;
  let ty = r.height / 2 - zoom.ny * dh;
  if (dw > r.width) tx = Math.min(0, Math.max(r.width - dw, tx)); else tx = (r.width - dw) / 2;
  if (dh > r.height) ty = Math.min(0, Math.max(r.height - dh, ty)); else ty = (r.height - dh) / 2;
  zoom.nx = (r.width / 2 - tx) / dw;
  zoom.ny = (r.height / 2 - ty) / dh;
  els.zimg.style.width = `${dw}px`;
  els.zimg.style.height = `${dh}px`;
  els.zimg.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
}

export function unzoom() {
  zoom.on = false;
  zoom.id = null;
  els.zoom.hidden = true;
  els.zchip.hidden = true;
  els.main.classList.remove('zoomed');
  els.frame.style.visibility = '';
}
export function isZoomed() { return zoom.on; }
export function leaveLoupe() { unzoom(); }

// ---------------------------------------------------------------- painel
function pct(v) { return v == null ? '—' : `${Math.round(v * 100)}%`; }
function num(v, casas = 0) { return v == null ? '—' : Number(v).toLocaleString('pt-BR', { maximumFractionDigits: casas, minimumFractionDigits: casas }); }

export function renderSide() {
  const id = S.current;
  const p = S.byId.get(id);
  if (!p) return;
  const d = details.get(id)?.value;
  const i = curIndex();
  const full = d?.full_size ? `${d.full_size[0]} × ${d.full_size[1]}` : '';
  let h = `<div class="ps"><div class="ph-name">${esc(p.name)}</div>` +
    `<div class="ph-sub">${hora(p.taken_at)} · ${data(p.taken_at)}${full ? ` · ${full}` : ''}</div>` +
    (p.error ? `<div class="ph-err">${icon('i-warn')}<span>${esc(p.error)}</span></div>` : '') + '</div>';

  const lab = p.label || 'none';
  const an = d?.analise;
  const why = [];
  if (an) {
    if (an.momento) why.push(['w-eyes', 'i-eye-closed', 'Olhos fechados de propósito (oração, bênção, canto): não conta como defeito.']);
    if (an.foco_errado && p.ai_category === 'blurred') why.push(['w-blur', 'i-blur', 'Foco errado: o rosto principal está fora de foco e o foco caiu em outra pessoa ou atrás.']);
    if (an.motivo_escolha && (p.ai_category === 'highlight' || p.ai_category === 'selected')) why.push(['w-info', 'i-spark', `Escolhida pela IA: ${an.motivo_escolha}.`]);
    if (an.gemea_de && an.gemea_de.name) why.push(['w-info', 'i-stack', `Quase igual a ${an.gemea_de.name.replace(/\.[^.]+$/, '')} (mesma pose ou a outra orientação), que já foi escolhida.`]);
  }
  h += `<div class="ps"><div class="ps-h">Decisão <span class="k">0–5 · 6–9 · − · =</span></div>` +
    `<span class="catpill"><span class="chip" data-l="${lab}"></span>${CAT_NOME[p.category] || 'Sem nota'}</span>` +
    (p.ai_category && p.ai_category !== p.category ? `<span class="ai-note">IA: ${CAT_NOME[p.ai_category] || p.ai_category}</span>` : '') +
    (why.length ? `<ul class="why-list">${why.map(([c, ic, t]) => `<li class="${c}">${icon(ic)}<span>${esc(t)}</span></li>`).join('')}</ul>` : '') +
    '<div class="rate-row" role="group" aria-label="Estrelas">' +
    [1, 2, 3, 4, 5].map((n) => `<button class="star-btn ${n <= p.rating ? 'on' : ''}" data-rate="${n === p.rating ? 0 : n}" title="${n} estrela${n > 1 ? 's' : ''} (${n})">${icon('i-star')}</button>`).join('') +
    '</div><div class="label-row" role="group" aria-label="Cor">' +
    LABELS.map((L) => `<button class="lab-btn ${p.label === L.l ? 'on' : ''}" data-label="${L.l}" title="${L.nome} = ${L.cat} (${L.key})"><span class="chip" data-l="${L.l}"></span></button>`).join('') +
    `<button class="lab-btn ${!p.label ? 'on' : ''}" data-label="none" title="Sem cor = Sem nota (=)"><span class="chip" data-l="none"></span></button>` +
    '</div><div class="toggle-row">' +
    `<button class="tgl ${p.my_selection ? 'on' : ''}" data-act="my">${icon('i-chosen')}Minha seleção <kbd>D</kbd></button>` +
    `<button class="tgl ${p.rejected ? 'on-rej' : ''}" data-act="rej">${icon('i-ban')}${p.rejected ? 'Rejeitada' : 'Rejeitar'} <kbd>R</kbd></button>` +
    '</div></div>';

  if (p.group_id != null) {
    const mem = groupMembers(p.group_id);
    const best = d?.grupo?.best_photo_id;
    h += `<div class="ps"><div class="ps-h">Grupo de ${mem.length} fotos parecidas <span class="k">, e . navegam</span></div><div class="members">` +
      mem.map((m) => `<button class="mem ${m.id === id ? 'cur vf' : ''} ${m.rejected ? 'rej' : ''}" data-mem="${m.id}" title="${esc(m.name)}${m.id === best ? ' · melhor pela IA' : ''}">` +
        `<img src="${img.thumb(m.id, S.token)}" alt="" loading="lazy">` +
        (m.id === best ? `<span class="best">${icon('i-spark')}</span>` : '') +
        (m.label ? `<span class="chip" data-l="${m.label}"></span>` : '') + '</button>').join('') +
      '</div><div class="grp-actions">' +
      `<button class="btn" data-act="keep" title="Esta fica; as outras do grupo viram Duplicada (amarelo) e rejeitadas">${icon('i-check')}<span>Manter esta</span> <kbd>Z</kbd></button>` +
      `<button class="btn btn-quiet" data-act="swap" title="Esta vira a escolhida do grupo no lugar da que a IA escolheu; ninguém é rejeitado">${icon('i-spark')}<span>Trocar</span> <kbd>S</kbd></button>` +
      `<button class="btn btn-quiet" data-act="cmpgroup">${icon('i-compare')}<span>Comparar o grupo</span> <kbd>C</kbd></button>` +
      '</div></div>';
  }

  if (d) {
    const faces = d.faces || [];
    const principais = faces.filter((f) => f.relevant !== 0);
    const fundo = faces.filter((f) => f.relevant === 0);
    h += `<div class="ps"><div class="ps-h">Rostos (${principais.length}${fundo.length ? ` + ${fundo.length} ao fundo` : ''}) <span class="k">${S.notes ? 'I esconde as marcas' : 'I mostra na foto'}</span></div>`;
    if (!faces.length) h += '<p class="muted small">Nenhum rosto encontrado nesta foto.</p>';
    else {
      const card = (f) => {
        const o = Math.min(f.eye_open_l ?? 1, f.eye_open_r ?? 1);
        // olhos sem medida (perfil, cabeça baixa, rosto pequeno): não dizer "abertos"
        const semOlhos = f.eye_open_l == null && f.eye_open_r == null && !f.eyes_closed;
        const eyes = f.eyes_closed
          ? `<span class="fact bad-eyes" title="O número é quanto o olho está aberto">${icon('i-eye-closed')}Olhos fechados<span class="num">abertura ${pct(o)}</span></span>`
          : semOlhos
            ? `<span class="fact muted" title="${esc(f.olhos_motivo || 'não deu para medir')}">${icon('i-eye')}Olhos não avaliados<span class="num">—</span></span>`
            : f.olhando_baixo
              ? `<span class="fact" title="Pálpebra baixa acompanhando o olhar (aliança, papel, celular): não é piscada">${icon('i-eye')}Olhando para baixo<span class="num">abertura ${pct(o)}</span></span>`
              : f.meio_fechado
                ? `<span class="fact hint" title="Só uma dica: não conta como olhos fechados">${icon('i-eye')}Olho meio fechado<span class="num">abertura ${pct(o)}</span></span>`
                : `<span class="fact">${icon('i-eye')}Olhos abertos<span class="num">${pct(o)}</span></span>`;
        // o motor só mede o foco nos rostos relevantes grandes; nos outros não dizer "foco ok"
        const foco = f.blurred
          ? `<span class="fact bad-blur">${icon('i-blur')}Fora de foco<span class="num">${num(f.sharpness)}</span></span>`
          : f.foco_avaliado === false
            ? `<span class="fact muted" title="Rosto pequeno ou ao fundo: o foco da foto é medido nos rostos maiores">${icon('i-target')}Foco não medido<span class="num">—</span></span>`
            : f.foco_duvidoso
              ? `<span class="fact hint" title="Perto do limite: confira no zoom 100% (Espaço)">${icon('i-target')}Foco duvidoso<span class="num">${num(f.sharpness)}</span></span>`
              : `<span class="fact">${icon('i-target')}Foco ok<span class="num">${num(f.sharpness)}</span></span>`;
        const smile = f.smile != null ? `<span class="fact">${icon('i-face')}${f.rindo ? 'Rindo (olhos apertados)' : 'Sorriso'}<span class="num">${pct(f.smile)}</span></span>` : '';
        const quem = f.principal ? `<span class="fact muted" title="Uma das pessoas que mais aparecem na sessão (em casamento, o casal)">${icon('i-spark')}Pessoa principal</span>` : '';
        const titulo = f.relevant === 0 ? ' · rosto ao fundo, não conta para olhos e foco'
          : f.borda ? ' · rosto cortado na borda: não decide olhos fechados'
            : f.desfocado_nao_decide ? ' · rosto fora de foco: não decide olhos fechados' : '';
        return `<button class="face-card ${f.id === hotFace ? 'hot' : ''}" data-face="${f.id}" title="Clique para ver em 100%${titulo}">` +
          `<img src="${img.face(f.id, S.token)}" alt="" loading="lazy"><span class="face-facts">${eyes}${foco}${smile}${quem}</span></button>`;
      };
      h += `<div class="faces-list">${principais.map(card).join('')}</div>`;
      if (fundo.length) {
        h += `<details class="faces-more"${fundoAberto || !principais.length ? ' open' : ''}><summary>${plural(fundo.length, 'rosto ao fundo', 'rostos ao fundo')} (não contam para olhos e foco)</summary>` +
          `<div class="faces-list">${fundo.map(card).join('')}</div></details>`;
      }
    }
    h += '</div>';
  } else {
    h += '<div class="ps"><div class="ps-h">Rostos</div><p class="muted small">Carregando…</p></div>';
  }

  if (S.notes && d) {
    const ph = d.photo;
    h += '<div class="ps"><div class="ps-h">Notas da análise <span class="k">I ou Q</span></div><dl class="notes-grid">' +
      `<dt>Nota final</dt><dd>${num(ph.quality)} / 100</dd><div class="qbar"><span style="width:${Math.max(0, Math.min(100, ph.quality || 0))}%"></span></div>` +
      `<dt>Estética</dt><dd>${num(ph.aesthetic, 1)} / 10</dd>` +
      `<dt>Nitidez do assunto</dt><dd>${num(ph.sharp_subject)}</dd>` +
      `<dt>Nitidez geral</dt><dd>${num(ph.sharp_global)}</dd>` +
      `<dt>Estourado</dt><dd>${pct(ph.exposure_clip_hi)}</dd>` +
      `<dt>Sombras sem detalhe</dt><dd>${pct(ph.exposure_clip_lo)}</dd>` +
      (ph.group_id != null ? `<dt>Posição no grupo</dt><dd>${ph.group_rank ?? '—'}º de ${groupMembers(ph.group_id).length}</dd>` : '') +
      `<dt>Decisão da IA</dt><dd>${CAT_NOME[ph.ai_category] || '—'}</dd>` +
      '</dl></div>';
  }
  els.side.innerHTML = h;
  els.pos.textContent = posText();
}

// ---------------------------------------------------------------- tira
export function renderFilm() {
  if (S.view !== 'loupe') return;
  const W = els.film.clientWidth || 800;
  const n = S.visible.length;
  const i = Math.max(0, curIndex());
  const cap = Math.ceil(W / 90) + 4;
  let start = Math.max(0, i - Math.floor(cap / 2));
  const end = Math.min(n, start + cap);
  start = Math.max(0, end - cap);
  let h = '';
  for (let k = start; k < end; k++) {
    const e = S.visible[k];
    const p = S.byId.get(e.id);
    const w = Math.round(76 * ((p.width && p.height) ? p.width / p.height : 1.5));
    h += `<button class="fthumb ${e.id === S.current ? 'cur vf' : ''} ${p.rejected ? 'rej' : ''}" data-id="${e.id}" style="width:${w}px" title="${esc(p.name)}">` +
      `<img src="${img.thumb(e.id, S.token)}" alt="" decoding="async">` +
      (e.stack ? `<span class="fstack">${e.n}</span>` : '') +
      (p.label ? `<span class="chip" data-l="${p.label}"></span>` : '') + '</button>';
  }
  els.film.innerHTML = h;
  const cur = els.film.querySelector('.cur');
  if (cur) els.film.scrollLeft = cur.offsetLeft - (W - cur.offsetWidth) / 2;
}

export function onLoupeData(ids) {
  if (S.view !== 'loupe') return;
  if (ids.includes(S.current)) renderSide();
  renderFilm();
}

export function onNotes() {
  if (S.view !== 'loupe') return;
  drawFaces();
  renderSide();
}
