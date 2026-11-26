"""Nota final, melhor do grupo e categorias do Decup (rápido: só lê o que a análise já gravou).

`rescore(con, target_percent=None)` recalcula a partir dos dados salvos. Regras (revisadas em 24/10/2026 com a
verificação com uma sessão real de casamento):

1. Rostos relevantes: >= face_min_rel_width da largura (ou entre os 3 maiores) e >= face_rel_to_largest do maior rosto
   (30% quando o maior rosto está desfocado ou na borda: gente em 1º plano não "apaga" quem está em foco).
   Rostos-chave: fora da borda, entre os 3 maiores e >= eye_key_rel (80%) do maior rosto nítido; em grupo posado
   (>= 4 rostos parecidos, de frente, sorrindo, na mesma altura, sem ser plateia) todos os parecidos; em foto com
   muita gente só os 2 maiores ou perto do maior; as pessoas principais da sessão (pessoas.py) também contam.
2. Olhos (por rosto): avaliados só com landmarks bons (tamanho, perfil, EAR plausível) e rosto nítido.
   Fechados = blink >= eye_closed_blink (0,55) nos dois olhos com a cabeça de frente, ou >= eye_closed_blink_down
   (0,70) com a cabeça baixa (pitch >= 10°) — olhando para baixo a pálpebra acompanha o olhar. Guarda do sorriso
   (rindo) só com a cabeça inclinada (pitch >= 7°).
   Foto com 3+ rostos de olhos fechados/baixos (e boa parte da foto), ou rajada inteira com o rosto-chave fechado =
   "olhos fechados (momento)": oração, bênção, canto. Não é defeito (eyes_closed_any = 2); piscada isolada =
   categoria closed_eyes (eyes_closed_any = 1).
3. Foco: face_focus por rosto (f_mid_low, razão de bandas; limiar menor para rosto grande). A foto é desfocada se
   nenhum rosto relevante >= face_sharp_min_px estiver nítido, ou se for "foco errado": a pessoa principal (casal)
   desfocada com outro rosto nítido menor, ou o maior rosto, no meio do quadro, desfocado com todos os nítidos bem
   menores (foco caiu atrás). Pessoa principal nítida salva a foto. Na rajada, muito abaixo da mais nítida só
   reprova se o próprio rosto também indicar desfoque. Sem rosto grande: região mais nítida, com confirmação por
   medida normalizada (detalhe escuro com fundo desfocado de propósito não é punido).
4. Nota 0-100 = estética LAION + nitidez + olhos + sorriso + exposição; defeito corta a nota (DEFECT_FACTOR).
   Olhos não avaliados = neutro (0,6); sorriso de quem está de perfil/cabeça baixa = neutro (0,4).
5. Melhor do grupo: sem defeito e maior nota de rajada (foco com zona morta: >= 80% da mais nítida não perde;
   olhos pesam 3x; olhos não avaliados = mediana do grupo; rosto-chave meio fechado perde se outra foto estiver melhor).
6. Escolha (meta %): primeiro as cotas — 1 por rajada de >= 5 fotos e por cena (intervalo > 15 s) com >= 3 fotos
   (1 + 1 a cada 12) —, depois o resto pela nota. "Gêmeas" de uma escolhida (mesma pose em até 20 s, ou a versão
   vertical/horizontal em até 8 s) só entram se sobrar vaga (twin_keep_both=True desliga isso). Rajada grande
   (> 8 fotos ou > 6 s) pode ter uma 2ª escolhida, se for diferente. Destaques: a melhor de cada cena grande +
   o topo da nota, no máximo 1 da mesma pose por minuto.
   Categorias: olhos fechados > desfocada > destaque/selecionada (escolhidas) > duplicada (não é a melhor do grupo)
   > sem nota.

Edições do usuário são preservadas: foto revisada (reviewed=1), campo editado (tabela history) ou category diferente da
ai_category anterior não têm category/rating/label sobrescritos. A decisão da IA sempre vai para ai_category.

Tabelas extras deste módulo (não mudam o contrato de db.py):
- photo_metrics(photo_id, data JSON): EXIF técnico, nitidez por blocos, exposição média, tempos, ligações do grupo,
  e o resultado do rescore em data["score"] (defeitos, momento, foco errado, cena, gêmea, motivo da escolha,
  componentes da nota e o estado de cada rosto em score["rostos"], usado pela lupa);
- face_extra(face_id, photo_id, data JSON): blendshapes brutos, EAR, pose, f_mid_low, motivo de olhos não avaliados;
- face_embedding / face_person: vetor de identidade e pessoa de cada rosto (pessoas.py).
"""
from __future__ import annotations

import json
import time

import numpy as np

from . import db
from .config import CATEGORIES, DEFAULTS

EXTRA_SCHEMA = """
CREATE TABLE IF NOT EXISTS photo_metrics (photo_id INTEGER PRIMARY KEY REFERENCES photo(id) ON DELETE CASCADE, data TEXT);
CREATE TABLE IF NOT EXISTS face_extra (
  face_id INTEGER PRIMARY KEY REFERENCES face(id) ON DELETE CASCADE, photo_id INTEGER, data TEXT);
CREATE INDEX IF NOT EXISTS face_extra_photo ON face_extra(photo_id);
CREATE TABLE IF NOT EXISTS face_embedding (
  face_id INTEGER PRIMARY KEY REFERENCES face(id) ON DELETE CASCADE, photo_id INTEGER, vec BLOB);
CREATE TABLE IF NOT EXISTS face_person (
  face_id INTEGER PRIMARY KEY REFERENCES face(id) ON DELETE CASCADE, photo_id INTEGER, person INTEGER, sim REAL);
CREATE INDEX IF NOT EXISTS face_person_photo ON face_person(photo_id);
"""

