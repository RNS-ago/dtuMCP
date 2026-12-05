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
