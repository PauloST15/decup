# Third-party models and libraries

Decup does not redistribute any model weights. `python -m decup.models` downloads them from the official sources below on first use and records origin and license (plus size and SHA-256 for the single-file models) in `models/MODELOS.json`.

## Models

| Model | Used for | License | Source |
|---|---|---|---|
| CLIP ViT-L/14 (OpenAI), loaded through OpenCLIP/timm | Image embeddings, similarity, grouping | MIT | https://github.com/openai/CLIP · https://github.com/mlfoundations/open_clip · weights from https://huggingface.co/timm/vit_large_patch14_clip_224.openai |
| Improved Aesthetic Predictor (`sac+logos+ava1-l14-linearMSE.pth`) | Aesthetic score | Apache-2.0 | https://github.com/christophschuhmann/improved-aesthetic-predictor |
| MediaPipe Face Landmarker | Eye blendshapes, head pose | Apache-2.0 | https://ai.google.dev/edge/mediapipe/solutions/vision/face_landmarker |
| YuNet (`face_detection_yunet_2023mar.onnx`, OpenCV Zoo) | Face detection | MIT | https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet |
| SFace (`face_recognition_sface_2021dec.onnx`, OpenCV Zoo) | Face embeddings to group the people of a session | Apache-2.0 | https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface |

Training data: the aesthetic predictor weights were trained on public rating datasets, including AVA, which is distributed for research. The face models were trained by their authors on public face datasets. If you plan commercial redistribution, check the terms of those datasets as well as the model licenses.

## Python libraries

| Library | License |
|---|---|
| PyTorch, torchvision | BSD-3-Clause |
| open_clip_torch | MIT-style (see repository) |
| timm, huggingface_hub | Apache-2.0 |
| MediaPipe | Apache-2.0 |
| OpenCV (opencv-python) | Apache-2.0 |
| NumPy | BSD-3-Clause |
| Pillow | MIT-CMU (HPND) |
| rawpy (LibRaw) | MIT (rawpy); LibRaw under LGPL-2.1 / CDDL-1.0 |
| FastAPI, Starlette | MIT; BSD-3-Clause |
| Uvicorn | BSD-3-Clause |
| Pydantic | MIT |
| psutil | BSD-3-Clause |

Check each project for its current license terms before redistributing a packaged build.
