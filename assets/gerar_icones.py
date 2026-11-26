"""Gera logo.png (512 px) e Decup.ico (16-256) a partir dos SVG próprios do Decup.

Uso:
  .venv\\Scripts\\python.exe -X utf8 assets\\gerar_icones.py            -> gera logo.png e Decup.ico
  .venv\\Scripts\\python.exe -X utf8 assets\\gerar_icones.py --folha A.svg B.svg   -> folha de comparação em assets\\_build

O SVG é renderizado pelo Edge em modo headless (fundo transparente) a 1024 px e reduzido com Lanczos.
Os tamanhos pequenos (<= 48 px) usam logo-pequeno.svg, uma versão com traços mais grossos e sem detalhes finos.
"""
import argparse
import io
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ASSETS = Path(__file__).resolve().parent
APP_DIR = ASSETS.parent
BUILD = ASSETS / "_build"
EDGE_CANDIDATES = [
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
]
RENDER_PROFILE = APP_DIR / "estado" / "edge-render"
ICO_SIZES = [16, 20, 24, 32, 40, 48, 64, 128, 256]
SMALL_MAX = 48  # até este tamanho usa a versão simplificada (área de trabalho a 100% usa 48 px)


def edge_exe() -> Path:
    for p in EDGE_CANDIDATES:
        if p.exists():
            return p
    sys.exit("Edge não encontrado.")


def render_svg(svg: Path, size: int = 1024) -> Image.Image:
    """Renderiza o SVG em PNG RGBA (fundo transparente) pelo Edge headless."""
    BUILD.mkdir(parents=True, exist_ok=True)
    RENDER_PROFILE.mkdir(parents=True, exist_ok=True)
    html = BUILD / f"_render_{svg.stem}.html"
    out = BUILD / f"_render_{svg.stem}_{size}.png"
    html.write_text(
        "<!doctype html><html><head><meta charset='utf-8'><style>"
        "html,body{margin:0;padding:0;background:transparent;overflow:hidden}"
        f"img{{display:block;width:{size}px;height:{size}px}}</style></head>"
        f"<body><img src='{svg.resolve().as_uri()}'></body></html>",
        encoding="utf-8",
    )
    if out.exists():
        out.unlink()
    cmd = [
        str(edge_exe()), "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--force-device-scale-factor=1", f"--window-size={size},{size}",
        "--default-background-color=00000000", f"--user-data-dir={RENDER_PROFILE}",
        "--no-first-run", "--disable-extensions", f"--screenshot={out}", html.resolve().as_uri(),
    ]
    subprocess.run(cmd, check=False, capture_output=True, timeout=60,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not out.exists():
        sys.exit(f"Edge não gerou {out}")
    img = Image.open(out).convert("RGBA")
    if img.size != (size, size):
        img = img.crop((0, 0, size, size))
    return img


def downscale(img: Image.Image, size: int) -> Image.Image:
    return img.resize((size, size), Image.LANCZOS)


def folha(svgs):
    """Folha de comparação: cada SVG em 256, 64, 48, 32, 24, 16 sobre fundo claro e escuro."""
    sizes = [256, 64, 48, 32, 24, 16]
    renders = [(s, render_svg(Path(s))) for s in svgs]
    row_h = 256 + 24
    W = 24 + sum(sizes) + 24 * len(sizes)
    sheet = Image.new("RGBA", (W * 2, row_h * len(renders) + 24), (255, 255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    draw.rectangle([W, 0, W * 2, sheet.height], fill=(32, 32, 32, 255))
    for r, (name, img) in enumerate(renders):
        for half in (0, 1):
            x = 24 + half * W
            for s in sizes:
                small = downscale(img, s)
                y = 12 + r * row_h + (256 - s) // 2
                sheet.alpha_composite(small, (x, y))
                x += s + 24
    out = BUILD / "folha.png"
    sheet.save(out)
    # ampliação dos tamanhos pequenos (pixels visíveis) para conferir legibilidade
    zoom_sizes = [32, 24, 16]
    z = 8
    zw = sum(s * z for s in zoom_sizes) + 16 * (len(zoom_sizes) + 1)
    zsheet = Image.new("RGBA", (zw, (32 * z + 16) * len(renders) + 16), (240, 240, 240, 255))
    for r, (name, img) in enumerate(renders):
        x = 16
        for s in zoom_sizes:
            small = downscale(img, s).resize((s * z, s * z), Image.NEAREST)
            zsheet.alpha_composite(small, (x, 16 + r * (32 * z + 16)))
            x += s * z + 16
    zsheet.save(BUILD / "folha_zoom.png")
    print(out)


def gerar():
    big = render_svg(ASSETS / "logo.svg", 1024)
    small_svg = ASSETS / "logo-pequeno.svg"
    small = render_svg(small_svg, 1024) if small_svg.exists() else big
    downscale(big, 512).save(ASSETS / "logo.png", optimize=True)
    frames = []
    for s in ICO_SIZES:
        frames.append(downscale(small if s <= SMALL_MAX else big, s))
    # Pillow grava ICO multi-tamanho a partir da maior imagem + append_images com os tamanhos exatos
    frames[-1].save(ASSETS / "Decup.ico", format="ICO", sizes=[(s, s) for s in ICO_SIZES],
                    append_images=frames[:-1])
    # prévias para conferência
    for s in (256, 48, 32, 16):
        downscale(small if s <= SMALL_MAX else big, s).save(BUILD / f"icone_{s}.png")
    ico = Image.open(ASSETS / "Decup.ico")
    print("logo.png e Decup.ico gerados; tamanhos no ICO:", sorted(ico.info.get("sizes", [])))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--folha", nargs="+", help="SVGs para comparar")
    a = ap.parse_args()
    if a.folha:
        folha(a.folha)
    else:
        gerar()
