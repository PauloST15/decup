"""Exportação para o Lightroom: XMP ao lado do RAW (padrão Adobe: DSC01234.ARW -> DSC01234.xmp).

- xmp:Rating (estrelas), xmp:Label (Red/Yellow/Green/Blue/Purple), dc:subject (palavra-chave da categoria + 'Decup').
- XMP já existente é MESCLADO, nunca recriado: tudo o que não é do Decup (ajustes crs:, palavras-chave do usuário, etc.)
  fica igual. As palavras que o Decup ACRESCENTOU ficam anotadas em decup:Keywords, para trocar só as nossas depois;
  palavra que já estava no arquivo (do usuário ou de outro programa) nunca entra nessa lista e nunca é removida.
- Palavras de categoria de outra seleção (outros programas de seleção usam as mesmas: Highlights, Selected, Duplicates, Blurred,
  Closed Eyes) só são tiradas se o usuário pedir (replace_other=True, opção na confirmação).
- dc:subject / lr:hierarchicalSubject que estiverem em rdf:Seq ou rdf:Alt são convertidos para rdf:Bag com os mesmos
  itens (nunca dois containers na mesma propriedade). O XML montado é conferido antes de gravar; se ficar inválido,
  o arquivo não é tocado.
- Cópia de segurança: antes de alterar um XMP que mudou FORA do Decup (do Lightroom, de outro programa, ou que o
  Decup nunca gravou), é feita uma cópia numerada <nome>.xmp.bak, .bak2, .bak3... (nunca sobrescreve uma cópia).
  XMP igual ao que o próprio Decup gravou da última vez (hash na tabela xmp_export) não ganha cópia nova.
- Estrelas e cor do Decup substituem as do arquivo (é o objetivo da exportação); sem rótulo = xmp:Label removido.
- O RAW nunca é aberto para escrita. Gravação atômica (arquivo temporário + troca; o temporário é apagado se falhar).
- JPG/PNG e DNG ficam de fora: o Lightroom não lê XMP separado para eles (no DNG os metadados vão dentro do arquivo).

`copy_selected` COPIA (nunca move) RAW + XMP das escolhidas para outra pasta; nunca sobrescreve arquivo existente.

Tabela NOVA deste módulo (não muda o contrato de db.py): xmp_export(photo_id, path, sha256, ts) = o que o Decup
gravou por último em cada XMP.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import time
import xml.etree.ElementTree as ET
from pathlib import Path

from .config import CATEGORIES, RAW_EXTS

NS = {
    "x": "adobe:ns:meta/",
    "rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "dc": "http://purl.org/dc/elements/1.1/",
    "lr": "http://ns.adobe.com/lightroom/1.0/",
    "decup": "http://ns.upsellstudio.com.br/decup/1.0/",
}
MARK = "Decup"
EXTRA_KEYWORDS = {"my_selection": "My Selection", "rejected": "Rejected"}
CATEGORY_KEYWORDS = {c["keyword"] for c in CATEGORIES.values()} | {"Highlights", "Selected", "Duplicates", "Blurred",
                                                                   "Closed Eyes"}
SIDECAR_SKIP = {".dng"}   # o Lightroom guarda os metadados dentro do DNG; XMP separado seria ignorado
SCHEMA = """
CREATE TABLE IF NOT EXISTS xmp_export (photo_id INTEGER PRIMARY KEY, path TEXT, sha256 TEXT, ts REAL);
"""


class XmpError(Exception):
    """Erro com mensagem em português para mostrar ao usuário."""


def _q(prefix: str, local: str) -> str:
    return f"{{{NS[prefix]}}}{local}"


def sidecar_path(raw_path) -> Path:
    p = Path(raw_path)
    return p.with_suffix(".xmp")


def _register_namespaces(text: str):
    for k, v in NS.items():
        ET.register_namespace(k, v)
    for prefix, uri in re.findall(r'xmlns:([A-Za-z_][\w.\-]*)="([^"]+)"', text):
        try:
            ET.register_namespace(prefix, uri)
        except ValueError:
            pass


def _new_tree() -> ET.ElementTree:
    _register_namespaces("")
    root = ET.Element(_q("x", "xmpmeta"), {_q("x", "xmptk"): "Decup 0.1"})
    rdf = ET.SubElement(root, _q("rdf", "RDF"))
    ET.SubElement(rdf, _q("rdf", "Description"), {_q("rdf", "about"): ""})
    return ET.ElementTree(root)


def _find_rdf(root):
    if root.tag == _q("rdf", "RDF"):
        return root
    return root.find(".//" + _q("rdf", "RDF"))


def _main_description(rdf):
    descs = rdf.findall(_q("rdf", "Description"))
    for d in descs:  # a que já tem xmp: costuma ser a principal
        if any(k.startswith("{" + NS["xmp"]) for k in d.attrib) or d.find(_q("xmp", "Rating")) is not None:
            return d
    if descs:
        return descs[0]
    return ET.SubElement(rdf, _q("rdf", "Description"), {_q("rdf", "about"): ""})


def _all_descriptions(rdf):
    return rdf.findall(_q("rdf", "Description"))


def _set_simple(descs, main, prefix, local, value):
    """Grava prop simples como atributo da Description principal; remove versões em elemento/atributo duplicadas."""
    qn = _q(prefix, local)
    for d in descs:
        for el in d.findall(qn):
            d.remove(el)
        if d is not main and qn in d.attrib:
            del d.attrib[qn]
    if value is None:
        main.attrib.pop(qn, None)
    else:
        main.set(qn, str(value))


CONTAINERS = ("Bag", "Seq", "Alt")


def _bag_items(descs, prefix, local):
    """(elemento da propriedade, rdf:Bag) já existentes. Um rdf:Seq/rdf:Alt vira rdf:Bag com os mesmos itens —
    a propriedade nunca fica com dois containers (o XMP Toolkit da Adobe recusa o arquivo inteiro nesse caso)."""
    qn = _q(prefix, local)
    for d in descs:
        el = d.find(qn)
        if el is None:
            continue
        found = [c for c in list(el) if c.tag in {_q("rdf", k) for k in CONTAINERS}]
        if not found:
            # valor simples em texto (fora do padrão, mas acontece): vira um item do Bag
            txt = (el.text or "").strip()
            el.text = None
            bag = ET.SubElement(el, _q("rdf", "Bag"))
            if txt:
                ET.SubElement(bag, _q("rdf", "li")).text = txt
            return el, bag
        bag = found[0]
        bag.tag = _q("rdf", "Bag")
        for extra in found[1:]:          # containers a mais: junta os itens no primeiro
            for li in extra.findall(_q("rdf", "li")):
                bag.append(li)
            el.remove(extra)
        return el, bag
    return None, None


def _ensure_bag(main, prefix, local):
    el = ET.SubElement(main, _q(prefix, local))
    bag = ET.SubElement(el, _q("rdf", "Bag"))
    return el, bag


def merge_values(tree: ET.ElementTree, rating: int | None, label: str | None, keywords: list[str],
                 replace_other: bool = False) -> ET.ElementTree:
    root = tree.getroot()
    rdf = _find_rdf(root)
    if rdf is None:
        rdf = ET.SubElement(root, _q("rdf", "RDF"))
    main = _main_description(rdf)
    descs = _all_descriptions(rdf)
    _set_simple(descs, main, "xmp", "Rating", int(rating or 0))
    _set_simple(descs, main, "xmp", "Label", label)
    _set_simple(descs, main, "xmp", "MetadataDate", time.strftime("%Y-%m-%dT%H:%M:%S") + _tz())
    # palavras que o Decup acrescentou antes (só essas podem ser tiradas)
    prev = set()
    pq = _q("decup", "Keywords")
    for d in descs:
        if pq in d.attrib:
            prev |= {k for k in d.attrib[pq].split("|") if k}
    new = list(dict.fromkeys(keywords))
    ours = []   # o que fica anotado em decup:Keywords: só o que o Decup pôs (não o que já estava no arquivo)
    for prefix, local in (("dc", "subject"), ("lr", "hierarchicalSubject")):
        el, bag = _bag_items(descs, prefix, local)
        if bag is None:
            if prefix == "lr":
                continue  # só mexe no hierarchicalSubject se ele já existir
            el, bag = _ensure_bag(main, prefix, local)
        before = [(li.text or "") for li in bag.findall(_q("rdf", "li"))]
        foreign = [k for k in before if k not in prev]          # do usuário ou de outro programa
        for li in list(bag.findall(_q("rdf", "li"))):
            t = li.text or ""
            if t in new:
                continue
            if t in prev or (replace_other and t in CATEGORY_KEYWORDS):
                bag.remove(li)
        existing = [(li.text or "") for li in bag.findall(_q("rdf", "li"))]
        for k in new:
            if k not in existing:
                ET.SubElement(bag, _q("rdf", "li")).text = k
        if prefix == "dc":
            ours = [k for k in new if k not in foreign]
    _set_simple(descs, main, "decup", "Keywords", "|".join(ours))
    return tree


def other_categories(tree: ET.ElementTree) -> list[str]:
    """Palavras de categoria que estão no arquivo mas não foram postas pelo Decup (ex.: seleção feita em outro programa)."""
    root = tree.getroot()
    rdf = _find_rdf(root)
    if rdf is None:
        return []
    descs = _all_descriptions(rdf)
    prev = set()
    for d in descs:
        prev |= {k for k in d.attrib.get(_q("decup", "Keywords"), "").split("|") if k}
    out = []
    for d in descs:
        el = d.find(_q("dc", "subject"))
        if el is None:
            continue
        for li in el.iter(_q("rdf", "li")):
            t = li.text or ""
            if t in CATEGORY_KEYWORDS and t not in prev and t not in out:
                out.append(t)
    return out


def _tz() -> str:
    off = -time.timezone if time.localtime().tm_isdst == 0 else -time.altzone
    sign = "+" if off >= 0 else "-"
    off = abs(off)
    return f"{sign}{off // 3600:02d}:{(off % 3600) // 60:02d}"


def _serialize(tree: ET.ElementTree) -> bytes:
    ET.indent(tree, space=" ")
    body = ET.tostring(tree.getroot(), encoding="unicode")
    return (body + "\n").encode("utf-8")


def _validate(data: bytes):
    """Confere o XML montado: precisa abrir de novo e cada propriedade de lista com um único container rdf."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as e:
        raise XmpError(f"o XMP ficaria inválido ({e}); não gravei") from e
    cont = {_q("rdf", k) for k in CONTAINERS}
    for el in root.iter():
        kids = [c for c in el if c.tag in cont]
        if len(kids) > 1:
            raise XmpError("o XMP ficaria com duas listas na mesma propriedade; não gravei")


