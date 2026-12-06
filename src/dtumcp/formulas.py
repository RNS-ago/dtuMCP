"""Displayed formulas found on the page's image and read as LaTeX, by
Pix2Text's formula detector (MFD 1.5) and recogniser (MFR 1.5), for
pdfmath's rebuild to put in place of its own reading of them. A rebuild from
the text layer gets scripts, limits and fractions mostly right, but loses
matrices, cases and anything Word or PowerPoint drew; a recogniser reads
what is drawn. In bench/formula_ocr it had the formulas' symbols right on
97% of 98 crops, where the rebuild had 21%, at under a second a formula on
the CPU. The detector finds them on the page whatever made the PDF, where
rules over the text layer missed Word's equations at the margin and took
figure labels for formulas (bench/formula_ocr/detect_eval.py). The page's
layout (layout.py) adds the formulas the detector takes for text within a
line, and tells it the figures, logos and pictures it takes for formulas
(_found).

The models are downloaded on first use into the data folder's models/,
about 200 MB, each file checked against its SHA-256: the detector, the
recogniser's encoder and tokenizer from Pix2Text's own releases, and its
decoder from an export of the same weights that keeps the attention state
between tokens (a KV cache), twice as fast, with the same output on every
benchmark crop. The detector is an Ultralytics YOLO11m, which Ultralytics
licenses under the AGPL-3.0, as dtumcp is. DTU_FORMULA_OCR=0 turns all this
off; so does a download that fails, until the next run."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
from pathlib import Path

from .app import _data_dir

MODELS = _data_dir().parent / "models" / "pix2text"
OFFICIAL = "https://huggingface.co/breezedeus/pix2text-mfr-1.5/resolve/1cef9f0bdcd6a4c63df7de1311fb0894593340cc/"
DETECTOR = "https://huggingface.co/breezedeus/pix2text-mfd-1.5/resolve/f470a885e0fca1d3d2bfa2a54991db7ae01f1861/"
CACHED = "https://huggingface.co/strangelab/pix2text-mfr-1.5-onnx-cache/resolve/a1af58ea9dbdd878820aec4bc6c84cf2a9bb3bc3/"
FILES = {  # name: (where from, SHA-256)
    "encoder_model.onnx": (OFFICIAL, "080a3f660f08bc9ebcacdd96e34be6b6400f8c7e62d7cd0dd8251badc37f610b"),
    "tokenizer.json": (OFFICIAL, "4ffbeb2143e6a38324bb6111b7a8109530d38a076a8439aa5777535f0a32758a"),
    "decoder_model_merged.onnx": (CACHED, "bdaca28c930e12a3d1149cac5327047fc3e63f32ea62c3cd88f578b74199662f"),
    "pix2text-mfd-1.5.onnx": (DETECTOR, "40d4fc852d99bcbf25a9478897d2f49fbbb8f7fdd6569c088cd1c31386293bd7"),
}
# onnxruntime 1.32 starts Microsoft's telemetry (1DS) on import, sending to
# mobile.events.data.microsoft.com; disable_telemetry_events() comes too late. Set
# when dtumcp loads, so no import of onnxruntime anywhere in the process comes first.
os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")
DPI = 150  # as the benchmark's crops, and the page images dtumcp shows
START, END, MAX_TOKENS = 1, 2, 512
DETECT_SIZE, DETECT_SCORE, DETECT_OVERLAP = 768, 0.25, 0.45  # as Pix2Text and Ultralytics run it
DETECT_NESTED = 0.8  # a box this much inside a larger one: the larger is left out
DISPLAYED = 1  # the detector's classes: 0 a formula within a line of text, 1 one set apart
LINE_GAP, LINE_HEIGHT = 8, 10  # pixels: blank rows that part two lines (a fraction's are fewer); the least a line is (_leftover)
REACH = 12  # pixels a detector's box may grow to take in ink it cuts (_grown)
FIGURE_SHARE = 0.1  # of a box that figure paths wholly inside it may cover (_on_figure)
FIGURE_MIN = 10  # points across a figure path spans, at least, to count (_on_figure)
OVERLAP = 0.3  # of either box: a detector's box the layout's formula covers this much is that formula (_found)
PICTURE = 0.5  # of a detector's box inside a block the layout takes for a picture: a figure, left out (_found)
NESTED = 0.8  # of a layout's formula inside a detector's box, and at most of that box it covers: the box takes it in (_found)
SAME = 0.9  # of each box in the other: the two models found one formula, and the detector's box, cut as the reader learned from, stands (_found)
SET = 0.3  # of a detector's box in a picture covered by the text layer's math: a set formula, kept (_found)
_load_lock, _run_lock = threading.Lock(), threading.Lock()
_model = None  # (encoder, decoder, tokenizer, detector) once loaded, False once it cannot be
_read = {}  # what _recognise made of each crop, by its pixels (_cached)
_missing = ""  # why _loaded could not have the model, for download._summary to say
_failed = []  # (file, page, error) of pages whose image could not be read, for download._summary
KEEP = 5000  # crops _read holds at most; it starts over past that


def _fetch(name: str, folder: Path | None = None, files: dict | None = None) -> None:
    """Download a model file into folder (MODELS) from files' (FILES) address, checked against its SHA-256."""
    import httpx

    folder, files = folder or MODELS, files or FILES
    base, digest = files[name]
    part = folder / (name + ".part")
    sha = hashlib.sha256()
    with httpx.stream("GET", base + name, follow_redirects=True, timeout=60) as r, part.open("wb") as f:
        r.raise_for_status()
        for chunk in r.iter_bytes(1 << 20):
            sha.update(chunk)
            f.write(chunk)
    if sha.hexdigest() != digest:
        part.unlink()
        raise RuntimeError(f"{name} from {base} is not the file dtumcp expects")
    part.replace(folder / name)


