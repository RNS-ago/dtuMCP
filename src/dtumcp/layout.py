"""The layout of a page, from its image, by PaddlePaddle's PP-DocLayoutV3
(Apache-2.0), the layout model of PaddleOCR-VL, on onnxruntime as
formulas.py runs Pix2Text: each block of the page (text, a title, a
displayed formula, a table, an image, a header, a footer, a page number,
25 kinds) as a box, in the order a reader takes them. In bench/layout it
told the 39 pages of the formula review's sample apart best of eight
layout models, MinerU's and Docling's among them, at about 1.2 s a page
on the CPU.

The model, 130 MB, is downloaded on first use into the data folder's
models/, checked against its SHA-256, from RapidAI's export of it
(RapidAI/RapidLayout on ModelScope). DTU_FORMULA_OCR=0 turns this off
with the formula reading; so does a download that fails, until the next
run. The model gives each block a polygon too; only the boxes are kept."""

import os
import threading

from .app import _data_dir
from .formulas import _fetch

MODELS = _data_dir().parent / "models" / "layout"
BASE = "https://www.modelscope.cn/models/RapidAI/RapidLayout/resolve/v1.2.0/onnx/pp_doc_layout/"
FILES = {  # name: (where from, SHA-256)
    "pp_doc_layoutv3.onnx": (BASE, "250dbad1dfb9e4983fab75e1bf5085cd56ec3f41d5c7d0f8623ec74856e7aa67"),
}
SIZE, SCORE = 800, 0.5  # as PaddleX and RapidLayout run it: the page squeezed to SIZE x SIZE; blocks over SCORE
# the kinds of block that are drawn, not set: not "chart", whose box takes in formulas set over or beside a plot
PICTURES = {"image", "header_image", "footer_image", "seal"}
FIGURES = {"image": "Figure", "chart": "Chart", "table": "Table"}  # the blocks marked in a page's text, by name
SMALL = 0.005  # of the page's area, at least, a figure covers to be marked: not an icon (_figures)
CAPTION = 0.1  # of the page's height, at most, between a figure and its caption (_figures)
WORDLESS = 3  # text-layer words, fewer than, in a table that is a picture of one (_figures)
_load_lock, _run_lock = threading.Lock(), threading.Lock()
_model = None  # (session, labels) once loaded, False once it cannot be
_missing = ""  # why _loaded could not have the model


def _loaded():
    """The model, downloaded the first time; None when off or not to be had."""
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
                session = ort.InferenceSession(str(MODELS / "pp_doc_layoutv3.onnx"), options,
                                               providers=["CPUExecutionProvider"])
                # the kinds of block, by class number, are in its metadata
                _model = (session, session.get_modelmeta().custom_metadata_map["character"].split())
            except Exception as e:  # offline, a broken file or no onnxruntime: no layout
                _missing = f"{type(e).__name__}: {e}"
                return None
        return _model or None


def _layout(image) -> list:
    """The blocks of a page image (PIL) as (kind, (left, top, right, bottom)
    in its pixels, score), in reading order; [] when the model is off."""
    import numpy as np
    from PIL import Image

    if (model := _loaded()) is None:
        return []
    session, labels = model
    w, h = image.size
    pixels = np.asarray(image.convert("RGB").resize((SIZE, SIZE), Image.BICUBIC), dtype=np.float32)
    with _run_lock:
        rows = session.run(None, {"im_shape": np.array([[SIZE, SIZE]], np.float32),
                                  "image": pixels.transpose(2, 0, 1)[None] / 255,
                                  "scale_factor": np.array([[SIZE / h, SIZE / w]], np.float32)})[0]
    # a row: class, score, left, top, right, bottom (the page's pixels), place in the reading order
    rows = rows[rows[:, 1] > SCORE]
    rows = rows[np.argsort(rows[:, 6], kind="stable")]
    return [(labels[int(r[0])], tuple(float(v) for v in r[2:6]), float(r[1])) for r in rows]


def _figures(blocks: list, size: tuple, words=()) -> list:
    """The figures among a page's blocks (_layout), in reading order, as
    (name, box, caption's box or None), boxes in the page image's pixels of
    size (width, height): images and charts covering SMALL of the page or
    more, and tables with fewer than WORDLESS words of the text layer (words,
    boxes in the same pixels) in them, which are pictures of a table. A
    figure's caption is the figure_title nearest above or below it, within
    CAPTION of the page's height and across from it, unless a table or
    another figure is nearer that caption."""
    w, h = size
    inside = lambda b, box: box[0] <= (b[0] + b[2]) / 2 <= box[2] and box[1] <= (b[1] + b[3]) / 2 <= box[3]
    figures = [(FIGURES[kind], box) for kind, box, _ in blocks if kind in FIGURES
               and ((box[2] - box[0]) * (box[3] - box[1]) >= SMALL * w * h if kind != "table"
                    else sum(inside(b, box) for b in words) < WORDLESS)]
    tables = [box for kind, box, _ in blocks if kind == "table"]  # a caption nearest a table is the table's

    def gap(caption, box) -> float:  # vertical, when the two overlap across; inf when they do not
        if min(caption[2], box[2]) <= max(caption[0], box[0]):
            return float("inf")
        return max(0.0, caption[1] - box[3], box[1] - caption[3])
    out = [[name, box, None] for name, box in figures]
    for kind, caption, _ in blocks:
        if kind != "figure_title":
            continue
        near = min(((gap(caption, box), i) for i, (_, box, _) in enumerate(out)), default=(float("inf"), -1))
        if near[0] <= CAPTION * h and out[near[1]][2] is None \
                and not any(gap(caption, t) < near[0] for t in tables if t != out[near[1]][1]):
            out[near[1]][2] = caption
    return [tuple(f) for f in out]