WEIGHTS = {"aesthetic": 0.40, "sharp": 0.25, "eyes": 0.12, "smile": 0.08, "exposure": 0.15}
DEFECT_FACTOR = 0.55
GROUP_FOCUS_WEIGHT = 25.0  # pontos perdidos na escolha da melhor da rajada por estar 100% abaixo da mais nítida
GROUP_BLINK_PENALTY = 15.0  # pontos perdidos na rajada por rosto-chave meio fechado (blink 0,35 -> 0,55)
EYE_NEUTRAL = 0.6           # olhos não avaliados (sem rosto, de costas, olhando para baixo, momento)
SMILE_NEUTRAL = 0.4


def ensure_extra_schema(con):
    con.executescript(EXTRA_SCHEMA)


def current_params(con, overrides: dict | None = None) -> dict:
    p = dict(DEFAULTS)
    stored = db.get_meta(con, "scoring_params", None)
    if isinstance(stored, dict):
        p.update({k: v for k, v in stored.items() if k in p})
    if overrides:
        p.update({k: v for k, v in overrides.items() if v is not None})
    return p


def _pct_rank(values: np.ndarray) -> np.ndarray:
    """Percentil (0-1) de cada valor dentro do próprio vetor (empates na média)."""
    n = len(values)
    if n == 0:
        return values
    if n == 1:
        return np.array([0.5])
    order = values.argsort(kind="mergesort")
    ranks = np.empty(n, dtype=np.float64)
    ranks[order] = np.arange(n)
    vals = values[order]
    i = 0
    while i < n:
        j = i
        while j + 1 < n and vals[j + 1] == vals[i]:
            j += 1
        if j > i:
            ranks[order[i:j + 1]] = (i + j) / 2.0
        i = j + 1
    return ranks / (n - 1)


def _clamp(v, lo=0.0, hi=1.0):
    return max(lo, min(hi, v))


def focus_threshold(px: float, p: dict) -> float:
    """Limiar de f_mid_low: rosto grande dá valores um pouco menores mesmo nítido (0,52 -> 0,495 de 200 a 260 px)."""
    a = _clamp(((px or 0) - p["focus_big_px0"]) / max(1.0, p["focus_big_px1"] - p["focus_big_px0"]))
    return p["focus_mid_low"] + (p["focus_mid_low_big"] - p["focus_mid_low"]) * a


def face_focus(f: dict, p: dict) -> tuple[float, bool, bool]:
    """(nota de foco 0-1, desfocado?, duvidoso?) de um rosto.

    Desde 24/10/2026 a medida principal é f_mid_low (quality.band_ratio): nos 75 rostos rotulados na verificação ela
    separou desfocado de nítido muito melhor que as medidas antigas (AUC 0,989 contra 0,82-0,86), sem ser enganada
    por ruído de ISO alto ou rosto escuro. O índice de re-desfoque só reprova quando é muito alto (>= 0,85), ou
    alto (>= 0,78) com f_mid_low perto do limiar.
    Banco analisado antes disso (sem f_mid_low): regra antiga (re-desfoque + nitidez da faixa dos olhos)."""
    fml = f.get("f_mid_low")
    cr = f.get("blur_idx")
    if fml is not None:
        thr = focus_threshold(f.get("px_w") or 0, p)
        very_soft = cr is not None and (cr >= p["focus_blur_idx_max"] or
                                        (cr >= p["focus_blur_idx_mid"] and fml < thr + 0.06))
        blurred = fml < thr or very_soft
        val = _clamp((fml - 0.40) / 0.35)
        if very_soft:
            val = min(val, 0.25)
        return val, bool(blurred), bool(not blurred and fml < thr + p["focus_doubt"])
    s = float(f.get("sharp_eyes_n") or 0.0)
    lm = bool(f.get("landmarks", True))
    luma = f.get("luma")
    dark = luma is not None and luma < p["focus_dark_luma"]
    s_part = _clamp(s / 40.0)
    if cr is None:
        return s_part, bool(lm and s < p["blur_eye_min"]), False
    c_part = _clamp((0.85 - cr) / 0.35)
    if lm and not dark:
        val = 0.5 * c_part + 0.5 * s_part
        blurred = cr >= p["blur_idx_hi"] or (cr >= p["blur_idx_mid"] and s < p["blur_eye_low"]) or s < p["blur_eye_min"]
    elif lm:
        val = s_part
        blurred = s < p["blur_eye_min_dark"] or cr >= p["blur_idx_hi"]
    else:
        val = c_part
        blurred = cr >= p["blur_idx_hi"]
    return val, bool(blurred), False


def eye_state(f: dict, p: dict, faces_mod) -> dict:
    """Olhos de um rosto: avaliados?, fechados?, olhando para baixo?, meio fechados?, guarda do sorriso?"""
    ok, why = faces_mod.eyes_reliable(f, p)
    ears = [e for e in (f.get("ear_l"), f.get("ear_r")) if e is not None]
    if ok and ears and max(ears) > p["eye_max_ear"]:
        ok, why = False, why + ["landmarks quebrados"]
    bl, br = f.get("blink_l"), f.get("blink_r")
    bmin = min(bl, br) if (bl is not None and br is not None) else None
    pitch = float(f.get("pitch") or 0.0)
    smile = float(f.get("smile") or 0.0)
    down = pitch >= p["eye_pitch_down"]
    thr = p["eye_closed_blink_down"] if down else p["eye_closed_blink"]
    st = {"ok": ok, "why": why, "bmin": bmin, "thr": thr, "closed": False, "looking_down": False, "half": False,
          "smile_guard": False}
    if not ok or bmin is None:
        return st
    if bmin >= thr:
        st["closed"] = True
        # rindo com a cabeça inclinada (pálpebra só meio baixa): não é piscada
        if smile >= p["eye_smile_guard"] and bmin < p["eye_smile_guard_blink"] and pitch >= p["eye_smile_guard_pitch"]:
            st["closed"], st["smile_guard"] = False, True
    elif down and bmin >= p["eye_half_open"]:
        st["looking_down"] = True     # pálpebra baixa acompanhando o olhar (alianças, comunhão, celular)
    elif bmin >= p["eye_half_open"]:
        st["half"] = True             # só uma dica na lupa ("olho meio fechado")
    return st


