// Conversa com o servidor local do Decup.

export class ApiError extends Error {
  constructor(msg, status) { super(msg); this.status = status; }
}

async function req(method, url, body) {
  const opt = { method, headers: {} };
  if (body !== undefined) {
    opt.headers['Content-Type'] = 'application/json';
    opt.body = JSON.stringify(body);
  }
  let r;
  try {
    r = await fetch(url, opt);
  } catch (e) {
    throw new ApiError('O servidor do Decup não respondeu. Ele ainda está aberto?', 0);
  }
  let data = null;
  const txt = await r.text();
  try { data = txt ? JSON.parse(txt) : null; } catch { data = null; }
  if (!r.ok) {
    const msg = (data && (data.detail || data.mensagem)) || `Erro ${r.status}`;
    throw new ApiError(typeof msg === 'string' ? msg : JSON.stringify(msg), r.status);
  }
  return data;
}

export const api = {
  get: (url) => req('GET', url),
  post: (url, body = {}) => req('POST', url, body),
};

export const img = {
  thumb: (id, t) => `/img/thumb/${id}?p=${t}`,
  preview: (id, t) => `/img/preview/${id}?p=${t}`,
  full: (id, t) => `/img/full/${id}?p=${t}`,
  face: (fid, t) => `/img/face/${fid}?p=${t}`,
};