def _write_atomic(path: Path, data: bytes):
    tmp = path.with_name(path.name + ".decup-tmp")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _next_backup(xmp_path: Path) -> Path:
    bak = xmp_path.with_name(xmp_path.name + ".bak")
    k = 2
    while bak.exists():
        bak = xmp_path.with_name(f"{xmp_path.name}.bak{k}")
        k += 1
    return bak


def _read_tree(xmp_path: Path) -> tuple[ET.ElementTree, bytes]:
    raw = xmp_path.read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise XmpError("o XMP que já existe está em UTF-16, que o Decup não mescla; não mexi nele")
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise XmpError("o XMP que já existe não está em UTF-8; não mexi nele") from e
    _register_namespaces(text)
    try:
        # alguns XMP vêm com <?xpacket ...?>: o ElementTree ignora instruções de processamento fora da raiz
        tree = ET.ElementTree(ET.fromstring(text.strip().encode("utf-8")))
    except ET.ParseError as e:
        raise XmpError(f"o XMP que já existe está corrompido ({e}); não mexi nele") from e
    return tree, raw


def write_xmp(xmp_path: Path, rating, label, keywords, backup: bool = True, last_sha: str | None = None,
              replace_other: bool = False) -> dict:
    """Cria ou mescla um XMP. Retorna {'created'|'merged': True, 'backup': caminho|None, 'sha256': ...}.
    backup=True: copia o XMP existente antes de alterar, a menos que ele seja exatamente o que o Decup gravou da
    última vez (last_sha)."""
    xmp_path = Path(xmp_path)
    info = {"path": str(xmp_path), "backup": None}
    if xmp_path.exists():
        if not os.access(xmp_path, os.W_OK):
            raise XmpError("o XMP está protegido contra gravação (somente leitura); tire o somente leitura e "
                           "exporte de novo")
        tree, raw = _read_tree(xmp_path)
        if backup and _sha(raw) != last_sha:
            bak = _next_backup(xmp_path)
            shutil.copy2(xmp_path, bak)
            info["backup"] = str(bak)
        info["merged"] = True
    else:
        tree = _new_tree()
        info["created"] = True
    merge_values(tree, rating, label, keywords, replace_other=replace_other)
    data = _serialize(tree)
    _validate(data)
    _write_atomic(xmp_path, data)
    info["sha256"] = _sha(data)
    return info


