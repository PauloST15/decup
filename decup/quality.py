"""Medidas técnicas do Decup: nitidez (Laplaciano, razão de bandas), exposição e estética (CLIP ViT-L/14 + LAION).

Nitidez = variância do Laplaciano de uma versão levemente suavizada (LoG, sigma ~1), que separa foco de ruído em ISO alto.
Foco de rosto (desde 24/10/2026): band_ratio (f_mid_low), a medida principal de scoring.face_focus.
Para comparar regiões de tamanhos diferentes (rostos grandes x pequenos) o recorte é reduzido a uma largura fixa antes
de medir (só reduz; nunca amplia). Valores são comparados de forma RELATIVA (percentis da sessão / do grupo) em scoring.py.
"""
from __future__ import annotations

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

FACE_NORM_W = 96       # largura FIXA da faixa dos olhos para medir nitidez (comparável entre rostos de tamanhos diferentes)
GLOBAL_NORM_W = 1500   # imagem inteira reduzida a este lado maior
GRID = (8, 8)          # grade para a nitidez do assunto quando não há rosto


def to_gray(rgb: np.ndarray) -> np.ndarray:
    if rgb.ndim == 2:
        return rgb
    return cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY)


def _resize_to_width(g: np.ndarray, width: int) -> np.ndarray:
    if g.shape[1] <= width:
        return g
    h = max(1, round(g.shape[0] * width / g.shape[1]))
    return cv2.resize(g, (width, h), interpolation=cv2.INTER_AREA)


def log_var(gray: np.ndarray, sigma: float = 1.0) -> float:
    """Variância do Laplaciano após suavização gaussiana (escala 0-255)."""
    if gray.size < 64:
        return 0.0
    g = gray.astype(np.float32)
    if sigma > 0:
        g = cv2.GaussianBlur(g, (0, 0), sigma)
    lap = cv2.Laplacian(g, cv2.CV_32F, ksize=3)
    return float(lap.var())


def _resample_to_width(g: np.ndarray, width: int) -> np.ndarray:
    h = max(4, round(g.shape[0] * width / max(1, g.shape[1])))
    interp = cv2.INTER_AREA if g.shape[1] > width else cv2.INTER_CUBIC
    return cv2.resize(g, (width, h), interpolation=interp)


def region_sharpness(gray: np.ndarray, norm_w: int = FACE_NORM_W) -> tuple[float, float]:
    """(nitidez, nitidez normalizada pelo contraste) de um recorte reamostrado para EXATAMENTE norm_w de largura.

    Largura fixa = a medida fica na escala do próprio rosto: rosto grande e rosto pequeno em foco dão valores
    parecidos; rosto minúsculo (ampliado) tende a dar valor baixo, por isso scoring.py só usa rosto como assunto
    a partir de face_sharp_min_px."""
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0, 0.0
    g = _resample_to_width(gray, norm_w)
    v = log_var(g)
    contrast = float(g.astype(np.float32).std())
    return v, v / (contrast * contrast + 25.0) * 100.0


def reblur_index(gray: np.ndarray, width: int = 128, denoise_sigma: float = 1.0) -> float:
    """Índice de desfoque por "re-desfoque" (Crété-Roffet et al., 2007): 0 = nítido .. 1 = desfocado.

    O recorte é reamostrado para largura fixa e suavizado (tira ruído de ISO alto), depois comparado com uma versão
    borrada (média de 9 px): se borrar quase não muda os gradientes, a imagem já estava desfocada.
    Menos dependente do conteúdo que a variância do Laplaciano (pele lisa x barba), mas engana em rosto muito escuro
    (ruído): por isso scoring.py combina as duas medidas."""
    if gray.shape[0] < 8 or gray.shape[1] < 8:
        return 1.0
    g = _resample_to_width(gray, width).astype(np.float32)
    if denoise_sigma > 0:
        g = cv2.GaussianBlur(g, (0, 0), denoise_sigma)
    k = np.ones((1, 9), np.float32) / 9.0
    worst = 0.0
    for axis, kern in ((1, k), (0, k.T)):
        b = cv2.filter2D(g, -1, kern)
        df = np.abs(np.diff(g, axis=axis))[1:-1, 1:-1]
        db = np.abs(np.diff(b, axis=axis))[1:-1, 1:-1]
        sf = float(df.sum())
        if sf <= 0:
            return 1.0
        sv = float(np.maximum(0.0, df - db).sum())
        worst = max(worst, (sf - sv) / sf)
    return worst


def band_ratio(gray: np.ndarray) -> float | None:
    """Foco por razão de bandas (f_mid_low): energia do detalhe médio (DoG sigma 1,6-3,2 px) dividida pela do detalhe
    grosso (DoG 3,2-6,4 px), no recorte com o contraste normalizado (percentis 2-98 -> 0-100).

    Foi a medida que melhor separou rosto nítido de desfocado na conferência com uma sessão de teste (AUC 0,989 em 75
    rostos rotulados, contra 0,82-0,86 das medidas antigas): o ruído de ISO alto e a pele escura quase não a enganam,
    porque ela compara bandas do mesmo recorte. Mede-se na meia resolução do RAW, sem reamostrar. Valor baixo = desfocado
    (~0,40-0,50); nítido fica em geral acima de 0,55. Rostos muito grandes dão valores um pouco menores (o limiar
    em scoring.face_focus cai com o tamanho)."""
    if gray is None or gray.size < 200 or min(gray.shape[:2]) < 8:
        return None
    g = gray.astype(np.float32)
    lo, hi = np.percentile(g, [2, 98])
    rng = max(float(hi - lo), 4.0)
    g1 = ((g - lo) / rng * 100.0).astype(np.float32)

    def dog(a, b):
        return float((cv2.GaussianBlur(g1, (0, 0), a) - cv2.GaussianBlur(g1, (0, 0), b)).std())

    return dog(1.6, 3.2) / max(dog(3.2, 6.4), 1e-3)


