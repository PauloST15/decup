// Confirmações que gravam arquivos (XMP e cópia) e a lista de atalhos.
import { api } from './api.js';
import { S, esc, icon, starsHTML, plural } from './store.js';

let cb = {};
const ORDEM = ['highlight', 'selected', 'duplicate', 'blurred', 'closed_eyes', 'unrated'];
const COR_PT = { Blue: 'Azul', Green: 'Verde', Yellow: 'Amarelo', Red: 'Vermelho', Purple: 'Roxo' };

export function initDialogs(callbacks) {
  cb = callbacks;
  for (const id of ['dlg-xmp', 'dlg-copy', 'dlg-help']) {
    const d = document.getElementById(id);
    d.addEventListener('close', () => cb.closed());
    d.addEventListener('click', (e) => { if (e.target === d) d.close('cancel'); });
  }
}

export function anyOpen() { return !!document.querySelector('dialog[open]'); }

function resumoResultado(res) {
  if (!res || typeof res !== 'object') return 'Pronto.';
  const nomes = {
    written: 'gravados', created: 'novos', merged: 'atualizados', backups: 'cópias de segurança (.bak)',
    copied: 'copiadas', skipped: 'puladas (já existiam no destino ou não são RAW)', xmp: 'XMP junto',
    skipped_dng: 'DNG de fora (metadados vão dentro do DNG)',
  };
  const partes = [];
  for (const [k, v] of Object.entries(res)) {
    if (k === 'bytes' && typeof v === 'number') {
      const fmt = (x, c) => x.toLocaleString('pt-BR', { maximumFractionDigits: c });
      partes.push(v >= 1024 ** 3 ? `${fmt(v / 1024 ** 3, 2)} GB` : v >= 1024 ** 2 ? `${fmt(v / 1024 ** 2, 0)} MB` : 'menos de 1 MB');
    }
    else if (typeof v === 'number' && (v || k === 'written' || k === 'copied')) partes.push(`${v} ${nomes[k] || k}`);
    else if (Array.isArray(v) && /err/i.test(k) && v.length) partes.push(`${v.length} com erro`);
  }
  return partes.length ? partes.join(' · ') : 'Pronto.';
}

function erros(res) {
  const lista = res && (res.errors || res.erros);
  if (!Array.isArray(lista) || !lista.length) return '';
  const txt = (e) => {
    if (typeof e === 'string') return e;
    const p = e.photo_id != null ? S.byId.get(e.photo_id) : null;
    return `${p ? p.name : (e.photo_id != null ? `foto ${e.photo_id}` : '')}: ${e.erro || e.error || JSON.stringify(e)}`;
  };
  return `<ul class="small muted">${lista.slice(0, 8).map((e) => `<li>${esc(txt(e))}</li>`).join('')}` +
    `${lista.length > 8 ? `<li>… e mais ${lista.length - 8}</li>` : ''}</ul>`;
}

