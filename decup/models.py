"""Modelos abertos do Decup: download (uma vez, para models/) e carregamento.

- MediaPipe Face Landmarker (Apache 2.0) — rostos, landmarks e blendshapes (olhos/sorriso).
- OpenCLIP ViT-L-14 com pesos 'openai' (MIT) — embedding para grupos e estética.
- LAION "improved aesthetic predictor" sac+logos+ava1-l14-linearMSE (Apache-2.0) — MLP sobre o embedding CLIP L/14.
- YuNet (OpenCV Zoo, MIT) — detector de rostos.
- SFace (OpenCV Zoo, Apache 2.0) — vetor de identidade por rosto, só para agrupar as pessoas da própria sessão.

Cada modelo fica numa subpasta própria de models/. Um manifesto (models/MODELOS.json) registra origem, licença,
tamanho e sha256. Só modelos de licença aberta são usados.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import urllib.request
from pathlib import Path

from .config import MODELS_DIR

FACE_LANDMARKER_URL = ("https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/"
                       "float16/latest/face_landmarker.task")
AESTHETIC_URL = ("https://github.com/christophschuhmann/improved-aesthetic-predictor/raw/main/"
                 "sac%2Blogos%2Bava1-l14-linearMSE.pth")
YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
             "face_detection_yunet_2023mar.onnx")
SFACE_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/"
             "face_recognition_sface_2021dec.onnx")
CLIP_ARCH = "ViT-L-14"
CLIP_PRETRAINED = "openai"

FACE_LANDMARKER_PATH = MODELS_DIR / "mediapipe" / "face_landmarker.task"
AESTHETIC_PATH = MODELS_DIR / "aesthetic" / "sac+logos+ava1-l14-linearMSE.pth"
YUNET_PATH = MODELS_DIR / "yunet" / "face_detection_yunet_2023mar.onnx"
SFACE_PATH = MODELS_DIR / "sface" / "face_recognition_sface_2021dec.onnx"
CLIP_DIR = MODELS_DIR / "clip"
MANIFEST = MODELS_DIR / "MODELOS.json"

_LICENSES = {
    "face_landmarker": ("Apache-2.0", FACE_LANDMARKER_URL),
    "aesthetic": ("Apache-2.0", "https://github.com/christophschuhmann/improved-aesthetic-predictor"),
    "clip": ("MIT (OpenAI CLIP / OpenCLIP)", "open_clip ViT-L-14 pretrained='openai' via Hugging Face"),
    "yunet": ("MIT (OpenCV Zoo, YuNet 2023mar)", YUNET_URL),
    "sface": ("Apache-2.0 (OpenCV Zoo, SFace 2021dec)", SFACE_URL),
}


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _record(name: str, path: Path):
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    except Exception:
        data = {}
    lic, src = _LICENSES.get(name, ("?", "?"))
    entry = {"arquivo": str(path), "licenca": lic, "origem": src, "baixado_em": time.strftime("%Y-%m-%d %H:%M:%S")}
    if path.is_file():
        entry["bytes"] = path.stat().st_size
        entry["sha256"] = _sha256(path)
    data[name] = entry
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _download(url: str, dest: Path, min_bytes: int) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "Decup/0.1"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk)
    if tmp.stat().st_size < min_bytes:
        size = tmp.stat().st_size
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"download incompleto de {url} ({size} bytes)")
    os.replace(tmp, dest)
    return dest


def ensure_face_landmarker() -> Path:
    if not FACE_LANDMARKER_PATH.is_file():
        _download(FACE_LANDMARKER_URL, FACE_LANDMARKER_PATH, min_bytes=1_000_000)
        _record("face_landmarker", FACE_LANDMARKER_PATH)
    return FACE_LANDMARKER_PATH


def ensure_yunet() -> Path | None:
    """Detector de rostos YuNet (OpenCV Zoo, MIT): acha rostos pequenos e de perfil que o BlazeFace do MediaPipe perde.
    Opcional: sem ele, faces.py usa só a pirâmide de blocos do MediaPipe."""
    if not YUNET_PATH.is_file():
        try:
            _download(YUNET_URL, YUNET_PATH, min_bytes=100_000)
            _record("yunet", YUNET_PATH)
        except Exception:
            return None
    return YUNET_PATH


def ensure_sface() -> Path | None:
    """Reconhecimento facial SFace (OpenCV Zoo, Apache 2.0): só um vetor de 128 números por rosto, usado para saber
    quem são as pessoas que mais aparecem na sessão (em casamento, o casal). Não identifica ninguém por nome.
    Opcional: sem ele, o foco da foto volta à regra antiga (qualquer rosto nítido salva a foto)."""
    if not SFACE_PATH.is_file():
        try:
            _download(SFACE_URL, SFACE_PATH, min_bytes=1_000_000)
            _record("sface", SFACE_PATH)
        except Exception:
            return None
    return SFACE_PATH


def ensure_aesthetic() -> Path:
    if not AESTHETIC_PATH.is_file():
        _download(AESTHETIC_URL, AESTHETIC_PATH, min_bytes=1_000_000)
        _record("aesthetic", AESTHETIC_PATH)
    return AESTHETIC_PATH


# ---------------------------------------------------------------- CLIP
def load_clip(device: str | None = None):
    """Retorna (model, mean, std, device). Pesos em models/clip (cache do Hugging Face)."""
    import torch
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
    if any(CLIP_DIR.glob("models--*/snapshots/*/open_clip_model.safetensors")):
        os.environ.setdefault("HF_HUB_OFFLINE", "1")  # pesos já baixados: não consultar a internet a cada análise
    import open_clip
    device = device or ("cuda" if torch.cuda.is_available() else "cpu")
    CLIP_DIR.mkdir(parents=True, exist_ok=True)
    # Os pesos 'openai' foram treinados com QuickGELU: force_quick_gelu mantém o embedding fiel ao original
    # (é o embedding esperado pelo preditor estético LAION).
    model, _, preprocess = open_clip.create_model_and_transforms(
        CLIP_ARCH, pretrained=CLIP_PRETRAINED, cache_dir=str(CLIP_DIR), device=device, force_quick_gelu=True)
    model.eval()
    if device == "cuda":
        model = model.half()
    try:
        known = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    except Exception:
        known = {}
    if "clip" not in known:
        _record("clip", CLIP_DIR)
    mean = getattr(model.visual, "image_mean", None) or (0.48145466, 0.4578275, 0.40821073)
    std = getattr(model.visual, "image_std", None) or (0.26862954, 0.26130258, 0.27577711)
    return model, tuple(mean), tuple(std), device


# ---------------------------------------------------------------- estética LAION
def _aesthetic_mlp():
    import torch.nn as nn

    class AestheticMLP(nn.Module):
        # Mesma arquitetura publicada no improved-aesthetic-predictor (Apache-2.0).
        def __init__(self, input_size=768):
            super().__init__()
            self.layers = nn.Sequential(
                nn.Linear(input_size, 1024), nn.Dropout(0.2),
                nn.Linear(1024, 128), nn.Dropout(0.2),
                nn.Linear(128, 64), nn.Dropout(0.1),
                nn.Linear(64, 16), nn.Linear(16, 1))

        def forward(self, x):
            return self.layers(x)

    return AestheticMLP()


def load_aesthetic(device: str):
    """MLP estético (saída ~1-10). Retorna None se o download falhar (o motor usa fallback técnico)."""
    import torch
    try:
        path = ensure_aesthetic()
    except Exception:
        return None
    mlp = _aesthetic_mlp()
    state = torch.load(str(path), map_location="cpu", weights_only=True)
    mlp.load_state_dict(state)
    mlp.eval().to(device)
    return mlp


def ensure_all() -> dict:
    """Baixa o que faltar. Retorna {nome: 'ok'|erro}."""
    out = {}
    for name, fn in (("face_landmarker", ensure_face_landmarker), ("yunet", ensure_yunet),
                     ("sface", ensure_sface), ("aesthetic", ensure_aesthetic)):
        try:
            r = fn()
            out[name] = str(r) if r else "ERRO: download falhou"
        except Exception as e:  # noqa: BLE001
            out[name] = f"ERRO: {e}"
    try:
        load_clip("cpu")
        out["clip"] = str(CLIP_DIR)
    except Exception as e:  # noqa: BLE001
        out["clip"] = f"ERRO: {e}"
    return out


if __name__ == "__main__":
    print(json.dumps(ensure_all(), ensure_ascii=False, indent=2))