def global_sharpness(gray: np.ndarray) -> dict:
    """Nitidez global e mapa por blocos (para assunto sem rosto).

    top3 = variância do LoG dos 3 blocos mais nítidos (absoluta: cai em quadro escuro/de pouco contraste);
    top3_n = a mesma medida dividida pelo contraste de cada bloco; region_mid_low = band_ratio do bloco mais nítido,
    na resolução de entrada (meia resolução do RAW); region_luma = brilho médio desse bloco."""
    H, W = gray.shape[:2]
    scale = GLOBAL_NORM_W / max(H, W)
    g = cv2.resize(gray, (round(W * scale), round(H * scale)), interpolation=cv2.INTER_AREA) if scale < 1 else gray
    if scale >= 1:
        scale = 1.0
    gv = log_var(g)
    # mapa de blocos na imagem reduzida (1500 px): menos sensível a ruído de ISO alto
    gy, gx = GRID
    tiles, tiles_n, pos = [], [], []
    gf = cv2.GaussianBlur(g.astype(np.float32), (0, 0), 1.0)
    lap = cv2.Laplacian(gf, cv2.CV_32F, ksize=3)
    h, w = g.shape[:2]
    th, tw = h // gy, w // gx
    for j in range(gy):
        for i in range(gx):
            v = float(lap[j * th:(j + 1) * th, i * tw:(i + 1) * tw].var())
            s = float(g[j * th:(j + 1) * th, i * tw:(i + 1) * tw].astype(np.float32).std())
            tiles.append(v)
            tiles_n.append(v / (s * s + 25.0) * 100.0)
            pos.append((j, i))
    arr = np.asarray(tiles)
    t = np.sort(arr)[::-1]
    tn = np.sort(np.asarray(tiles_n))[::-1]
    center = lap[h // 4: 3 * h // 4, w // 4: 3 * w // 4]
    bj, bi = pos[int(arr.argmax())]
    y0, y1 = int(bj * th / scale), int((bj + 1) * th / scale)
    x0, x1 = int(bi * tw / scale), int((bi + 1) * tw / scale)
    best = gray[y0:y1, x0:x1]
    return {
        "global": gv,
        "top3": float(t[:3].mean()),         # região mais nítida (provável assunto em foco)
        "p90": float(np.percentile(t, 90)),
        "center": float(center.var()),
        "top3_n": float(tn[:3].mean()),
        "region_mid_low": band_ratio(best),
        "region_luma": float(best.mean()) if best.size else None,
    }


def exposure(rgb_preview: np.ndarray) -> dict:
    """Frações estouradas / sem detalhe na prévia renderizada pela câmera (JPEG embutido)."""
    g = to_gray(rgb_preview)
    if max(g.shape) > 800:
        s = 800 / max(g.shape)
        g = cv2.resize(g, (round(g.shape[1] * s), round(g.shape[0] * s)), interpolation=cv2.INTER_AREA)
    n = g.size
    return {
        "clip_hi": float(np.count_nonzero(g >= 250) / n),
        "clip_lo": float(np.count_nonzero(g <= 5) / n),
        "mean": float(g.mean()),
    }


def face_region_exposure(gray_face: np.ndarray) -> float:
    if gray_face.size == 0:
        return 0.0
    return float(np.count_nonzero(gray_face >= 250) / gray_face.size)


# ---------------------------------------------------------------- estética (GPU, no processo principal)
class AestheticScorer:
    """CLIP ViT-L/14 (openai) -> embedding normalizado -> MLP LAION (0-10).

    Sem os pesos LAION, `aesthetic` vira None e scoring.py usa só a parte técnica (fallback registrado em meta).
    """

    def __init__(self, device: str | None = None):
        import torch

        from . import models
        self.torch = torch
        self.model, mean, std, self.device = models.load_clip(device)
        self.mean = torch.tensor(mean, device=self.device).view(1, 3, 1, 1)
        self.std = torch.tensor(std, device=self.device).view(1, 3, 1, 1)
        self.dtype = torch.float16 if self.device == "cuda" else torch.float32
        self.mlp = models.load_aesthetic(self.device)
        self.aesthetic_model = "laion-sac+logos+ava1-l14-linearMSE" if self.mlp is not None else "fallback-tecnico"

    def __call__(self, batch_u8: np.ndarray) -> tuple[np.ndarray, np.ndarray | None]:
        """batch_u8: N x 224 x 224 x 3 uint8. Retorna (embeddings normalizados float32 Nx768, estética N ou None)."""
        torch = self.torch
        with torch.inference_mode():
            x = torch.from_numpy(batch_u8).to(self.device).permute(0, 3, 1, 2).float().div_(255.0)
            x = ((x - self.mean) / self.std).to(self.dtype)
            emb = self.model.encode_image(x).float()
            emb = emb / emb.norm(dim=-1, keepdim=True).clamp_min(1e-6)
            aest = None
            if self.mlp is not None:
                aest = self.mlp(emb).squeeze(-1).clamp(0, 10).cpu().numpy()
        return emb.cpu().numpy().astype(np.float32), aest
