"""Prévias do Decup: JPEG embutido do RAW, decodificação em meia resolução, EXIF (com subsegundos) e miniaturas em cache.

O original nunca é alterado: o arquivo é lido uma vez (bytes em memória) e tudo sai dessa leitura.
"""
from __future__ import annotations

import datetime as _dt
import io
import struct
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps

from .config import RAW_EXTS

THUMB_PX = 400
PREVIEW_PX = 1600
HALF_MAX_PX = 3100  # JPG/PNG de entrada são reduzidos a este lado maior para a análise de rostos

# EXIF/TIFF tags usadas
_T_ORIENT, _T_MAKE, _T_MODEL, _T_DATETIME = 0x0112, 0x010F, 0x0110, 0x0132
_T_EXIF_IFD = 0x8769
_T_EXPTIME, _T_FNUM, _T_ISO, _T_DTO, _T_DTD = 0x829A, 0x829D, 0x8827, 0x9003, 0x9004
_T_OFFSET_ORIG, _T_SUBSEC_ORIG, _T_SUBSEC, _T_FOCAL, _T_LENS = 0x9011, 0x9291, 0x9290, 0x920A, 0xA434
_TYPE_SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}


# ---------------------------------------------------------------- EXIF (parser TIFF mínimo, só leitura)
def _read_ifd(buf: bytes, off: int, bo: str, wanted: set[int]) -> dict:
    out = {}
    if off <= 0 or off + 2 > len(buf):
        return out
    n = struct.unpack_from(bo + "H", buf, off)[0]
    if n > 1000:
        return out
    for i in range(n):
        e = off + 2 + 12 * i
        if e + 12 > len(buf):
            break
        tag, typ, cnt = struct.unpack_from(bo + "HHI", buf, e)
        if tag not in wanted:
            continue
        size = _TYPE_SIZES.get(typ, 1) * cnt
        voff = e + 8 if size <= 4 else struct.unpack_from(bo + "I", buf, e + 8)[0]
        if voff + size > len(buf):
            continue
        raw = buf[voff:voff + size]
        try:
            if typ == 2:
                val = raw.split(b"\0", 1)[0].decode("latin-1").strip()
            elif typ == 3:
                val = struct.unpack_from(bo + "H" * cnt, raw)
            elif typ == 4:
                val = struct.unpack_from(bo + "I" * cnt, raw)
            elif typ in (5, 10):
                fmt = "I" if typ == 5 else "i"
                nums = struct.unpack_from(bo + fmt * (2 * cnt), raw)
                val = tuple(nums[k] / nums[k + 1] if nums[k + 1] else 0.0 for k in range(0, len(nums), 2))
            else:
                val = raw
            if isinstance(val, tuple) and len(val) == 1:
                val = val[0]
            out[tag] = val
        except struct.error:
            continue
    return out


def read_tiff_exif(buf: bytes) -> dict:
    """EXIF de um RAW baseado em TIFF (ARW, NEF, CR2, DNG...). Retorna dict com nomes legíveis ou {}."""
    if len(buf) < 8 or buf[:2] not in (b"II", b"MM"):
        return {}
    bo = "<" if buf[:2] == b"II" else ">"
    ifd0 = struct.unpack_from(bo + "I", buf, 4)[0]
    t0 = _read_ifd(buf, ifd0, bo, {_T_ORIENT, _T_MAKE, _T_MODEL, _T_DATETIME, _T_EXIF_IFD})
    ex = {}
    if _T_EXIF_IFD in t0:
        ex = _read_ifd(buf, int(t0[_T_EXIF_IFD]), bo, {_T_EXPTIME, _T_FNUM, _T_ISO, _T_DTO, _T_DTD, _T_OFFSET_ORIG,
                                                       _T_SUBSEC_ORIG, _T_SUBSEC, _T_FOCAL, _T_LENS})
    return _named(t0, ex)


