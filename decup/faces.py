"""Rostos do Decup: detecção (YuNet, OpenCV Zoo, MIT) + landmarks/blendshapes (MediaPipe Face Landmarker, Apache 2.0).

Fluxo, na imagem em meia resolução do RAW (orientada):
1. Detecção: YuNet em duas escalas (lado maior 2048 e 640 px) — acha rostos pequenos (grupos, corpo inteiro) e de
   perfil. Sem o YuNet, cai para uma pirâmide de blocos sobrepostos só com o MediaPipe (mais lenta).
2. Para cada rosto, um recorte quadrado centrado (2x o rosto, ampliado se pequeno) vai para o MediaPipe Face Landmarker
   (Tasks API, blendshapes + matriz de pose). Daí saem:
   - olhos: eyeBlinkLeft/Right (abertura = 1 - blink) e a razão de abertura geométrica (EAR) dos landmarks;
   - sorriso: média de mouthSmileLeft/Right;
   - pose (yaw/pitch): perfil forte, cabeça muito baixa ou rosto pequeno => olhos "não avaliados" (eye_open = None).
   Se o landmarker não confirma o rosto (costas, perfil extremo), o rosto fica com caixa e nitidez, sem olhos.
3. Nitidez na faixa dos olhos e no rosto (LoG em recorte de largura fixa), foco por razão de bandas (f_mid_low,
   quality.band_ratio) e recorte salvo em cache.
4. Identidade (opcional, SFace da OpenCV Zoo, Apache 2.0): vetor de 128 números do rosto alinhado. Só serve para
   juntar as fotos da mesma pessoa dentro da sessão (decup/pessoas.py); não reconhece ninguém por nome.
"""
from __future__ import annotations

import math
from pathlib import Path

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

from . import quality

# Landmarks (malha de 478 pontos do MediaPipe). "R" = olho direito da pessoa (lado esquerdo da imagem).
EYE_R = (33, 160, 158, 133, 153, 144)
EYE_L = (362, 385, 387, 263, 373, 380)
BROWS = (70, 63, 105, 66, 107, 336, 296, 334, 293, 300)
EYE_RING = (33, 7, 163, 144, 145, 153, 154, 155, 133, 173, 157, 158, 159, 160, 161, 246,
            362, 382, 381, 380, 374, 373, 390, 249, 263, 466, 388, 387, 386, 385, 384, 398)

DEFAULT_LEVELS = (1.0, 0.5, 0.25)   # fallback sem YuNet: lado do bloco como fração do lado menor
YUNET_SCALES = (2048, 640)
ID_MIN_FACE_PX = 36                 # rosto menor que isso (meia resolução) não recebe vetor de identidade
FACE_PARAMS = {
    "eye_min_face_px": 40,       # rosto mais estreito que isso (px na meia resolução) não tem olhos avaliados
    "pose_max_yaw": 40.0,        # graus; acima disso = perfil
    "pose_max_pitch_down": 25.0, # graus (pitch positivo = cabeça para baixo); acima disso = "olhando para baixo"
    "yunet_min_score": 0.6,
}


def _blend(cats, name):
    for c in cats:
        if c.category_name == name:
            return float(c.score)
    return None


def _euler_from_matrix(m: np.ndarray) -> tuple[float, float, float]:
    """(yaw, pitch, roll) em graus a partir da matriz 4x4 do MediaPipe (face canônica -> câmera)."""
    r = np.asarray(m, dtype=np.float64)[:3, :3]
    r = r / np.maximum(np.linalg.norm(r, axis=0, keepdims=True), 1e-9)
    pitch = math.degrees(math.atan2(r[2, 1], r[2, 2]))
    yaw = math.degrees(math.atan2(-r[2, 0], math.hypot(r[2, 1], r[2, 2])))
    roll = math.degrees(math.atan2(r[1, 0], r[0, 0]))
    return yaw, pitch, roll


