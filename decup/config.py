"""Configuração do Decup: caminhos, limiares padrão e mapeamento das categorias para o Lightroom (XMP)."""
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
MODELS_DIR = APP_DIR / "models"
WEB_DIR = Path(__file__).resolve().parent / "web"
HOST = "127.0.0.1"
PORT = 8765
RAW_EXTS = {".arw", ".cr2", ".cr3", ".nef", ".raf", ".dng", ".orf", ".rw2"}
IMG_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff"}


def project_work_dir(photos_dir: Path) -> Path:
    """Banco e caches: <projeto>/Trabalho/Decup se houver uma pasta "Trabalho" acima das fotos; senão <fotos>/_Decup."""
    photos_dir = Path(photos_dir).resolve()
    for parent in [photos_dir, *photos_dir.parents]:
        if (parent / "Trabalho").is_dir():
            return parent / "Trabalho" / "Decup"
    return photos_dir / "_Decup"


# Categorias na ordem de prioridade de exibição. Cores/estrelas/palavras-chave seguem o mapeamento padrão do Decup.
CATEGORIES = {
    "highlight": {"nome": "Destaques", "label": "Blue", "rating": 5, "keyword": "Highlights"},
    "selected": {"nome": "Selecionadas", "label": "Green", "rating": 4, "keyword": "Selected"},
    "duplicate": {"nome": "Duplicadas", "label": "Yellow", "rating": 1, "keyword": "Duplicates"},
    "blurred": {"nome": "Desfocadas", "label": "Red", "rating": 1, "keyword": "Blurred"},
    "closed_eyes": {"nome": "Olhos fechados", "label": "Purple", "rating": 1, "keyword": "Closed Eyes"},
    "unrated": {"nome": "Sem nota", "label": None, "rating": 0, "keyword": "Unrated"},
}
LABEL_KEYS = {"6": "Red", "7": "Yellow", "8": "Green", "9": "Blue", "-": "Purple", "=": None}

