"""Análise do Decup (orquestra o motor). Uso:

    .venv\\Scripts\\python.exe -X utf8 -m decup.analyze <pasta_das_fotos> [--work-dir DIR] [--limit N] [--force]
                                                     [--workers 8] [--target 25]

- Banco: <work-dir>\\decup.sqlite (db.connect); caches: <work-dir>\\cache\\{thumb,preview,face}.
  Sem --work-dir usa config.project_work_dir(pasta) = <projeto>\\Trabalho\\Decup.
- Retomável: fotos já analisadas (analyzed_at preenchido e sem erro) são puladas; --force refaz todas.
- CPU (ProcessPool, ~8 processos): ler o RAW uma vez, JPEG embutido -> thumb/preview, meia resolução -> rostos/nitidez,
  exposição. GPU (processo principal, em lote): CLIP ViT-L/14 -> embedding + estética LAION.
- Depois: horário com desempate por ordem de arquivo (algumas câmeras não gravam subsegundos), pessoas da sessão
  (pessoas.build_people, vetor SFace), grupos e notas (rescore).
- Progresso em meta 'progress': {stage, done, total, started, finished, error, message, updated, eta_s}.
  stage: 'listando' | 'analisando' | 'agrupando' | 'notas' | 'concluido' | 'erro'.

Em Python: analyze_folder(pasta, work_dir=None, limit=None, force=False, workers=None, target_percent=None) -> dict
(bloqueia até terminar) ou spawn(...) -> subprocess.Popen (processo separado, saída em <work-dir>/analise.log).

O original nunca é alterado: só leitura do RAW. Nada é apagado.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from pathlib import Path

from . import __version__, db
from .config import DEFAULTS, IMG_EXTS, RAW_EXTS, project_work_dir

ENGINE_VERSION = f"motor-{__version__}"


# ---------------------------------------------------------------- arquivos
def scan_folder(photos_dir: Path, recursive: bool = False) -> list[Path]:
    """RAW e imagens da pasta, em ordem de nome. JPG com RAW de mesmo nome é tratado como acompanhante (ignorado)."""
    photos_dir = Path(photos_dir)
    it = photos_dir.rglob("*") if recursive else photos_dir.iterdir()
    files = [p for p in it if p.is_file() and p.suffix.lower() in (RAW_EXTS | IMG_EXTS) and not p.name.startswith("._")]
    raw_stems = {(p.parent, p.stem.lower()) for p in files if p.suffix.lower() in RAW_EXTS}
    files = [p for p in files if p.suffix.lower() in RAW_EXTS or (p.parent, p.stem.lower()) not in raw_stems]
    return sorted(files, key=lambda p: (str(p.parent).lower(), p.name.lower()))


# ---------------------------------------------------------------- processo de CPU
_W: dict = {}


def _init_worker(params: dict):
    os.environ.setdefault("OMP_NUM_THREADS", "1")
    import cv2
    cv2.setNumThreads(1)
    from . import faces, models
    yunet = models.YUNET_PATH if models.YUNET_PATH.is_file() else None
    sface = models.SFACE_PATH if models.SFACE_PATH.is_file() else None
    _W["fa"] = faces.FaceAnalyzer(models.FACE_LANDMARKER_PATH, yunet, num_faces=20, sface_path=sface)
    _W["params"] = params


def _work(task):
    pid, path, cache = task
    import numpy as np

    from . import preview, quality
    t0 = time.perf_counter()
    out = {"photo_id": pid, "ok": False}
    try:
        cache = Path(cache)
        ph = preview.load_photo(Path(path))
        t1 = time.perf_counter()
        thumb = cache / "thumb" / f"{pid}.jpg"
        prev = cache / "preview" / f"{pid}.jpg"
        preview.save_cache_images(ph.preview, thumb, prev)
        prev_arr = np.asarray(ph.preview)
        exp = quality.exposure(prev_arr)
        gray = quality.to_gray(ph.half)
        sharp = quality.global_sharpness(gray)
        t2 = time.perf_counter()
        fr = _W["fa"].analyze(ph.half, crop_prefix=cache / "face" / f"{pid}", params=_W["params"])
        t3 = time.perf_counter()
        clip = preview.clip_input(ph.preview)
        out.update({
            "ok": True, "taken_at": ph.taken_at, "exif": ph.exif, "width": ph.width, "height": ph.height,
            "orientation": ph.orientation, "source": ph.source, "half_w": int(ph.half.shape[1]),
            "half_h": int(ph.half.shape[0]), "thumb_path": str(thumb), "preview_path": str(prev),
            "sharp": sharp, "exposure": exp, "faces": fr["faces"], "detector": fr["detector"],
            "face_candidates": fr["candidates"], "clip": clip,
            "timing": {"read_decode": round(t1 - t0, 3), "cache_sharp_exp": round(t2 - t1, 3),
                       "faces": round(t3 - t2, 3), "total_cpu": round(time.perf_counter() - t0, 3)},
        })
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"
        out["trace"] = traceback.format_exc(limit=4)
    return out


# ---------------------------------------------------------------- trava (uma análise por banco)
def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


class _Lock:
    def __init__(self, path: Path):
        self.path = path

    def __enter__(self):
        if self.path.exists():
            try:
                other = int(self.path.read_text(encoding="utf-8").strip() or 0)
            except Exception:
                other = 0
            if other and other != os.getpid() and _pid_alive(other):
                raise RuntimeError(f"Já existe uma análise rodando neste projeto (processo {other}).")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(str(os.getpid()), encoding="utf-8")
        return self

    def __exit__(self, *a):
        try:
            if self.path.read_text(encoding="utf-8").strip() == str(os.getpid()):
                self.path.unlink()
        except Exception:
            pass


# ---------------------------------------------------------------- gravação
def _face_extra(f: dict) -> dict:
    keep = ("px_w", "px_h", "det_score", "landmarks", "blink_l", "blink_r", "ear_l", "ear_r", "squint_l", "squint_r",
            "look_down", "smile", "yaw", "pitch", "roll", "sharp_eyes", "sharp_eyes_n", "sharp_face", "sharp_face_n",
            "blur_idx", "luma", "f_mid_low", "eyes_reliable", "unreliable_why")
    return {k: (round(f[k], 4) if isinstance(f.get(k), float) else f.get(k)) for k in keep}


def _write_results(con, results, emb, aest, aest_ok: bool):
    import numpy as np
    now = time.time()
    k = 0
    for r in results:
        pid = r["photo_id"]
        if not r.get("ok"):
            con.execute("UPDATE photo SET analyzed_at=?, error=? WHERE id=?", (now, r.get("error", "erro"), pid))
            continue
        vec = emb[k] if emb is not None else None
        a = float(aest[k]) if (aest is not None and aest_ok) else None
        k += 1
        con.execute("DELETE FROM face_extra WHERE photo_id=?", (pid,))
        con.execute("DELETE FROM face_embedding WHERE photo_id=?", (pid,))
        con.execute("DELETE FROM face WHERE photo_id=?", (pid,))
        for f in r["faces"]:
            cur = con.execute(
                "INSERT INTO face(photo_id, x, y, w, h, eye_open_l, eye_open_r, eyes_closed, smile, sharpness, blurred, "
                "relevant, crop_path) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, f["x"], f["y"], f["w"], f["h"],
                 f["eye_open_l"] if f["eyes_reliable"] else None, f["eye_open_r"] if f["eyes_reliable"] else None,
                 0, f["smile"], f["sharp_eyes_n"], 0, 1, f.get("crop_path")))
            con.execute("INSERT INTO face_extra(face_id, photo_id, data) VALUES(?,?,?)",
                        (cur.lastrowid, pid, json.dumps(_face_extra(f), ensure_ascii=False)))
            if f.get("id_vec"):
                con.execute("INSERT INTO face_embedding(face_id, photo_id, vec) VALUES(?,?,?)",
                            (cur.lastrowid, pid, f["id_vec"]))
        if vec is not None:
            con.execute("INSERT INTO embedding(photo_id, vec) VALUES(?, ?) ON CONFLICT(photo_id) DO UPDATE SET vec=excluded.vec",
                        (pid, np.asarray(vec, dtype=np.float16).tobytes()))
        metrics = {"exif": r["exif"], "taken_at_exif": r["taken_at"], "source": r["source"],
                   "half_size": [r["half_w"], r["half_h"]], "sharp": r["sharp"], "exposure": r["exposure"],
                   "detector": r["detector"], "face_candidates": r["face_candidates"], "timing": r["timing"]}
        con.execute("INSERT INTO photo_metrics(photo_id, data) VALUES(?, ?) ON CONFLICT(photo_id) DO UPDATE SET data=excluded.data",
                    (pid, json.dumps(metrics, ensure_ascii=False)))
        con.execute(
            "UPDATE photo SET taken_at=?, width=?, height=?, orientation=?, thumb_path=?, preview_path=?, sharp_global=?, "
            "sharp_subject=?, exposure_clip_hi=?, exposure_clip_lo=?, aesthetic=?, n_faces=?, analyzed_at=?, error=NULL "
            "WHERE id=?",
            (r["taken_at"], r["width"], r["height"], r["orientation"], r["thumb_path"], r["preview_path"],
             r["sharp"]["global"], r["sharp"]["top3"], r["exposure"]["clip_hi"], r["exposure"]["clip_lo"], a,
             len(r["faces"]), now, pid))
    con.commit()


def fix_same_second(con) -> int:
    """Sem SubSecTimeOriginal (caso de algumas câmeras), fotos do mesmo segundo recebem frações pela ordem do arquivo."""
    rows = con.execute("SELECT p.id, p.name, m.data FROM photo p JOIN photo_metrics m ON m.photo_id=p.id "
                       "WHERE p.analyzed_at IS NOT NULL AND p.error IS NULL").fetchall()
    from .preview import taken_at_epoch
    buckets = {}
    for r in rows:
        d = json.loads(r["data"] or "{}")
        ex = d.get("exif") or {}
        base = taken_at_epoch(ex) if ex else d.get("taken_at_exif")  # recalcula com a regra atual
        if base is None:
            continue
        if ex.get("subsec"):
            con.execute("UPDATE photo SET taken_at=? WHERE id=?", (float(base), r["id"]))
            continue
        buckets.setdefault(int(base), []).append((r["name"], r["id"], base))
    changed = 0
    for sec, items in buckets.items():
        items.sort()
        n = len(items)
        for i, (_, pid, base) in enumerate(items):
            con.execute("UPDATE photo SET taken_at=? WHERE id=?", (float(base) + (i / n if n > 1 else 0.0), pid))
            changed += 1
    con.commit()
    return changed


# ---------------------------------------------------------------- orquestração
def _log(msg: str):
    print(msg, flush=True)


def analyze_folder(photos_dir, work_dir=None, limit: int | None = None, force: bool = False, workers: int | None = None,
                   target_percent: float | None = None, batch: int = 8, log=_log) -> dict:
    """Analisa a pasta e devolve um resumo (dict). Pode ser chamada pelo servidor numa thread ou processo separado;
    o andamento fica em meta 'progress'. Levanta RuntimeError se já houver outra análise no mesmo projeto."""
    from . import grouping, scoring

    photos_dir = Path(photos_dir).resolve()
    work_dir = Path(work_dir).resolve() if work_dir else project_work_dir(photos_dir)
    cache = work_dir / "cache"
    for sub in ("thumb", "preview", "face"):
        (cache / sub).mkdir(parents=True, exist_ok=True)
    con = db.connect(work_dir / "decup.sqlite")
    scoring.ensure_extra_schema(con)
    started = time.time()
    prog = {"stage": "listando", "done": 0, "total": 0, "started": started, "finished": None, "error": None,
            "message": "Lendo a pasta de fotos", "updated": started, "eta_s": None}

    def progress(**kw):
        prog.update(kw)
        prog["updated"] = time.time()
        db.set_meta(con, "progress", prog)

    with _Lock(work_dir / "analise.lock"):
        try:
            progress()
            files = scan_folder(photos_dir)
            if limit:
                files = files[:int(limit)]
            con.executemany("INSERT OR IGNORE INTO photo(path, name) VALUES(?, ?)", [(str(p), p.name) for p in files])
            con.commit()
            paths = [str(p) for p in files]
            rows = []
            for i in range(0, len(paths), 500):
                chunk = paths[i:i + 500]
                rows += con.execute(f"SELECT id, path, analyzed_at, error FROM photo WHERE path IN ({','.join('?' * len(chunk))})",
                                    chunk).fetchall()
            pending = sorted(((r["id"], r["path"]) for r in rows if force or r["analyzed_at"] is None or r["error"]),
                             key=lambda t: t[1].lower())
            nworkers = max(1, int(workers or min(8, max(1, (os.cpu_count() or 4) - 2))))
            from . import faces, models
            models.ensure_face_landmarker()
            yunet = models.ensure_yunet()
            sface = models.ensure_sface()
            db.set_meta(con, "photos_dir", str(photos_dir))
            params = dict(scoring.current_params(con))
            analysis_params = {"motor": ENGINE_VERSION, "workers": nworkers, "limit": limit, "force": bool(force),
                               "detector": "yunet+mediapipe" if yunet else "mediapipe-blocos",
                               "face_model": "MediaPipe face_landmarker.task (float16)",
                               "face_id_model": "SFace 2021dec (OpenCV Zoo)" if sface else "indisponivel",
                               "clip": f"{models.CLIP_ARCH} {models.CLIP_PRETRAINED} (quick_gelu)",
                               "preview_px": 1600, "thumb_px": 400, "face_crop_px": 256,
                               "half_size": "rawpy half_size=True use_camera_wb=True", "params": params,
                               "face_params": faces.FACE_PARAMS}
            prev_params = db.get_meta(con, "analysis_params", None)
            if not pending and isinstance(prev_params, dict):
                # nada novo para analisar: mantém o que a última análise de verdade registrou (modelo, GPU)
                for k in ("aesthetic_model", "device", "workers", "force", "limit"):
                    if k in prev_params:
                        analysis_params[k] = prev_params[k]
            db.set_meta(con, "analysis_params", analysis_params)
            log(f"Decup: {len(files)} fotos na pasta, {len(pending)} para analisar, {nworkers} processos. Banco: {work_dir}")
            progress(stage="analisando", total=len(pending), message=f"Analisando {len(pending)} fotos")

            stats = {"ok": 0, "errors": 0, "faces": 0, "cpu_s": 0.0, "gpu_s": 0.0}
            if pending:
                stats.update(_run_pool(con, pending, cache, nworkers, params, batch, progress, log, analysis_params))
                db.set_meta(con, "analysis_params", analysis_params)
            progress(stage="agrupando", message="Agrupando rajadas e duplicadas")
            fix_same_second(con)
            from . import pessoas
            pe = pessoas.build_people(con)
            g = grouping.build_groups(con, params=params)
            progress(stage="notas", message="Calculando notas e categorias")
            s = scoring.rescore(con, target_percent=target_percent)
            elapsed = time.time() - started
            summary = {"photos_in_folder": len(files), "analyzed_now": len(pending), "seconds": round(elapsed, 1),
                       "sec_per_photo": round(elapsed / len(pending), 3) if pending else None,
                       **stats, "people": pe, "grouping": g, "scoring": s, "work_dir": str(work_dir)}
            # 'last_analysis' guarda a última análise que realmente processou fotos; reprocessar só grupos/notas
            # vai para 'last_refresh'
            db.set_meta(con, "last_analysis" if pending else "last_refresh", summary)
            progress(stage="concluido", done=len(pending), finished=time.time(), eta_s=0,
                     message=f"Concluído: {len(pending)} fotos em {elapsed / 60:.1f} min")
            return summary
        except KeyboardInterrupt:
            progress(stage="erro", error="interrompida", finished=time.time(), message="Análise interrompida")
            raise
        except Exception as e:  # noqa: BLE001
            progress(stage="erro", error=f"{type(e).__name__}: {e}", finished=time.time(), message="Erro na análise")
            raise
        finally:
            con.close()


def _run_pool(con, pending, cache, nworkers, params, batch, progress, log, analysis_params) -> dict:
    import numpy as np

    from . import quality
    stats = {"ok": 0, "errors": 0, "faces": 0, "cpu_s": 0.0, "gpu_s": 0.0, "timing_sum": {}}
    total = len(pending)
    t_start = time.time()
    with ProcessPoolExecutor(max_workers=nworkers, initializer=_init_worker, initargs=(params,)) as pool:
        it = iter(pending)
        futs = set()

        def fill():
            while len(futs) < nworkers * 3:
                try:
                    pid, path = next(it)
                except StopIteration:
                    return
                futs.add(pool.submit(_work, (pid, path, str(cache))))

        fill()
        # o CLIP carrega enquanto os processos já trabalham
        scorer = None
        try:
            scorer = quality.AestheticScorer()
            analysis_params["aesthetic_model"] = scorer.aesthetic_model
            analysis_params["device"] = scorer.device
        except Exception as e:  # noqa: BLE001
            log(f"Aviso: CLIP/estética indisponível ({e}); seguindo sem embedding/estética.")
            analysis_params["aesthetic_model"] = f"indisponivel: {e}"
        buf = []
        done = 0

        def flush():
            nonlocal buf
            if not buf:
                return
            oks = [r for r in buf if r.get("ok")]
            emb = aest = None
            if oks and scorer is not None:
                tg = time.perf_counter()
                emb, aest = scorer(np.stack([r["clip"] for r in oks]))
                stats["gpu_s"] += time.perf_counter() - tg
            _write_results(con, buf, emb, aest, aest is not None)
            buf = []

        while futs:
            finished, futs_left = wait(futs, return_when=FIRST_COMPLETED)
            futs.clear()
            futs.update(futs_left)
            for f in finished:
                r = f.result()
                buf.append(r)
                done += 1
                if r.get("ok"):
                    stats["ok"] += 1
                    stats["faces"] += len(r["faces"])
                    stats["cpu_s"] += r["timing"]["total_cpu"]
                    for k, v in r["timing"].items():
                        stats["timing_sum"][k] = stats["timing_sum"].get(k, 0.0) + v
                else:
                    stats["errors"] += 1
                    log(f"  erro na foto {r.get('photo_id')}: {r.get('error')}")
            fill()
            if len(buf) >= batch or not futs:
                flush()
                el = time.time() - t_start
                eta = el / done * (total - done) if done else None
                progress(done=done, eta_s=round(eta, 1) if eta is not None else None,
                         message=f"Analisando: {done} de {total}")
                if done % 40 < batch or not futs:
                    log(f"  {done}/{total}  {el:.0f}s  ~{el / max(done, 1):.2f}s/foto")
        flush()
    n = max(stats["ok"], 1)
    stats["cpu_s_per_photo"] = round(stats["cpu_s"] / n, 3)
    stats["gpu_s_per_photo"] = round(stats["gpu_s"] / n, 4)
    stats["timing_avg"] = {k: round(v / n, 3) for k, v in stats.pop("timing_sum").items()}
    stats["cpu_s"] = round(stats["cpu_s"], 1)
    stats["gpu_s"] = round(stats["gpu_s"], 2)
    return stats


def spawn(photos_dir, work_dir=None, limit: int | None = None, force: bool = False, workers: int | None = None,
          target_percent: float | None = None):
    """Inicia a análise num processo separado (sem janela) e devolve o Popen. Para o servidor/lançador: o andamento
    fica em meta 'progress' e a saída em <work-dir>/analise.log."""
    import subprocess

    from .config import APP_DIR
    photos_dir = Path(photos_dir).resolve()
    work_dir = Path(work_dir).resolve() if work_dir else project_work_dir(photos_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    cmd = [sys.executable, "-X", "utf8", "-m", "decup.analyze", str(photos_dir), "--work-dir", str(work_dir)]
    if limit:
        cmd += ["--limit", str(int(limit))]
    if force:
        cmd.append("--force")
    if workers:
        cmd += ["--workers", str(int(workers))]
    if target_percent is not None:
        cmd += ["--target", str(float(target_percent))]
    log = open(work_dir / "analise.log", "a", encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return subprocess.Popen(cmd, cwd=str(APP_DIR), stdout=log, stderr=subprocess.STDOUT, creationflags=flags)


def main(argv=None):
    ap = argparse.ArgumentParser(prog="decup.analyze", description="Decup: análise das fotos de uma pasta")
    ap.add_argument("pasta", help="pasta com os RAW/JPG")
    ap.add_argument("--work-dir", default=None, help="pasta do banco e caches (padrão: <projeto>/Trabalho/Decup)")
    ap.add_argument("--limit", type=int, default=None, help="analisar só as N primeiras fotos (ordem de nome)")
    ap.add_argument("--force", action="store_true", help="refazer fotos já analisadas")
    ap.add_argument("--workers", type=int, default=None, help="processos de CPU (padrão 8)")
    ap.add_argument("--target", type=float, default=None, help="meta de seleção em %% (padrão: a salva ou 25)")
    a = ap.parse_args(argv)
    if not Path(a.pasta).is_dir():
        print(f"Pasta não encontrada: {a.pasta}", file=sys.stderr)
        return 2
    try:
        summary = analyze_folder(a.pasta, a.work_dir, a.limit, a.force, a.workers, a.target)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
