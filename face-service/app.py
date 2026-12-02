"""face-service: Gesichtserkennung (InsightFace) und OCR (RapidOCR) als HTTP-Dienst.

POST /analyze  Bild -> Gesichter mit Box, Qualitätswerten und 512-d Embedding
POST /ocr      Bild -> Textboxen mit Koordinaten
GET  /health
"""
import logging
import os

import cv2
import numpy as np
import onnxruntime as ort
from fastapi import FastAPI, File, HTTPException, UploadFile
from insightface.app import FaceAnalysis

log = logging.getLogger("face-service")
logging.basicConfig(level=logging.INFO)

MODEL = os.getenv("FACE_MODEL", "buffalo_l")
MODEL_ROOT = os.getenv("MODEL_ROOT", "/models")
DET_SIZE = int(os.getenv("DET_SIZE", "640"))
DET_THRESH = float(os.getenv("DET_THRESH", "0.5"))
MAX_SIDE = int(os.getenv("MAX_SIDE", "3000"))

wanted = [p.strip() for p in os.getenv("ORT_PROVIDERS", "CPUExecutionProvider").split(",") if p.strip()]
available = ort.get_available_providers()
providers = [p for p in wanted if p in available] or ["CPUExecutionProvider"]
log.info("ONNX Runtime providers: %s (verfügbar: %s)", providers, available)

face_app = FaceAnalysis(name=MODEL, root=MODEL_ROOT, providers=providers,
                        allowed_modules=["detection", "recognition"])
face_app.prepare(ctx_id=-1, det_size=(DET_SIZE, DET_SIZE), det_thresh=DET_THRESH)

_ocr = None


def get_ocr():
    global _ocr
    if _ocr is None:
        from rapidocr_onnxruntime import RapidOCR
        _ocr = RapidOCR()
    return _ocr


app = FastAPI(title="face-service")


def decode(data: bytes):
    arr = np.frombuffer(data, np.uint8)
    img = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "Bild konnte nicht dekodiert werden")
    scale = 1.0
    h, w = img.shape[:2]
    if max(h, w) > MAX_SIDE:
        scale = MAX_SIDE / max(h, w)
        img = cv2.resize(img, (int(w * scale), int(h * scale)), interpolation=cv2.INTER_AREA)
    return img, scale, (w, h)


def is_grayscale(img) -> bool:
    small = cv2.resize(img, (64, 64))
    b, g, r = [small[:, :, i].astype(np.int16) for i in range(3)]
    return float(np.mean(np.abs(b - g)) + np.mean(np.abs(g - r))) < 6.0


def frontalness(kps) -> float:
    """Grobe Frontalität aus 5 Landmarken: Nase mittig zwischen den Augen = 1."""
    le, re, nose = kps[0], kps[1], kps[2]
    eye_dist = float(np.linalg.norm(re - le)) or 1.0
    mid = (le + re) / 2.0
    offset = abs(float(nose[0] - mid[0])) / eye_dist
    return float(max(0.0, 1.0 - 2.0 * offset))


def blur_score(img, bbox) -> float:
    x1, y1, x2, y2 = [int(round(v)) for v in bbox]
    h, w = img.shape[:2]
    x1, y1, x2, y2 = max(0, x1), max(0, y1), min(w, x2), min(h, y2)
    if x2 - x1 < 4 or y2 - y1 < 4:
        return 0.0
    crop = cv2.cvtColor(img[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY)
    crop = cv2.resize(crop, (112, 112))
    return float(cv2.Laplacian(crop, cv2.CV_64F).var())


@app.get("/health")
def health():
    return {"ok": True, "model": MODEL, "providers": providers}


@app.post("/analyze")
async def analyze(file: UploadFile = File(...)):
    img, scale, (w, h) = decode(await file.read())
    faces = face_app.get(img)
    out = []
    for f in faces:
        bbox = f.bbox.astype(float)
        kps = f.kps.astype(float)
        out.append({
            "bbox": [round(v / scale, 1) for v in bbox.tolist()],
            "kps": [[round(x / scale, 1), round(y / scale, 1)] for x, y in kps.tolist()],
            "det_score": round(float(f.det_score), 4),
            "blur": round(blur_score(img, bbox), 1),
            "frontal": round(frontalness(kps), 3),
            "face_px": int(min(bbox[2] - bbox[0], bbox[3] - bbox[1]) / scale),
            "embedding": f.normed_embedding.astype(float).tolist(),
        })
    return {"width": w, "height": h, "grayscale": is_grayscale(img), "faces": out}


@app.post("/ocr")
async def ocr(file: UploadFile = File(...)):
    img, scale, (w, h) = decode(await file.read())
    result, _ = get_ocr()(img)
    boxes = []
    for pts, text, score in result or []:
        xs = [p[0] / scale for p in pts]
        ys = [p[1] / scale for p in pts]
        boxes.append({"text": text, "score": round(float(score), 3),
                      "box": [round(min(xs), 1), round(min(ys), 1), round(max(xs), 1), round(max(ys), 1)]})
    return {"width": w, "height": h, "boxes": boxes}
