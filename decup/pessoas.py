"""Pessoas da sessão: junta os rostos da mesma pessoa (vetor SFace de faces.py) e aponta as pessoas PRINCIPAIS —
as que aparecem em mais fotos. Num casamento são o casal (e às vezes filhos/pais muito fotografados).

Para que serve: decidir o foco e os olhos pelas pessoas que importam. Exemplo real (sessão de teste): a
noiva fora de foco e uma convidada atrás nítida — sem saber quem é a noiva, a foto passava como boa.

Não reconhece ninguém por nome e não sai do projeto: os vetores ficam só no banco da sessão (tabela face_embedding)
e o resultado na tabela face_person (face_id, photo_id, person, sim) + meta 'pessoas'.

Agrupamento: rostos "bons" (>= people_core_px, com landmarks, pouco de perfil) entram por ordem de tamanho num
agrupamento por centróide (cosseno >= people_join_cos); depois os centróides se juntam se forem muito parecidos e
todos os rostos com vetor são reatribuídos ao centróide mais próximo (>= people_assign_cos). Só conta como pessoa
"coerente" o grupo com no máximo 1,2 rosto por foto e cosseno mediano >= 0,65 (rostos desfocados ou pintados de
várias pessoas formam um grupo "lixo" com vários rostos por foto). Pessoa principal = coerente, aparece em pelo
menos people_main_min_photos fotos E em pelo menos people_main_rel da pessoa coerente mais frequente (no máximo
people_main_max pessoas). Na sessão de teste: noivo (537 fotos) e noiva (448); a terceira pessoa mais frequente (130) ficou de fora.
Rosto muito desfocado quase nunca é reconhecido (o vetor perde a identidade) — scoring.py não depende só disto.
"""
from __future__ import annotations

import json

import numpy as np

from . import db
from .config import DEFAULTS

P_KEYS = ("people_core_px", "people_join_cos", "people_merge_cos", "people_assign_cos", "people_main_min_photos",
          "people_main_rel", "people_main_max")


def _p(params: dict | None) -> dict:
    p = {k: DEFAULTS[k] for k in P_KEYS}
    if params:
        p.update({k: v for k, v in params.items() if k in p and v is not None})
    return p