// ---------------------------------------------------------------- XMP
export async function openXmp() {
  const dlg = document.getElementById('dlg-xmp');
  const box = document.getElementById('xmp-content');
  const ok = document.getElementById('xmp-ok');
  const cancel = document.getElementById('xmp-cancel');
  const sel = S.selection.size > 1 ? [...S.selection] : null;
  ok.hidden = false; ok.disabled = true; cancel.textContent = 'Cancelar';
  box.innerHTML = '<p class="muted">Conferindo as fotos…</p>';
  dlg.showModal();
  let tudo, so = null;
  try {
    tudo = await api.get('/api/export/xmp/resumo');
    if (sel) so = await api.get(`/api/export/xmp/resumo?ids=${sel.join(',')}`);
  } catch (e) {
    box.innerHTML = `<div class="result-err">${esc(e.message)}</div>`;
    ok.hidden = true;
    return;
  }
  const render = (r) => {
    const pastas = Object.keys(r.pastas);
    const mapa = r.mapa || S.categorias;
    const linhas = ORDEM.filter((c) => mapa[c] && r.por_categoria[c]).map((c) => {
      const m = mapa[c];
      return `<tr><td>${esc(m.nome)}</td><td>${esc(m.keyword)}</td><td class="n">${r.por_categoria[c]}</td></tr>`;
    }).join('');
    const estrelas = Object.keys(r.por_estrela).map(Number).sort((a, b) => b - a)
      .map((k) => `${k ? `<span class="stars">${starsHTML(k)}</span>` : 'sem estrela'} ${r.por_estrela[k]}`).join(' · ');
    const cores = ['Blue', 'Green', 'Yellow', 'Red', 'Purple', 'none'].filter((c) => r.por_cor[c])
      .map((c) => `${c === 'none' ? 'sem cor' : `<span class="chip" data-l="${c}"></span>${COR_PT[c]}`} ${r.por_cor[c]}`).join(' · ');
    return `<p>Vai gravar <b>${plural(r.n, 'arquivo .xmp', 'arquivos .xmp')}</b> ao lado dos RAW, com o mesmo nome de cada foto${pastas.length === 1 ? ', nesta pasta:' : ` (${pastas.length} pastas):`}</p>` +
      `<div class="path-box">${pastas.map(esc).join('<br>') || '—'}</div>` +
      '<p>Em cada foto vão as <b>estrelas e a cor que ela tem agora no Decup</b> e a <b>palavra-chave da categoria</b>' +
      ' (mais “My Selection” e “Rejected” quando for o caso, e “Decup”):</p>' +
      `<table class="map-table"><thead><tr><th>Categoria</th><th>Palavra-chave</th><th class="n">Fotos</th></tr></thead><tbody>${linhas}</tbody></table>` +
      `<p class="small">Estrelas: ${estrelas || '—'}</p><p class="small">Cores: ${cores || '—'}</p>` +
      `<p class="note-ok">${icon('i-check')}<span>Os arquivos RAW não são alterados. ${r.xmp_existentes
        ? `Já existe XMP para ${plural(r.xmp_existentes, 'foto', 'fotos')}: o Decup guarda uma cópia (.bak) quando o arquivo foi mexido fora dele e atualiza só estrelas, cor e palavras-chave, mantendo o resto.`
        : 'Nenhuma destas fotos tem XMP ainda.'}${r.nao_raw ? ` ${plural(r.nao_raw, 'foto JPG fica', 'fotos JPG ficam')} de fora (o Lightroom não lê XMP separado para JPG).` : ''}` +
      `${r.dng ? ` ${plural(r.dng, 'foto DNG fica', 'fotos DNG ficam')} de fora (no DNG o Lightroom lê os metadados de dentro do arquivo).` : ''}</span></p>` +
      (r.outras_categorias ? `<label class="check-line"><input type="checkbox" id="xmp-outras"> ` +
        `<span>${plural(r.outras_categorias, 'foto já tem', 'fotos já têm')} categoria de outro programa (${esc((r.outras_palavras || []).join(', '))}). ` +
        'Marque para <b>substituir</b> pela do Decup; sem marcar, as palavras antigas ficam junto.</span></label>' : '') +
      (r.momentos_sem_escolhida && r.momentos_sem_escolhida.length
        ? `<div class="note-warn">${icon('i-warn')}<span><b>${plural(r.momentos_sem_escolhida.length, 'momento ficou', 'momentos ficaram')} sem nenhuma foto escolhida:</b> ` +
          r.momentos_sem_escolhida.slice(0, 6).map((m) => `${esc(m.hora || '')} (${esc(m.primeira.replace(/\.[^.]+$/, ''))}, ${m.fotos} fotos)`).join(' · ') +
          `${r.momentos_sem_escolhida.length > 6 ? ' …' : ''}. Confira antes de gravar, se quiser.</span></div>`
        : '') +
      (r.motor ? '' : '<div class="result-err">O módulo que grava os XMP (decup/xmp.py) ainda não está pronto. A gravação vai falhar até ele ser instalado.</div>') +
      (r.bloqueio ? `<div class="result-err">${esc(r.bloqueio)}</div>` : '');
  };
  let escopo = 'tudo';
  const draw = () => {
    const r = escopo === 'sel' && so ? so : tudo;
    box.innerHTML = (so ? `<div class="radio-row">` +
      `<label><input type="radio" name="xmp-esc" value="tudo" ${escopo === 'tudo' ? 'checked' : ''}> Todas as fotos do projeto (${tudo.n})</label>` +
      `<label><input type="radio" name="xmp-esc" value="sel" ${escopo === 'sel' ? 'checked' : ''}> Só as ${so.n} selecionadas na grade</label></div>` : '') + render(r);
    ok.textContent = `Gravar ${plural(r.n, 'XMP', 'XMP')}`;
    ok.disabled = !r.n || !r.motor || !!r.bloqueio;
    box.querySelectorAll('input[name="xmp-esc"]').forEach((i) => i.addEventListener('change', () => { escopo = i.value; draw(); }));
  };
  draw();
  ok.onclick = async (e) => {
    e.preventDefault();
    ok.disabled = true;
    ok.textContent = 'Gravando…';
    try {
      const outras = box.querySelector('#xmp-outras');
      const r = await api.post('/api/export/xmp', { ids: escopo === 'sel' && sel ? sel : null, substituir_outras: !!(outras && outras.checked) });
      box.innerHTML = `<div class="result-ok"><b>XMP gravados.</b> ${esc(resumoResultado(r.resultado))}</div>${erros(r.resultado)}` +
        '<p class="small muted" style="margin-top:12px">No Lightroom: importe a pasta (ou use Metadados › Ler metadados do arquivo nas fotos já importadas).</p>';
      ok.hidden = true;
      cancel.textContent = 'Fechar';
    } catch (err) {
      box.insertAdjacentHTML('afterbegin', `<div class="result-err" style="margin-bottom:12px">${esc(err.message)}</div>`);
      ok.disabled = false;
      ok.textContent = 'Tentar de novo';
    }
  };
}