def _named(t0: dict, ex: dict) -> dict:
    def s(v):
        return v.strip() if isinstance(v, str) else None

    out = {
        "orientation": int(t0[_T_ORIENT]) if isinstance(t0.get(_T_ORIENT), int) else None,
        "make": s(t0.get(_T_MAKE)), "model": s(t0.get(_T_MODEL)),
        "datetime_original": s(ex.get(_T_DTO)) or s(ex.get(_T_DTD)) or s(t0.get(_T_DATETIME)),
        "subsec": s(ex.get(_T_SUBSEC_ORIG)) or s(ex.get(_T_SUBSEC)),
        "offset": s(ex.get(_T_OFFSET_ORIG)),
        "exposure_time": float(ex[_T_EXPTIME]) if isinstance(ex.get(_T_EXPTIME), float) else None,
        "f_number": float(ex[_T_FNUM]) if isinstance(ex.get(_T_FNUM), float) else None,
        "iso": int(ex[_T_ISO]) if isinstance(ex.get(_T_ISO), int) else None,
        "focal_length": float(ex[_T_FOCAL]) if isinstance(ex.get(_T_FOCAL), float) else None,
        "lens": s(ex.get(_T_LENS)),
    }
    return out


def exif_from_pil(im: Image.Image) -> dict:
    try:
        e = im.getexif()
    except Exception:
        return {}
    try:
        ex = dict(e.get_ifd(_T_EXIF_IFD))
    except Exception:
        ex = {}
    t0 = {k: v for k, v in e.items()}
    # Pillow devolve IFDRational: converter para float
    for d in (t0, ex):
        for k, v in list(d.items()):
            if hasattr(v, "numerator") and hasattr(v, "denominator") and not isinstance(v, int):
                d[k] = float(v)
    return _named(t0, ex)