def _loaded():
    """The model, downloaded the first time; None when it is off or cannot be had."""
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
                        _fetch(name)
                ort.disable_telemetry_events()
                # no spinning: onnxruntime's threads otherwise busy-wait between runs, and with a
                # course's other PDFs in work beside them, 40 formulas took 933 s of CPU, not 113
                options = ort.SessionOptions()
                options.add_session_config_entry("session.intra_op.allow_spinning", "0")
                session = lambda name: ort.InferenceSession(str(MODELS / name), options, providers=["CPUExecutionProvider"])
                _model = (session("encoder_model.onnx"), session("decoder_model_merged.onnx"),
                          _decoder(json.loads((MODELS / "tokenizer.json").read_text(encoding="utf-8"))),
                          session("pix2text-mfd-1.5.onnx"))
            except Exception as e:  # offline, a broken file or no onnxruntime: the rebuild's text stands
                _missing = f"{type(e).__name__}: {e}"
                return None
        return _model or None


def _decoder(tokenizer: dict):
    """Token ids to text for tokenizer.json's byte-level BPE, as Hugging
    Face's tokenizers decodes them without its special tokens: each token is
    bytes written as GPT-2's printable stand-ins for them."""
    printable = [*range(ord("!"), ord("~") + 1), *range(ord("¡"), ord("¬") + 1), *range(ord("®"), ord("ÿ") + 1)]
    others = [b for b in range(256) if b not in printable]
    byte = {chr(c): b for b, c in zip(printable + others, printable + [256 + i for i in range(len(others))])}
    tokens = {i: t for t, i in tokenizer["model"]["vocab"].items()}
    special = {t["id"] for t in tokenizer.get("added_tokens", ()) if t.get("special")}
    return lambda ids: bytes(byte[c] for i in ids if i not in special for c in tokens.get(i, "")).decode("utf-8", "replace")