// ---------------------------------------------------------------- cópia
export async function openCopy() {
  const dlg = document.getElementById('dlg-copy');
  const box = document.getElementById('copy-content');
  const ok = document.getElementById('copy-ok');
  const cancel = document.getElementById('copy-cancel');
  ok.hidden = false; cancel.textContent = 'Cancelar';
  const pd = S.proj?.photos_dir || '';
  const base = pd.replace(/[\\/][^\\/]+[\\/]?$/, '');
  const sugestao = base ? `${base}\\Selecionadas Decup` : '';
  const vivas = (f) => S.photos.filter((p) => !p.rejected && f(p)).length;
  const grupos = [
    { k: 'highlight', nome: 'Destaques', n: vivas((p) => p.category === 'highlight'), on: true },
    { k: 'selected', nome: 'Selecionadas', n: vivas((p) => p.category === 'selected'), on: true },
    { k: 'my_selection', nome: 'Minha seleção', n: vivas((p) => p.my_selection === 1), on: true },
  ];
  box.innerHTML =
    '<label class="fld-label" for="copy-dest">Pasta de destino</label>' +
    `<div class="open-row"><input id="copy-dest" type="text" spellcheck="false" value="${esc(sugestao)}">` +
    `<button type="button" class="btn" id="copy-pick">${icon('i-folder')}<span>Procurar…</span></button></div>` +
    '<p style="margin-top:14px">Copiar:</p><div class="check-row">' +
    grupos.map((g) => `<label><input type="checkbox" value="${g.k}" ${g.on ? 'checked' : ''}> ${g.nome}<span class="n">${g.n}</span></label>`).join('') +
    '</div>' +
    `<p class="note-ok">${icon('i-check')}<span>Copia o RAW e o XMP (estrelas, cor e palavras-chave) de cada foto escolhida. Rejeitadas ficam de fora. Nada é movido nem apagado, e arquivo que já existe no destino não é substituído.</span></p>` +
    (S.motor.xmp ? '' : '<div class="result-err">O módulo de cópia (decup/xmp.py) ainda não está pronto. A cópia vai falhar até ele ser instalado.</div>');
  const dest = box.querySelector('#copy-dest');
  const total = () => {
    const ks = [...box.querySelectorAll('.check-row input:checked')].map((i) => i.value);
    const n = S.photos.filter((p) => !p.rejected && ks.some((k) => (k === 'my_selection' ? p.my_selection === 1 : p.category === k))).length;
    ok.textContent = `Copiar ${plural(n, 'foto', 'fotos')}`;
    ok.disabled = !n || !dest.value.trim() || !S.motor.xmp;
    return ks;
  };
  box.querySelectorAll('.check-row input').forEach((i) => i.addEventListener('change', total));
  dest.addEventListener('input', total);
  box.querySelector('#copy-pick').addEventListener('click', async () => {
    try {
      const r = await api.post('/api/pick-folder', { initial: dest.value || base || null });
      if (r.path) { dest.value = r.path; total(); }
    } catch (e) { cb.toast(e.message, 'err'); }
  });
  total();
  dlg.showModal();
  ok.onclick = async (e) => {
    e.preventDefault();
    const which = total();
    ok.disabled = true;
    ok.textContent = 'Copiando…';
    try {
      const r = await api.post('/api/export/copy', { dest_dir: dest.value.trim(), which });
      box.innerHTML = `<div class="result-ok"><b>Cópia feita.</b> ${esc(resumoResultado(r.resultado))}</div>${erros(r.resultado)}` +
        `<div class="path-box" style="margin-top:12px">${esc(r.destino)}</div>`;
      ok.hidden = true;
      cancel.textContent = 'Fechar';
    } catch (err) {
      const old = box.querySelector('.result-err.tmp');
      if (old) old.remove();
      box.insertAdjacentHTML('afterbegin', `<div class="result-err tmp" style="margin-bottom:12px">${esc(err.message)}</div>`);
      total();
    }
  };
}

