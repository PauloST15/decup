"""Grupos de duplicadas/rajadas: fotos vizinhas no tempo E parecidas no embedding CLIP (cosseno).

Encadeamento: a foto entra no grupo da anterior se (a) o intervalo até a anterior é curto (group_max_gap_s) e o cosseno
com a anterior >= group_min_cosine, ou (b) o intervalo é médio (group_long_gap_s) e o cosseno é muito alto
(group_long_min_cosine, mesma pose repetida). Para não "arrastar" um grupo por uma cena que muda aos poucos, o cosseno
com a média do grupo também precisa ficar acima do limiar menos uma pequena tolerância (group_drift_tol) e, desde
24/10/2026, o cosseno com a 1ª foto do grupo precisa ficar >= group_anchor_min_cosine (âncora; na sessão de teste o
grupo de 22 fotos "saída sorrindo + beijo + abraço" virou 3 grupos, um por momento).
Troca de orientação (vertical x horizontal) e mudança de distância focal > group_focal_change (zoom) sempre abrem
grupo novo. As versões vertical/horizontal da mesma pose são tratadas como "gêmeas" na escolha (scoring.py).
Sem embedding, só agrupa fotos com até 1 s de diferença.
"""
from __future__ import annotations

import json

import numpy as np

from . import db
from .config import DEFAULTS


def _p(params: dict | None) -> dict:
    p = {"group_max_gap_s": 4.0, "group_min_cosine": 0.92, "group_long_gap_s": 20.0,
         "group_long_min_cosine": 0.95, "group_drift_tol": 0.04, "group_anchor_min_cosine": 0.90,
         "group_focal_change": 0.2}
    p.update({k: v for k, v in DEFAULTS.items() if k in p})
    if params:
        p.update({k: v for k, v in params.items() if k in p and v is not None})
    return p


def _landscape(r) -> bool | None:
    if not r["width"] or not r["height"]:
        return None
    return r["width"] >= r["height"]


def load_vectors(con, ids) -> dict:
    out = {}
    q = "SELECT photo_id, vec FROM embedding WHERE photo_id IN (%s)"
    ids = list(ids)
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for r in con.execute(q % ",".join("?" * len(chunk)), chunk):
            v = np.frombuffer(r["vec"], dtype=np.float16).astype(np.float32)
            n = np.linalg.norm(v)
            out[r["photo_id"]] = v / n if n > 0 else v
    return out


def build_groups(con, max_gap_s: float | None = None, min_cosine: float | None = None, params: dict | None = None) -> dict:
    from .scoring import ensure_extra_schema
    ensure_extra_schema(con)
    p = _p(params)
    if max_gap_s is not None:
        p["group_max_gap_s"] = float(max_gap_s)
    if min_cosine is not None:
        p["group_min_cosine"] = float(min_cosine)
    rows = con.execute("SELECT id, name, taken_at, quality, width, height FROM photo WHERE analyzed_at IS NOT NULL "
                       "AND error IS NULL ORDER BY taken_at IS NULL, taken_at, name").fetchall()
    vecs = load_vectors(con, [r["id"] for r in rows])
    focal = {}
    for m in con.execute("SELECT photo_id, data FROM photo_metrics"):
        try:
            fl = (json.loads(m["data"] or "{}").get("exif") or {}).get("focal_length")
            focal[m["photo_id"]] = float(fl) if fl else None
        except (TypeError, ValueError):
            focal[m["photo_id"]] = None
    groups, cur, centroid, anchor = [], [], None, None
    links = {}
    prev = None
    for r in rows:
        v = vecs.get(r["id"])
        link = False
        info = {}
        if prev is not None:
            gap = (r["taken_at"] - prev["taken_at"]) if (r["taken_at"] is not None and prev["taken_at"] is not None) else None
            pv = vecs.get(prev["id"])
            info["gap"] = None if gap is None else round(float(gap), 3)
            same_orient = _landscape(r) == _landscape(prev)
            f0, f1 = focal.get(prev["id"]), focal.get(r["id"])
            zoom = bool(f0 and f1 and abs(f1 - f0) / max(f0, f1) > p["group_focal_change"])
            if not same_orient:
                info["orientation_change"] = True
            if zoom:
                info["focal_change"] = True
            if not same_orient or zoom:
                link = False  # vertical x horizontal (ou zoom) = versões/enquadramentos diferentes
            elif v is not None and pv is not None and gap is not None:
                cp = float(v @ pv)
                cc = float(v @ (centroid / max(np.linalg.norm(centroid), 1e-9))) if centroid is not None else cp
                ca = float(v @ anchor) if anchor is not None else cp
                info["cos_prev"], info["cos_group"], info["cos_first"] = round(cp, 4), round(cc, 4), round(ca, 4)
                short = gap <= p["group_max_gap_s"] and cp >= p["group_min_cosine"] and \
                    cc >= p["group_min_cosine"] - p["group_drift_tol"]
                long_ = gap <= p["group_long_gap_s"] and cp >= p["group_long_min_cosine"] and \
                    cc >= p["group_long_min_cosine"] - p["group_drift_tol"]
                # âncora: a cena não pode "escorregar" aos poucos para outra (saída sorrindo -> beijo -> abraço)
                link = (short or long_) and ca >= p["group_anchor_min_cosine"]
                if (short or long_) and not link:
                    info["anchor_break"] = True
            elif gap is not None:
                link = gap <= 1.0
        links[r["id"]] = info
        if link:
            cur.append(r)
            if v is not None:
                centroid = v if centroid is None else centroid + v
                anchor = v if anchor is None else anchor
        else:
            if cur:
                groups.append(cur)
            cur = [r]
            centroid = v.copy() if v is not None else None
            anchor = v.copy() if v is not None else None
        prev = r
    if cur:
        groups.append(cur)

    con.execute("UPDATE photo SET group_id=NULL, group_rank=NULL")
    con.execute("DELETE FROM grp")
    n_groups = n_in = 0
    for g in groups:
        if len(g) < 2:
            continue
        # posição provisória: melhor nota já calculada (se houver), senão ordem de captura; scoring.rescore refaz
        order = sorted(g, key=lambda r: (-(r["quality"] or 0.0), r["taken_at"] or 0))
        cur_ = con.execute("INSERT INTO grp(size, best_photo_id) VALUES(?, ?)", (len(g), order[0]["id"]))
        gid = cur_.lastrowid
        for rank, r in enumerate(order, start=1):
            con.execute("UPDATE photo SET group_id=?, group_rank=? WHERE id=?", (gid, rank, r["id"]))
        n_groups += 1
        n_in += len(g)
    # guarda as ligações (intervalo/cosseno com a anterior) para conferência e ajuste fino
    for pid, info in links.items():
        row = con.execute("SELECT data FROM photo_metrics WHERE photo_id=?", (pid,)).fetchone()
        data = json.loads(row["data"]) if row and row["data"] else {}
        data["link"] = info
        con.execute("INSERT INTO photo_metrics(photo_id, data) VALUES(?, ?) ON CONFLICT(photo_id) DO UPDATE SET data=excluded.data",
                    (pid, json.dumps(data, ensure_ascii=False)))
    con.commit()
    db.set_meta(con, "grouping_params", p)
    return {"groups": n_groups, "photos_in_groups": n_in, "singles": len(rows) - n_in, "params": p}
