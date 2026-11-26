# Decup

**Local, AI-assisted photo culling for photographers.** Decup makes the first pass over a shoot: it picks the best frames, stacks near-duplicates and bursts, flags blurred shots and closed eyes, and writes the result as standard XMP sidecars that Lightroom Classic reads on import. Everything runs on your own computer; your photos never leave it.

> **Status: alpha (0.1).** Built and used by a working photographer on real sessions (weddings, events, portraits). The interface is currently in **Brazilian Portuguese**; English is planned. Expect rough edges.

**Your RAW files are never modified, moved or deleted.** Decup only reads them and, when you export, writes `.xmp` files next to them (backing up any existing XMP first).

## What it does

- **Picks the best of each moment.** Splits the shoot into moments and bursts, scores every frame (aesthetics, focus, eyes, faces) and selects a target percentage (default 25%), guaranteeing at least one pick per moment so short but important moments are not lost.
- **Stacks near-duplicates.** Same pose repeated, or the vertical/horizontal version of the same scene, stays in one stack instead of filling the selection twice.
- **Closed eyes, done carefully.** Distinguishes a real blink from people looking down (at a ring, a paper, a phone) and from moments where eyes are closed on purpose (prayer, singing).
- **Focus per face.** Measures sharpness on the faces that matter, not on the whole frame, and flags "wrong focus" (main subject soft, someone in the background sharp). Out-of-focus foreground framing at the edges is not penalized.
- **Main people of the session.** Recognizes who appears most in the shoot (for example, a couple), only inside that shoot and without names, to prioritize them in focus and eye checks.
- **Explains its choices.** In the loupe, each photo shows *why* it was picked, stacked or flagged.
- **Fast keyboard review.** Grid, loupe and side-by-side compare, with the culling shortcuts most photographers already know (0–5 stars, 6–9 color labels, Z to keep and reject the rest of a group, S to swap the group pick, Ctrl+Z to undo).
- **Lightroom-ready export.** Stars, color label and a keyword per category, merged into existing XMP without removing your own keywords.

| Category | Lightroom color | Stars | Keyword |
|---|---|---|---|
| Highlights | Blue | 5 | Highlights |
| Selected | Green | 4 | Selected |
| Duplicates | Yellow | 1 | Duplicates |
| Blurred | Red | 1 | Blurred |
| Closed eyes | Purple | 1 | Closed Eyes |
| Unrated | none | 0 | Unrated |

Measured speed: about 3 minutes for ~800 RAW files on an NVIDIA RTX 4070 Ti.

## Requirements

- **Windows 10/11** (the launcher opens Decup as a Microsoft Edge app window). The server itself is plain Python and may run elsewhere, but only Windows is tested.
- **Python 3.12**
- **NVIDIA GPU with CUDA** recommended (CPU works, much slower).
- About **2 GB** of disk for the models, downloaded on first use.

## Install

```powershell
git clone <this repository> Decup
cd Decup
py -3.12 -m venv .venv
.venv\Scripts\python.exe -m pip install --upgrade pip
# PyTorch with CUDA: pick the command for your CUDA version at https://pytorch.org/get-started/locally/
.venv\Scripts\python.exe -m pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
.venv\Scripts\python.exe -m pip install -r requirements.txt
# Download the open models (MediaPipe, YuNet, SFace, CLIP, aesthetic predictor) into .\models
.venv\Scripts\python.exe -m decup.models
# Optional: Desktop and Start menu shortcut
powershell -ExecutionPolicy Bypass -File criar_atalho.ps1
```

## Use

1. Open Decup (shortcut, or `.venv\Scripts\pythonw.exe decup.pyw`).
2. Choose the folder with your photos and click **Analisar** (analyze).
3. Review in the grid, loupe or compare view; adjust the **Selecionar X%** target if you want more or fewer picks.
4. Click **Exportar XMP**, then import the folder into Lightroom Classic. For photos already in the catalog, use *Metadata › Read Metadata from Files*.

Decup keeps its database and caches in `<project>/Trabalho/Decup` when there is a `Trabalho` folder above the photos, otherwise in `<photos>/_Decup`. You can delete that folder after the job; your RAW files and XMP files do not depend on it.

Command line options: `decup.pyw --help`, `python -m decup.server --help`, `python -m decup.analyze --help`.

A detailed user guide in Portuguese is in [README.pt-BR.md](README.pt-BR.md).

## How it works

A local FastAPI server (`decup/server.py`) serves the web interface (`decup/web`) and stores everything in SQLite. Analysis (`decup/analyze.py`) decodes RAW previews with rawpy, then:

- **CLIP ViT-L/14** embeddings for similarity and grouping, plus the **LAION improved aesthetic predictor** for an aesthetic score;
- **YuNet** face detection, **MediaPipe Face Landmarker** for eye blendshapes and head pose, **SFace** embeddings to cluster the people of the session;
- classic image measures (frequency-band ratios, re-blur index) for per-face focus.

The selection logic and all thresholds are in `decup/scoring.py`, `decup/grouping.py` and `decup/config.py`.

## Models and licenses

Decup is licensed under the **Apache License 2.0** (see [LICENSE](LICENSE)). The models are **not** included in this repository; `python -m decup.models` downloads them from their official sources and records origin and license (plus size and SHA-256 for the single-file models) in `models/MODELOS.json`. See [THIRD_PARTY.md](THIRD_PARTY.md) for the models and libraries and their licenses.

## Privacy

No telemetry, no accounts, no cloud. The only network access is the one-time model download. Face data (embeddings, landmarks) stays in the project's local database and is never shared. Face embeddings are biometric data under laws such as the GDPR and Brazil's LGPD: keep the work folder private and delete it (`Trabalho/Decup` or `_Decup`) when the job is done.

## Author

Created by Paulo Zorzette (Upsell Studio, Brazil), a photographer and filmmaker, to cull his own sessions. Issues and pull requests are welcome.
