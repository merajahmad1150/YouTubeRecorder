"""
FACE-AWARE frame rating (v2.3) - "better facial expressions".

Model: Google MediaPipe *Face Landmarker* (478 landmarks + 52 blendshape coefficients, runs on the CPU, ~3.7 MB model file
that is downloaded once into  <app>\\models\\face_landmarker.task ).  The blendshapes are what make it right for this job:
they say directly whether the eyes are closed (eyeBlink*), whether the person smiles (mouthSmile*), has the mouth wide open
in the middle of a word (jawOpen), frowns / squints, and where the eyes look (eyeLook*).

Everything that turns those numbers into a score is pure Python (`face_score`, `compose`) so it can be unit-tested without the
model. If mediapipe or the model is not available the app says so clearly and falls back to sharpness/steadiness only.
"""

from __future__ import annotations

import math
import urllib.request
from pathlib import Path
from typing import Callable, Optional

from utils.logging_setup import get_logger

logger = get_logger()

MODEL_URL = "https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task"
MODEL_NAME = "face_landmarker.task"
MIN_MODEL_BYTES = 1_000_000

# landmark indices of the standard 478-point face mesh
NOSE, EYE_R_OUT, EYE_L_OUT, MOUTH_R, MOUTH_L, LIP_TOP, LIP_BOT = 1, 33, 263, 61, 291, 13, 14


def _clip(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, v))


def _bs(b: dict, name: str) -> float:
    return float(b.get(name, 0.0))


def face_metrics(landmarks: list[tuple[float, float]], blend: dict[str, float], img_w: int, img_h: int) -> dict:
    """Raw, human-readable measurements of ONE face. landmarks = [(x, y)] normalised 0..1, blend = {name: 0..1}."""
    xs = [p[0] for p in landmarks]
    ys = [p[1] for p in landmarks]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    eye_mid_x = (landmarks[EYE_R_OUT][0] + landmarks[EYE_L_OUT][0]) / 2
    eye_mid_y = (landmarks[EYE_R_OUT][1] + landmarks[EYE_L_OUT][1]) / 2
    eye_dist = max(1e-6, abs(landmarks[EYE_L_OUT][0] - landmarks[EYE_R_OUT][0]))
    mouth_y = (landmarks[MOUTH_R][1] + landmarks[MOUTH_L][1]) / 2
    yaw_ratio = (landmarks[NOSE][0] - eye_mid_x) / eye_dist                       # 0 = looking straight into the camera
    pitch_ratio = (landmarks[NOSE][1] - eye_mid_y) / max(1e-6, mouth_y - eye_mid_y)  # ~0.55-0.65 when frontal
    blink = (_bs(blend, "eyeBlinkLeft") + _bs(blend, "eyeBlinkRight")) / 2
    squint = (_bs(blend, "eyeSquintLeft") + _bs(blend, "eyeSquintRight")) / 2
    smile = (_bs(blend, "mouthSmileLeft") + _bs(blend, "mouthSmileRight")) / 2
    frown = (_bs(blend, "mouthFrownLeft") + _bs(blend, "mouthFrownRight")) / 2
    press = (_bs(blend, "mouthPressLeft") + _bs(blend, "mouthPressRight")) / 2
    brow_down = (_bs(blend, "browDownLeft") + _bs(blend, "browDownRight")) / 2
    gaze = max(_bs(blend, n) for n in ("eyeLookInLeft", "eyeLookOutLeft", "eyeLookInRight", "eyeLookOutRight",
                                       "eyeLookUpLeft", "eyeLookUpRight", "eyeLookDownLeft", "eyeLookDownRight"))
    return {"bbox": (x0, y0, x1, y1), "area": (x1 - x0) * (y1 - y0), "height_frac": (y1 - y0), "yaw_ratio": yaw_ratio,
            "pitch_ratio": pitch_ratio, "blink": blink, "squint": squint, "smile": smile, "frown": frown, "press": press,
            "brow_down": brow_down, "jaw_open": _bs(blend, "jawOpen"), "gaze_off": gaze,
            "touches_edge": x0 < 0.005 or y0 < 0.005 or x1 > 0.995 or y1 > 0.995}


def face_score(m: dict, sharp_rel: float = 1.0) -> dict:
    """0..1 quality of one face from its raw metrics. sharp_rel = the face's sharpness relative to the sharpest face
    in the neighbourhood (1.0 = as sharp as it gets)."""
    eyes_open = _clip(1.0 - 2.0 * m["blink"]) * (1.0 - 0.4 * _clip(m["squint"]))
    # pleasant & natural: a gentle smile is good, mouth wide open mid-word / frown / heavy brows are not
    expr = _clip(0.55 + 0.9 * min(m["smile"], 0.7) - 0.9 * max(0.0, m["jaw_open"] - 0.22) - 0.7 * m["frown"]
                 - 0.6 * m["brow_down"] - 0.3 * m["press"])
    frontal = 0.7 * _clip(1.0 - abs(m["yaw_ratio"]) / 0.30) + 0.3 * _clip(1.0 - abs(m["pitch_ratio"] - 0.6) / 0.30)
    gaze = _clip(1.0 - 1.5 * m["gaze_off"])
    size = _clip(m["height_frac"] / 0.30, 0.25, 1.0)
    score = (0.30 * eyes_open + 0.22 * expr + 0.15 * frontal + 0.10 * gaze + 0.13 * _clip(sharp_rel) + 0.10 * size)
    if m["touches_edge"]:
        score *= 0.65
    if eyes_open < 0.3:
        score *= 0.4                                  # closed eyes ruin a portrait
    return {"score": _clip(score), "eyes_open": eyes_open, "expression": expr, "frontal": frontal, "gaze": gaze, "size": size}