def _ear(pts: np.ndarray, idx) -> float:
    p1, p2, p3, p4, p5, p6 = (pts[i] for i in idx)
    horiz = np.linalg.norm(p1 - p4)
    if horiz < 1e-6:
        return 0.0
    return float((np.linalg.norm(p2 - p6) + np.linalg.norm(p3 - p5)) / (2.0 * horiz))


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    if inter <= 0:
        return 0.0
    return inter / ((a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter)


def _contains_center(a, b) -> bool:
    cx, cy = (b[0] + b[2]) / 2, (b[1] + b[3]) / 2
    return a[0] <= cx <= a[2] and a[1] <= cy <= a[3]


def _tiles(w: int, h: int, levels):
    yield 0, 0, w, h, 0
    m = min(w, h)
    for li, frac in enumerate(levels, start=1):
        t = int(m * frac)
        if t < 160:
            continue
        stride = max(1, t // 2)
        xs = list(range(0, max(w - t, 0) + 1, stride))
        ys = list(range(0, max(h - t, 0) + 1, stride))
        if xs[-1] != max(w - t, 0):
            xs.append(max(w - t, 0))
        if ys[-1] != max(h - t, 0):
            ys.append(max(h - t, 0))
        for y in ys:
            for x in xs:
                yield x, y, min(t, w - x), min(t, h - y), li


class FaceAnalyzer:
    def __init__(self, landmarker_path: str | Path, yunet_path: str | Path | None = None, num_faces: int = 20,
                 min_detection: float = 0.5, min_presence: float = 0.5, levels=DEFAULT_LEVELS,
                 sface_path: str | Path | None = None):
        import mediapipe as mp
        from mediapipe.tasks.python.core.base_options import BaseOptions
        from mediapipe.tasks.python.vision import FaceLandmarker, FaceLandmarkerOptions
        from mediapipe.tasks.python.vision.core.vision_task_running_mode import VisionTaskRunningMode

        self.mp = mp

        def make(n):
            return FaceLandmarker.create_from_options(FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(landmarker_path)),
                running_mode=VisionTaskRunningMode.IMAGE, num_faces=n,
                min_face_detection_confidence=min_detection, min_face_presence_confidence=min_presence,
                output_face_blendshapes=True, output_facial_transformation_matrixes=True))

        self.landmarker = make(num_faces)      # pirâmide (fallback)
        self.landmarker_crop = make(3)         # recorte de um rosto
        self.levels = tuple(levels)
        self.yunet = None
        if yunet_path and Path(yunet_path).is_file():
            self.yunet = cv2.FaceDetectorYN.create(str(yunet_path), "", (320, 320), 0.5, 0.3, 5000)
        self.detector = "yunet+mediapipe" if self.yunet is not None else "mediapipe-blocos"
        self.sface = None
        if sface_path and Path(sface_path).is_file():
            try:
                self.sface = cv2.FaceRecognizerSF.create(str(sface_path), "")
            except Exception:  # noqa: BLE001 — sem identidade a análise continua
                self.sface = None

    def close(self):
        for lm in (self.landmarker, self.landmarker_crop):
            try:
                lm.close()
            except Exception:
                pass

    # ------------------------------------------------------------ MediaPipe
    def _landmark(self, lm, rgb_tile: np.ndarray):
        img = self.mp.Image(image_format=self.mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb_tile))
        return lm.detect(img)

    @staticmethod
    def _pack(res, i, tw, th, x0, y0, sx=1.0, sy=1.0):
        """Landmarks do resultado i -> coordenadas da imagem inteira (tile em x0,y0, ampliado por sx/sy)."""
        lms = res.face_landmarks[i]
        pts = np.array([[p.x * tw / sx + x0, p.y * th / sy + y0] for p in lms], dtype=np.float32)
        cats = res.face_blendshapes[i] if i < len(res.face_blendshapes) else []
        mat = res.facial_transformation_matrixes[i] if i < len(res.facial_transformation_matrixes) else None
        box = (float(pts[:, 0].min()), float(pts[:, 1].min()), float(pts[:, 0].max()), float(pts[:, 1].max()))
        return {"pts": pts, "cats": cats, "mat": mat, "box": box}

    # ------------------------------------------------------------ detecção
    def _detect_yunet(self, rgb: np.ndarray, min_score: float):
        h, w = rgb.shape[:2]
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        cands = []
        for side in YUNET_SCALES:
            s = min(1.0, side / max(h, w))
            im = bgr if s == 1.0 else cv2.resize(bgr, (round(w * s), round(h * s)), interpolation=cv2.INTER_AREA)
            self.yunet.setInputSize((im.shape[1], im.shape[0]))
            _, det = self.yunet.detect(im)
            if det is None:
                continue
            for d in det:
                x, y, bw, bh = (float(v) / s for v in d[:4])
                score = float(d[14])
                if score < min_score or bw < 8:
                    continue
                kp = (np.asarray(d[4:14], dtype=np.float32) / s).reshape(5, 2)
                cands.append({"box": (x, y, x + bw, y + bh), "score": score, "kp5": kp, "scale": side})
        cands.sort(key=lambda c: -c["score"])
        kept = []
        for c in cands:
            if any(_iou(c["box"], k["box"]) > 0.35 or _contains_center(k["box"], c["box"]) for k in kept):
                continue
            kept.append(c)
        return kept

    def _detect_tiles(self, rgb: np.ndarray):
        h, w = rgb.shape[:2]
        found = []
        for x0, y0, tw, th, level in _tiles(w, h, self.levels):
            res = self._landmark(self.landmarker, rgb[y0:y0 + th, x0:x0 + tw])
            for i in range(len(res.face_landmarks)):
                f = self._pack(res, i, tw, th, x0, y0)
                bx0, by0, bx1, by1 = f["box"]
                margin = 0.01 * max(tw, th)
                f["inside"] = ((bx0 - x0 > margin or x0 == 0) and (by0 - y0 > margin or y0 == 0) and
                               (x0 + tw - bx1 > margin or x0 + tw >= w) and (y0 + th - by1 > margin or y0 + th >= h))
                found.append(f)
        found.sort(key=lambda f: (not f["inside"], -((f["box"][2] - f["box"][0]) * (f["box"][3] - f["box"][1]))))
        kept = []
        for f in found:
            hit = next((k for k in kept if _iou(f["box"], k["box"]) > 0.3 or _contains_center(k["box"], f["box"])), None)
            if hit is not None:
                hit["hits"] += 1
                continue
            f["hits"] = 1
            kept.append(f)
        # rosto visto em um único bloco é mais provável de ser textura: exige confirmação no recorte
        return [{"box": f["box"], "score": min(1.0, 0.5 + 0.1 * f["hits"]), "kp5": None, "scale": 0} for f in kept]

    def _refine(self, rgb: np.ndarray, box):
        """Landmarker num recorte centrado no rosto. Retorna dict de landmarks ou None."""
        h, w = rgb.shape[:2]
        bw, bh = box[2] - box[0], box[3] - box[1]
        cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        side = 2.0 * max(bw, bh)
        x0, y0 = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
        x1, y1 = int(min(w, cx + side / 2)), int(min(h, cy + side / 2))
        crop = rgb[y0:y1, x0:x1]
        if crop.shape[0] < 16 or crop.shape[1] < 16:
            return None
        sx = sy = 1.0
        if max(crop.shape[:2]) < 256:  # amplia rostos pequenos para o detector interno (128 px) achar
            s = 256 / max(crop.shape[:2])
            crop = cv2.resize(crop, (round(crop.shape[1] * s), round(crop.shape[0] * s)), interpolation=cv2.INTER_CUBIC)
            sx = crop.shape[1] / (x1 - x0)
            sy = crop.shape[0] / (y1 - y0)
        res = self._landmark(self.landmarker_crop, crop)
        best, best_iou = None, 0.0
        for i in range(len(res.face_landmarks)):
            f = self._pack(res, i, crop.shape[1], crop.shape[0], x0, y0, sx, sy)
            iou = _iou(f["box"], box)
            if _contains_center(box, f["box"]) and iou > best_iou:
                best, best_iou = f, iou
        if best is not None and best_iou < 0.2:
            return None
        return best

    # ------------------------------------------------------------ análise
    def analyze(self, rgb: np.ndarray, crop_prefix: Path | None = None, params: dict | None = None) -> dict:
        """rgb: imagem orientada (meia resolução). Retorna {'faces': [...], 'detector': str, 'candidates': n}."""
        p = dict(FACE_PARAMS)
        if params:
            p.update({k: v for k, v in params.items() if k in p})
        h, w = rgb.shape[:2]
        if self.yunet is not None:
            cands = self._detect_yunet(rgb, p["yunet_min_score"])
        else:
            cands = self._detect_tiles(rgb)
        gray = quality.to_gray(rgb)
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR) if self.sface is not None else None
        faces = []
        for c in cands:
            if c["box"][2] - c["box"][0] < 16:
                continue  # menor que 16 px (meia resolução): nada aproveitável
            lm = self._refine(rgb, c["box"])
            if lm is None and (self.yunet is None or c["score"] < 0.75):
                continue  # candidato fraco sem confirmação do landmarker = provável falso positivo
            face = self._measure(c, lm, gray, w, h, p)
            face["id_vec"] = self._identity(bgr, c, lm) if bgr is not None and face["px_w"] >= ID_MIN_FACE_PX else None
            faces.append(face)
        faces.sort(key=lambda d: -d["px_w"])
        if crop_prefix is not None:
            for i, face in enumerate(faces):
                face["crop_path"] = str(save_face_crop(rgb, face, Path(f"{crop_prefix}_{i}.jpg")))
        return {"faces": faces, "detector": self.detector, "candidates": len(cands)}

    def _measure(self, c, lm, gray, w, h, p) -> dict:
        # caixa: a do detector (estável); landmarks só para olhos/sorriso/pose
        bx0, by0, bx1, by1 = c["box"]
        bx0, by0 = max(0.0, bx0), max(0.0, by0)
        bx1, by1 = min(float(w), bx1), min(float(h), by1)
        bw, bh = bx1 - bx0, by1 - by0
        face = {"x": bx0 / w, "y": by0 / h, "w": bw / w, "h": bh / h, "px_w": bw, "px_h": bh,
                "det_score": c["score"], "landmarks": lm is not None,
                "blink_l": None, "blink_r": None, "eye_open_l": None, "eye_open_r": None, "ear_l": None, "ear_r": None,
                "squint_l": None, "squint_r": None, "look_down": None, "smile": None,
                "yaw": None, "pitch": None, "roll": None}
        why = []
        if lm is not None:
            pts, cats = lm["pts"], lm["cats"]
            face["blink_l"], face["blink_r"] = _blend(cats, "eyeBlinkLeft"), _blend(cats, "eyeBlinkRight")
            sl, sr = _blend(cats, "mouthSmileLeft"), _blend(cats, "mouthSmileRight")
            face["smile"] = None if sl is None else (sl + (sr if sr is not None else sl)) / 2.0
            face["squint_l"], face["squint_r"] = _blend(cats, "eyeSquintLeft"), _blend(cats, "eyeSquintRight")
            ld = [v for v in (_blend(cats, "eyeLookDownLeft"), _blend(cats, "eyeLookDownRight")) if v is not None]
            face["look_down"] = float(np.mean(ld)) if ld else None
            face["ear_l"], face["ear_r"] = _ear(pts, EYE_L), _ear(pts, EYE_R)
            if lm["mat"] is not None:
                face["yaw"], face["pitch"], face["roll"] = _euler_from_matrix(lm["mat"])
            ring = pts[list(EYE_RING) + list(BROWS)]
            ey0, ey1 = float(ring[:, 1].min()), float(ring[:, 1].max())
            exa, exb = float(ring[:, 0].min()), float(ring[:, 0].max())
        else:
            why.append("sem landmarks")
            # faixa dos olhos estimada pela caixa do detector (terço superior-médio do rosto)
            ey0, ey1 = by0 + 0.2 * bh, by0 + 0.5 * bh
            exa, exb = bx0 + 0.1 * bw, bx1 - 0.1 * bw
        pad_y, pad_x = 0.25 * (ey1 - ey0), 0.08 * (exb - exa)
        eb = (max(0, int(exa - pad_x)), max(0, int(ey0 - pad_y)), min(w, int(exb + pad_x)), min(h, int(ey1 + pad_y)))
        eg = gray[eb[1]:eb[3], eb[0]:eb[2]]
        face["sharp_eyes"], face["sharp_eyes_n"] = quality.region_sharpness(eg) if eg.size else (0.0, 0.0)
        ib = (int(bx0 + 0.15 * bw), int(by0 + 0.15 * bh), int(bx1 - 0.15 * bw), int(by1 - 0.1 * bh))
        fg = gray[max(0, ib[1]):max(0, ib[3]), max(0, ib[0]):max(0, ib[2])]
        face["sharp_face"], face["sharp_face_n"] = quality.region_sharpness(fg) if fg.size else (0.0, 0.0)
        face["blur_idx"] = quality.reblur_index(fg) if fg.size else 1.0   # 0 nítido .. 1 desfocado
        face["luma"] = float(fg.mean()) if fg.size else 0.0
        # foco por razão de bandas no rosto (10-90% da caixa), a medida principal desde 24/10/2026
        mb = gray[max(0, int(by0 + 0.1 * bh)):max(0, int(by0 + 0.9 * bh)),
                  max(0, int(bx0 + 0.1 * bw)):max(0, int(bx0 + 0.9 * bw))]
        face["f_mid_low"] = quality.band_ratio(mb)

        if bw < p["eye_min_face_px"]:
            why.append("rosto pequeno")
        if face["yaw"] is not None and abs(face["yaw"]) > p["pose_max_yaw"]:
            why.append("perfil")
        if face["pitch"] is not None and face["pitch"] > p["pose_max_pitch_down"]:
            why.append("olhando para baixo")
        face["eyes_reliable"] = not why
        face["unreliable_why"] = why
        return face

    def _identity(self, bgr: np.ndarray, c, lm) -> bytes | None:
        """Vetor de identidade (SFace, 128 números, float16) do rosto alinhado pelos 5 pontos (olhos, nariz, boca).
        Os pontos vêm do YuNet; sem eles, dos landmarks do MediaPipe. Sem pontos, None."""
        kp = c.get("kp5")
        if kp is None and lm is not None:
            pts = lm["pts"]
            kp = np.array([pts[[33, 133]].mean(axis=0), pts[[362, 263]].mean(axis=0), pts[1], pts[61], pts[291]],
                          dtype=np.float32)
        if kp is None:
            return None
        x0, y0, x1, y1 = c["box"]
        row = np.array([[x0, y0, x1 - x0, y1 - y0, *np.asarray(kp, dtype=np.float32).reshape(-1),
                         float(c.get("score") or 0.9)]], dtype=np.float32)
        try:
            aligned = self.sface.alignCrop(bgr, row[0])
            feat = np.asarray(self.sface.feature(aligned), dtype=np.float32).reshape(-1)
        except Exception:  # noqa: BLE001
            return None
        n = float(np.linalg.norm(feat))
        if not np.isfinite(n) or n <= 0:
            return None
        return (feat / n).astype(np.float16).tobytes()