// ---------------------------------------------------------------- atalhos
const K = (...ks) => ks.map((k) => `<kbd>${k}</kbd>`).join('');
const HELP = [
  ['Decidir', [
    [K('0', '–', '5'), 'Estrelas (0 tira)'],
    [K('6'), 'Vermelho = Desfocada'], [K('7'), 'Amarelo = Duplicada'], [K('8'), 'Verde = Selecionada'],
    [K('9'), 'Azul = Destaque'], [K('-'), 'Roxo = Olhos fechados'], [K('='), 'Sem cor = Sem nota'],
    [K('X'), 'Tira estrela e cor'], [K('D'), 'Minha seleção'], [K('R'), 'Rejeitar / voltar'],
    [K('Z'), 'Mantém esta; as outras do grupo viram duplicadas e rejeitadas'],
    [K('S'), 'Troca: esta vira a escolhida do grupo no lugar da da IA'],
  ]],
  ['Navegar', [
    [K('←', '→', '↑', '↓'), 'Anterior / próxima'], [K('Shift', '+ setas'), 'Selecionar várias'],
    [K(',', '.'), 'Duplicada anterior / próxima'], [K(';', "'"), 'Grupo anterior / próximo'],
    [K('Home', 'End'), 'Primeira / última'], [K('Ctrl', 'A'), 'Selecionar todas da vista'], [K('Ctrl', 'D'), 'Limpar seleção'],
    [K('Ctrl', 'Z'), 'Desfazer'],
  ]],
  ['Ver', [
    [K('Enter'), 'Lupa'], [K('L'), 'Lupa'], [K('C'), 'Comparar (2 a 4, ou o grupo)'], [K('G'), 'Grade'],
    [K('Espaço'), 'Zoom 100% no rosto ou região'], [K('I'), 'Notas dos rostos'], [K('Q'), 'Notas dos rostos'],
    [K('F'), 'Tela cheia'], [K('Esc'), 'Volta'], [K('?'), 'Esta lista'],
  ]],
];

export function openHelp() {
  const box = document.getElementById('help-content');
  box.innerHTML = '<div class="help-cols">' + HELP.map(([t, items]) =>
    `<div><h3>${t}</h3><dl>${items.map(([k, d]) => `<dt>${k}</dt><dd>${d}</dd>`).join('')}</dl></div>`).join('') +
    '</div><p class="small muted">Na grade, as teclas valem para todas as fotos selecionadas ' +
    '(com as pilhas ligadas, só para as capas: as fotos dentro da pilha não mudam); na lupa e no comparar, só para a foto ativa. ' +
    'Ao mudar a cor, as estrelas acompanham a categoria (a não ser que você já tenha mudado as estrelas à mão).</p>';
  document.getElementById('dlg-help').showModal();
}