def compose(faces: list[dict], sharp_rels: list[float]) -> Optional[dict]:
    """Combine all faces of one frame (area-weighted; a prominent face with closed eyes drags the frame down)."""
    if not faces:
        return None
    scored = [face_score(f, r) for f, r in zip(faces, sharp_rels)]
    big = max(f["area"] for f in faces)
    weights = [f["area"] for f in faces]
    total = sum(weights) or 1.0
    s = sum(sc["score"] * w for sc, w in zip(scored, weights)) / total
    worst_eyes = min(sc["eyes_open"] for sc, f in zip(scored, faces) if f["area"] >= 0.5 * big)
    if worst_eyes < 0.4:
        s *= 0.6
    best = max(range(len(faces)), key=lambda i: faces[i]["area"])
    return {"score": _clip(s), "faces": len(faces), "area": big, "eyes_open": scored[best]["eyes_open"],
            "expression": scored[best]["expression"], "frontal": scored[best]["frontal"], "smile": faces[best]["smile"]}


# ---------------------------------------------------------------------------------------------- the model
def ensure_model(models_dir: Path, status: Callable[[str], None] = lambda m: None) -> Path:
    """Path of face_landmarker.task, downloading it once (about 3.7 MB) if it is not there yet."""
    models_dir = Path(models_dir)
    models_dir.mkdir(parents=True, exist_ok=True)
    path = models_dir / MODEL_NAME
    if path.exists() and path.stat().st_size > MIN_MODEL_BYTES:
        return path
    status(f"Downloading the face model once (about 3.7 MB) to {path} ...")
    tmp = path.with_suffix(".part")
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "YouTubeRecorder"})
    with urllib.request.urlopen(req, timeout=60) as r, open(tmp, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        got = 0
        while True:
            b = r.read(65536)
            if not b:
                break
            out.write(b)
            got += len(b)
    if got < MIN_MODEL_BYTES:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"model download incomplete ({got} of {total or '?'} bytes)")
    tmp.replace(path)
    status(f"Face model saved ({got / 1048576:.1f} MB).")
    return path


class FaceScorer:
    """Wraps mediapipe's FaceLandmarker. `analyze(rgb)` -> list of raw face metrics (see face_metrics)."""

    def __init__(self, models_dir: Path, status: Callable[[str], None] = lambda m: None, num_faces: int = 4):
        import mediapipe as mp                                   # noqa: WPS433  (optional dependency)
        from mediapipe.tasks import python as mp_python
        from mediapipe.tasks.python import vision
        self._mp = mp
        model = ensure_model(models_dir, status)
        opts = vision.FaceLandmarkerOptions(
            base_options=mp_python.BaseOptions(model_asset_path=str(model)), running_mode=vision.RunningMode.IMAGE,
            num_faces=num_faces, min_face_detection_confidence=0.45, min_face_presence_confidence=0.45,
            output_face_blendshapes=True, output_facial_transformation_matrixes=False)
        self._lm = vision.FaceLandmarker.create_from_options(opts)
        status(f"Face model ready ({model.name}, MediaPipe {getattr(mp, '__version__', '?')}).")

    def analyze(self, rgb) -> list[dict]:
        import numpy as np
        h, w = rgb.shape[:2]
        img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=np.ascontiguousarray(rgb))
        res = self._lm.detect(img)
        out = []
        for i, lms in enumerate(res.face_landmarks or []):
            pts = [(float(p.x), float(p.y)) for p in lms]
            blend = {c.category_name: float(c.score) for c in res.face_blendshapes[i]} if res.face_blendshapes else {}
            out.append(face_metrics(pts, blend, w, h))
        return out

    def close(self):
        try:
            self._lm.close()
        except Exception:
            pass


def create_face_scorer(models_dir: Path, status: Callable[[str], None]) -> Optional[FaceScorer]:
    """FaceScorer or None (with the reason logged and shown) - the app keeps working without faces."""
    try:
        return FaceScorer(models_dir, status)
    except ImportError as e:
        status("WARNING: face analysis is OFF - the 'mediapipe' package is not installed (" + str(e) + "). "
               "Close the app and start it with Start_YouTubeRecorder.bat (it installs mediapipe), or run: uv pip install mediapipe")
    except Exception as e:
        logger.exception("face model could not be loaded")
        status(f"WARNING: face analysis is OFF - {type(e).__name__}: {e}")
    return None