def _border(f, p) -> bool:
    x, w = f.get("x_rel") or 0.0, f.get("w_rel") or 0.0
    return x < p["face_border"] or x + w > 1.0 - p["face_border"]


def _center(f):
    return ((f.get("x_rel") or 0) + (f.get("w_rel") or 0) / 2, (f.get("y_rel") or 0) + (f.get("h_rel") or 0) / 2)


def _posed(sim: list, rel: list, p) -> bool:
    """Foto de grupo posada: >= 4 rostos parecidos, quase todos de frente, pelo menos metade sorrindo, e não é
    plateia (mais de 12 rostos relevantes). Antes bastava o tamanho/frente e a plateia da igreja virava "posada"
    (124 fotos na sessão de teste), transformando convidados ao fundo em rosto-chave."""
    if len(sim) < 4 or len(rel) > 12:
        return False
    yaws = [abs(f["yaw"]) for f in sim if f.get("yaw") is not None]
    if len(yaws) < 0.7 * len(sim) or sum(y <= 20 for y in yaws) < 0.7 * len(sim):
        return False
    return sum((f.get("smile") or 0) >= 0.3 for f in sim) >= 0.5 * len(sim)


def _load_vectors(con):
    out = {}
    for r in con.execute("SELECT photo_id, vec FROM embedding"):
        v = np.frombuffer(r["vec"], dtype=np.float16).astype(np.float32)
        n = np.linalg.norm(v)
        out[r["photo_id"]] = v / n if n > 0 else v
    return out