def values_for(row) -> tuple[int, str | None, list[str]]:
    cat = row["category"] or "unrated"
    kws = [CATEGORIES.get(cat, CATEGORIES["unrated"])["keyword"]]
    if row["my_selection"]:
        kws.append(EXTRA_KEYWORDS["my_selection"])
    if row["rejected"]:
        kws.append(EXTRA_KEYWORDS["rejected"])
    kws.append(MARK)
    return int(row["rating"] or 0), row["label"], kws


def _erro_pt(e: Exception) -> str:
    if isinstance(e, XmpError):
        return str(e)
    if isinstance(e, PermissionError):
        return "sem permissão para gravar (arquivo somente leitura ou pasta protegida)"
    if isinstance(e, FileNotFoundError):
        return "pasta ou arquivo não encontrado"
    if isinstance(e, OSError):
        return f"erro do disco ao gravar ({e.strerror or e})"
    return f"erro inesperado ({type(e).__name__}: {e})"


def skip_reason(raw: Path) -> str | None:
    ext = raw.suffix.lower()
    if ext in SIDECAR_SKIP:
        return "dng"
    if ext not in RAW_EXTS:
        return "nao_raw"
    return None


def export_xmp(con, photo_ids=None, replace_other: bool = False) -> dict:
    """Escreve <RAW>.xmp ao lado de cada RAW (todas as fotos analisadas ou só photo_ids). JPG/PNG/DNG são pulados
    (o Lightroom não lê XMP separado para eles). photo_ids=[] não grava nada."""
    con.executescript(SCHEMA)
    q = "SELECT id, path, category, rating, label, my_selection, rejected FROM photo WHERE analyzed_at IS NOT NULL"
    args = []
    out = {"written": 0, "created": 0, "merged": 0, "backups": 0, "skipped": 0, "skipped_dng": 0, "errors": []}
    if photo_ids is not None:
        ids = [int(i) for i in photo_ids]
        if not ids:
            return out
        q += f" AND id IN ({','.join('?' * len(ids))})"
        args = ids
    last = {r[0]: r[1] for r in con.execute("SELECT photo_id, sha256 FROM xmp_export").fetchall()}
    for r in con.execute(q, args).fetchall():
        raw = Path(r["path"])
        why = skip_reason(raw)
        if why:
            out["skipped_dng" if why == "dng" else "skipped"] += 1
            continue
        if not raw.exists():
            out["errors"].append({"photo_id": r["id"], "erro": "RAW não encontrado"})
            continue
        try:
            info = write_xmp(sidecar_path(raw), *values_for(r), backup=True, last_sha=last.get(r["id"]),
                             replace_other=replace_other)
            out["written"] += 1
            out["created" if info.get("created") else "merged"] += 1
            out["backups"] += 1 if info.get("backup") else 0
            con.execute("INSERT INTO xmp_export(photo_id, path, sha256, ts) VALUES(?,?,?,?) ON CONFLICT(photo_id) "
                        "DO UPDATE SET path=excluded.path, sha256=excluded.sha256, ts=excluded.ts",
                        (r["id"], str(sidecar_path(raw)), info["sha256"], time.time()))
        except Exception as e:  # noqa: BLE001
            out["errors"].append({"photo_id": r["id"], "erro": _erro_pt(e)})
    con.commit()
    return out