def _recognise(image) -> str | None:
    """A cropped formula's LaTeX, as Pix2Text writes it (tokens apart by
    spaces), or None when it runs on past MAX_TOKENS, as on a crop it cannot
    read. Greedy decoding, with the decoder's KV cache."""
    import numpy as np
    from PIL import Image

    encoder, decoder, tokenizer, _ = _loaded()
    x = np.asarray(image.convert("RGB").resize((384, 384), Image.BICUBIC), dtype=np.float32) / 255
    pixels = ((x - 0.5) / 0.5).transpose(2, 0, 1)[None]
    with _run_lock:  # one at a time: each run uses every core
        hidden = encoder.run(None, {"pixel_values": pixels})[0]
        names = [o.name for o in decoder.get_outputs()]
        # the first step has no cache yet: empty tensors, and the graph's other branch
        feed = {i.name: np.zeros((1, i.shape[1], 0, i.shape[3]), dtype=np.float32)
                for i in decoder.get_inputs() if i.name.startswith("past_key_values.")}
        feed |= {"input_ids": np.array([[START]], dtype=np.int64), "encoder_hidden_states": hidden,
                 "use_cache_branch": np.array([False])}
        ids = []
        for _ in range(MAX_TOKENS):
            outs = dict(zip(names, decoder.run(None, feed)))
            token = int(outs["logits"][0, -1].argmax())
            if token == END:
                return tokenizer(ids)
            ids.append(token)
            # the encoder's keys and values come back empty after the first step: keep those
            feed |= {n.replace("present.", "past_key_values."): v for n, v in outs.items()
                     if n.startswith("present.") and v.shape[0]}
            feed |= {"input_ids": np.array([[token]], dtype=np.int64), "use_cache_branch": np.array([True])}
    return None


def _cached(image) -> str | None:
    """_recognise's reading of a crop, from _read when the same pixels were
    read before in this process: the same slide in an annotated copy, an old
    version or a solution beside its exercise (a tenth of the formulas on the
    course pages). Starts over past KEEP crops, a long-running server's."""
    key = hashlib.sha1(repr((image.mode, image.size)).encode() + image.tobytes()).digest()
    if key not in _read:
        if len(_read) >= KEEP:
            _read.clear()
        _read[key] = _recognise(image)
    return _read[key]


def _tidy(latex: str) -> str:
    """Pix2Text's LaTeX without the spaces between its tokens, but the one a
    command name needs before a letter (\\in A): a ^ { - 1 } is a^{-1}. A %
    it reads as a calligraphic Y over a 0 (\\mathcal{Y}_{0}) is \\%. A boxed
    formula it writes as \\fbox, which takes text, is \\boxed, which takes
    math; \\hfill, layout that MathJax and KaTeX do not know, goes."""
    text = ""
    for token in re.findall(r"\\[A-Za-z]+|\\.|\S", latex, re.S):  # \  (a space it means) is a token too
        if token[0].isalpha() and re.search(r"\\[A-Za-z]+$", text):
            text += " "
        text += token
    text = re.sub(r"\\fbox(?![A-Za-z])", lambda m: r"\boxed", text)
    text = re.sub(r"\\hfill(?![A-Za-z]) ?", "", text)
    return re.sub(r"\{\\(?:mathcal|cal) Y\}_\{0\}|\\mathcal\{Y\}_\{0\}", lambda m: r"\%", text)


def _balanced(latex: str) -> str | None:
    """The LaTeX when it has a letter or digit, no character 8 times running,
    and its braces, \\left and \\right and \\begin and \\end pair up, else None: Pix2Text's one way to get a formula wrong that a
    reader could not see. A bar it wrote as \\left| inside \\left[ … \\right],
    where the formula wants \\middle|, is put right."""
    def pairs(text: str) -> int:  # surplus \left, or -1 when anything does not pair
        depth, envs, lefts = 0, [], 0
        for m in re.finditer(r"\\begin\{(\w+\*?)\}|\\end\{(\w+\*?)\}|\\(left|right|middle)(?![A-Za-z])|\\.|[{}]", text):
            token = m.group(0)
            if m.group(1):
                envs.append(m.group(1))
            elif m.group(2):
                if not envs or envs.pop() != m.group(2):
                    return -1
            elif m.group(3) in ("left", "right", "middle"):
                lefts += {"left": 1, "right": -1, "middle": 0}[m.group(3)]
                if lefts < 0 or m.group(3) == "middle" and not lefts:
                    return -1
            elif token in "{}":
                depth += 1 if token == "{" else -1
                if depth < 0:
                    return -1
        return lefts if depth == 0 and not envs else -1

    # a letter or digit, not command names alone: \P, an empty array, off a crop with no formula;
    # and no character 8 times running, as 777777777776 off a figure taken for one
    if not re.search(r"[A-Za-z0-9]", re.sub(r"\\(begin|end)\{\w+\*?\}(\{[lcr|@\s]*\})?|\\[A-Za-z]+", "", latex)) \
            or re.search(r"(.)\1{7}", latex):
        return None
    surplus = pairs(latex)
    while surplus > 0:  # the last surplus \left| first, the one nearest its \right
        at = max(latex.rfind(r"\left|"), latex.rfind(r"\left\vert"))
        if at < 0:
            return None
        latex = latex[:at] + r"\middle" + latex[at + len(r"\left"):]
        surplus = pairs(latex)
    return latex if surplus == 0 and latex.strip() else None


