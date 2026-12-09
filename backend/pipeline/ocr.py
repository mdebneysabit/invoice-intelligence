"""OCR for scans and photos: clean the image, read it with Tesseract, keep the best reading.

Poor images get extra treatment: small images are enlarged, tilted scans are
straightened, shadows are evened out, and sideways or upside-down pages are
turned. Each attempt is scored by Tesseract's own word confidence.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import cv2
import numpy as np
import pytesseract
from PIL import Image

TESS_CONFIG = "--oem 1 --psm 6"
GOOD_ENOUGH = 80.0


@dataclass
class OcrResult:
    text: str
    confidence: float          # mean word confidence, 0-100
    steps: list[str]


def _to_gray(img: Image.Image) -> np.ndarray:
    if img.mode not in ("L", "RGB"):
        img = img.convert("RGB")
    arr = np.array(img)
    return arr if arr.ndim == 2 else cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)


def _upscale(gray: np.ndarray, steps: list[str]) -> np.ndarray:
    h, w = gray.shape
    if w < 1600:
        f = min(3.0, 2000 / max(w, 1))
        steps.append(f"enlarged x{f:.1f}")
        return cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
    return gray


def _skew_angle(gray: np.ndarray) -> float:
    """Projection profiles: rotate a small copy and keep the angle where text rows line up best.
    Unlike fitting a box around dark pixels, this is not thrown off by speckle noise."""
    f = 1000 / gray.shape[1]
    small = cv2.GaussianBlur(cv2.resize(gray, None, fx=f, fy=f, interpolation=cv2.INTER_AREA), (3, 3), 0)
    bw = cv2.adaptiveThreshold(small, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 25, 15)
    bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
    h, w = bw.shape

    def score(angle: float) -> float:
        m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
        rows = cv2.warpAffine(bw, m, (w, h), flags=cv2.INTER_NEAREST).sum(axis=1).astype(np.float64)
        return float(((rows[1:] - rows[:-1]) ** 2).sum())

    best = max(np.arange(-5, 5.01, 0.5), key=score)
    return float(max(np.arange(best - 0.5, best + 0.51, 0.1), key=score))


def _deskew(gray: np.ndarray, steps: list[str]) -> np.ndarray:
    angle = _skew_angle(gray)
    if abs(angle) < 0.2:
        return gray
    h, w = gray.shape
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1.0)
    steps.append(f"straightened {angle:+.1f}°")
    return cv2.warpAffine(gray, m, (w, h), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)


def _flatten(gray: np.ndarray) -> np.ndarray:
    """Even out shadows and uneven light: divide by a heavily blurred copy of the page."""
    return cv2.divide(gray, cv2.GaussianBlur(gray, (0, 0), 25), scale=255)


def _clean(gray: np.ndarray) -> np.ndarray:
    gray = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(gray)
    return cv2.medianBlur(gray, 3)


def _denoise(gray: np.ndarray) -> np.ndarray:
    return cv2.fastNlMeansDenoising(gray, None, h=15, templateWindowSize=7, searchWindowSize=21)


def _read(gray: np.ndarray) -> tuple[str, float]:
    data = pytesseract.image_to_data(gray, config=TESS_CONFIG, output_type=pytesseract.Output.DICT)
    lines: dict[tuple, list[tuple[int, int, str]]] = {}
    confs, weights = [], []
    for i, word in enumerate(data["text"]):
        word = (word or "").strip()
        conf = float(data["conf"][i])
        if not word or conf < 0:
            continue
        if conf < 40 and len(word) <= 2 and not word.isdigit():
            continue        # specks and page-edge marks read as stray letters
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append((data["left"][i], data["width"][i], word))
        confs.append(conf)
        weights.append(len(word))
    out = []
    for key in sorted(lines):
        words = sorted(lines[key])
        avg_char = max(1.0, sum(w for _, w, t in words) / max(1, sum(len(t) for _, _, t in words)))
        parts, prev_end = [], None
        for left, width, text in words:
            if prev_end is not None:
                gap = left - prev_end
                parts.append("   " if gap > 2.5 * avg_char else " ")   # keep column gaps visible
            parts.append(text)
            prev_end = left + width
        out.append(_fix_digits("".join(parts)))
    mean = float(np.average(confs, weights=weights)) if confs else 0.0
    return "\n".join(out), mean


# Inside a number, these characters are almost always misread digits.
_DIGIT_LOOKALIKES = str.maketrans({"O": "0", "o": "0", "§": "5", "l": "1", "I": "1", "S": "5", "B": "8"})


def _fix_digits(line: str) -> str:
    """'§,17,090.70' -> '5,17,090.70', '1,2O4.00' -> '1,204.00'; letters in words are left alone."""
    return re.sub(r"(?<![A-Za-z])[\d§OolISB]?[\d,.]*\d[\d,.OolISB§]*\d(?![A-Za-z])|§(?=[\d,.]{3,})",
                  lambda m: m.group(0).translate(_DIGIT_LOOKALIKES) if re.search(r"\d.*[,.]|[,.].*\d", m.group(0)) or "§" in m.group(0) else m.group(0),
                  line)


def _rotation(gray: np.ndarray) -> int:
    try:
        osd = pytesseract.image_to_osd(gray, config="--psm 0")
    except pytesseract.TesseractError:
        return 0
    m = re.search(r"Rotate: (\d+)", osd)
    return int(m.group(1)) if m else 0


def ocr_image(img: Image.Image) -> OcrResult:
    steps: list[str] = []
    gray = _upscale(_to_gray(img), steps)
    gray = _flatten(_deskew(gray, steps))
    best_text, best_conf = _read(_clean(gray))
    tried = ["even lighting"]
    if best_conf < GOOD_ENOUGH:
        text, conf = _read(_clean(_denoise(gray)))
        tried.append("noise removal")
        if conf > best_conf:
            best_text, best_conf = text, conf
    if best_conf < 50:
        rot = _rotation(gray)
        if rot:
            turned = np.rot90(gray, k={90: -1, 180: 2, 270: 1}[rot]).copy()
            text, conf = _read(_clean(turned))
            tried.append(f"turned {rot}°")
            if conf > best_conf:
                best_text, best_conf = text, conf
    steps.append("tried: " + ", ".join(tried))
    return OcrResult(best_text, round(best_conf, 1), steps)