# Limiares padrão (ajustados na validação com uma sessão real de casamento)
DEFAULTS = {
    "target_percent": 25,          # meta "selecionar X%"
    "group_max_gap_s": 4.0,        # rajada: intervalo máximo entre fotos vizinhas
    "group_min_cosine": 0.92,      # similaridade mínima (CLIP) para mesmo grupo
    "eye_closed_blink": 0.55,      # blendshape eyeBlink acima disso = olho fechado
    "face_min_rel_width": 0.02,    # rosto relevante: >= 2% da largura da imagem (ou entre os 3 maiores)
    "blur_percentile": 12,         # nitidez do assunto abaixo deste percentil da sessão = desfocada
    "highlight_percent": 8,        # topo da sessão que vira Destaque
    # --- motor (acrescentados em 24/10/2026; ver decup/scoring.py e decup/grouping.py)
    "group_long_gap_s": 20.0,      # mesma pose repetida: intervalo maior aceito se o cosseno for muito alto
    "group_long_min_cosine": 0.95, # (era 0,96: separava a mesma fala/bênção com pausa de 5-6 s; verificação 24/10)
    "group_drift_tol": 0.04,       # cosseno com a média do grupo pode ficar até isso abaixo do limiar
    "group_anchor_min_cosine": 0.90,  # e com a 1ª foto do grupo >= isso (não deixa uma cena "escorregar" para outra)
    "group_focal_change": 0.2,     # distância focal (EXIF) mudou mais de 20% = enquadramento novo, grupo novo
    "face_rel_to_largest": 0.4,    # rosto relevante também precisa ter >= 40% da largura do maior rosto da foto
    "eye_min_face_px": 40,         # rosto mais estreito (px na meia resolução) não tem olhos avaliados
    "pose_max_yaw": 40.0,          # graus; rosto mais virado = perfil, olhos não avaliados
    "pose_max_pitch_down": 25.0,   # graus; cabeça mais baixa = olhando para baixo, olhos não avaliados
    "eye_key_rel": 0.8,            # rosto-chave: entre os 3 maiores e >= 80% da largura do maior nítido (era 0,6)
    "eye_key_min_px": 70,          # olhos fechados só reprovam a foto em rosto-chave com >= 70 px (meia resolução)
    "face_sharp_min_px": 80,       # rosto menor que isso (px na meia resolução) não decide o foco: usa a região
    "eye_smile_guard": 0.6,        # sorriso >= isso com blink < eye_smile_guard_blink = rindo/olhando p/ baixo, não piscada
    "eye_smile_guard_blink": 0.75,
    "blur_rel_median": 0.6,        # sem rosto: desfocada só se também ficar abaixo de 60% da mediana da sessão
    "blur_group_ratio": 0.33,      # numa rajada: abaixo de 33% da mais nítida do grupo (e foco < blur_focus_max) = desfocada
    "blur_focus_max": 0.3,         # nota de foco (0-1) acima disso nunca é "desfocada" por regra relativa (sessão/grupo)
    # foco por rosto (scoring.face_focus): índice de re-desfoque 0 nítido..1 desfocado + nitidez da faixa dos olhos
    "blur_idx_hi": 0.78,           # índice >= isso = rosto desfocado
    "blur_idx_mid": 0.68,          # índice >= isso E olhos < blur_eye_low = rosto desfocado
    "blur_eye_low": 12.0,
    "blur_eye_min": 6.0,           # olhos com nitidez < isso = desfocado (rosto com landmarks)
    "blur_eye_min_dark": 8.0,      # idem para rosto escuro
    "focus_dark_luma": 40.0,       # brilho médio do rosto (0-255) abaixo disso = escuro
    # --- correções de 24/10/2026 (verificação com uma sessão real de casamento)
    # olhos
    "eye_closed_blink_down": 0.70, # cabeça baixa (pitch >= eye_pitch_down): a pálpebra acompanha o olhar; exige mais
    "eye_pitch_down": 10.0,        # graus; daqui para baixo blink entre 0,45 e 0,70 = "olhando para baixo" (sem defeito)
    "eye_smile_guard_pitch": 7.0,  # a guarda do sorriso só vale com a cabeça inclinada para baixo (>= 7°)
    "eye_max_ear": 0.5,            # EAR maior que isso (impossível em olho real) = landmarks quebrados: olhos não avaliados
    "eye_min_sharp_n": 8.0,        # faixa dos olhos com nitidez < isso (cabelo, mão, óculos na frente) não decide olhos
    "eye_half_open": 0.45,         # blink entre isso e o limiar: só a dica "olho meio fechado" na lupa
    "eye_moment_faces": 3,         # >= 3 rostos (e boa parte da foto) de olhos fechados/baixos = momento (oração,
                                   # bênção): não é defeito; rajada inteira com o rosto-chave fechado também
    "face_border": 0.02,           # rosto encostado na borda (x < 2% ou x+w > 98%) não é rosto-chave
    "crowd_faces": 8,              # foto com mais rostos que isso: rosto-chave só os 2 maiores ou perto do maior
    "crowd_key_dist": 0.25,
    # foco (f_mid_low = quality.band_ratio no rosto)
    "focus_mid_low": 0.52,         # f_mid_low abaixo disso = rosto desfocado (rosto até focus_big_px0)
    "focus_mid_low_big": 0.495,    # ... e abaixo disso a partir de focus_big_px1 (rosto grande dá valores menores)
    "focus_big_px0": 200,
    "focus_big_px1": 260,
    "focus_blur_idx_max": 0.85,    # índice de re-desfoque >= isso = desfocado mesmo com f_mid_low alto
    "focus_blur_idx_mid": 0.78,    # ... ou >= isso com f_mid_low perto do limiar (até +0,06); pele lisa ao sol engana
    "focus_edge": 0.15,            # rosto desfocado com o centro a menos de 15% da lateral = moldura de 1º plano
    "focus_doubt": 0.04,           # até 0,04 acima do limiar = "foco duvidoso" (só aviso na lupa)
    "face_rel_to_largest_blurred": 0.3,  # sem rosto nítido de referência, relevância relativa cai para 30%
    "wrong_focus_center": 0.3,     # "foco errado": maior rosto desfocado no meio do quadro (centro entre 30% e 70%)...
    "wrong_focus_ratio": 0.85,     # ... e todo rosto nítido (fora da borda) menor que 85% dele
    "group_blur_confirm_mid_low": 0.55,   # regra da rajada só reprova se o próprio rosto também indicar desfoque
    "group_blur_confirm_blur_idx": 0.70,
    "region_blur_mid_low": 0.45,   # foto sem rosto: desfocada só se o bloco mais nítido também ficar abaixo disso
    # melhor do grupo e seleção
    "group_focus_deadzone": 0.8,   # na rajada, foco >= 80% da mais nítida não perde pontos
    "group_eye_boost": 2.0,        # na rajada, olhos pesam 3x (1 + 2)
    "group_half_blink": 0.35,      # na rajada, rosto-chave com blink >= isso perde pontos se outra foto estiver melhor
    "scene_gap_s": 15.0,           # cena nova quando passam mais de 15 s sem foto (25 s juntava assinatura e abraço)
    "scene_min_photos": 3,         # cena com >= 3 fotos tem cota mínima: 1 + 1 a cada 12 fotos
    "scene_quota_every": 12,
    "quota_max_share": 0.6,        # as cotas usam no máximo 60% da meta; o resto é sempre pela nota
    "group_quota_min": 5,          # rajada com >= 5 fotos ganha 1 escolhida (se a melhor não tiver defeito)
    "big_group_size": 8,           # rajada grande (> 8 fotos ou > 6 s) pode ter 2ª escolhida, se for diferente
    "big_group_span_s": 6.0,
    "big_group_alt_cos": 0.95,
    "twin_same_gap_s": 20.0,       # "gêmea": mesma orientação, até 20 s e cosseno >= 0,95 ...
    "twin_same_cos": 0.95,
    "twin_hv_gap_s": 8.0,          # ... ou vertical x horizontal da mesma cena, até 8 s e cosseno >= 0,90
    "twin_hv_cos": 0.90,
    "twin_keep_both": False,       # True = gêmeas também entram na meta (antes de 24/10 era assim)
    # Cada pose escolhida leva também a versão na outra orientação (vertical + horizontal),
    # além da meta. Gêmeas na MESMA orientação continuam só uma.
    "hv_pair_both": True,
    "hv_pair_gap_s": 12.0,         # par vertical/horizontal: até 12 s de distância...
    "hv_pair_min_cos": 0.90,       # ... e cosseno CLIP >= 0,90 (mesma cena)
    "highlight_scene_min": 12,     # cena com >= 12 fotos tem a sua melhor como Destaque
    "highlight_pose_gap_s": 60.0,  # no máximo 1 Destaque da mesma pose (cosseno >= 0,92) em 60 s
    "highlight_pose_cos": 0.92,
    # --- pessoas da sessão (decup/pessoas.py, vetor SFace por rosto)
    "people_core_px": 56,          # rosto que forma os grupos de pessoa: >= 56 px, com landmarks, até 35° de perfil
    "people_join_cos": 0.45,       # cosseno mínimo para entrar no grupo de uma pessoa
    "people_merge_cos": 0.55,      # dois grupos tão parecidos assim = a mesma pessoa
    "people_assign_cos": 0.40,     # reatribuição final (rosto pequeno/de lado exige +0,05)
    "people_main_min_photos": 15,  # pessoa principal: aparece em >= 15 fotos...
    "people_main_rel": 0.35,       # ...e em >= 35% das fotos da pessoa mais frequente
    "people_main_max": 4,
}
