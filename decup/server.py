"""Servidor da interface do Decup: FastAPI + uvicorn em 127.0.0.1.

Uso:
  .venv\\Scripts\\python.exe -X utf8 -m decup.server [--work-dir DIR] [--photos-dir DIR] [--port 8765] [--no-browser]

- Serve a interface (decup/web) em /, os ícones/logo (assets/) em /assets e a API em /api.
- Imagens: usa thumb_path/preview_path/crop_path do banco; se faltar, gera sob demanda a partir do JPEG
  embutido do RAW (ou do próprio JPG) e guarda em <work-dir>/cache-interface/. O zoom 100% revela o RAW
  na hora (rawpy) e guarda só em memória (as últimas fotos), para não encher o disco.
- Os módulos do motor (analyze, scoring, xmp) são importados tarde; se ainda não existirem, a API responde
  com uma mensagem amigável em vez de quebrar.

Chaves extras usadas na tabela meta (sem mudar o schema): photos_dir (pasta das fotos), target_percent (meta %).
Lotes do histórico gravados pela interface usam o texto "b<epoch>|<ação>" em history.batch, para o desfazer
dizer o que foi desfeito.
Tabela NOVA deste módulo: ui_meta_undo(id, ts, old_percent, new_percent) — desfazer da meta %. Ctrl+Z desfaz o que
for mais recente: o último lote do history ou a última troca de meta (que é desfeita recalculando com a meta
anterior). A meta não vai para o history porque o motor (scoring.rescore) trata linhas do history como edição manual.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import importlib.util
import io
import json
import mimetypes
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from collections import OrderedDict
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import db
from .config import (APP_DIR, CATEGORIES, DEFAULTS, HOST, IMG_EXTS, PORT, RAW_EXTS, WEB_DIR,
                     project_work_dir)

# No Windows o registro às vezes diz que .js é text/plain, o que quebra os módulos do navegador.
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

ASSETS_DIR = APP_DIR / "assets"
ESTADO_DIR = APP_DIR / "estado"
RECENTES = ESTADO_DIR / "recentes.json"
DB_NAME = "decup.sqlite"
CACHE_NAME = "cache-interface"
LABELS = ("Red", "Yellow", "Green", "Blue", "Purple")
LABEL_TO_CAT = {"Green": "selected", "Blue": "highlight", "Yellow": "duplicate", "Red": "blurred",
                "Purple": "closed_eyes", None: "unrated"}
FILTERS = ("all", "highlight", "selected", "my_selection", "duplicate", "blurred", "closed_eyes", "unrated",
           "rejected", "unreviewed")
ACOES_PT = {"rating": "estrelas", "label": "cor", "clear": "limpar estrela e cor", "my_selection": "minha seleção",
            "rejected": "rejeitar", "reviewed": "revisada", "category": "categoria", "group": "manter esta no grupo",
            "swap": "trocar a escolhida do grupo", "meta": "meta %", "edit": "edição"}
ETAPAS_PT = {"listando": "Lendo a pasta", "analisando": "Analisando as fotos", "agrupando": "Agrupando duplicadas",
             "notas": "Calculando notas e categorias", "concluido": "Concluída", "erro": "A análise parou",
             "scan": "Lendo a pasta", "listing": "Lendo a pasta", "preview": "Prévias", "previews": "Prévias",
             "thumbs": "Miniaturas", "exif": "Horários", "faces": "Rostos e olhos", "face": "Rostos e olhos",
             "quality": "Nitidez e exposição", "sharpness": "Nitidez e exposição", "aesthetic": "Nota estética",
             "embedding": "Semelhança", "embeddings": "Semelhança", "clip": "Semelhança", "grouping": "Grupos de duplicadas",
             "groups": "Grupos de duplicadas", "scoring": "Notas e categorias", "score": "Notas e categorias",
             "done": "Concluída", "finished": "Concluída", "error": "Erro"}
PHOTO_COLS = ("id, name, path, taken_at, width, height, category, ai_category, rating, label, my_selection, rejected, "
              "reviewed, group_id, group_rank, quality, n_faces, eyes_closed_any, sharp_subject, aesthetic, error")
MSG_MOTOR = "O motor do Decup ainda não tem esta parte ({mod}). Dá para revisar, mas esta ação fica para quando ele estiver pronto."


# ---------------------------------------------------------------- projeto aberto
class Projeto:
    """Projeto aberto no servidor. con é None enquanto não existe banco (pasta ainda não analisada)."""

    def __init__(self, work_dir: Path, photos_dir: Optional[Path] = None):
        self.work_dir = Path(work_dir).resolve()
        self.db_path = self.work_dir / DB_NAME
        self.lock = threading.RLock()
        self.con: Optional[sqlite3.Connection] = None
        self.photos_dir = Path(photos_dir).resolve() if photos_dir else None
        self.token = hashlib.sha1(f"{self.work_dir}|{time.time()}".encode()).hexdigest()[:10]
        self.full_sizes: dict[int, tuple[int, int]] = {}
        if self.db_path.exists():
            self.conectar()

    def conectar(self):
        with self.lock:
            if self.con is None:
                self.con = db.connect(self.db_path)
                pd = db.get_meta(self.con, "photos_dir")
                if self.photos_dir is None and pd:
                    self.photos_dir = Path(pd)
                if self.photos_dir is None:
                    row = self.con.execute("SELECT path FROM photo ORDER BY id LIMIT 1").fetchone()
                    if row:
                        self.photos_dir = Path(row["path"]).parent
                if self.photos_dir is not None and pd != str(self.photos_dir):
                    db.set_meta(self.con, "photos_dir", str(self.photos_dir))
                self.token = hashlib.sha1(f"{self.work_dir}|{time.time()}".encode()).hexdigest()[:10]

    def fechar(self):
        with self.lock:
            if self.con is not None:
                try:
                    self.con.close()
                finally:
                    self.con = None

    @property
    def cache(self) -> Path:
        return self.work_dir / CACHE_NAME

    def n_fotos(self) -> int:
        if self.con is None:
            return 0
        with self.lock:
            return self.con.execute("SELECT COUNT(*) FROM photo").fetchone()[0]

    def info(self) -> dict:
        nome, cliente = nomes_projeto(self.work_dir, self.photos_dir)
        fixture = None
        alvo = DEFAULTS["target_percent"]
        if self.con is not None:
            with self.lock:
                fixture = db.get_meta(self.con, "fixture")
                alvo = db.get_meta(self.con, "target_percent", alvo) or alvo
        n = self.n_fotos()
        return {"nome": nome, "cliente": cliente, "work_dir": str(self.work_dir),
                "photos_dir": str(self.photos_dir) if self.photos_dir else None,
                "analisado": n > 0, "n_fotos": n, "token": self.token, "fixture": bool(fixture),
                "target_percent": alvo}


PROJ: Optional[Projeto] = None
PROJ_LOCK = threading.RLock()
ANALISE: dict[str, Any] = {}
ANALISE_LOCK = threading.Lock()
GEN_LOCKS: dict[str, threading.Lock] = {}
GEN_LOCKS_LOCK = threading.Lock()
FULL_CACHE: "OrderedDict[tuple, bytes]" = OrderedDict()
FULL_LOCK = threading.Lock()
FULL_SEM = threading.Semaphore(2)
PICK_LOCK = threading.Lock()
PORTA = PORT


def nomes_projeto(work_dir: Path, photos_dir: Optional[Path]) -> tuple[str, str]:
    """'Projeto', 'Cliente' a partir de <cliente>/<projeto>/Trabalho/Decup."""
    base = None
    for p in [work_dir, *work_dir.parents]:
        if p.name.lower() == "trabalho":
            base = p.parent
            break
    if base is None and photos_dir is not None:
        base = photos_dir
    if base is None:
        base = work_dir
    return base.name, base.parent.name if base.parent != base else ""


def projeto() -> Projeto:
    if PROJ is None:
        raise HTTPException(409, "Nenhum projeto aberto. Abra uma pasta de fotos na tela inicial.")
    return PROJ


def con_aberta() -> tuple[Projeto, sqlite3.Connection]:
    p = projeto()
    if p.con is None:
        if ANALISE.get("proc") is not None and ANALISE["proc"].poll() is None:
            raise HTTPException(409, "A análise ainda está rodando. As fotos aparecem quando ela terminar.")
        if p.db_path.exists():
            p.conectar()
        else:
            raise HTTPException(409, "Esta pasta ainda não foi analisada.")
    return p, p.con


def abrir_projeto(work_dir: Optional[Path] = None, photos_dir: Optional[Path] = None) -> Projeto:
    global PROJ
    if work_dir is None and photos_dir is None:
        raise ValueError("informe a pasta")
    if work_dir is None:
        work_dir = project_work_dir(photos_dir)
    with PROJ_LOCK:
        if PROJ is not None:
            PROJ.fechar()
        PROJ = Projeto(work_dir, photos_dir)
        lembrar_recente(PROJ)
        return PROJ


# ---------------------------------------------------------------- recentes
def ler_recentes() -> list[dict]:
    try:
        data = json.loads(RECENTES.read_text(encoding="utf-8"))
        return [r for r in data if isinstance(r, dict) and r.get("work_dir")]
    except (OSError, ValueError):
        return []


def lembrar_recente(p: Projeto):
    nome, cliente = nomes_projeto(p.work_dir, p.photos_dir)
    item = {"nome": nome, "cliente": cliente, "work_dir": str(p.work_dir),
            "photos_dir": str(p.photos_dir) if p.photos_dir else None, "aberto_em": time.time(),
            "n_fotos": p.n_fotos()}
    lista = [r for r in ler_recentes() if os.path.normcase(r["work_dir"]) != os.path.normcase(item["work_dir"])]
    lista.insert(0, item)
    ESTADO_DIR.mkdir(parents=True, exist_ok=True)
    tmp = RECENTES.with_suffix(".tmp")
    tmp.write_text(json.dumps(lista[:12], ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, RECENTES)


# ---------------------------------------------------------------- motor (importação tardia)
def motor(nome: str):
    try:
        return importlib.import_module(f"decup.{nome}")
    except ModuleNotFoundError as e:
        if e.name in (f"decup.{nome}", "decup"):
            raise HTTPException(503, MSG_MOTOR.format(mod=f"decup/{nome}.py"))
        raise HTTPException(503, f"O motor do Decup não carregou ({nome}): falta o pacote {e.name}.")
    except Exception as e:  # erro dentro do módulo do motor
        raise HTTPException(503, f"O motor do Decup não carregou ({nome}): {e}")


def motor_disponivel() -> dict:
    out = {}
    for nome in ("analyze", "scoring", "xmp"):
        try:
            out[nome] = importlib.util.find_spec(f"decup.{nome}") is not None
        except (ImportError, ValueError):
            out[nome] = False
    return out


def jsonable(x):
    return json.loads(json.dumps(x, ensure_ascii=False, default=str))


# ---------------------------------------------------------------- fotos
def linha(r: sqlite3.Row) -> dict:
    return {"id": r["id"], "name": r["name"], "taken_at": r["taken_at"], "width": r["width"], "height": r["height"],
            "category": r["category"] or "unrated", "ai_category": r["ai_category"], "rating": r["rating"] or 0,
            "label": r["label"], "my_selection": r["my_selection"] or 0, "rejected": r["rejected"] or 0,
            "reviewed": r["reviewed"] or 0, "group_id": r["group_id"], "group_rank": r["group_rank"],
            "quality": r["quality"], "n_faces": r["n_faces"] or 0, "eyes_closed_any": r["eyes_closed_any"] or 0,
            "sharp_subject": r["sharp_subject"], "aesthetic": r["aesthetic"], "error": r["error"]}


def filtro_sql(filtro: str) -> str:
    return {"all": "1", "highlight": "category='highlight'", "selected": "category='selected'",
            "my_selection": "my_selection=1", "duplicate": "category='duplicate'", "blurred": "category='blurred'",
            "closed_eyes": "category='closed_eyes'", "unrated": "(category IS NULL OR category='unrated')",
            "rejected": "rejected=1", "unreviewed": "(reviewed IS NULL OR reviewed=0)"}[filtro]


def fotos_por_id(con, ids) -> list[dict]:
    ids = [int(i) for i in ids]
    if not ids:
        return []
    out = []
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        q = f"SELECT {PHOTO_COLS} FROM photo WHERE id IN ({','.join('?' * len(part))})"
        out += [linha(r) for r in con.execute(q, part).fetchall()]
    return out


def contagens(con) -> dict:
    r = con.execute("""SELECT COUNT(*) AS total,
        SUM(category='highlight') AS highlight, SUM(category='selected') AS selected,
        SUM(my_selection=1) AS my_selection, SUM(category='duplicate') AS duplicate,
        SUM(category='blurred') AS blurred, SUM(category='closed_eyes') AS closed_eyes,
        SUM(category IS NULL OR category='unrated') AS unrated, SUM(rejected=1) AS rejected,
        SUM(reviewed IS NULL OR reviewed=0) AS unreviewed FROM photo""").fetchone()
    out = {k: (r[k] or 0) for k in r.keys()}
    out["all"] = out["total"]
    out["groups"] = con.execute("SELECT COUNT(DISTINCT group_id) FROM photo WHERE group_id IS NOT NULL").fetchone()[0]
    return out


def estado_edicao(con, ids) -> dict[int, sqlite3.Row]:
    out = {}
    ids = list(ids)
    for k in range(0, len(ids), 500):
        part = ids[k:k + 500]
        q = (f"SELECT id, category, rating, label, my_selection, rejected, reviewed FROM photo "
             f"WHERE id IN ({','.join('?' * len(part))})")
        out.update({r["id"]: r for r in con.execute(q, part).fetchall()})
    return out


def estrelas_do_mapa(row, nova_cat: str) -> Optional[int]:
    """Estrelas que acompanham a troca de categoria (cor, categoria, Z, S). Se o usuário já mudou as estrelas à mão
    (estrelas atuais diferentes do mapa da categoria atual), elas ficam como estão: devolve None."""
    atual_cat = row["category"] or "unrated"
    atual = int(row["rating"] or 0)
    if atual != CATEGORIES.get(atual_cat, CATEGORIES["unrated"])["rating"]:
        return None
    return CATEGORIES[nova_cat]["rating"]


def calcular_mudancas(con, ids: list[int], acao: str, valor: Any) -> list[tuple]:
    rows = estado_edicao(con, ids)
    if not rows:
        raise HTTPException(404, "Foto não encontrada.")
    ch: list[tuple] = []

    def put(pid, campo, novo):
        atual = rows[pid][campo]
        if campo in ("rating", "my_selection", "rejected", "reviewed"):
            atual = atual or 0
        if campo == "category":
            atual = atual or "unrated"
        if atual != novo:
            ch.append((pid, campo, novo))

    def categoria(pid, nova):
        """Muda a categoria e leva junto cor e estrelas do mapa (estrelas manuais ficam)."""
        put(pid, "category", nova)
        put(pid, "label", CATEGORIES[nova]["label"])
        est = estrelas_do_mapa(rows[pid], nova)
        if est is not None:
            put(pid, "rating", est)

    alvo = [i for i in ids if i in rows]
    if acao in ("my_selection", "rejected") and valor is None:
        valor = 0 if all((rows[i][acao] or 0) == 1 for i in alvo) else 1
    for pid in alvo:
        if acao == "rating":
            v = int(valor)
            if not 0 <= v <= 5:
                raise HTTPException(400, "Estrelas vão de 0 a 5.")
            put(pid, "rating", v)
        elif acao == "label":
            lab = valor if valor in LABELS else None
            categoria(pid, LABEL_TO_CAT[lab])
            if lab in ("Green", "Blue"):
                put(pid, "rejected", 0)
        elif acao == "clear":
            put(pid, "rating", 0)
            put(pid, "label", None)
            put(pid, "category", "unrated")
        elif acao in ("my_selection", "rejected"):
            put(pid, acao, 1 if int(valor) else 0)
        elif acao == "reviewed":
            put(pid, "reviewed", 1 if int(valor) else 0)
            continue
        elif acao == "category":
            if valor not in CATEGORIES:
                raise HTTPException(400, "Categoria desconhecida.")
            categoria(pid, valor)
        else:
            raise HTTPException(400, f"Ação desconhecida: {acao}")
        put(pid, "reviewed", 1)
    return ch


def aplicar(con, ch: list[tuple], acao: str) -> Optional[str]:
    if not ch:
        return None
    return db.edit_photos(con, ch, batch=f"b{time.time():.6f}|{acao}")


def acao_do_lote(batch: str) -> str:
    acao = batch.split("|", 1)[1] if "|" in batch else "edit"
    return ACOES_PT.get(acao, acao)


# ---------------------------------------------------------------- imagens
def lock_de(chave: str) -> threading.Lock:
    with GEN_LOCKS_LOCK:
        lk = GEN_LOCKS.get(chave)
        if lk is None:
            lk = GEN_LOCKS[chave] = threading.Lock()
        return lk


def abrir_fonte(path: Path):
    """Imagem orientada (PIL RGB) do JPEG embutido do RAW, ou do próprio arquivo de imagem."""
    from PIL import Image, ImageOps
    ext = path.suffix.lower()
    if ext in RAW_EXTS:
        import rawpy
        with rawpy.imread(str(path)) as r:
            flip = r.sizes.flip
            th = None
            try:
                th = r.extract_thumb()
            except (rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError):
                th = None
            if th is not None and th.format == rawpy.ThumbFormat.JPEG:
                im = Image.open(io.BytesIO(th.data))
                im.load()
                if im.getexif().get(274, 1) in (None, 1) and flip in (3, 5, 6):
                    im = im.rotate({3: 180, 5: 90, 6: -90}[flip], expand=True)
                else:
                    im = ImageOps.exif_transpose(im)
            elif th is not None and th.format == rawpy.ThumbFormat.BITMAP:
                im = Image.fromarray(th.data)
            else:
                im = Image.fromarray(r.postprocess(use_camera_wb=True, half_size=True, output_bps=8))
        return im.convert("RGB")
    im = Image.open(path)
    im = ImageOps.exif_transpose(im)
    return im.convert("RGB")


def resposta_img(path: Path) -> FileResponse:
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


def caminho_ok(s: Optional[str]) -> Optional[Path]:
    if not s:
        return None
    p = Path(s)
    return p if p.is_file() else None


def gerar_previa(p: Projeto, pid: int, src: Path) -> Path:
    destino = p.cache / "previas" / f"{pid}.jpg"
    if destino.is_file():
        return destino
    with lock_de(str(destino)):
        if not destino.is_file():
            im = abrir_fonte(src)
            if max(im.size) > 2048:
                im.thumbnail((2048, 2048))
            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp = destino.with_suffix(".tmp")
            im.save(tmp, "JPEG", quality=90)
            os.replace(tmp, destino)
    return destino


def gerar_miniatura(p: Projeto, pid: int, base: Path, de_previa: bool) -> Path:
    from PIL import Image
    destino = p.cache / "miniaturas" / f"{pid}.jpg"
    if destino.is_file():
        return destino
    with lock_de(str(destino)):
        if not destino.is_file():
            im = Image.open(base).convert("RGB") if de_previa else abrir_fonte(base)
            im.thumbnail((480, 480), Image.LANCZOS)
            destino.parent.mkdir(parents=True, exist_ok=True)
            tmp = destino.with_suffix(".tmp")
            im.save(tmp, "JPEG", quality=84)
            os.replace(tmp, destino)
    return destino


def linha_img(pid: int):
    p, con = con_aberta()
    with p.lock:
        r = con.execute("SELECT id, path, thumb_path, preview_path FROM photo WHERE id=?", (pid,)).fetchone()
    if r is None:
        raise HTTPException(404, "Foto não encontrada.")
    return p, r


def previa_de(p: Projeto, r) -> Path:
    pv = caminho_ok(r["preview_path"])
    if pv:
        return pv
    src = Path(r["path"])
    if not src.is_file():
        raise HTTPException(404, f"Arquivo original não encontrado: {src}")
    return gerar_previa(p, r["id"], src)


def tamanho_full(p: Projeto, pid: int, path: Path) -> Optional[tuple[int, int]]:
    if pid in p.full_sizes:
        return p.full_sizes[pid]
    size = None
    try:
        if path.suffix.lower() in RAW_EXTS:
            import rawpy
            with rawpy.imread(str(path)) as r:
                w, h = r.sizes.width, r.sizes.height
                if r.sizes.flip in (5, 6):
                    w, h = h, w
                size = (int(w), int(h))
        elif path.is_file():
            from PIL import Image, ImageOps
            with Image.open(path) as im:
                size = ImageOps.exif_transpose(im).size
    except Exception:
        size = None
    p.full_sizes[pid] = size
    return size


# ---------------------------------------------------------------- análise (subprocesso)
def ler_progresso_ro(work_dir: Path) -> tuple[Optional[dict], Optional[int]]:
    dbp = Path(work_dir) / DB_NAME
    if not dbp.exists():
        return None, None
    uri = "file:///" + urllib.parse.quote(dbp.resolve().as_posix(), safe="/:") + "?mode=ro"
    try:
        c = sqlite3.connect(uri, uri=True, timeout=2)
        try:
            row = c.execute("SELECT value FROM meta WHERE key='progress'").fetchone()
            n = c.execute("SELECT COUNT(*) FROM photo").fetchone()[0]
        finally:
            c.close()
    except sqlite3.Error:
        return None, None
    prog = None
    if row and row[0]:
        try:
            prog = json.loads(row[0])
        except ValueError:
            prog = {"stage": str(row[0])}
    return prog, n


def resumo_progresso(prog: Optional[dict], inicio: Optional[float]) -> dict:
    prog = prog if isinstance(prog, dict) else ({} if prog is None else {"stage": str(prog)})

    def pega(*nomes):
        for n in nomes:
            if prog.get(n) is not None:
                return prog[n]
        return None

    etapa = pega("stage", "etapa", "step", "phase")
    done, total = pega("done", "feitas", "current", "i", "n_done"), pega("total", "n", "n_total")
    pct = pega("percent", "pct", "progress", "porcentagem")
    try:
        pct = float(pct) if pct is not None else None
        if pct is not None and pct <= 1.0 and isinstance(prog.get("progress"), float):
            pct *= 100
    except (TypeError, ValueError):
        pct = None
    if pct is None and done is not None and total:
        try:
            pct = 100.0 * float(done) / float(total)
        except (TypeError, ValueError, ZeroDivisionError):
            pct = None
    inicio = pega("started_at", "started", "inicio", "start") or inicio
    fim = prog.get("finished")
    try:
        if inicio and isinstance(fim, (int, float)) and fim > 1e9:
            decorrido = float(fim) - float(inicio)
        else:
            decorrido = time.time() - float(inicio) if inicio else pega("elapsed_s", "elapsed")
    except (TypeError, ValueError):
        decorrido = None
    eta = pega("eta_s", "eta", "remaining_s", "restante_s")
    if eta is None and pct and pct > 1.5 and decorrido:
        eta = decorrido * (100 - pct) / pct
    etapa_txt = ETAPAS_PT.get(str(etapa).lower(), str(etapa)) if etapa is not None else None
    terminou = bool(pega("finished", "done_all", "concluida")) or (
        str(etapa).lower() in ("done", "finished", "concluída", "concluido", "erro"))
    return {"etapa": etapa_txt, "etapa_codigo": etapa, "pct": None if pct is None else round(min(100.0, pct), 1),
            "feitas": done, "total": total, "decorrido_s": decorrido, "restante_s": eta,
            "mensagem": pega("message", "msg", "mensagem", "detail"), "erro": pega("error", "erro"),
            "terminou": terminou}


def cauda_log(path: Path, n: int = 12) -> str:
    try:
        txt = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return "\n".join(txt.strip().splitlines()[-n:])


# ---------------------------------------------------------------- app
app = FastAPI(title="Decup", docs_url=None, redoc_url=None, openapi_url=None)


@app.middleware("http")
async def protecao_local(request: Request, call_next):
    """Só atende o próprio computador: Host local e, para escrita, origem local (evita sites de fora)."""
    host = (request.headers.get("host") or "").split(":")[0].strip("[]").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return JSONResponse({"detail": "Acesso só pelo próprio computador."}, status_code=403)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        origin = request.headers.get("origin")
        if origin:
            o = urllib.parse.urlparse(origin)
            if (o.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
                return JSONResponse({"detail": "Origem não permitida."}, status_code=403)
    resp = await call_next(request)
    path = request.url.path
    if not path.startswith("/img/") and "cache-control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.exception_handler(HTTPException)
async def erro_http(request: Request, exc: HTTPException):
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)


@app.get("/api/ping")
def ping():
    return {"app": "decup", "pid": os.getpid()}


@app.get("/api/state")
def api_state():
    p = PROJ
    logo = {"svg": (ASSETS_DIR / "logo.svg").is_file(), "png": (ASSETS_DIR / "logo.png").is_file(),
            "pequeno": (ASSETS_DIR / "logo-pequeno.svg").is_file()}
    return {"projeto": p.info() if p else None, "recentes": ler_recentes(), "motor": motor_disponivel(),
            "analise": progresso_atual(), "logo": logo, "categorias": CATEGORIES, "defaults": DEFAULTS}


class AbrirBody(BaseModel):
    path: Optional[str] = None
    work_dir: Optional[str] = None
    photos_dir: Optional[str] = None


def resolver_pasta(path: str) -> tuple[Optional[Path], Optional[Path]]:
    """Aceita a pasta das fotos, a pasta de trabalho do Decup ou o próprio decup.sqlite."""
    p = Path(path.strip().strip('"')).expanduser()
    if p.is_file() and p.suffix.lower() == ".sqlite":
        return p.parent, None
    if not p.is_dir():
        raise HTTPException(404, f"Pasta não encontrada: {p}")
    if (p / DB_NAME).is_file():
        return p, None
    return None, p


@app.get("/api/inspect")
def api_inspect(path: str):
    try:
        work_dir, photos_dir = resolver_pasta(path)
    except HTTPException as e:
        return {"ok": False, "mensagem": e.detail}
    if photos_dir is None:
        prog, n = ler_progresso_ro(work_dir)
        return {"ok": True, "tipo": "trabalho", "work_dir": str(work_dir), "photos_dir": None, "n_raw": None,
                "n_img": None, "analisado": bool(n), "n_banco": n}
    n_raw = n_img = 0
    try:
        for f in photos_dir.iterdir():
            ext = f.suffix.lower()
            if ext in RAW_EXTS:
                n_raw += 1
            elif ext in IMG_EXTS:
                n_img += 1
    except OSError as e:
        return {"ok": False, "mensagem": f"Não consegui ler a pasta: {e}"}
    wd = project_work_dir(photos_dir)
    prog, n = ler_progresso_ro(wd)
    return {"ok": True, "tipo": "fotos", "work_dir": str(wd), "photos_dir": str(photos_dir), "n_raw": n_raw,
            "n_img": n_img, "analisado": bool(n), "n_banco": n}


@app.post("/api/open")
def api_open(body: AbrirBody):
    if body.work_dir or body.photos_dir:
        wd = Path(body.work_dir) if body.work_dir else None
        pd = Path(body.photos_dir) if body.photos_dir else None
        if pd is not None and not pd.is_dir():
            raise HTTPException(404, f"Pasta não encontrada: {pd}")
    elif body.path:
        wd, pd = resolver_pasta(body.path)
    else:
        raise HTTPException(400, "Informe a pasta das fotos.")
    p = abrir_projeto(wd, pd)
    return {"projeto": p.info()}


@app.post("/api/close")
def api_close():
    global PROJ
    with PROJ_LOCK:
        if PROJ is not None:
            PROJ.fechar()
        PROJ = None
    return {"ok": True}


class PickBody(BaseModel):
    initial: Optional[str] = None


@app.post("/api/pick-folder")
def api_pick_folder(body: PickBody):
    """Abre a janela do Windows para escolher pasta (no próprio computador)."""
    if not PICK_LOCK.acquire(blocking=False):
        raise HTTPException(409, "A janela de escolher pasta já está aberta.")
    try:
        res: dict = {}

        def run():
            try:
                import tkinter as tk
                from tkinter import filedialog
                root = tk.Tk()
                root.withdraw()
                root.attributes("-topmost", True)
                ini = body.initial if body.initial and Path(body.initial).is_dir() else None
                res["path"] = filedialog.askdirectory(parent=root, initialdir=ini, mustexist=True,
                                                      title="Escolha a pasta das fotos")
                root.destroy()
            except Exception as e:  # sem tkinter, por exemplo
                res["erro"] = str(e)

        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join()
        if res.get("erro"):
            raise HTTPException(500, f"Não consegui abrir a janela de pastas: {res['erro']}")
        path = res.get("path")
        return {"path": str(Path(path)) if path else None}
    finally:
        PICK_LOCK.release()


@app.get("/api/project")
def api_project():
    p, con = con_aberta()
    with p.lock:
        c = contagens(con)
    return {"projeto": p.info(), "contagens": c}


@app.get("/api/photos")
def api_photos(filter: str = "all", group: Optional[int] = None, stars: Optional[int] = None,
               label: Optional[str] = None):
    if filter not in FILTERS:
        raise HTTPException(400, f"Filtro desconhecido: {filter}")
    p, con = con_aberta()
    where = [filtro_sql(filter)]
    args: list = []
    if group is not None:
        where.append("group_id=?")
        args.append(group)
    if stars:
        where.append("rating>=?")
        args.append(int(stars))
    if label:
        if label == "none":
            where.append("label IS NULL")
        else:
            where.append("label=?")
            args.append(label)
    q = f"SELECT {PHOTO_COLS} FROM photo WHERE {' AND '.join(where)} ORDER BY taken_at IS NULL, taken_at, name"
    with p.lock:
        rows = [linha(r) for r in con.execute(q, args).fetchall()]
        c = contagens(con)
    return {"photos": rows, "contagens": c, "token": p.token}


MOTIVOS_OLHOS = {"sem landmarks": "rosto de costas, coberto ou muito de lado", "rosto pequeno": "rosto pequeno",
                 "perfil": "rosto de perfil", "olhando para baixo": "cabeça baixa",
                 "landmarks quebrados": "olhos mal medidos (perfil, óculos ou rosto encoberto)"}
# etiqueta curta para escrever em cima da foto (o texto longo fica no painel)
MOTIVO_CURTO = {"sem landmarks": "de costas", "rosto pequeno": "pequeno", "perfil": "perfil",
                "olhando para baixo": "cabeça baixa", "landmarks quebrados": "mal medido"}


def score_da_foto(con, pid: int) -> dict:
    try:
        row = con.execute("SELECT data FROM photo_metrics WHERE photo_id=?", (pid,)).fetchone()
        return (json.loads(row[0] or "{}").get("score") or {}) if row else {}
    except sqlite3.Error:
        return {}


def detalhar_rostos(con, pid: int, faces: list[dict], score: Optional[dict] = None):
    """Acrescenta a cada rosto o que o painel precisa para não enganar o usuário (dados do motor, tabelas extras):
    olhos_avaliados/olhos_motivo (perfil, cabeça baixa... = olhos não medidos), foco_avaliado (o motor só mede o foco
    em rosto relevante com >= face_sharp_min_px), chave (rosto-chave, o que decide olhos fechados da foto) e as
    marcas do motor (olhando para baixo, olho meio fechado, rindo, foco duvidoso, pessoa principal, borda)."""
    try:
        extra = {r[0]: json.loads(r[1] or "{}") for r in con.execute(
            "SELECT face_id, data FROM face_extra WHERE photo_id=?", (pid,)).fetchall()}
    except sqlite3.Error:  # banco sem as tabelas do motor (fixture antiga)
        extra = {}
    score = score_da_foto(con, pid) if score is None else score
    params = dict(DEFAULTS)
    guardados = db.get_meta(con, "scoring_params", None)
    if isinstance(guardados, dict):
        params.update({k: v for k, v in guardados.items() if k in params})
    chaves = set(score.get("key_face_ids") or [])
    marcas = score.get("rostos") or {}
    for f in faces:
        x = extra.get(f["id"])
        mk = marcas.get(str(f["id"])) or {}
        avaliados = f.get("eye_open_l") is not None or f.get("eye_open_r") is not None
        f["olhos_avaliados"] = avaliados
        porque = mk.get("por_que") or (x or {}).get("unreliable_why") or []
        motivos = [MOTIVOS_OLHOS.get(m, m) for m in porque]
        f["olhos_motivo"] = None if avaliados else (", ".join(motivos) or "não deu para medir")
        f["olhos_motivo_curto"] = None if avaliados else (MOTIVO_CURTO.get(porque[0], "sem olhos") if porque else "sem olhos")
        f["olhando_baixo"] = bool(mk.get("olhando_baixo"))
        f["meio_fechado"] = bool(mk.get("meio_fechado"))
        f["rindo"] = bool(mk.get("rindo"))
        f["foco_duvidoso"] = bool(mk.get("foco_duvidoso"))
        f["principal"] = bool(mk.get("principal"))
        f["borda"] = bool(mk.get("borda"))
        f["desfocado_nao_decide"] = bool(mk.get("desfocado_nao_decide"))
        if x is None:
            f["foco_avaliado"] = None  # sem dados do motor: a interface mostra o que houver
            f["chave"] = None
            continue
        f["foco_avaliado"] = bool(f.get("relevant")) and (x.get("px_w") or 0) >= params["face_sharp_min_px"]
        f["chave"] = f["id"] in chaves


MOTIVO_ESCOLHA = {"cota_rajada": "melhor de uma rajada longa (momento que você fotografou muito)",
                  "cota_cena": "melhor deste momento (cada momento tem pelo menos uma escolhida)",
                  "nota": "nota alta", "nota_gemea": "nota alta (sobrou vaga na meta)",
                  "meta_completa": "entrou para completar a meta",
                  "par_vertical_horizontal": "mesma pose na outra orientação (vertical + horizontal), além da meta"}


def analise_da_foto(con, score: dict) -> dict:
    """Resumo em português do que o motor decidiu (para a lupa)."""
    out = {"momento": bool(score.get("closed_moment")), "foco_errado": bool(score.get("wrong_focus")),
           "posado": bool(score.get("posed_group")), "motivo_escolha": MOTIVO_ESCOLHA.get(score.get("chosen_by") or ""),
           "gemea_de": None}
    tw = score.get("twin_of")
    if tw:
        r = con.execute("SELECT name FROM photo WHERE id=?", (tw,)).fetchone()
        out["gemea_de"] = {"id": tw, "name": r[0] if r else None}
    return out


@app.get("/api/photo/{pid}")
def api_photo(pid: int):
    p, con = con_aberta()
    with p.lock:
        r = con.execute("SELECT * FROM photo WHERE id=?", (pid,)).fetchone()
        if r is None:
            raise HTTPException(404, "Foto não encontrada.")
        faces = [dict(f) for f in con.execute(
            "SELECT id, x, y, w, h, eye_open_l, eye_open_r, eyes_closed, smile, sharpness, blurred, relevant "
            "FROM face WHERE photo_id=? ORDER BY relevant DESC, (w*h) DESC", (pid,)).fetchall()]
        score = score_da_foto(con, pid)
        detalhar_rostos(con, pid, faces, score)
        analise = analise_da_foto(con, score)
        grupo = None
        if r["group_id"] is not None:
            g = con.execute("SELECT id, size, best_photo_id FROM grp WHERE id=?", (r["group_id"],)).fetchone()
            membros = [m[0] for m in con.execute(
                "SELECT id FROM photo WHERE group_id=? ORDER BY taken_at, name", (r["group_id"],)).fetchall()]
            grupo = {"id": r["group_id"], "size": g["size"] if g else len(membros),
                     "best_photo_id": g["best_photo_id"] if g else None, "membros": membros}
    d = dict(r)
    d.pop("thumb_path", None)
    d.pop("preview_path", None)
    full = tamanho_full(p, pid, Path(r["path"]))
    return {"photo": d, "faces": faces, "grupo": grupo, "full_size": full, "analise": analise}


class EditBody(BaseModel):
    ids: list[int]
    acao: str
    valor: Any = None


@app.post("/api/edit")
def api_edit(body: EditBody):
    """Edição em lote (seleção múltipla) com uma entrada no histórico; cores também mudam a categoria."""
    if not body.ids:
        raise HTTPException(400, "Nenhuma foto escolhida.")
    p, con = con_aberta()
    with p.lock:
        ch = calcular_mudancas(con, body.ids, body.acao, body.valor)
        batch = aplicar(con, ch, body.acao)
        rows = fotos_por_id(con, body.ids)
    return {"photos": rows, "mudancas": len(ch), "batch": batch}


class PhotoBody(BaseModel):
    rating: Optional[int] = None
    label: Optional[str] = None
    clear_label: bool = False
    my_selection: Optional[int] = None
    rejected: Optional[int] = None
    category: Optional[str] = None
    reviewed: Optional[int] = None


@app.post("/api/photo/{pid}")
def api_photo_edit(pid: int, body: PhotoBody):
    """Forma da especificação: um ou mais campos de uma foto, num só lote do histórico."""
    p, con = con_aberta()
    ch: list[tuple] = []
    with p.lock:
        if body.category is not None:
            ch += calcular_mudancas(con, [pid], "category", body.category)
        if body.label is not None or body.clear_label:
            ch += calcular_mudancas(con, [pid], "label", None if body.clear_label else body.label)
        if body.rating is not None:
            ch += calcular_mudancas(con, [pid], "rating", body.rating)
        if body.my_selection is not None:
            ch += calcular_mudancas(con, [pid], "my_selection", body.my_selection)
        if body.rejected is not None:
            ch += calcular_mudancas(con, [pid], "rejected", body.rejected)
        if body.reviewed is not None:
            ch += calcular_mudancas(con, [pid], "reviewed", body.reviewed)
        # mesma foto/campo repetido: fica a última
        uniq = {}
        for c in ch:
            uniq[(c[0], c[1])] = c
        batch = aplicar(con, list(uniq.values()), "edit")
        rows = fotos_por_id(con, [pid])
    return {"photos": rows, "mudancas": len(uniq), "batch": batch}


class KeepBody(BaseModel):
    keep_id: int


def mudar_categoria(ch: list, pid: int, r, nova: str):
    """Acrescenta em ch a troca de categoria com a cor e as estrelas do mapa (estrelas manuais ficam)."""
    if (r["category"] or "unrated") != nova:
        ch.append((pid, "category", nova))
    if r["label"] != CATEGORIES[nova]["label"]:
        ch.append((pid, "label", CATEGORIES[nova]["label"]))
    est = estrelas_do_mapa(r, nova)
    if est is not None and int(r["rating"] or 0) != est:
        ch.append((pid, "rating", est))


@app.post("/api/group/{gid}/reject-others")
def api_reject_others(gid: int, body: KeepBody):
    """Tecla Z: mantém a foto atual (vira Selecionada, ou continua Destaque) e marca as outras do grupo como
    Duplicada (amarelo, 1 estrela) e rejeitadas. Estrelas acompanham a categoria, salvo as mudadas à mão."""
    p, con = con_aberta()
    with p.lock:
        membros = [r[0] for r in con.execute("SELECT id FROM photo WHERE group_id=?", (gid,)).fetchall()]
        if body.keep_id not in membros:
            raise HTTPException(400, "A foto escolhida não é deste grupo.")
        rows = estado_edicao(con, membros)
        ch = []
        for pid in membros:
            r = rows[pid]
            if pid == body.keep_id:
                # "manter esta" é escolha do usuário: vale até para foto com defeito (olhos fechados, desfocada)
                if (r["category"] or "unrated") != "highlight":
                    mudar_categoria(ch, pid, r, "selected")
                if r["rejected"]:
                    ch.append((pid, "rejected", 0))
            else:
                mudar_categoria(ch, pid, r, "duplicate")
                if not r["rejected"]:
                    ch.append((pid, "rejected", 1))
            if not r["reviewed"]:
                ch.append((pid, "reviewed", 1))
        batch = aplicar(con, ch, "group")
        out = fotos_por_id(con, membros)
    return {"photos": out, "mudancas": len(ch), "batch": batch}


@app.post("/api/group/{gid}/swap")
def api_swap(gid: int, body: KeepBody):
    """Tecla S (trocar imagem): esta foto passa a ser a escolhida do grupo no lugar da que a IA
    escolheu (herda Destaque ou Selecionada); a antiga vira Duplicada. Ninguém é rejeitado."""
    p, con = con_aberta()
    with p.lock:
        membros = [r[0] for r in con.execute("SELECT id FROM photo WHERE group_id=? ORDER BY group_rank", (gid,)).fetchall()]
        if body.keep_id not in membros:
            raise HTTPException(400, "A foto escolhida não é deste grupo.")
        rows = estado_edicao(con, membros)
        atual = rows[body.keep_id]
        if (atual["category"] or "unrated") in ("highlight", "selected"):
            raise HTTPException(409, "Esta foto já é a escolhida do grupo.")
        escolhidas = [m for m in membros if m != body.keep_id and (rows[m]["category"] or "") in ("highlight", "selected")]
        ch = []
        nova = rows[escolhidas[0]]["category"] if escolhidas else "selected"
        mudar_categoria(ch, body.keep_id, atual, nova)
        if atual["rejected"]:
            ch.append((body.keep_id, "rejected", 0))
        if escolhidas:
            mudar_categoria(ch, escolhidas[0], rows[escolhidas[0]], "duplicate")
        for pid in [body.keep_id] + escolhidas[:1]:
            if not rows[pid]["reviewed"]:
                ch.append((pid, "reviewed", 1))
        batch = aplicar(con, ch, "swap")
        out = fotos_por_id(con, membros)
    return {"photos": out, "mudancas": len(ch), "batch": batch,
            "trocada": escolhidas[0] if escolhidas else None}


@app.post("/api/undo")
def api_undo():
    p, con = con_aberta()
    with p.lock:
        con.executescript(UI_SCHEMA)
        row = con.execute("SELECT batch, ts FROM history ORDER BY id DESC LIMIT 1").fetchone()
        m = con.execute("SELECT id, ts, old_percent, new_percent FROM ui_meta_undo ORDER BY id DESC LIMIT 1").fetchone()
        if m is not None and (row is None or (m["ts"] or 0) >= (row["ts"] or 0)):
            scoring = motor("scoring")
            try:
                scoring.rescore(con, target_percent=m["old_percent"])
            except Exception as e:
                con.rollback()
                raise HTTPException(500, f"O motor não conseguiu voltar a meta: {e}")
            con.execute("DELETE FROM ui_meta_undo WHERE id=?", (m["id"],))
            con.commit()
            antiga = num_bonito(m["old_percent"])
            return {"desfeitas": 1, "photos": [], "recarregar": True, "target_percent": antiga,
                    "acao": f"meta {num_bonito(m['new_percent'])}% (voltou para {antiga}%)", "n_fotos": 0}
        if not row:
            return {"desfeitas": 0, "photos": [], "acao": None}
        batch = row["batch"]
        ids = [r[0] for r in con.execute("SELECT DISTINCT photo_id FROM history WHERE batch=?", (batch,)).fetchall()]
        n = db.undo_last(con)
        out = fotos_por_id(con, ids)
    return {"desfeitas": n, "photos": out, "acao": acao_do_lote(batch or ""), "n_fotos": len(ids)}


class TargetBody(BaseModel):
    percent: float


UI_SCHEMA = """
CREATE TABLE IF NOT EXISTS ui_meta_undo (id INTEGER PRIMARY KEY, ts REAL, old_percent REAL, new_percent REAL);
"""


def meta_atual(con) -> float:
    v = db.get_meta(con, "target_percent", None)
    try:
        return float(v) if v is not None else float(DEFAULTS["target_percent"])
    except (TypeError, ValueError):
        return float(DEFAULTS["target_percent"])


def num_bonito(v: float):
    return int(v) if float(v) == int(v) else round(float(v), 1)


@app.post("/api/target")
def api_target(body: TargetBody):
    """Meta "selecionar X%": chama scoring.rescore. O desfazer guarda só a meta anterior (tabela ui_meta_undo) e
    recalcula com ela; não grava no history, porque o motor trata linhas do history como edição manual do usuário."""
    pct = num_bonito(max(1.0, min(100.0, float(body.percent))))
    p, con = con_aberta()
    with p.lock:
        antiga = meta_atual(con)
        db.set_meta(con, "target_percent", pct)
    scoring = motor("scoring")
    campos = ("category", "rating", "label")
    with p.lock:
        con.executescript(UI_SCHEMA)
        antes = {r["id"]: tuple(r[c] for c in campos) for r in con.execute(
            f"SELECT id, {', '.join(campos)} FROM photo").fetchall()}
        try:
            res = scoring.rescore(con, target_percent=pct)
        except Exception as e:
            con.rollback()
            db.set_meta(con, "target_percent", num_bonito(antiga))
            raise HTTPException(500, f"O motor não conseguiu recalcular a meta: {e}")
        mudou = sum(1 for r in con.execute(f"SELECT id, {', '.join(campos)} FROM photo").fetchall()
                    if antes.get(r["id"]) != tuple(r[c] for c in campos))
        if float(antiga) != float(pct):
            con.execute("INSERT INTO ui_meta_undo(ts, old_percent, new_percent) VALUES(?,?,?)",
                        (time.time(), antiga, pct))
        con.commit()
        c = contagens(con)
    return {"ok": True, "percent": pct, "resultado": jsonable(res), "mudaram": mudou, "contagens": c}


def caminho_xmp(raw: Path) -> Path:
    return raw.with_suffix(".xmp")


def bloqueio_xmp(con) -> Optional[str]:
    """Banco de teste com dados falsos (meta 'fixture', exceto o de arquivos falsos do teste de XMP) aponta para os
    RAW reais do cliente: gravar XMP dali poria categorias inventadas ao lado dos originais. Devolve o motivo."""
    fx = db.get_meta(con, "fixture")
    if not fx:
        return None
    if isinstance(fx, dict) and fx.get("tipo") == "xmp":
        return None
    return ("Este é um banco de teste com dados falsos. O Decup não grava XMP a partir dele, para não pôr "
            "categorias inventadas ao lado dos RAW. Abra o projeto de verdade (Trabalho\\Decup) para exportar.")


@app.get("/api/export/xmp/resumo")
def api_xmp_resumo(ids: Optional[str] = None):
    """O que será gravado, para a confirmação antes de exportar."""
    p, con = con_aberta()
    cols = "path, category, rating, label, my_selection, rejected"
    with p.lock:
        if ids:
            lista = [int(i) for i in ids.split(",") if i.strip()]
            rows = [con.execute(f"SELECT {cols} FROM photo WHERE id=? AND analyzed_at IS NOT NULL", (i,)).fetchone()
                    for i in lista]
            rows = [r for r in rows if r]
        else:
            rows = con.execute(f"SELECT {cols} FROM photo WHERE analyzed_at IS NOT NULL").fetchall()
    pastas: dict[str, int] = {}
    existentes = nao_raw = dng = 0
    por_cat: dict[str, int] = {}
    por_estrela: dict[int, int] = {}
    por_cor: dict[str, int] = {}
    minha = rejeitadas = 0
    gravaveis = []
    for r in rows:
        raw = Path(r["path"])
        if raw.suffix.lower() == ".dng":
            dng += 1  # DNG: o Lightroom guarda os metadados dentro do arquivo; XMP separado seria ignorado
            continue
        if raw.suffix.lower() not in RAW_EXTS:
            nao_raw += 1  # JPG/PNG: o Lightroom não lê XMP separado; o motor pula
            continue
        gravaveis.append(raw)
        pastas[str(raw.parent)] = pastas.get(str(raw.parent), 0) + 1
        if caminho_xmp(raw).exists():
            existentes += 1
        c = r["category"] or "unrated"
        por_cat[c] = por_cat.get(c, 0) + 1
        est = int(r["rating"] or 0)
        por_estrela[est] = por_estrela.get(est, 0) + 1
        cor = r["label"] or "none"
        por_cor[cor] = por_cor.get(cor, 0) + 1
        minha += 1 if r["my_selection"] else 0
        rejeitadas += 1 if r["rejected"] else 0
    with p.lock:
        bloqueio = bloqueio_xmp(con)
        momentos = momentos_sem_escolhida(con) if not ids else []
    outras = {"outras_categorias": 0, "outras_palavras": []}
    if existentes:
        try:
            outras = motor("xmp").summarize_existing(gravaveis)
        except HTTPException:
            pass
    return {"n": len(gravaveis), "nao_raw": nao_raw, "dng": dng, "pastas": pastas, "xmp_existentes": existentes,
            "outras_categorias": outras.get("outras_categorias", 0), "outras_palavras": outras.get("outras_palavras", []),
            "por_categoria": por_cat, "por_estrela": por_estrela, "por_cor": por_cor, "minha_selecao": minha,
            "rejeitadas": rejeitadas, "mapa": CATEGORIES, "motor": motor_disponivel().get("xmp", False),
            "bloqueio": bloqueio, "momentos_sem_escolhida": momentos}


def momentos_sem_escolhida(con) -> list[dict]:
    """Cenas (do motor) com 3 fotos ou mais e nenhuma escolhida (Destaque, Selecionada ou Minha seleção):
    aviso antes de exportar, para nenhum momento do casamento sumir sem o usuário saber."""
    try:
        rows = con.execute("SELECT p.id, p.name, p.taken_at, p.category, p.my_selection, m.data FROM photo p "
                           "JOIN photo_metrics m ON m.photo_id=p.id ORDER BY p.taken_at, p.name").fetchall()
    except sqlite3.Error:
        return []
    cenas: dict[int, list] = {}
    for r in rows:
        try:
            sc = (json.loads(r["data"] or "{}").get("score") or {}).get("scene")
        except ValueError:
            sc = None
        if sc is not None:
            cenas.setdefault(sc, []).append(r)
    minimo = int(DEFAULTS.get("scene_min_photos", 3))
    out = []
    for sc, lst in sorted(cenas.items()):
        if len(lst) < minimo:
            continue
        if any((r["category"] in ("highlight", "selected")) or r["my_selection"] for r in lst):
            continue
        out.append({"cena": sc, "fotos": len(lst), "primeira": lst[0]["name"], "id": lst[0]["id"],
                    "hora": time.strftime("%H:%M", time.localtime(lst[0]["taken_at"])) if lst[0]["taken_at"] else None})
    return out


class XmpBody(BaseModel):
    ids: Optional[list[int]] = None
    substituir_outras: bool = False


@app.post("/api/export/xmp")
def api_export_xmp(body: XmpBody):
    p, con = con_aberta()
    if body.ids is not None and not body.ids:
        raise HTTPException(400, "Nenhuma foto escolhida para gravar o XMP.")
    with p.lock:
        bloqueio = bloqueio_xmp(con)
    if bloqueio:
        raise HTTPException(409, bloqueio)
    xmp = motor("xmp")
    with p.lock:
        try:
            res = xmp.export_xmp(con, photo_ids=body.ids, replace_other=bool(body.substituir_outras))
        except Exception as e:
            raise HTTPException(500, f"Falha ao gravar os XMP: {e}")
    return {"ok": True, "resultado": jsonable(res)}


class CopyBody(BaseModel):
    dest_dir: str
    which: list[str] = ["highlight", "selected", "my_selection"]


@app.post("/api/export/copy")
def api_export_copy(body: CopyBody):
    p, con = con_aberta()
    dest = Path(body.dest_dir.strip().strip('"'))
    if not dest.is_absolute():
        raise HTTPException(400, "Use o caminho completo da pasta de destino (ex.: D:\\...\\Selecionadas).")
    if p.photos_dir is not None and os.path.normcase(str(dest.resolve())) == os.path.normcase(str(p.photos_dir.resolve())):
        raise HTTPException(400, "O destino não pode ser a própria pasta dos originais.")
    validos = set(CATEGORIES) | {"my_selection"}
    which = tuple(w for w in body.which if w in validos)
    if not which:
        raise HTTPException(400, "Escolha pelo menos um grupo de fotos para copiar.")
    xmp = motor("xmp")
    with p.lock:
        try:
            res = xmp.copy_selected(con, dest, which=which)
        except Exception as e:
            raise HTTPException(500, f"Falha ao copiar: {e}")
    return {"ok": True, "resultado": jsonable(res), "destino": str(dest)}


class AnalyzeBody(BaseModel):
    photos_dir: Optional[str] = None


def progresso_atual() -> dict:
    with ANALISE_LOCK:
        proc = ANALISE.get("proc")
        wd = ANALISE.get("work_dir") or (PROJ.work_dir if PROJ else None)
        inicio = ANALISE.get("inicio")
        rodando = proc is not None and proc.poll() is None
        codigo = proc.poll() if proc is not None else None
        log = ANALISE.get("log")
    if wd is None:
        return {"rodando": False}
    prog, n = ler_progresso_ro(Path(wd))
    out = resumo_progresso(prog, inicio if rodando else None)
    fora = False
    if not rodando and isinstance(prog, dict) and not out.get("terminou"):
        # análise iniciada fora daqui (linha de comando ou outro Decup): o motor atualiza 'updated'
        try:
            fora = time.time() - float(prog.get("updated") or 0) < 90
        except (TypeError, ValueError):
            fora = False
    out.update({"rodando": rodando or fora, "fora": fora, "codigo_saida": codigo, "n_banco": n, "work_dir": str(wd),
                "iniciada_aqui": proc is not None})
    if proc is not None and not rodando:
        fh = ANALISE.pop("fh", None)
        if fh is not None:
            try:
                fh.close()
            except OSError:
                pass
        if codigo != 0:
            out["erro"] = out.get("erro") or f"A análise parou com erro (código {codigo})."
            out["log"] = cauda_log(Path(log)) if log else ""
        if not ANALISE.get("reaberto") and PROJ is not None and Path(wd) == PROJ.work_dir:
            ANALISE["reaberto"] = True
            PROJ.conectar()
    return out


@app.post("/api/analyze")
def api_analyze(body: AnalyzeBody):
    p = projeto()
    pd = Path(body.photos_dir) if body.photos_dir else p.photos_dir
    if pd is None or not pd.is_dir():
        raise HTTPException(400, "Não sei qual é a pasta das fotos. Abra a pasta das fotos na tela inicial.")
    if importlib.util.find_spec("decup.analyze") is None:
        raise HTTPException(503, MSG_MOTOR.format(mod="decup/analyze.py"))
    if progresso_atual().get("fora"):
        raise HTTPException(409, "Já tem uma análise rodando nesta pasta (aberta fora desta janela). Espere ela terminar.")
    with ANALISE_LOCK:
        proc = ANALISE.get("proc")
        if proc is not None and proc.poll() is None:
            raise HTTPException(409, "Já tem uma análise rodando.")
        p.fechar()  # o motor pode recriar o banco; reabrimos quando ele terminar
        p.work_dir.mkdir(parents=True, exist_ok=True)
        log = p.work_dir / "decup-analise.log"
        cmd = [sys.executable, "-X", "utf8", "-m", "decup.analyze", str(pd), "--work-dir", str(p.work_dir)]
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        fh = open(log, "a", encoding="utf-8")
        fh.write(f"\n==== {time.strftime('%d/%m/%Y %H:%M:%S')} {' '.join(cmd)}\n")
        fh.flush()
        env = dict(os.environ, PYTHONIOENCODING="utf-8")
        proc = subprocess.Popen(cmd, cwd=str(APP_DIR), stdout=fh, stderr=subprocess.STDOUT, creationflags=flags,
                                env=env)
        ANALISE.clear()
        ANALISE.update({"proc": proc, "inicio": time.time(), "work_dir": str(p.work_dir), "photos_dir": str(pd),
                        "log": str(log), "fh": fh})
        p.photos_dir = pd
    return {"ok": True, "pid": proc.pid}


@app.post("/api/analyze/cancel")
def api_analyze_cancel():
    with ANALISE_LOCK:
        proc = ANALISE.get("proc")
        if proc is None or proc.poll() is not None:
            return {"ok": False, "mensagem": "Nenhuma análise rodando."}
        proc.terminate()
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
    return {"ok": True}


@app.get("/api/progress")
def api_progress():
    return progresso_atual()


# ---------------------------------------------------------------- imagens (rotas)
@app.get("/img/thumb/{pid}")
def img_thumb(pid: int):
    p, r = linha_img(pid)
    t = caminho_ok(r["thumb_path"])
    if t:
        return resposta_img(t)
    pv = caminho_ok(r["preview_path"])
    try:
        if pv:
            return resposta_img(gerar_miniatura(p, pid, pv, True))
        src = Path(r["path"])
        if not src.is_file():
            raise HTTPException(404, "Original não encontrado.")
        return resposta_img(gerar_miniatura(p, pid, src, False))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Não consegui gerar a miniatura: {e}")


@app.get("/img/preview/{pid}")
def img_preview(pid: int):
    p, r = linha_img(pid)
    try:
        return resposta_img(previa_de(p, r))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Não consegui gerar a prévia: {e}")


@app.get("/img/face/{fid}")
def img_face(fid: int):
    from PIL import Image
    p, con = con_aberta()
    with p.lock:
        f = con.execute("SELECT id, photo_id, x, y, w, h, crop_path FROM face WHERE id=?", (fid,)).fetchone()
    if f is None:
        raise HTTPException(404, "Rosto não encontrado.")
    c = caminho_ok(f["crop_path"])
    if c:
        return resposta_img(c)
    destino = p.cache / "rostos" / f"{fid}.jpg"
    if not destino.is_file():
        _, r = linha_img(f["photo_id"])
        base = previa_de(p, r)
        with lock_de(str(destino)):
            if not destino.is_file():
                im = Image.open(base).convert("RGB")
                W, H = im.size
                x, y, w, h = (f["x"] or 0), (f["y"] or 0), (f["w"] or 0.1), (f["h"] or 0.1)
                lado = max(w * W, h * H) * 1.5
                cx, cy = (x + w / 2) * W, (y + h / 2) * H
                box = (int(max(0, cx - lado / 2)), int(max(0, cy - lado / 2)),
                       int(min(W, cx + lado / 2)), int(min(H, cy + lado / 2)))
                crop = im.crop(box)
                crop.thumbnail((256, 256), Image.LANCZOS)
                destino.parent.mkdir(parents=True, exist_ok=True)
                tmp = destino.with_suffix(".tmp")
                crop.save(tmp, "JPEG", quality=88)
                os.replace(tmp, destino)
    return resposta_img(destino)


def casar_tons(rgb, previa: Path):
    """Deixa a revelação do RAW com o mesmo brilho/cor da prévia (casamento de histograma por canal),
    para o zoom não 'mudar de foto' quando o RAW chega."""
    import cv2
    import numpy as np
    pv = cv2.imread(str(previa), cv2.IMREAD_COLOR)
    if pv is None:
        return rgb
    pv = cv2.cvtColor(pv, cv2.COLOR_BGR2RGB)
    small = cv2.resize(rgb, (pv.shape[1], pv.shape[0]), interpolation=cv2.INTER_AREA)
    out = np.empty_like(rgb)
    niveis = np.arange(256, dtype=np.float64)
    for c in range(3):
        hs = np.bincount(small[..., c].ravel(), minlength=256).cumsum().astype(np.float64)
        hp = np.bincount(pv[..., c].ravel(), minlength=256).cumsum().astype(np.float64)
        hs /= hs[-1]
        hp /= hp[-1]
        lut = np.interp(hs, hp, niveis).clip(0, 255).astype(np.uint8)
        out[..., c] = cv2.LUT(np.ascontiguousarray(rgb[..., c]), lut)
    return out


@app.get("/img/full/{pid}")
def img_full(pid: int):
    """Zoom 100%: RAW revelado na resolução total (só em memória, últimas 6 fotos)."""
    p, r = linha_img(pid)
    src = Path(r["path"])
    if not src.is_file():
        raise HTTPException(404, "Original não encontrado.")
    if src.suffix.lower() in (".jpg", ".jpeg"):
        return FileResponse(src, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})
    chave = (str(p.work_dir), pid)
    with FULL_LOCK:
        data = FULL_CACHE.get(chave)
        if data is not None:
            FULL_CACHE.move_to_end(chave)
    if data is None:
        with FULL_SEM, lock_de(f"full:{chave}"):
            with FULL_LOCK:
                data = FULL_CACHE.get(chave)
            if data is None:
                try:
                    import cv2
                    if src.suffix.lower() in RAW_EXTS:
                        import rawpy
                        with rawpy.imread(str(src)) as raw:
                            rgb = raw.postprocess(use_camera_wb=True, output_bps=8)
                        try:
                            rgb = casar_tons(rgb, previa_de(p, r))
                        except Exception:
                            pass  # sem prévia para comparar: fica a revelação padrão
                    else:
                        import numpy as np
                        rgb = np.asarray(abrir_fonte(src))
                    ok, buf = cv2.imencode(".jpg", cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR), [cv2.IMWRITE_JPEG_QUALITY, 90])
                    if not ok:
                        raise RuntimeError("falha ao codificar JPEG")
                    data = buf.tobytes()
                except Exception as e:
                    raise HTTPException(500, f"Não consegui revelar o RAW para o zoom: {e}")
                with FULL_LOCK:
                    FULL_CACHE[chave] = data
                    while len(FULL_CACHE) > 6:
                        FULL_CACHE.popitem(last=False)
    return Response(data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=600"})


# arquivos estáticos (depois das rotas da API)
app.mount("/assets", StaticFiles(directory=str(ASSETS_DIR), check_dir=False), name="assets")
app.mount("/", StaticFiles(directory=str(WEB_DIR), html=True), name="web")


# ---------------------------------------------------------------- lançamento
def porta_ocupada(porta: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((HOST, porta)) == 0


def e_decup(porta: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://{HOST}:{porta}/api/ping", timeout=1.5) as r:
            return json.loads(r.read().decode()).get("app") == "decup"
    except Exception:
        return False


def abrir_navegador(url: str):
    """Janela de app do Edge (sem abas); se não achar o Edge, o navegador padrão."""
    cands = []
    for var in ("ProgramFiles(x86)", "ProgramFiles", "LOCALAPPDATA"):
        base = os.environ.get(var)
        if base:
            cands.append(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe")
    for c in cands:
        if c.is_file():
            try:
                subprocess.Popen([str(c), f"--app={url}", "--window-size=1600,1000"])
                return
            except OSError:
                break
    webbrowser.open(url)


def main(argv=None):
    global PORTA
    ap = argparse.ArgumentParser(prog="decup.server", description="Interface do Decup (seleção de fotos).")
    ap.add_argument("--work-dir", help="pasta de trabalho do Decup (onde fica o decup.sqlite)")
    ap.add_argument("--photos-dir", help="pasta das fotos (RAW/JPG)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true", help="não abrir a janela")
    a = ap.parse_args(argv)
    PORTA = a.port
    url = f"http://{HOST}:{a.port}/"
    if porta_ocupada(a.port):
        if e_decup(a.port):
            print(f"O Decup já está aberto em {url}")
            if a.work_dir or a.photos_dir:
                try:
                    body = json.dumps({"work_dir": a.work_dir, "photos_dir": a.photos_dir}).encode()
                    req = urllib.request.Request(f"{url}api/open", data=body, method="POST",
                                                 headers={"Content-Type": "application/json"})
                    urllib.request.urlopen(req, timeout=5).read()
                except Exception as e:
                    print("Não consegui trocar o projeto do Decup aberto:", e)
            if not a.no_browser:
                abrir_navegador(url)
            return 0
        print(f"A porta {a.port} está ocupada por outro programa. Use --port com outro número.")
        return 2
    if a.work_dir or a.photos_dir:
        wd = Path(a.work_dir) if a.work_dir else None
        pd = Path(a.photos_dir) if a.photos_dir else None
        abrir_projeto(wd, pd)
    if not a.no_browser:
        threading.Timer(1.2, abrir_navegador, args=(url,)).start()
    print(f"Decup em {url}  (Ctrl+C para fechar)")
    import uvicorn
    uvicorn.run(app, host=HOST, port=a.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
