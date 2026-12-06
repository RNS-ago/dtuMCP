"""The words of a scanned page, which has no text layer, read from its image
by PaddleOCR's PP-OCRv6 small text detector and recogniser (Apache-2.0), on
onnxruntime as formulas.py runs Pix2Text, for pdfmath to keep as the page's
text with its displayed formulas. On pages with a text layer, drawn and read
back, it had 92-99% of the layer's text (bench/text_ocr). Its recogniser
knows Latin, Greek and math signs (æøå, σ, ∑, √, ≤), so Danish too.

The two models, about 31 MB, are downloaded on first use into the data
folder's models/, each checked against its SHA-256, from RapidOCR's export
of them (RapidAI/RapidOCR on ModelScope). DTU_FORMULA_OCR=0 turns this off
with the formula reading; so does a download that fails, until the next run.
The detector's map becomes lines as RapidOCR's does, without OpenCV: pixels
over THRESH joined into regions, those whose mean is under BOX_SCORE
dropped, each a band along its own slant (a scan is often a degree off,
and an upright box round a long line takes in the next one's letters),
grown by UNCLIP and cut out turned level."""

import math
import os
import subprocess
import tempfile
import threading
from pathlib import Path

from .app import _data_dir
from .formulas import DPI, _fetch

MODELS = _data_dir().parent / "models" / "ppocr"
BASE = "https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv6/"
FILES = {  # name: (where from, SHA-256)
    "PP-OCRv6_det_small.onnx": (BASE + "det/", "090f04abcd9d9a7498bc4ebf677e4cb9bdce1fe4197ddb7e529f1ef44e1ff94f"),
    "PP-OCRv6_rec_small.onnx": (BASE + "rec/", "6f327246b50388f3c176ae304bd95767ea6dc0c9ae92153ef8cbe210b3c14884"),
}
# As RapidOCR runs them: the page's shorter side at least MIN_SIDE pixels and its longer at most
# MAX_SIDE, each a multiple of 32; a line read at HEIGHT pixels, BATCH at a time
MIN_SIDE, MAX_SIDE, HEIGHT, BATCH = 736, 2000, 48, 6
THRESH, BOX_SCORE, UNCLIP, TEXT_SCORE = 0.3, 0.5, 1.6, 0.5
# the recogniser's Chinese training gives a full-width comma or bracket now and then
WIDE = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)} | {0x3000: " "}
MAX_SLOPE = 0.2  # about 11°: a line's slant beyond it is taken to be a misfit
_load_lock, _run_lock = threading.Lock(), threading.Lock()
_model = None  # (detector, recogniser, characters) once loaded, False once it cannot be
_missing = ""  # why _loaded could not have the models, for download._summary to say
_failed = []  # (file, page, error) of pages whose image could not be read, for download._summary


def _loaded():
    """The models, downloaded the first time; None when off or not to be had."""
    global _model, _missing
    with _load_lock:
        if _model is None:
            _model = False
            if os.environ.get("DTU_FORMULA_OCR", "1") == "0":
                return None
            try:
                import onnxruntime as ort

                MODELS.mkdir(parents=True, exist_ok=True)
                for name in FILES:
                    if not (MODELS / name).exists():
                        _fetch(name, MODELS, FILES)
                options = ort.SessionOptions()
                options.add_session_config_entry("session.intra_op.allow_spinning", "0")  # as formulas._loaded
                session = lambda name: ort.InferenceSession(str(MODELS / name), options, providers=["CPUExecutionProvider"])
                rec = session("PP-OCRv6_rec_small.onnx")
                # the recogniser's characters are in its metadata; 0 is CTC's blank, the last a space
                chars = ["", *rec.get_modelmeta().custom_metadata_map["character"].splitlines(), " "]
                _model = (session("PP-OCRv6_det_small.onnx"), rec, chars)
            except Exception as e:  # offline, a broken file or no onnxruntime: the page keeps its formulas alone
                _missing = f"{type(e).__name__}: {e}"
                return None
        return _model or None