def rescore(con, target_percent=None, params: dict | None = None) -> dict:
    from . import faces as faces_mod
    from . import pessoas

    t0 = time.time()
    ensure_extra_schema(con)
    p = current_params(con, params)
    if target_percent is None:
        target_percent = db.get_meta(con, "target_percent", None)
        if target_percent is None:
            target_percent = p["target_percent"]
    else:
        db.set_meta(con, "target_percent", float(target_percent))
    target_percent = float(target_percent)

    photos = con.execute(
        "SELECT id, name, taken_at, width, height, aesthetic, exposure_clip_hi, exposure_clip_lo, group_id, category, "
        "ai_category, rating, label, reviewed FROM photo WHERE analyzed_at IS NOT NULL AND error IS NULL "
        "ORDER BY taken_at IS NULL, taken_at, name").fetchall()
    if not photos:
        return {"total": 0, "target_percent": target_percent, "counts": {}}
    ids = [r["id"] for r in photos]
    row_of = {r["id"]: r for r in photos}
    metrics = {r["photo_id"]: json.loads(r["data"] or "{}") for r in con.execute("SELECT photo_id, data FROM photo_metrics")}
    face_rows = con.execute("SELECT f.id, f.photo_id, f.x, f.y, f.w, f.h, f.smile, f.sharpness, x.data FROM face f "
                            "LEFT JOIN face_extra x ON x.face_id=f.id").fetchall()
    person_of, known_people, main_people = pessoas.face_people(con)
    faces_by = {}
    for fr in face_rows:
        d = json.loads(fr["data"]) if fr["data"] else {}
        per = person_of.get(fr["id"])
        d.update({"id": fr["id"], "x_rel": fr["x"], "y_rel": fr["y"], "w_rel": fr["w"], "h_rel": fr["h"],
                  "smile_db": fr["smile"], "sharpness": fr["sharpness"], "person": per,
                  "main": per if per in main_people else None, "known": per in known_people})
        if d.get("px_w") is None and fr["w"] is not None:
            d["px_w"] = 0.0
        faces_by.setdefault(fr["photo_id"], []).append(d)
    edited = {}
    for r in con.execute("SELECT DISTINCT photo_id, field FROM history WHERE field IN ('category','rating','label')"):
        edited.setdefault(r["photo_id"], set()).add(r["field"])

    face_updates = []
    info = {}
    for r in photos:
        pid = r["id"]
        m = metrics.get(pid, {})
        fl = sorted(faces_by.get(pid, []), key=lambda f: -(f.get("px_w") or 0))
        for f in fl:
            f["border"] = _border(f, p)
            f["focus"], f["fblur"], f["fdoubt"] = face_focus(f, p)
            f["eyes"] = eye_state(f, p, faces_mod)
        largest_f = fl[0] if fl else None
        largest = (largest_f.get("px_w") or 0) if largest_f else 0
        # relevância: com o maior rosto desfocado ou na borda (gente em 1º plano), a régua cai para 30%
        rel_ratio = p["face_rel_to_largest"]
        if largest_f is not None and (largest_f["fblur"] or largest_f["border"]):
            rel_ratio = p["face_rel_to_largest_blurred"]
        rel_faces = []
        for i, f in enumerate(fl):
            rel_min = rel_ratio if f.get("landmarks", True) else max(0.6, rel_ratio)
            big_enough = (f.get("px_w") or 0) >= rel_min * largest
            f["relevant"] = bool(big_enough and ((f.get("w_rel") or 0) >= p["face_min_rel_width"] or i < 3))
            f["key"] = False
            if f["relevant"]:
                rel_faces.append(f)
        # ---- rostos-chave (decidem olhos fechados)
        cand = [f for f in rel_faces if not f["border"]]
        sharp_cand = [f for f in cand if not f["fblur"]]
        ref = sharp_cand[0] if sharp_cand else (cand[0] if cand else None)
        ref_px = (ref.get("px_w") or 0) if ref else 0
        sim = [f for f in cand if (f.get("px_w") or 0) >= 0.75 * ref_px]
        posed = _posed(sim, rel_faces, p)
        if posed:
            keys = list(sim)
        else:
            # os 3 maiores com >= 80% do maior nítido, e qualquer outro praticamente do mesmo tamanho (>= 90%)
            keys = [f for k, f in enumerate(cand) if (f.get("px_w") or 0) >= p["eye_key_rel"] * ref_px
                    and (k < 3 or (f.get("px_w") or 0) >= 0.9 * ref_px)]
            if len(fl) > p["crowd_faces"] and ref is not None:
                rc = _center(ref)
                top2 = {id(f) for f in cand[:2]}
                keys = [f for f in keys if id(f) in top2 or
                        np.hypot(_center(f)[0] - rc[0], _center(f)[1] - rc[1]) <= p["crowd_key_dist"]]
        for f in cand:  # pessoas principais (casal) também são rosto-chave
            if f.get("main") and f not in keys and (f.get("px_w") or 0) >= max(p["eye_key_min_px"], 0.5 * ref_px):
                keys.append(f)
        for f in keys:
            f["key"] = True
        # ---- olhos da foto: só rosto-chave grande e nítido decide
        # (faixa dos olhos sem detalhe nenhum = olho encoberto por cabelo/óculos/mão: não decide)
        deciders = [f for f in keys if (f.get("px_w") or 0) >= p["eye_key_min_px"] and not f["fblur"]
                    and f["eyes"]["ok"] and f["eyes"]["bmin"] is not None
                    and (f.get("sharp_eyes_n") is None or f["sharp_eyes_n"] >= p["eye_min_sharp_n"])]
        closed_keys = [f for f in deciders if f["eyes"]["closed"]]
        closed = bool(closed_keys)
        # momento (oração, bênção, canto): muita gente de olhos fechados/baixos ao mesmo tempo, não uma piscada.
        # Conta os rostos relevantes avaliados; exige >= 3 e uma boa parte deles (em multidão 3 piscadas é acaso)
        ev = [f for f in rel_faces if f["eyes"]["ok"] and f["eyes"]["bmin"] is not None and not f["fblur"]
              and (f.get("px_w") or 0) >= p["eye_min_face_px"]]
        n_closed = sum(1 for f in ev if f["eyes"]["closed"])
        n_low = sum(1 for f in ev if max(f.get("blink_l") or 0, f.get("blink_r") or 0) >= 0.5)
        moment = closed and ((n_closed >= p["eye_moment_faces"] and n_closed >= 0.4 * len(ev)) or
                             (n_low >= p["eye_moment_faces"] and n_low >= 0.5 * len(ev)))
        # ---- foco da foto
        subj = [f for f in rel_faces if (f.get("px_w") or 0) >= p["face_sharp_min_px"]]
        # rosto desfocado na lateral do quadro = moldura de 1º plano (leitor, convidado): não decide sozinho
        subj = [f for f in subj if not (f["fblur"] and not (p["focus_edge"] <= _center(f)[0] <= 1 - p["focus_edge"]))]
        wrong_focus = False
        if subj:
            kind = "face"
            s = max(f["focus"] for f in subj)
            main_px = max(f.get("px_w") or 0 for f in subj)
            sharp_nb = [f for f in subj if not f["fblur"] and not f["border"]]
            sharp_px = max((f.get("px_w") or 0) for f in sharp_nb) if sharp_nb else 0.0
            mains = [f for f in subj if f.get("main")]
            if any(not f["fblur"] for f in mains):
                subj_blurred = False             # o casal está nítido: foto boa
            elif mains and sharp_nb:
                # casal desfocado e foco num convidado. Benefício da dúvida: um rosto nítido quase do tamanho do
                # casal e não reconhecido pode ser o outro do casal de perfil (a identidade falha de lado)
                mpx = max(f.get("px_w") or 0 for f in mains)
                benefit = any(not f["known"] and (f.get("px_w") or 0) >= 0.8 * mpx for f in sharp_nb)
                subj_blurred = wrong_focus = bool(not benefit and mpx >= 0.8 * sharp_px)
            elif all(f["fblur"] for f in subj):
                subj_blurred = True
            else:
                # foco caiu atrás: o maior rosto, no meio do quadro, desfocado e todos os nítidos bem menores
                L = subj[0]
                cx = _center(L)[0]
                wrong_focus = bool(L["fblur"] and not L["border"] and
                                   p["wrong_focus_center"] <= cx <= 1 - p["wrong_focus_center"] and
                                   sharp_px < p["wrong_focus_ratio"] * (L.get("px_w") or 0))
                subj_blurred = wrong_focus
            if wrong_focus:
                s = min(s, max((f["focus"] for f in subj if f["fblur"]), default=s))
        else:
            sh = m.get("sharp") or {}
            top3 = float(sh.get("top3") or 0.0)
            kind, main_px, subj_blurred = "region", 0.0, None
            s = _clamp((np.log10(max(top3, 1.0)) - 2.0) / 1.3)  # ~100 -> 0, ~2000 -> 1 (LoG da região mais nítida)
        # olhos (nota): rostos-chave avaliados, sem quem olha para baixo; momento = neutro
        eye_vals = [1.0 - f["eyes"]["bmin"] for f in deciders if not f["eyes"]["looking_down"]]
        smiles = []
        for f in keys:
            if f.get("smile") is None:
                continue
            tilt = abs(f.get("yaw") or 0) > 20 or (f.get("pitch") or 0) > 10
            smiles.append(SMILE_NEUTRAL if tilt else float(f["smile"]))
        hc = [f["eyes"]["bmin"] for f in deciders if not f["eyes"]["looking_down"]]
        info[pid] = {"faces": fl, "rel": rel_faces, "keys": keys, "posed_group": posed, "kind": kind, "S": s,
                     "main_px": main_px, "subj_blurred": subj_blurred, "wrong_focus": wrong_focus,
                     "closed": closed and not moment, "moment": moment, "closed_any": closed,
                     "eye_min": None if (moment or not eye_vals) else min(eye_vals),
                     "half_closed": None if (moment or not hc) else max(hc),
                     "smile": float(np.mean(smiles)) if smiles else None}

    # ---- rajada inteira com o rosto-chave fechado = momento (oração, bênção), não piscada
    members_of = {}
    for r in photos:
        if r["group_id"] is not None:
            members_of.setdefault(r["group_id"], []).append(r["id"])
    for gid, mem in members_of.items():
        if len(mem) >= 2 and all(info[x]["closed_any"] for x in mem):
            for x in mem:
                info[x]["moment"], info[x]["closed"] = True, False
                info[x]["eye_min"] = info[x]["half_closed"] = None

    # ---- nitidez relativa (sessão por tipo + grupo)
    for kind in ("face", "region"):
        ks = [pid for pid in ids if info[pid]["kind"] == kind]
        if not ks:
            continue
        vals = np.array([info[pid]["S"] for pid in ks], dtype=np.float64)
        pr = _pct_rank(vals)
        med = float(np.median(vals))
        cut = float(np.percentile(vals, p["blur_percentile"]))
        for pid, v, q in zip(ks, vals, pr):
            info[pid]["S_pct"] = float(q)
            info[pid]["S_med"] = med
            if kind == "face":
                info[pid]["blur_session"] = bool(info[pid]["subj_blurred"])
            else:
                # sem rosto: percentil da sessão E bem abaixo da mediana E foco baixo E confirmação normalizada
                rml = (metrics.get(pid, {}).get("sharp") or {}).get("region_mid_low")
                confirm = rml is None or rml < p["region_blur_mid_low"]
                info[pid]["blur_session"] = bool(v <= cut and v < p["blur_rel_median"] * med
                                                 and v < p["blur_focus_max"] and confirm)

    def group_max(gid, pid):
        it = info[pid]
        best = 0.0
        for o in members_of.get(gid, []):
            io = info[o]
            if io["kind"] != it["kind"]:
                continue
            if it["kind"] == "face" and not (0.67 <= (io["main_px"] or 1) / max(it["main_px"], 1) <= 1.5):
                continue
            best = max(best, io["S"])
        return best

    def own_blur_signal(pid):
        it = info[pid]
        if it["kind"] == "face":
            subj = [f for f in it["rel"] if (f.get("px_w") or 0) >= p["face_sharp_min_px"]]
            if not subj:
                return False
            f = subj[0]
            fml, cr = f.get("f_mid_low"), f.get("blur_idx")
            if fml is None and cr is None:
                return True
            return bool((fml is not None and fml < p["group_blur_confirm_mid_low"]) or
                        (cr is not None and cr >= p["group_blur_confirm_blur_idx"]))
        rml = (metrics.get(pid, {}).get("sharp") or {}).get("region_mid_low")
        return rml is None or rml < p["region_blur_mid_low"]

    # ---- estética relativa
    aest = np.array([r["aesthetic"] if r["aesthetic"] is not None else np.nan for r in photos], dtype=np.float64)
    has_aest = bool(np.isfinite(aest).any())
    a_pct = _pct_rank(np.nan_to_num(aest, nan=np.nanmedian(aest) if has_aest else 0.0)) if has_aest else None

    for idx, r in enumerate(photos):
        pid = r["id"]
        it = info[pid]
        s_grp = 1.0
        if r["group_id"] is not None:
            gm = group_max(r["group_id"], pid)
            s_grp = it["S"] / gm if gm > 0 else 1.0
        it["s_grp"] = s_grp
        blur_group = (r["group_id"] is not None and s_grp < p["blur_group_ratio"] and it["S"] < p["blur_focus_max"]
                      and own_blur_signal(pid))
        it["blurred"] = bool(it.get("blur_session") or blur_group)
        s_comp = 0.6 * it.get("S_pct", 0.5) + 0.4 * s_grp
        if has_aest and r["aesthetic"] is not None:
            a_comp = 0.5 * _clamp((r["aesthetic"] - 4.0) / 3.0) + 0.5 * float(a_pct[idx])
        else:
            a_comp = s_comp
        e_comp = _clamp((it["eye_min"] - 0.3) / 0.5) if it["eye_min"] is not None else EYE_NEUTRAL
        m_comp = it["smile"] if it["smile"] is not None else SMILE_NEUTRAL
        hi, lo = r["exposure_clip_hi"] or 0.0, r["exposure_clip_lo"] or 0.0
        x_comp = 1.0 - _clamp(max(0.0, hi - 0.02) * 8 + max(0.0, lo - 0.08) * 4)
        q = 100.0 * (WEIGHTS["aesthetic"] * a_comp + WEIGHTS["sharp"] * s_comp + WEIGHTS["eyes"] * e_comp +
                     WEIGHTS["smile"] * m_comp + WEIGHTS["exposure"] * x_comp)
        it["defect"] = it["closed"] or it["blurred"]
        if it["defect"]:
            q *= DEFECT_FACTOR
        it["quality"] = round(q, 2)
        it["e_comp"] = e_comp
        it["comp"] = {"a": round(a_comp, 3), "s": round(s_comp, 3), "s_grp": round(s_grp, 3), "e": round(e_comp, 3),
                      "m": round(m_comp, 3), "x": round(x_comp, 3)}

    # ---- grupos: melhor = sem defeito e maior nota de rajada
    rank = {}
    best_of = {}
    for gid, members in members_of.items():
        evald = [info[x]["e_comp"] for x in members if info[x]["eye_min"] is not None]
        e_med = float(np.median(evald)) if evald else EYE_NEUTRAL
        hcs = [info[x]["half_closed"] for x in members if info[x]["half_closed"] is not None]
        hc_best = min(hcs) if hcs else None
        for x in members:
            it = info[x]
            e_grp = it["e_comp"] if it["eye_min"] is not None else e_med
            w_e = 100.0 * WEIGHTS["eyes"]
            focus_pen = GROUP_FOCUS_WEIGHT * max(0.0, p["group_focus_deadzone"] - it["s_grp"]) / p["group_focus_deadzone"]
            blink_pen = 0.0
            hc = it["half_closed"]
            if hc is not None and hc >= p["group_half_blink"] and hc_best is not None and hc_best < p["group_half_blink"]:
                blink_pen = GROUP_BLINK_PENALTY * _clamp((hc - p["group_half_blink"]) / 0.2)
            it["grp_score"] = (it["quality"] + w_e * (e_grp - it["e_comp"]) + p["group_eye_boost"] * w_e * e_grp
                               - focus_pen - blink_pen)
        order = sorted(members, key=lambda x: (info[x]["defect"], -info[x]["grp_score"]))
        best_of[gid] = order[0]
        for k, x in enumerate(order, start=1):
            rank[x] = k

    # ---- cenas (intervalo > scene_gap_s)
    scene_of, scenes = {}, []
    prev_t = None
    for r in photos:
        t = r["taken_at"]
        if not scenes or prev_t is None or t is None or t - prev_t > p["scene_gap_s"]:
            scenes.append([])
        scenes[-1].append(r["id"])
        scene_of[r["id"]] = len(scenes) - 1
        prev_t = t if t is not None else prev_t

    # ---- gêmeas (mesma pose de outra foto): só pelas fotos próximas no tempo
    vecs = _load_vectors(con)
    tt = {r["id"]: (r["taken_at"] or 0.0) for r in photos}
    land = {r["id"]: (r["width"] or 0) >= (r["height"] or 0) for r in photos}
    pos = {pid: k for k, pid in enumerate(ids)}
    win = max(p["twin_same_gap_s"], p["twin_hv_gap_s"], p["highlight_pose_gap_s"])

    def near(pid, gap):
        k = pos[pid]
        out = []
        for d in (-1, 1):
            j = k + d
            while 0 <= j < len(ids) and abs(tt[ids[j]] - tt[pid]) <= gap:
                out.append(ids[j])
                j += d
        return out

    def cos(a, b):
        va, vb = vecs.get(a), vecs.get(b)
        return float(va @ vb) if va is not None and vb is not None else 0.0

    def is_twin(a, b):
        dt = abs(tt[a] - tt[b])
        if land[a] == land[b]:
            return dt <= p["twin_same_gap_s"] and cos(a, b) >= p["twin_same_cos"]
        if p.get("hv_pair_both"):
            return False  # vertical x horizontal da mesma pose: o fotógrafo quer as duas
        return dt <= p["twin_hv_gap_s"] and cos(a, b) >= p["twin_hv_cos"]

    def hv_partners(pid):
        """Fotos da mesma pose na outra orientação (vertical x horizontal)."""
        return [o for o in near(pid, p["hv_pair_gap_s"])
                if land[o] != land[pid] and abs(tt[o] - tt[pid]) <= p["hv_pair_gap_s"]
                and cos(pid, o) >= p["hv_pair_min_cos"]]

    # ---- escolha (meta %)
    n = len(photos)
    n_target = int(round(n * target_percent / 100.0))
    n_high = min(n_target, int(round(n * p["highlight_percent"] / 100.0)))
    chosen, why_chosen, twin_of = [], {}, {}
    chosen_set = set()
    in_group = {}

    def big_group(gid):
        mem = members_of.get(gid, [])
        span = (max(tt[x] for x in mem) - min(tt[x] for x in mem)) if mem else 0
        return len(mem) > p["big_group_size"] or span > p["big_group_span_s"]

    def eligible(pid):
        it = info[pid]
        if it["defect"]:
            return False
        gid = row_of[pid]["group_id"]
        if gid is None or rank.get(pid, 1) == 1:
            return True
        if not big_group(gid) or in_group.get(gid, 0) >= 2:
            return False
        return all(cos(pid, x) < p["big_group_alt_cos"] for x in chosen_set if row_of[x]["group_id"] == gid)

    def twin_with_chosen(pid):
        for o in near(pid, win):
            if o in chosen_set and is_twin(pid, o):
                return o
        return None

    quota_cap = int(round(n_target * p["quota_max_share"]))  # meta pequena: as cotas não tomam a meta inteira

    def pick(pid, motivo, allow_twin=False):
        limit = quota_cap if motivo.startswith("cota") else n_target
        if pid in chosen_set or len(chosen) >= limit or not eligible(pid):
            return False
        tw = twin_with_chosen(pid)
        if tw is not None and not (allow_twin or p["twin_keep_both"]):
            twin_of.setdefault(pid, tw)
            return False
        chosen.append(pid)
        chosen_set.add(pid)
        why_chosen[pid] = motivo
        gid = row_of[pid]["group_id"]
        if gid is not None:
            in_group[gid] = in_group.get(gid, 0) + 1
        return True

    qual = lambda x: info[x]["quality"]
    # 1) rajada longa = momento que o fotógrafo achou importante: a melhor entra
    for gid in sorted((g for g, mem in members_of.items() if len(mem) >= p["group_quota_min"]),
                      key=lambda g: -qual(best_of[g])):
        pick(best_of[gid], "cota_rajada")
    # 2) cota por cena, em rodadas (1ª de cada cena, depois a 2ª das cenas grandes...)
    quota = {k: 1 + len(sc) // p["scene_quota_every"] for k, sc in enumerate(scenes) if len(sc) >= p["scene_min_photos"]}
    for rnd in range(1, max(quota.values(), default=0) + 1):
        for k in sorted(quota, key=lambda k: -max((qual(x) for x in scenes[k]), default=0)):
            have = sum(1 for x in scenes[k] if x in chosen_set)
            if have >= min(rnd, quota[k]):
                continue
            for x in sorted(scenes[k], key=lambda x: -qual(x)):
                if pick(x, "cota_cena"):
                    break
    # 3) o resto da meta pela nota
    by_q = sorted(ids, key=lambda x: -qual(x))
    for x in by_q:
        if len(chosen) >= n_target:
            break
        pick(x, "nota")
    # 4) faltou foto boa: gêmeas também, depois as 2ªs/3ªs das rajadas (meta sempre cumprida quando possível)
    promoted = 0
    for x in by_q:
        if len(chosen) >= n_target:
            break
        pick(x, "nota_gemea", allow_twin=True)
    if len(chosen) < n_target:
        extra = [x for x in ids if x not in chosen_set and not info[x]["defect"]]
        extra.sort(key=lambda x: (rank.get(x, 99), -qual(x)))
        for x in extra[:n_target - len(chosen)]:
            chosen.append(x)
            chosen_set.add(x)
            why_chosen[x] = "meta_completa"
            promoted += 1
    # 5) par vertical/horizontal (fora da meta): cada escolhida leva a melhor versão sem defeito na outra orientação
    hv_pair_of = {}
    if p.get("hv_pair_both"):
        for x in list(chosen):
            parts = hv_partners(x)
            if not parts or any(o in chosen_set for o in parts):
                continue
            ok = [o for o in parts if not info[o]["defect"]]
            if not ok:
                continue
            best = max(ok, key=lambda o: (rank.get(o, 1) == 1, qual(o)))
            chosen.append(best)
            chosen_set.add(best)
            why_chosen[best] = "par_vertical_horizontal"
            hv_pair_of[best] = x
            gid = row_of[best]["group_id"]
            if gid is not None:
                in_group[gid] = in_group.get(gid, 0) + 1
    # destaques: a melhor de cada cena grande + o topo da nota; no máximo 1 da mesma pose por minuto
    highlights = []
    hl_set = set()
    floor = float(np.percentile([qual(x) for x in chosen], 40)) if chosen else 0.0

    def pose_blocked(x):
        return any(abs(tt[x] - tt[h]) <= p["highlight_pose_gap_s"] and cos(x, h) >= p["highlight_pose_cos"]
                   for h in hl_set)

    big_scenes = [k for k, sc in enumerate(scenes) if len(sc) >= p["highlight_scene_min"]]
    for k in sorted(big_scenes, key=lambda k: -max((qual(x) for x in scenes[k] if x in chosen_set), default=0)):
        cs = sorted((x for x in scenes[k] if x in chosen_set), key=lambda x: -qual(x))
        if cs and len(highlights) < n_high and qual(cs[0]) >= floor and not pose_blocked(cs[0]):
            highlights.append(cs[0])
            hl_set.add(cs[0])
    for x in sorted(chosen, key=lambda x: -qual(x)):
        if len(highlights) >= n_high:
            break
        if x not in hl_set and not pose_blocked(x):
            highlights.append(x)
            hl_set.add(x)
    if p.get("hv_pair_both"):  # Destaque também na outra orientação da mesma pose
        for h in list(hl_set):
            for o in hv_partners(h):
                if o in chosen_set and o not in hl_set:
                    hl_set.add(o)
                    highlights.append(o)
    for pid in ids:
        it = info[pid]
        if it["closed"]:
            it["cat"] = "closed_eyes"
        elif it["blurred"]:
            it["cat"] = "blurred"
        elif pid in hl_set:
            it["cat"] = "highlight"
        elif pid in chosen_set:
            it["cat"] = "selected"
        elif row_of[pid]["group_id"] is not None and rank.get(pid, 1) > 1:
            it["cat"] = "duplicate"
        else:
            it["cat"] = "unrated"
    # momentos sem nenhuma escolhida (aviso antes de exportar)
    no_pick_scenes = [k for k, sc in enumerate(scenes)
                      if len(sc) >= p["scene_min_photos"] and not any(x in chosen_set for x in sc)]
    no_pick_groups = [g for g, mem in members_of.items()
                      if len(mem) >= p["group_quota_min"] and not any(x in chosen_set for x in mem)]

    # ---- gravação
    preserved = 0
    counts = {c: 0 for c in CATEGORIES}
    for r in photos:
        pid = r["id"]
        it = info[pid]
        cat = it["cat"]
        ed = edited.get(pid, set())
        manual = bool(r["reviewed"]) or ("category" in ed) or (
            r["category"] is not None and r["ai_category"] is not None and r["category"] != r["ai_category"])
        closed_flag = 1 if it["closed"] else (2 if it["moment"] else 0)
        sets = {"ai_category": cat, "quality": it["quality"], "sharp_subject": round(100.0 * it["S"], 1),
                "eyes_closed_any": closed_flag, "smile": it["smile"], "n_faces": len(it["faces"]),
                "group_rank": rank.get(pid)}
        if manual:
            preserved += 1
            counts[r["category"] if r["category"] in counts else cat] += 1
        else:
            sets["category"] = cat
            if "rating" not in ed:
                sets["rating"] = CATEGORIES[cat]["rating"]
            if "label" not in ed:
                sets["label"] = CATEGORIES[cat]["label"]
            counts[cat] += 1
        cols = ", ".join(f"{k}=?" for k in sets)
        con.execute(f"UPDATE photo SET {cols} WHERE id=?", (*sets.values(), pid))
        rostos = {}
        for f in it["faces"]:
            e = f["eyes"]
            ok = e["ok"]
            eo_l = (1.0 - f["blink_l"]) if ok and f.get("blink_l") is not None else None
            eo_r = (1.0 - f["blink_r"]) if ok and f.get("blink_r") is not None else None
            evaluated_focus = f["relevant"] and (f.get("px_w") or 0) >= p["face_sharp_min_px"]
            face_updates.append((eo_l, eo_r, int(e["closed"]), int(bool(evaluated_focus and f["fblur"])),
                                 int(f["relevant"]), f["id"]))
            d = {}
            if not ok:
                d["por_que"] = e["why"]
            if e["looking_down"]:
                d["olhando_baixo"] = 1
            if e["half"]:
                d["meio_fechado"] = 1
            if e["smile_guard"]:
                d["rindo"] = 1
            if evaluated_focus and f["fdoubt"]:
                d["foco_duvidoso"] = 1
            if f["border"]:
                d["borda"] = 1
            if f.get("main"):
                d["principal"] = f["main"]
            if f["key"] and (f.get("px_w") or 0) >= p["eye_key_min_px"] and f["fblur"]:
                d["desfocado_nao_decide"] = 1
            if d:
                rostos[str(f["id"])] = d
        m = metrics.get(pid, {})
        m["score"] = {"sharp_kind": it["kind"], "sharp_pct": round(it.get("S_pct", 0.5), 4),
                      "faces_min_eye_open": None if it["eye_min"] is None else round(it["eye_min"], 4),
                      "relevant_faces": len(it["rel"]), "key_face_ids": [f["id"] for f in it["keys"]],
                      "posed_group": it["posed_group"], "main_face_px": round(it["main_px"], 1),
                      "blurred": it["blurred"], "wrong_focus": it["wrong_focus"], "closed_eyes": it["closed"],
                      "closed_moment": it["moment"], "scene": scene_of.get(pid), "twin_of": twin_of.get(pid),
                      "chosen_by": why_chosen.get(pid), "hv_pair_of": hv_pair_of.get(pid), "components": it["comp"],
                      "grp_score": round(it.get("grp_score", it["quality"]), 2), "rostos": rostos,
                      "manual": manual}
        con.execute("INSERT INTO photo_metrics(photo_id, data) VALUES(?, ?) ON CONFLICT(photo_id) DO UPDATE SET "
                    "data=excluded.data", (pid, json.dumps(m, ensure_ascii=False)))
    con.executemany("UPDATE face SET eye_open_l=?, eye_open_r=?, eyes_closed=?, blurred=?, relevant=? WHERE id=?",
                    face_updates)
    for gid, members in members_of.items():
        con.execute("UPDATE grp SET size=?, best_photo_id=? WHERE id=?", (len(members), best_of[gid], gid))
    con.commit()
    result = {
        "total": n, "target_percent": target_percent, "target_count": n_target, "counts": counts,
        "groups": len(members_of), "preserved_manual": preserved, "promoted_from_groups": promoted,
        "closed_eyes_ai": sum(1 for pid in ids if info[pid]["closed"]),
        "closed_moment_ai": sum(1 for pid in ids if info[pid]["moment"]),
        "blurred_ai": sum(1 for pid in ids if info[pid]["blurred"]),
        "wrong_focus_ai": sum(1 for pid in ids if info[pid]["blurred"] and info[pid]["wrong_focus"]),
        "scenes": len(scenes), "scenes_without_pick": len(no_pick_scenes), "groups5_without_pick": len(no_pick_groups),
        "chosen_by": {k: sum(1 for v in why_chosen.values() if v == k) for k in set(why_chosen.values())},
        "twins_deferred": len(twin_of),
        "hv_pairs_added": len(hv_pair_of),
        "chosen_total": len(chosen_set),
        "aesthetic": "laion" if has_aest else "fallback-tecnico",
        "seconds": round(time.time() - t0, 3),
    }
    db.set_meta(con, "last_rescore", {**result, "ts": time.time()})
    return result


if __name__ == "__main__":
    import argparse
    from pathlib import Path

    ap = argparse.ArgumentParser(prog="decup.scoring", description="Recalcula notas/categorias de um banco do Decup")
    ap.add_argument("work_dir")
    ap.add_argument("--target", type=float, default=None)
    ap.add_argument("--regroup", action="store_true", help="refaz também os grupos (grouping.build_groups)")
    ap.add_argument("--people", action="store_true", help="refaz também as pessoas da sessão (pessoas.build_people)")
    a = ap.parse_args()
    c = db.connect(Path(a.work_dir) / "decup.sqlite")
    if a.people:
        from . import pessoas
        print(json.dumps(pessoas.build_people(c), ensure_ascii=False))
    if a.regroup:
        from . import grouping
        print(json.dumps(grouping.build_groups(c), ensure_ascii=False))
    print(json.dumps(rescore(c, a.target), ensure_ascii=False, indent=2))