def summarize_existing(paths) -> dict:
    """Para a confirmação: quantos XMP já existem e quantos têm categoria de outro programa (ex.: outro programa de seleção)."""
    existentes = outras = 0
    exemplos = []
    for raw in paths:
        x = sidecar_path(raw)
        if not x.exists():
            continue
        existentes += 1
        try:
            tree, _ = _read_tree(x)
            oc = other_categories(tree)
        except Exception:  # noqa: BLE001 — arquivo estranho: a exportação mostra o erro dele
            oc = []
        if oc:
            outras += 1
            for k in oc:
                if k not in exemplos:
                    exemplos.append(k)
    return {"xmp_existentes": existentes, "outras_categorias": outras, "outras_palavras": exemplos[:6]}


def copy_selected(con, dest_dir, which=("highlight", "selected", "my_selection")) -> dict:
    """COPIA (nunca move) RAW + XMP das fotos escolhidas para dest_dir. O XMP do destino recebe estrelas/cor/palavras
    do Decup (mesclado com o XMP de origem, se houver); a pasta de origem não é tocada. Rejeitadas ficam de fora.
    Arquivo que já existe no destino nunca é sobrescrito: com o mesmo tamanho conta como 'já existia' (e o XMP é
    criado se faltar); com tamanho diferente vira erro."""
    dest = Path(dest_dir).resolve()
    which = set(which or ())
    cats = [c for c in which if c in CATEGORIES]
    conds = []
    args = []
    if cats:
        conds.append(f"category IN ({','.join('?' * len(cats))})")
        args += cats
    if "my_selection" in which:
        conds.append("my_selection=1")
    out = {"dest": str(dest), "copied": 0, "skipped": 0, "bytes": 0, "xmp": 0, "errors": []}
    if not conds:
        return out
    rows = con.execute("SELECT id, path, name, category, rating, label, my_selection, rejected FROM photo WHERE "
                       f"analyzed_at IS NOT NULL AND COALESCE(rejected,0)=0 AND ({' OR '.join(conds)}) ORDER BY name",
                       args).fetchall()
    dest.mkdir(parents=True, exist_ok=True)
    for r in rows:
        src = Path(r["path"])
        try:
            if src.parent.resolve() == dest:
                raise XmpError("o destino é a própria pasta das fotos")
            target = dest / src.name
            if target.exists():
                if target.stat().st_size != src.stat().st_size:
                    raise XmpError("já existe no destino um arquivo com o mesmo nome e tamanho diferente; não mexi")
                out["skipped"] += 1
            else:
                tmp = target.with_name(target.name + ".decup-tmp")
                try:
                    shutil.copy2(src, tmp)
                    if tmp.stat().st_size != src.stat().st_size:
                        raise XmpError("a cópia saiu com tamanho diferente do original")
                    os.replace(tmp, target)
                except BaseException:
                    tmp.unlink(missing_ok=True)
                    raise
                out["copied"] += 1
                out["bytes"] += target.stat().st_size
            if skip_reason(src) is None:
                sx, tx = sidecar_path(src), sidecar_path(target)
                if not tx.exists():
                    if sx.exists():
                        shutil.copy2(sx, tx)
                    # no destino não precisa de .bak: o XMP original continua intacto na pasta de origem
                    write_xmp(tx, *values_for(r), backup=False)
                    out["xmp"] += 1
        except Exception as e:  # noqa: BLE001
            out["errors"].append({"photo_id": r["id"], "erro": _erro_pt(e)})
    return out