def _bands(image):
    """A crop's ink (40 or more from its edges' median grey) and its bands:
    runs of inked rows, a blank row or more apart."""
    import numpy as np

    grey = np.asarray(image.convert("L"), dtype=np.int16)
    edge = np.concatenate([grey[0], grey[-1], grey[:, 0], grey[:, -1]])
    ink = np.abs(grey - np.median(edge)) > 40
    rows = np.flatnonzero(ink.any(axis=1))
    return ink, np.split(rows, np.flatnonzero(np.diff(rows) > 2) + 1) if len(rows) else []


def _trimmed(image):
    """A crop without the lines of text above and below the formula that its
    box cut into: a band of ink at its top or bottom edge that also runs off
    its left or right edge, as a sentence wider than the formula does, and is
    not its tallest. A formula's own numerator or script, within its width,
    stays. So does the tip of a descender that painting the line above
    left (_reader): a band at most 2 rows high and over 4 blank rows from
    the rest, which the model reads as an accent. The crop as it was when
    there is none. With it, the part of the crop kept, as (left, top, right,
    bottom) in its pixels."""
    ink, bands = _bands(image)
    if len(bands) < 2:
        return image, (0, 0, image.width, image.height)
    h, w = ink.shape
    tallest = max(len(b) for b in bands)
    wide = lambda b: (cols := ink[b[0]:b[-1] + 1].any(axis=0).nonzero()[0]).size and (cols[0] <= 1 or cols[-1] >= w - 2)
    top, bottom = 0, h
    if (bands[0][0] <= 1 and len(bands[0]) < tallest and wide(bands[0])
            or len(bands[0]) <= 2 and bands[1][0] - bands[0][-1] > 5):
        top = bands[1][0] - 2
    if (bands[-1][-1] >= h - 2 and len(bands[-1]) < tallest and wide(bands[-1])
            or len(bands[-1]) <= 2 and bands[-1][0] - bands[-2][-1] > 5):
        bottom = bands[-2][-1] + 3
    return (image.crop((0, top, w, bottom)) if (top, bottom) != (0, h) else image), (0, top, w, bottom)


def _numbered(image, whole: bool = True) -> tuple:
    """A crop as (the formula, its equation number) when ink at its right
    end stands apart, as a number set at the margin does: a piece narrower
    than the crop is high, more than twice the crop's height of blank
    columns from the rest. The model squeezes every crop to a square, so a
    formula that wide loses its scripts (t_{N(t)} read as 0|t|). The
    number comes cut to its ink with wide margins: cut tight, it is read
    as a superscript, ^{(1)}; one the box cut through (whole false: ink
    goes on past the crop's right edge) is None, as half a number reads as
    anything. (crop, None) when there is no such piece."""
    import numpy as np

    ink, _ = _bands(image)
    cols = np.flatnonzero(ink.any(axis=0))
    if len(cols) < 2:
        return image, None
    gap = int(np.argmax(np.diff(cols)))
    left, right = int(cols[gap]), int(cols[gap + 1])
    if right - left <= 2 * image.height or cols[-1] - right >= image.height:
        return image, None
    if not whole:
        return image.crop((0, 0, left + 6, image.height)), None
    return image.crop((0, 0, left + 6, image.height)), _padded(image.crop((right - 6, 0, image.width, image.height)))