def _regions(mask) -> list:
    """The bounding boxes (x0, y0, x1, y1, exclusive) of mask's 8-connected
    regions, by their runs of set pixels a row: union-find over the runs
    that touch the row above's."""
    import numpy as np

    parent, boxes, above = [], [], []

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for y, row in enumerate(mask):
        edges = np.flatnonzero(np.diff(np.concatenate(([0], row.view(np.int8), [0]))))
        here, k = [], 0
        for a, b in zip(edges[::2].tolist(), edges[1::2].tolist()):
            i = len(parent)
            parent.append(i)
            boxes.append([a, y, b, y + 1])
            while k < len(above) and above[k][2] < a:  # runs above, left to right: those ending before this one never touch it
                k += 1
            for j, c, d in above[k:]:
                if c > b:
                    break
                ri, rj = root(i), root(j)  # touching, diagonals too
                if ri != rj:
                    parent[rj] = ri
            here.append((i, a, b))
        above = here
    merged = {}
    for i, box in enumerate(boxes):
        r = root(i)
        m = merged.setdefault(r, list(box))
        m[0], m[1], m[2], m[3] = min(m[0], box[0]), min(m[1], box[1]), max(m[2], box[2]), max(m[3], box[3])
    return list(merged.values())


def _lines(prob, scale_x: float, scale_y: float, size: tuple) -> list:
    """The text lines of the detector's map (prob, the page drawn at 1 /
    scale), each as (its upright box on the page image (size: width,
    height), the affine map from a level crop to the page image (PIL's
    Image.AFFINE data), that crop's size)."""
    import numpy as np

    mask = prob > THRESH
    mask[1:] |= mask[:-1]  # dilated by 2×2, as RapidOCR
    mask[:, 1:] |= mask[:, :-1]
    scale = (scale_x + scale_y) / 2  # the crop's pixels, the page image's near enough
    found = []
    for x0, y0, x1, y1 in _regions(mask):
        w, h = x1 - x0, y1 - y0
        band = mask[y0:y1, x0:x1]  # another region's pixels never fall in it: regions do not touch
        if min(w, h) < 3 or prob[y0:y1, x0:x1][band].mean() < BOX_SCORE:
            continue
        across = band.sum(0)  # each column's pixels, and their middle row
        middle = (band * (np.arange(y0, y1)[:, None] + 0.5)).sum(0) / np.maximum(across, 1)
        cols = np.flatnonzero(across)
        slope, at = 0.0, (y0 + y1) / 2
        if w > 2 * h and len(cols) > 2:  # a line, not a lone mark, sets its slant
            slope, start = np.polyfit(x0 + cols + 0.5, middle[cols], 1)
            slope = float(np.clip(slope, -MAX_SLOPE, MAX_SLOPE))
            at = start + slope * x0
        cos, sin = 1 / math.hypot(1, slope), slope / math.hypot(1, slope)
        long, thick = w / cos, float(np.median(across[cols])) * cos if slope else h
        grow = long * thick * UNCLIP / (2 * (long + thick))  # pyclipper's unclip of a rectangle
        # the crop's top left: back along the line by grow, up from its middle by half its height
        ox, oy = x0 - grow * cos + (thick / 2 + grow) * sin, at - grow * sin - (thick / 2 + grow) * cos
        crop = (max(1, round((long + 2 * grow) * scale)), max(1, round((thick + 2 * grow) * scale)))
        affine = (scale_x * cos / scale, -scale_x * sin / scale, scale_x * ox,
                  scale_y * sin / scale, scale_y * cos / scale, scale_y * oy)
        corners = [(affine[0] * u + affine[1] * v + affine[2], affine[3] * u + affine[4] * v + affine[5])
                   for u in (0, crop[0]) for v in (0, crop[1])]
        box = (max(0, min(x for x, _ in corners)), max(0, min(y for _, y in corners)),
               min(size[0], max(x for x, _ in corners)), min(size[1], max(y for _, y in corners)))
        found.append((box, affine, crop))
    return found


def _ctc(probs, chars: list) -> tuple[str, float]:
    """CTC's greedy reading of one line: the best character at each step,
    repeats and blanks dropped; with its mean probability."""
    best, score = probs.argmax(1), probs.max(1)
    keep = [t for t in range(len(best)) if best[t] and (t == 0 or best[t] != best[t - 1])]
    return "".join(chars[best[t]] for t in keep), float(score[keep].mean()) if keep else 0.0