def eyes_reliable(face: dict, p: dict | None = None) -> tuple[bool, list]:
    """Recalcula a confiabilidade dos olhos a partir dos dados salvos (usado por scoring.rescore)."""
    q = dict(FACE_PARAMS)
    if p:
        q.update({k: v for k, v in p.items() if k in q})
    why = []
    if not face.get("landmarks", True) or face.get("blink_l") is None:
        why.append("sem landmarks")
    if (face.get("px_w") or 0) < q["eye_min_face_px"]:
        why.append("rosto pequeno")
    if face.get("yaw") is not None and abs(face["yaw"]) > q["pose_max_yaw"]:
        why.append("perfil")
    if face.get("pitch") is not None and face["pitch"] > q["pose_max_pitch_down"]:
        why.append("olhando para baixo")
    return not why, why


def save_face_crop(rgb: np.ndarray, face: dict, dest: Path, out_px: int = 256) -> Path:
    h, w = rgb.shape[:2]
    cx = (face["x"] + face["w"] / 2) * w
    cy = (face["y"] + face["h"] / 2) * h
    side = 1.5 * max(face["w"] * w, face["h"] * h)
    x0, y0 = int(max(0, cx - side / 2)), int(max(0, cy - side / 2))
    x1, y1 = int(min(w, cx + side / 2)), int(min(h, cy + side / 2))
    crop = rgb[y0:y1, x0:x1]
    if crop.size == 0:
        crop = rgb[:1, :1]
    if max(crop.shape[:2]) > out_px:
        s = out_px / max(crop.shape[:2])
        crop = cv2.resize(crop, (max(1, round(crop.shape[1] * s)), max(1, round(crop.shape[0] * s))),
                          interpolation=cv2.INTER_AREA)
    dest.parent.mkdir(parents=True, exist_ok=True)
    ok, enc = cv2.imencode(".jpg", cv2.cvtColor(np.ascontiguousarray(crop), cv2.COLOR_RGB2BGR),
                           [int(cv2.IMWRITE_JPEG_QUALITY), 88])
    if ok:
        dest.write_bytes(enc.tobytes())
    return dest