def _padded(image):
    """A small crop cut to its ink, with margins as wide as it is high at its
    sides and half that above and below: the model reads a lone (1) cut
    tight as a superscript, ^{(1)}."""
    from PIL import ImageOps

    image = (_cleaned(image) or (image,))[0]
    return ImageOps.expand(image, (image.height, image.height // 2), fill=image.getpixel((0, 0)))


def _cleaned(image):
    """A crop without the bits of the lines above and below it that reach in
    at its top or bottom edge, as a band of ink a blank row apart from the
    rest and shorter than its tallest, then cut to its ink with a small margin; None when nothing is left
    or nothing changes. The model reads nothing, or only spaces, off some
    crops with a stray fragment or wide blank margins that it reads right
    without them. With it, the part of the crop kept, as (left, top, right,
    bottom) in its pixels, without the margin."""
    import numpy as np
    from PIL import ImageOps

    ink, bands = _bands(image)
    if not bands:
        return None
    tallest = max(len(b) for b in bands)
    if len(bands) > 1 and bands[0][0] <= 4 and len(bands[0]) < tallest:
        bands = bands[1:]
    if len(bands) > 1 and bands[-1][-1] >= len(ink) - 5 and len(bands[-1]) < tallest:
        bands = bands[:-1]
    top, bottom = bands[0][0], bands[-1][-1] + 1
    cols = np.flatnonzero(ink[top:bottom].any(axis=0))
    box = (int(cols[0]), int(top), int(cols[-1]) + 1, int(bottom))
    if box == (0, 0, image.width, image.height):
        return None
    background = tuple(int(v) for v in np.median(np.asarray(image.convert("RGB")).reshape(-1, 3)[np.flatnonzero(~ink.ravel())], axis=0))
    return ImageOps.expand(image.convert("RGB").crop(box), 8, fill=background), box


def _detect(image) -> list:
    """The displayed formulas the detector finds on a page image, as (left,
    top, right, bottom) in its pixels, top to bottom: the image letterboxed
    to DETECT_SIZE on its long side, padded grey to a multiple of 32 as
    Ultralytics does; boxes it scores over DETECT_SCORE as displayed; of two
    overlapping by more than DETECT_OVERLAP, the higher scored; of a box
    and those lying mostly (DETECT_NESTED) inside it, the ones inside, and
    the lines of it they leave out (_leftover)."""
    import numpy as np
    from PIL import Image

    detector = _loaded()[3]
    w, h = image.size
    r = DETECT_SIZE / max(w, h)
    nw, nh = round(w * r), round(h * r)
    pw, ph = -nw % 32, -nh % 32
    canvas = Image.new("RGB", (nw + pw, nh + ph), (114, 114, 114))
    canvas.paste(image.convert("RGB").resize((nw, nh), Image.BILINEAR), (pw // 2, ph // 2))
    with _run_lock:
        out = detector.run(None, {"images": np.asarray(canvas, dtype=np.float32).transpose(2, 0, 1)[None] / 255})[0][0].T
    out = out[(out[:, 4:].argmax(1) == DISPLAYED) & (out[:, 4 + DISPLAYED] > DETECT_SCORE)]  # cx, cy, w, h, scores
    boxes = (np.stack([out[:, 0] - out[:, 2] / 2, out[:, 1] - out[:, 3] / 2, out[:, 0] + out[:, 2] / 2,
                       out[:, 1] + out[:, 3] / 2], 1) - [pw // 2, ph // 2, pw // 2, ph // 2]) / r
    order, kept = list(np.argsort(-out[:, 4 + DISPLAYED])), []
    area = lambda b: (b[2] - b[0]) * (b[3] - b[1])
    while order:
        a = boxes[order.pop(0)]
        kept.append(tuple(float(v) for v in a))
        def overlap(b):
            inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
            return inter / (area(a) + area(b) - inter)
        order = [i for i in order if overlap(boxes[i]) <= DETECT_OVERLAP]

    def within(b, a):  # b mostly inside a, a larger box
        inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
        return b is not a and area(b) <= area(a) and inter > DETECT_NESTED * area(b)
    # A box around others reads them again, with whatever lies between and
    # beside them (a table's labels, a figure): the ones inside are kept, and
    # the lines of it above, between and below them are read each on its own
    # (_leftover); beside them, it stays the page's text.
    grey = np.asarray(image.convert("L"), dtype=np.int16)
    boxes = []
    for a in kept:
        inside = [b for b in kept if within(b, a)]
        boxes += _leftover(grey, a, inside) if inside else [a]
    return sorted(boxes, key=lambda b: (b[1], b[0]))


def _found(image, sentences=(), maths=(), blocks=None) -> list:
    """The displayed formulas on a page image, as boxes in its pixels (left,
    top, right, bottom), top to bottom: the layout model's (layout._layout,
    or blocks, its blocks of this image worked out already) and the
    detector's (_detect).

    The detector's in a block the layout takes for a picture by PICTURE are
    left out, as labels in a figure, unless the text layer's math (maths,
    boxes in points) covers SET of it: a formula set on a slide's drawing.
    A layout formula holding two or more of the detector's boxes, as the
    lines of a derivation, or words of sentences (boxes in points, as for
    _reader) that the detector's boxes inside it leave out, a line of text
    beside the formula, gives way to the detector's boxes: the recogniser
    reads the lines one by one better than the block (on 41526's 17 such
    pages, 1 word of the text layer lost against 0, and a denominator).
    Where the two overlap by OVERLAP of either box, the detector's box
    stands when the layout's lie wholly in it and leave a part of it out
    (NESTED), as the lines of an aligned block, or a line drawn with no
    text under it that the layout leaves out, or the two boxes all but
    the same (SAME), as the recogniser learned from the detector's crops;
    else the layout's. A box inside another is left to it.

    On the formula review's 39 pages (bench/layout/review_v3.py) the layout
    had 7 formulas the detector took for text within a line, PowerPoint's
    and Word's among them, and none of the 10 labels in figures, logos and a
    portrait it read; the detector had 3 the layout took for text, one a
    chain of steps in a list. On 41526's 483 math pages the text layer's
    math covered 0.41 to 0.72 of the 3 set formulas in pictures, at most
    0.21 of the 21 labels and figures."""
    from . import layout

    blocks = layout._layout(image) if blocks is None else blocks
    pictures = [box for kind, box, _ in blocks if kind in layout.PICTURES]
    detected = _detect(image)
    sentences, maths = ([tuple(v * DPI / 72 for v in b) for b in boxes] for boxes in (sentences, maths))

    def share(a, b) -> float:  # of box a, how much lies in box b
        inter = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
        return inter / max(1e-9, (a[2] - a[0]) * (a[3] - a[1]))

    def holds(box, b) -> bool:  # b's middle in box
        return box[0] <= (b[0] + b[2]) / 2 <= box[2] and box[1] <= (b[1] + b[3]) / 2 <= box[3]
    found = []
    for kind, f, _ in blocks:
        if kind == "display_formula":
            inside = [d for d in detected if share(d, f) > NESTED]
            if len(inside) >= 2 or inside and any(holds(f, w) and not any(holds(d, w) for d in inside) for w in sentences):
                found += inside
            else:
                found.append(f)
    for b in detected:
        if any(share(b, p) > PICTURE for p in pictures) and sum(share(b, m) for m in maths) < SET:
            continue
        overlapping = [f for f in found if share(b, f) > OVERLAP or share(f, b) > OVERLAP]
        if not overlapping:
            found.append(b)
        elif (all(share(f, b) > NESTED for f in overlapping) and sum(share(b, f) for f in overlapping) < NESTED
              or len(overlapping) == 1 and min(share(b, overlapping[0]), share(overlapping[0], b)) > SAME):
            found = [f for f in found if f not in overlapping] + [b]
    # a box inside another, as the layout's inner box of a formula it also boxed whole, is read with it
    found = [b for b in found if not any(f != b and share(b, f) > NESTED and share(f, b) <= NESTED for f in found)]
    return sorted(found, key=lambda b: (b[1], b[0]))


def _leftover(grey, box: tuple, inside: list) -> list:
    """The lines of ink in a detector's box (pixels) on rows none of the boxes
    inside it reach, nor come within REACH of (_grown would take them in),
    as boxes the box's width: lines of a formula's ink a gap of LINE_GAP
    rows or more apart."""
    import numpy as np

    x0, y0, x1, y1 = (round(v) for v in box)
    rows = np.ones(max(0, y1 - y0), dtype=bool)
    for b in inside:
        rows[max(0, round(b[1]) - REACH - y0):max(0, round(b[3]) + REACH - y0)] = False
    strip = grey[max(0, y0):y1, max(0, x0):x1]
    if not strip.size:
        return []
    ink = (np.abs(strip - float(np.median(grey))) > 40).any(1) & rows[:len(strip)]
    lines, start, last = [], None, None
    for y in np.flatnonzero(ink):
        if start is not None and y - last > LINE_GAP:
            lines.append((start, last + 1))
            start = None
        start, last = y if start is None else start, y
    if start is not None:
        lines.append((start, last + 1))
    top = max(0, y0)
    return [(box[0], float(top + a), box[2], float(top + b)) for a, b in lines if b - a >= LINE_HEIGHT]


def _grown(grey, box: tuple, background: float) -> tuple:
    """box (pixels, (left, top, right, bottom)) pushed out a pixel at a time
    on each side whose next line of pixels has ink, REACH pixels at most: the
    detector's box can cut the top of a numerator or a script. grey is the
    page in grey; ink is 40 or more from the background's grey."""
    import numpy as np

    h, w = grey.shape
    x0, y0, x1, y1 = max(0, box[0]), max(0, box[1]), min(w, box[2]), min(h, box[3])
    ink = lambda strip: bool((np.abs(strip - background) > 40).any())
    for _ in range(REACH):
        grew = False
        if y0 > 0 and ink(grey[y0 - 1, x0:x1]):
            y0, grew = y0 - 1, True
        if y1 < h and ink(grey[y1, x0:x1]):
            y1, grew = y1 + 1, True
        if x0 > 0 and ink(grey[y0:y1, x0 - 1]):
            x0, grew = x0 - 1, True
        if x1 < w and ink(grey[y0:y1, x1]):
            x1, grew = x1 + 1, True
        if not grew:
            break
    return x0, y0, x1, y1


def _on_figure(box: tuple, figures) -> bool:
    """Whether a detector's box (points, (left, top, right, bottom)) is a
    figure: the boxes of the figure paths (pdfmath._figure_shape) that lie
    wholly inside it cover more than FIGURE_SHARE of it. The detector takes a
    diagram with labels for a formula, and its reading of one is garbage; an
    arrow drawn across a formula reaches outside its box, and a path smaller
    than a letter (FIGURE_MIN) is a symbol drawn as an outline, as a ∨, or
    an arrowhead. On the course pages' TeX PDFs, figures covered 0.13 to
    0.74 of their box, formulas 0.07 at most; pdfmath gives figures for
    those alone, as Office's formulas can be drawn as outlines, pen notes
    too, and cover as much."""
    import numpy as np

    x0, y0, x1, y1 = box
    covered = np.zeros((max(1, round(y1 - y0)), max(1, round(x1 - x0))), bool)
    for left, top, right, bottom in figures:
        if x0 - 3 <= left and y0 - 3 <= top and right <= x1 + 3 and bottom <= y1 + 3 \
                and max(right - left, bottom - top) >= FIGURE_MIN:
            covered[max(0, round(top - y0)):round(bottom - y0) + 1, max(0, round(left - x0)):round(right - x0) + 1] = True
    return covered.mean() > FIGURE_SHARE


def _reader(pdf: Path, page: int, figures=(), blocks=None):
    """For _rebuild_page: a function giving the page's displayed formulas
    as (box in points as (left, top, right, bottom), LaTeX): found by the
    layout and the detector on the page rendered at DPI, told apart by the text layer's sentences and math (maths, boxes in points) (_found), less those on a figure (_on_figure,
    figures being the page's figure paths' boxes in points), each box grown to its ink (_grown),
    blocks being the page's layout if worked out already (_found),
    the words of sentences given (boxes in points) that lie mostly above or
    below the detector's box, as the line above a formula on a slide that
    the box cuts into, painted out of it, and read, as cut and, when that gives nothing that holds together
    (_balanced), once more with its edges cleaned (_cleaned). A formula it
    cannot read is left out, so the rebuild's text stands there. Worked out
    once, when first asked; None when the model is off."""
    if _loaded() is None:
        return None
    done = []

    def read(sentences=(), maths=()) -> list:
        import numpy as np
        from PIL import Image, ImageDraw, ImageStat

        if done:
            return done[0]
        found = []
        try:
            with tempfile.TemporaryDirectory() as tmp:
                # PPM, not PNG: the same pixels, without the compression that took 85% of the time
                subprocess.run(["pdftoppm", "-r", str(DPI), "-f", str(page), "-l", str(page),
                                "-singlefile", str(pdf), str(Path(tmp) / "page")],
                               capture_output=True, check=True, timeout=60)
                image = Image.open(Path(tmp) / "page.ppm").convert("RGB")
            grey = np.asarray(image.convert("L"), dtype=np.int16)
            background = float(np.median(grey))  # the page's: mostly paper
            for box in _found(image, sentences, maths, blocks):
                if _on_figure(tuple(v * 72 / DPI for v in box), figures):
                    continue
                x0, y0, x1, y1 = _grown(grey, tuple(round(v) for v in box), background)
                left, top = max(0, x0 - 4), max(0, y0 - 4)
                crop = image.crop((left, top, min(image.width, x1 + 4), min(image.height, y1 + 4)))
                draw = ImageDraw.Draw(crop)
                for b in sentences:  # the middle of its height, where a line's ink is, in its median colour
                    b = [round(v * DPI / 72) for v in (b[0], b[1] + 0.1 * (b[3] - b[1]), b[2], b[3] - 0.1 * (b[3] - b[1]))]
                    if min(b[3], box[3]) - max(b[1], box[1]) >= 0.75 * (b[3] - b[1]):
                        continue  # on the formula's own rows, however wide: its words, as for, and, an equation number
                    b = (max(0, b[0] - left), max(0, b[1] - top), min(crop.width, b[2] - left), min(crop.height, b[3] - top))
                    if b[0] < b[2] and b[1] < b[3]:
                        draw.rectangle(b, fill=tuple(round(v) for v in ImageStat.Stat(crop.crop(b)).median))
                # As cut, less the lines of text it cut into, is best (the benchmark's 98 crops: 94%
                # right, against 76% squared up); a crop it reads nothing sensible from gets one more
                # go, its edges cleaned harder (_cleaned).
                # the number goes on past the box when there is ink in the next 5 columns: a gap between glyphs is less
                crop, number = _numbered(crop, not (np.abs(grey[y0:y1, x1:x1 + 5] - background) > 40).any())
                for attempt in (_trimmed(crop), _cleaned(crop)):
                    if attempt and (latex := _cached(attempt[0])) and (latex := _balanced(_tidy(latex))):
                        if number and (tag := _cached(number)) and (tag := _balanced(_tidy(tag))):
                            latex += r"\qquad " + tag
                        # the box of what was read: lines a try cut off stay the rebuild's, not this formula's
                        a, b, c, d = attempt[1]
                        kept = (max(x0, left + a), max(y0, top + b), min(x1, left + c), min(y1, top + d))
                        found.append((tuple(v * 72 / DPI for v in kept), latex))
                        break
        except Exception as e:  # a page pdftoppm cannot render, or a model run that fails: what was read stands
            _failed.append((pdf.name, page, f"{type(e).__name__}: {e}"))
        done.append(found)
        return found

    return read