def taken_at_epoch(info: dict) -> float | None:
    """DateTimeOriginal + SubSecTimeOriginal -> epoch, lendo o relógio da câmera como hora local do PC.

    O fuso gravado pela câmera (OffsetTimeOriginal) é ignorado de propósito: assim a interface mostra a mesma hora
    que aparece na câmera (ex.: câmera com o fuso diferente do local). O fuso fica guardado em photo_metrics."""
    dt = info.get("datetime_original")
    if not dt:
        return None
    try:
        d = _dt.datetime.strptime(dt[:19], "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None
    sub = (info.get("subsec") or "").strip()
    frac = float("0." + "".join(ch for ch in sub if ch.isdigit())) if any(ch.isdigit() for ch in sub) else 0.0
    return d.timestamp() + frac


# ---------------------------------------------------------------- leitura da foto
@dataclass
class PhotoImages:
    preview: Image.Image                 # RGB, orientação aplicada (JPEG embutido ou a própria imagem)
    half: np.ndarray | None              # RGB uint8 orientado (RAW meia resolução) para rostos/nitidez
    width: int                           # tamanho cheio já orientado
    height: int
    orientation: int                     # EXIF 1..8
    exif: dict = field(default_factory=dict)
    taken_at: float | None = None
    source: str = ""                     # 'raw-embedded' | 'raw-scan' | 'raw-render' | 'image'


_FLIP_TO_EXIF = {0: 1, 3: 3, 5: 8, 6: 6}


def _scan_largest_jpeg(buf: bytes) -> bytes | None:
    """Varre o arquivo atrás do maior JPEG embutido (SOI FFD8FF ... EOI FFD9) que abre sem erro."""
    best = None
    pos = 0
    tries = 0
    while tries < 40:
        i = buf.find(b"\xff\xd8\xff", pos)
        if i < 0:
            break
        tries += 1
        j = buf.find(b"\xff\xd9", i + 3)
        cand_end = []
        while j >= 0 and len(cand_end) < 64:
            cand_end.append(j + 2)
            j = buf.find(b"\xff\xd9", j + 2)
        for end in reversed(cand_end[-3:]):  # tenta os EOIs mais distantes primeiro
            chunk = buf[i:end]
            try:
                im = Image.open(io.BytesIO(chunk))
                im.load()
                if best is None or im.width * im.height > best[0]:
                    best = (im.width * im.height, chunk)
                break
            except Exception:
                continue
        pos = i + 3
    return best[1] if best else None


def _orient(im: Image.Image, orientation: int) -> Image.Image:
    method = {2: Image.Transpose.FLIP_LEFT_RIGHT, 3: Image.Transpose.ROTATE_180, 4: Image.Transpose.FLIP_TOP_BOTTOM,
              5: Image.Transpose.TRANSPOSE, 6: Image.Transpose.ROTATE_270, 7: Image.Transpose.TRANSVERSE,
              8: Image.Transpose.ROTATE_90}.get(orientation)
    return im.transpose(method) if method else im


def load_photo(path: Path, want_half: bool = True) -> PhotoImages:
    """Lê o arquivo uma vez e devolve prévia orientada, meia resolução orientada e EXIF."""
    path = Path(path)
    buf = path.read_bytes()
    if path.suffix.lower() in RAW_EXTS:
        return _load_raw(buf, want_half)
    im = Image.open(io.BytesIO(buf))
    im.load()
    info = exif_from_pil(im)
    orientation = info.get("orientation") or 1
    im = ImageOps.exif_transpose(im).convert("RGB")
    half = None
    if want_half:
        h = im.copy()
        h.thumbnail((HALF_MAX_PX, HALF_MAX_PX), Image.Resampling.LANCZOS)
        half = np.asarray(h)
    prev = im.copy()
    if max(prev.size) > PREVIEW_PX * 1.25:
        prev.thumbnail((PREVIEW_PX, PREVIEW_PX), Image.Resampling.LANCZOS)
    return PhotoImages(prev, half, im.width, im.height, orientation, info, taken_at_epoch(info), "image")


def _load_raw(buf: bytes, want_half: bool) -> PhotoImages:
    import rawpy

    info = read_tiff_exif(buf)
    with rawpy.imread(io.BytesIO(buf)) as raw:
        s = raw.sizes
        flip = int(s.flip)
        orientation = info.get("orientation") or _FLIP_TO_EXIF.get(flip, 1)
        w, h = int(s.width), int(s.height)
        if flip in (5, 6):
            w, h = h, w
        prev, source = None, "raw-embedded"
        try:
            th = raw.extract_thumb()
            if th.format == rawpy.ThumbFormat.JPEG:
                prev = Image.open(io.BytesIO(th.data))
                prev.load()
            else:
                prev = Image.fromarray(th.data)
        except Exception:
            prev = None
        if prev is None:
            chunk = _scan_largest_jpeg(buf)
            if chunk:
                prev = Image.open(io.BytesIO(chunk))
                prev.load()
                source = "raw-scan"
        half = None
        if want_half or prev is None:
            half = raw.postprocess(half_size=True, use_camera_wb=True, output_bps=8)  # já sai orientado (flip)
        if prev is None:
            prev = Image.fromarray(half)
            prev.thumbnail((PREVIEW_PX, PREVIEW_PX), Image.Resampling.LANCZOS)
            source = "raw-render"
        else:
            prev = prev.convert("RGB")
            # O JPEG embutido vem sem rotação: aplicar a orientação do RAW (90°: só se o formato ainda não bate)
            if orientation in (5, 6, 7, 8):
                if (prev.width > prev.height) != (w > h):
                    prev = _orient(prev, orientation)
            elif orientation in (2, 3, 4):
                prev = _orient(prev, orientation)
    return PhotoImages(prev, half, w, h, orientation, info, taken_at_epoch(info), source)


def save_cache_images(im: Image.Image, thumb_path: Path, preview_path: Path,
                      thumb_px: int = THUMB_PX, preview_px: int = PREVIEW_PX):
    thumb_path.parent.mkdir(parents=True, exist_ok=True)
    preview_path.parent.mkdir(parents=True, exist_ok=True)
    p = im
    if max(p.size) > preview_px:
        p = im.copy()
        p.thumbnail((preview_px, preview_px), Image.Resampling.LANCZOS)
    p.save(preview_path, "JPEG", quality=88, optimize=False)
    t = im.copy()
    t.thumbnail((thumb_px, thumb_px), Image.Resampling.LANCZOS)
    t.save(thumb_path, "JPEG", quality=82)


def clip_input(im: Image.Image, size: int = 224) -> np.ndarray:
    """Pré-processamento do CLIP (lado menor 224 bicúbico + recorte central) como uint8 HxWx3."""
    w, h = im.size
    sc = size / min(w, h)
    r = im.resize((max(size, round(w * sc)), max(size, round(h * sc))), Image.Resampling.BICUBIC)
    l = (r.width - size) // 2
    t = (r.height - size) // 2
    return np.asarray(r.crop((l, t, l + size, t + size)).convert("RGB"), dtype=np.uint8)