def read(pdf: Path, page: int) -> list:
    """A scanned page's lines of text, as (box in points (left, top, right,
    bottom), text), in no order; [] when the models are off or the page
    cannot be drawn."""
    from PIL import Image

    if _loaded() is None:
        return []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["pdftoppm", "-r", str(DPI), "-f", str(page), "-l", str(page),
                            "-singlefile", str(pdf), str(Path(tmp) / "page")],
                           capture_output=True, check=True, timeout=60)
            image = Image.open(Path(tmp) / "page.ppm").convert("RGB")
    except (OSError, subprocess.SubprocessError) as e:
        _failed.append((pdf.name, page, f"{type(e).__name__}: {e}"))
        return []
    return [(tuple(v * 72 / DPI for v in box), text) for box, text in _read_image(image)]


def read_box(image, box: tuple) -> str:
    """The text in a box (pixels) of a page image (PIL), as one line, its
    lines top to bottom; "" when the models are off. The box goes on a white
    page of at least MIN_SIDE a side, as it is: alone, a caption's thin strip
    would be scaled up until its short side is MIN_SIDE."""
    from PIL import Image

    if _loaded() is None:
        return ""
    crop = image.crop(tuple(round(v) for v in (max(0, box[0] - 4), max(0, box[1] - 4),
                                                min(image.width, box[2] + 4), min(image.height, box[3] + 4))))
    page = Image.new("RGB", (max(crop.width, MIN_SIDE), max(crop.height, MIN_SIDE)), "white")
    page.paste(crop, (0, 0))
    lines = sorted(_read_image(page), key=lambda line: (round(line[0][1] / 8), line[0][0]))
    return " ".join(text for _, text in lines)


def _read_image(image) -> list:
    """The lines of text on an image (PIL, RGB), as (box in its pixels, text), in no order."""
    import numpy as np
    from PIL import Image

    detector, recogniser, chars = _loaded()
    w, h = image.size
    ratio = min(1.0, MAX_SIDE / max(w, h))
    ratio = max(ratio, MIN_SIDE / min(w, h))
    dw, dh = max(32, round(w * ratio / 32) * 32), max(32, round(h * ratio / 32) * 32)
    normal = lambda a: (np.asarray(a, dtype=np.float32) / 255 - 0.5) / 0.5
    with _run_lock:
        prob = detector.run(None, {detector.get_inputs()[0].name:
                                   normal(image.resize((dw, dh), Image.BILINEAR)).transpose(2, 0, 1)[None]})[0][0, 0]
        found = _lines(prob, w / dw, h / dh, (w, h))
        boxes = [box for box, _, _ in found]
        crops = [image.transform(crop, Image.AFFINE, affine, Image.BILINEAR, fillcolor=(255, 255, 255))
                 for _, affine, crop in found]
        lines = []
        order = sorted(range(len(crops)), key=lambda i: crops[i].width / max(1, crops[i].height))
        for at in range(0, len(order), BATCH):
            batch = order[at:at + BATCH]
            widths = [max(1, math.ceil(HEIGHT * crops[i].width / max(1, crops[i].height))) for i in batch]
            width = max(max(widths), HEIGHT * 320 // 48)
            pixels = np.zeros((len(batch), 3, HEIGHT, width), np.float32)  # padding: 0, a mid grey once normal
            for k, (i, cw) in enumerate(zip(batch, widths)):
                pixels[k, :, :, :cw] = normal(crops[i].resize((cw, HEIGHT), Image.BILINEAR)).transpose(2, 0, 1)
            out = recogniser.run(None, {recogniser.get_inputs()[0].name: pixels})[0]
            for k, i in enumerate(batch):
                # the steps past a line's own width read the padding
                text, score = _ctc(out[k][:math.ceil(out.shape[1] * widths[k] / width)], chars)
                if score >= TEXT_SCORE and text.strip():
                    lines.append((tuple(boxes[i]), text.translate(WIDE).strip()))
    return lines