def build_people(con, params: dict | None = None) -> dict:
    from .scoring import ensure_extra_schema
    ensure_extra_schema(con)
    p = _p(params)
    rows = con.execute("SELECT e.face_id, e.photo_id, e.vec, x.data FROM face_embedding e "
                       "JOIN face_extra x ON x.face_id=e.face_id").fetchall()
    con.execute("DELETE FROM face_person")
    if not rows:
        db.set_meta(con, "pessoas", {"principais": [], "pessoas": 0, "rostos_com_vetor": 0})
        con.commit()
        return {"people": 0, "main": [], "faces_with_vector": 0}
    ids = np.array([r["face_id"] for r in rows])
    photo = np.array([r["photo_id"] for r in rows])
    V = np.stack([np.frombuffer(r["vec"], dtype=np.float16).astype(np.float32) for r in rows])
    V /= np.maximum(np.linalg.norm(V, axis=1, keepdims=True), 1e-9)
    ex = [json.loads(r["data"] or "{}") for r in rows]
    px = np.array([float(d.get("px_w") or 0) for d in ex])
    yaw = np.array([abs(float(d["yaw"])) if d.get("yaw") is not None else 0.0 for d in ex])
    lm = np.array([bool(d.get("landmarks", True)) for d in ex])
    core = (px >= p["people_core_px"]) & lm & (yaw <= 35.0)

    # 1) agrupamento guloso por centróide, do maior rosto para o menor
    sums: list[np.ndarray] = []
    cents = np.zeros((0, V.shape[1]), dtype=np.float32)
    for i in np.argsort(-px):
        if not core[i]:
            continue
        v = V[i]
        if len(sums):
            s = cents @ v
            j = int(s.argmax())
            if s[j] >= p["people_join_cos"]:
                sums[j] = sums[j] + v
                cents[j] = sums[j] / max(np.linalg.norm(sums[j]), 1e-9)
                continue
        sums.append(v.copy())
        cents = np.vstack([cents, v[None, :]])
    # 2) junta centróides muito parecidos (a mesma pessoa com véu/sem véu, luz diferente)
    merged = True
    while merged and len(cents) > 1:
        merged = False
        S = cents @ cents.T
        np.fill_diagonal(S, -1)
        a, b = np.unravel_index(int(S.argmax()), S.shape)
        if S[a, b] >= p["people_merge_cos"]:
            sums[a] = sums[a] + sums[b]
            del sums[b]
            cents = np.delete(cents, b, axis=0)
            cents[a] = sums[a] / max(np.linalg.norm(sums[a]), 1e-9)
            merged = True
    # 3) reatribui todos os rostos com vetor ao centróide mais próximo (2 voltas, recalculando os centróides)
    assign = np.full(len(V), -1)
    best_sim = np.zeros(len(V))
    for _ in range(2):
        if not len(cents):
            break
        S = V @ cents.T
        assign = S.argmax(axis=1)
        best_sim = S[np.arange(len(V)), assign]
        thr = np.where(core, p["people_assign_cos"], p["people_assign_cos"] + 0.05)
        assign = np.where(best_sim >= thr, assign, -1)
        new = []
        for k in range(len(cents)):
            m = (assign == k) & core
            if m.any():
                s = V[m].sum(axis=0)
                new.append(s / max(np.linalg.norm(s), 1e-9))
            else:
                new.append(cents[k])
        cents = np.stack(new)
    # contagem de fotos por pessoa (um rosto por foto conta uma vez)
    fotos, n_rostos, sims = {}, {}, {}
    for k, ph, s in zip(assign, photo, best_sim):
        if k >= 0:
            fotos.setdefault(int(k), set()).add(int(ph))
            n_rostos[int(k)] = n_rostos.get(int(k), 0) + 1
            sims.setdefault(int(k), []).append(float(s))
    order = sorted(fotos, key=lambda k: -len(fotos[k]))
    # numeração estável: 1 = quem mais aparece
    num = {k: n + 1 for n, k in enumerate(order)}

    def coerente(k):
        # pessoa de verdade aparece uma vez por foto e seus rostos são bem parecidos com o centróide; rostos
        # desfocados/pintados de várias pessoas formam um grupo "lixo" com vários rostos por foto e cosseno baixo
        return n_rostos[k] <= 1.2 * len(fotos[k]) and float(np.median(sims[k])) >= 0.65

    limpas = [k for k in order if coerente(k)]
    top = len(fotos[limpas[0]]) if limpas else 0
    main = [num[k] for k in limpas[:int(p["people_main_max"])]
            if len(fotos[k]) >= p["people_main_min_photos"] and len(fotos[k]) >= p["people_main_rel"] * top]
    con.executemany("INSERT INTO face_person(face_id, photo_id, person, sim) VALUES(?,?,?,?)",
                    [(int(f), int(ph), num[int(k)], round(float(s), 4))
                     for f, ph, k, s in zip(ids, photo, assign, best_sim) if k >= 0])
    resumo = {"principais": main, "pessoas": len(order), "rostos_com_vetor": int(len(V)),
              "rostos_atribuidos": int((assign >= 0).sum()),
              "fotos_por_pessoa": {str(num[k]): len(fotos[k]) for k in order[:12]},
              "coerentes": [num[k] for k in limpas], "params": p}
    db.set_meta(con, "pessoas", resumo)
    con.commit()
    return {"people": len(order), "main": main, "faces_with_vector": int(len(V)),
            "photos_of_main": {str(m): resumo["fotos_por_pessoa"].get(str(m)) for m in main}}


def main_faces(con) -> dict[int, int]:
    """{face_id: person} só das pessoas principais (vazio se a sessão não tem vetores de identidade)."""
    per, _, main = face_people(con)
    return {f: k for f, k in per.items() if k in main}


def face_people(con) -> tuple[dict[int, int], set, set]:
    """({face_id: person}, pessoas coerentes (reconhecidas com segurança), pessoas principais).
    Banco sem identidade (antigo ou sem o SFace): tudo vazio."""
    try:
        info = db.get_meta(con, "pessoas", None) or {}
        per = {r[0]: r[1] for r in con.execute("SELECT face_id, person FROM face_person").fetchall()}
        return per, set(info.get("coerentes") or []), set(info.get("principais") or [])
    except Exception:  # noqa: BLE001 — banco antigo sem a tabela
        return {}, set(), set()
