"""PDF pages: fonts, TeX glyph maps, formulas written out and figures."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zlib
from xml.etree import ElementTree as ET
from collections import Counter
from html import unescape
from pathlib import Path

from .formulas import _reader
from .textocr import read as _scan_lines
from .text import PIECES, _pdf_text


# $$ in a page's own text, as an unreadable font's glyphs can give, set apart ($ $), so
# only a formula read from the page's image (_read_formulas) stands between $$ and $$
DOLLARS = re.compile(r"\$(?=\$)")


def _numbered_pages(text: str, marks: dict | None = None, rebuilt: dict | None = None) -> list[str]:
    """pdftotext's output, a page each, headed [Page n] and with what
    _page_marks found on it, as [Page n, has images, drawing, math, unreadable
    symbols], and its figures marked (_with_figure). pdftotext ends every page with a form feed, which says nothing to
    a reader. Only the last one goes: the ones before it may close blank pages,
    which still count."""
    pages = [DOLLARS.sub("$ ", page) for page in text.removesuffix("\f").split("\f")]
    for n, page in (rebuilt or {}).items():  # math pages with their formulas written out
        if 0 < int(n) <= len(pages):
            pages[int(n) - 1] = page
    on = {}
    for kind, label in (("images", "images"), ("drawing", "drawing"), ("math", "math"),
                        ("symbols", "unreadable symbols"), ("scanned", "no text layer, read by OCR")):
        for n in (marks or {}).get(kind, ()):
            on.setdefault(n, []).append(label)
    for n, hidden in (marks or {}).get("hidden", ()):  # _hidden_text: left out, said so
        if 0 < n <= len(pages):
            # pdftotext -layout pads words with runs of spaces and may wrap the
            # sentence, so its words match with any white space between them;
            # a line that held only them goes whole.
            words = r"\s+".join(map(re.escape, hidden.split()))
            page, whole = re.subn(rf"(?m)^[ \t]*{words}[ \t]*(?:\n|\Z)", "", pages[n - 1])
            pages[n - 1], inline = re.subn(words, "", page)
            label = "hidden text left out" if whole or inline else "hidden text it could not take out"
            if label not in on.get(n, []):
                on.setdefault(n, []).append(label)
    for n, name, caption, file, *_ in (marks or {}).get("figures", ()):
        if 0 < n <= len(pages) and f"[{name}: {file}]" not in pages[n - 1]:  # a scan's text has it in place
            pages[n - 1] = _with_figure(pages[n - 1], name, caption, file)
    return [
        f"[Page {n}{', has ' + ', '.join(on[n]) if n in on else ''}]\n{page.strip(chr(10))}"
        for n, page in enumerate(pages, 1)
    ]


def _with_figure(page: str, name: str, caption: str, picture: str) -> str:
    """A page's text with a figure marked as [name: picture], its file in the
    folder beside the PDF (FIGURES), on its own line
    before the line its caption starts on, when the text has the caption's
    first words (CAPTION_WORDS of them, at least); otherwise last, with the
    caption, as a scan's, whose text the layout's caption box may cut across."""
    first = caption.split()[:6]
    if len(first) >= CAPTION_WORDS and (found := re.search(r"(?m)^.*?" + r"\s+".join(map(re.escape, first)), page)):
        return f"{page[:found.start()]}[{name}: {picture}]\n{page[found.start():]}"
    return f"{page.rstrip(chr(10))}\n[{name}: {picture}{f' — {caption}' if caption else ''}]"


PAD = 12  # pixels round a figure's box, cut out with it: the layout's box can cut an axis's label (_figure_pages)
CAPTION_WORDS = 3  # a shorter caption, as "Figure 3", can be a sentence's too: the marker goes last (_with_figure)


def _poppler(*args, timeout: int = 120) -> str:
    """A poppler tool's output, or empty when it is missing, fails or hangs."""
    try:
        done = subprocess.run(
            [str(a) for a in args], capture_output=True, encoding="utf-8",
            errors="replace", timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    return done.stdout if done.returncode == 0 else ""


def _page_marks(path: Path, step=lambda: None) -> dict:
    """What a PDF's pages hold that its text loses, as page numbers under
    images, drawing, math and symbols (text in a font with no usable character
    map, see _unmapped_fonts), and its figures (_figure_pages). Worked out when a course downloads and kept in
    its record, since the drawing pass takes seconds on a long PDF. A poppler
    tool that is missing leaves its kind out. The math pages' formulas are
    rebuilt on the way (_write_math_text), from the same poppler output.
    None found when the analysis fails: one odd PDF must not fail a course.
    step() is called as each math page is done (_math_count counts them)."""
    try:
        return _marks(path, step)
    except Exception:  # best effort: what is lost is page headings, not the file
        return {}


def _math_count(path: Path) -> int:
    """How many pages _page_marks will read formulas on in a PDF, for its
    progress: its math pages and its scans, and every page once more when
    the layout model looks for its figures (_figure_pages)."""
    from . import layout

    try:
        math, pages = _math_pages(_poppler("pdftohtml", "-enc", "UTF-8", "-xml", "-i", "-stdout", "-q", path))
        return len(math | _scanned(path, _picture_pages(_poppler("pdfimages", "-list", path, timeout=60), pages))) \
            + (pages if layout._loaded() is not None else 0)
    except Exception:  # as _page_marks: an odd PDF counts none
        return 0


SCAN_TEXT = 30  # characters, at most, of text on a page taken for a scan: a page number, a stamp


def _scanned(path: Path, images: set) -> set[int]:
    """The pages with a picture (_picture_pages) and next to no text: a scan
    or a photo of pages, with no text layer, whose displayed formulas
    _write_math_text reads all the same. None when pdftotext is missing."""
    raw = _poppler("pdftotext", "-enc", "UTF-8", "-q", path, "-")  # a form feed a page; "" when it failed
    plain = raw.removesuffix("\f").split("\f")
    return {n for n in images if n <= len(plain) and len(re.sub(r"\s", "", plain[n - 1])) < SCAN_TEXT} if raw else set()


def _from_tex(path: Path) -> bool:
    """Whether TeX made the PDF, so formulas._on_figure can tell its figures from its formulas."""
    return bool(re.search(r"^(Producer|Creator):.*(TeX|xdvipdfmx)", _poppler("pdfinfo", path), re.M))


def _marks(path: Path, step=lambda: None) -> dict:
    xml = _poppler("pdftohtml", "-enc", "UTF-8", "-xml", "-i", "-stdout", "-q", path)
    math, pages = _math_pages(xml)
    with tempfile.TemporaryDirectory() as tmp:
        svg = Path(tmp) / "pages.svg"
        _poppler("pdftocairo", "-svg", path, svg)
        drawing, rules, width, delimiters, figures = _drawing_pages(svg) if svg.exists() else (set(), [], 0.0, [], [])
    images = _picture_pages(_poppler("pdfimages", "-list", path, timeout=60), pages)
    scans = _scanned(path, images)
    words = _word_boxes(_poppler("pdftotext", "-enc", "UTF-8", "-bbox", path, "-"))
    try:
        shown, layouts, placed = _figure_pages(path, pages, words, step)
    except Exception:  # as _page_marks: no figures marked, the rest still counts
        shown, layouts, placed = [], {}, {}
    # A page whose layout has a displayed formula is a math page too: one set
    # in a picture, or in a font no math font names, which _math_pages misses.
    math |= {n for n, blocks in layouts.items() if any(kind == "display_formula" for kind, *_ in blocks)} - scans
    # Only TeX draws every formula as text: Word's and PowerPoint's, through Distiller,
    # can come out as outlines, which _on_figure would take for a figure.
    if not _from_tex(path):
        figures = []
    try:
        _write_math_text(path, xml, math, rules, width, delimiters, words, figures, step, scans, layouts, placed)
    except OSError:  # no rebuilt math beside the PDF; its marks still count
        pass
    try:
        symbols = _font_pages(xml, _unmapped_fonts(path.read_bytes()))
    except OSError:
        symbols = set()
    marks = {kind: sorted(found) for kind, found in
             (("images", images), ("drawing", drawing), ("math", math), ("symbols", symbols),
              ("scanned", scans)) if found}
    if hidden := _hidden_text(xml):
        marks["hidden"] = hidden
    if shown:
        marks["figures"] = shown
    return marks


def _figure_pages(path: Path, pages: int, words: list, step=lambda: None) -> tuple[list, dict, dict]:
    """The figures of a PDF's pages (layout._figures), each cut out of its
    page's image at formulas.DPI into a JPEG in the folder beside the PDF
    (FIGURES), made afresh: as [page, name, caption, file, box], the box
    [left, top, right, bottom] as fractions of the page, for show_pdf's
    viewer (figures saved before it have none), the caption as
    the text layer has it (words, _word_boxes's), or as textocr reads it off
    the image when the layer has none of it there; each page's layout
    (layout._layout) by page number, so _write_math_text does not work it out
    again; and each page's figures as (box in points, marker), for a scan's
    text (_scan_text). None when the layout model is off. step() is called
    after each page."""
    from PIL import Image

    from . import layout, textocr
    from .formulas import DPI

    folder = path.with_name(path.name + FIGURES)
    shutil.rmtree(folder, ignore_errors=True)
    found, layouts, placed = [], {}, {}
    if not pages or layout._loaded() is None:
        return found, layouts, placed
    inside = lambda b, box: box[0] <= (b[0] + b[2]) / 2 <= box[2] and box[1] <= (b[1] + b[3]) / 2 <= box[3]
    with tempfile.TemporaryDirectory() as tmp:
        for n in range(1, pages + 1):
            try:
                subprocess.run(["pdftoppm", "-r", str(DPI), "-f", str(n), "-l", str(n), "-singlefile",
                                str(path), str(Path(tmp) / "page")], capture_output=True, check=True, timeout=60)
                image = Image.open(Path(tmp) / "page.ppm").convert("RGB")
            except (OSError, subprocess.SubprocessError):  # a page pdftoppm cannot render has no figures marked
                step()
                continue
            layouts[n] = blocks = layout._layout(image)
            boxes = [(*(v * DPI / 72 for v in b[:4]), b[4]) for b in (words[n - 1][1] if n <= len(words) else ())]
            for i, (name, box, caption) in enumerate(layout._figures(blocks, image.size, boxes), 1):
                folder.mkdir(exist_ok=True)
                file = f"p{n}-{i}.jpg"
                image.crop((max(0, round(box[0]) - PAD), max(0, round(box[1]) - PAD),
                            min(image.width, round(box[2]) + PAD), min(image.height, round(box[3]) + PAD))
                           ).save(folder / file, quality=85)
                text = " ".join(b[4] for b in boxes if caption and inside(b, caption))
                if caption and not text:  # set in a picture, or on a scan: read off the image
                    text = textocr.read_box(image, caption)
                found.append([n, name, text, file, [min(1, max(0, round(v / s, 4))) for v, s in zip(box, image.size * 2)]])
                placed.setdefault(n, []).append((tuple(v * 72 / DPI for v in box), f"[{name}: {file}]"))
            step()
    return found, layouts, placed


def _hidden_text(xml: str) -> list:
    """Text set at size 0, which no reader sees, as [page, text] pairs from
    pdftohtml's XML. Left out of what the tools give, as a course's trap
    for AI help or a planted instruction would otherwise read as part of
    the page."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return []
    return [[int(page.get("number")), text]
            for page in root.iter("page") for t in page.iter("text")
            # a sentence, not a stray digit: taken out wherever it occurs
            if t.get("height") == "0" and len(text := "".join(t.itertext()).strip()) >= 20]


# TeX's fonts as pdfTeX embeds them draw the right shapes but tell text tools
# the wrong characters. Each font carries a ToUnicode map from its codes to
# Unicode, and pdfTeX's leaves out what Unicode has no plain letter for: the
# big-operator font's sum is code X, the symbol font's calligraphic N is N,
# the \big delimiters are control characters. pdftotext then writes the code
# itself. _tex_maps completes those maps, by font and code.
OMX = {  # TeX's big operators and delimiters, CMEX
    **dict(zip(map(chr, range(32)), "()[]⌊⌋⌈⌉{}⟨⟩|‖/\\()()[]⌊⌋⌈⌉{}⟨⟩/\\")),
    **dict(zip(" !\"#$%&'()*+,-./", "()[]⌊⌋⌈⌉{}⟨⟩/\\/\\")),
    **dict(zip("0123456789:;<=>?@ABCDE", "⎛⎞⎡⎤⎣⎦⎢⎥⎧⎫⎩⎭⎨⎬⎪⏐⎝⎠⎜⎟⟨⟩")),
    **dict(zip("FGHIJKLMNOPQRSTUVWXYZ[\\]^_`a", "⨆⨆∮∮⨀⨀⨁⨁⨂⨂∑∏∫⋃⋂⨄⋀⋁∑∏∫⋃⋂⨄⋀⋁∐∐")),
    **dict(zip("hijklmnopqrst", "[]⌊⌋⌈⌉{}√√√√⎷")),
}
CAPITALS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
TEX_GLYPHS = (  # by font name: what its codes stand for
    (re.compile(r"CMEX\d|LMMathExtension"), OMX),  # Latin Modern's math fonts code alike
    (re.compile(r"CMB?SY\d|LMMathSymbols"), dict(zip(CAPITALS, "𝒜ℬ𝒞𝒟ℰℱ𝒢ℋℐ𝒥𝒦ℒℳ𝒩𝒪𝒫𝒬ℛ𝒮𝒯𝒰𝒱𝒲𝒳𝒴𝒵"))),
    (re.compile(r"MSBM\d"), dict(zip(CAPITALS, "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ"))),
)
# Word and PowerPoint's Cambria Math maps tell the same kind of lie about its
# n-ary products and sums: a displayed ∏ is the Sinhala sign ෑ, an inline one
# ς, a displayed ∑ ෍ and an inline one σ. _tex_maps swaps them back, by glyph
# where it knows the font's glyph order (OFFICE_GLYPHS), else by character.
# shortcut: in a Cambria Math of another glyph order, an upright σ or ς reads
# as ∑ or ∏; the downloads' Office PDFs all have the known order.
CAMBRIA = re.compile(r"CambriaMath")
OFFICE_NARY = {"ෑ": "∏", "ς": "∏", "෍": "∑", "σ": "∑"}


def _run(first: int, chars: str) -> dict:
    return dict(zip(range(first, first + len(chars)), chars))


# Cambria Math's glyphs by number, as Word and PowerPoint embed it (code =
# glyph, Identity-H). Their maps leave out the smaller shapes they set
# scripts in (OpenType ssty: x_i's i is glyph 3036, not 𝑖's 1861), so
# pdftotext drops every sub- and superscript. The glyph order is the font's
# own (6.98 and 6.99): each run checked against the shapes, and against the
# maps of other downloads where theirs name the glyph. _tex_maps adds what a
# map leaves out, once the map agrees with this one where both name a glyph.
ITALIC_CAPS = "".join(chr(0x1D434 + i) for i in range(26))
ITALIC_SMALL = "".join("ℎ" if i == 7 else chr(0x1D44E + i) for i in range(26))  # Unicode's italic h is ℎ
# 𝛼 to 𝜌, then 𝜎 before 𝜍, as the font has them, then 𝜏 to 𝜛
ITALIC_GREEK = "".join(map(chr, [*range(0x1D6FC, 0x1D70D), 0x1D70E, 0x1D70D, *range(0x1D70F, 0x1D71C)]))
OFFICE_GLYPHS = {
    **_run(882, "0123456789"), **_run(1827, ITALIC_CAPS), **_run(1853, ITALIC_SMALL), **_run(2009, ITALIC_GREEK),
    # script size
    **_run(2868, "0123456789+−="), **_run(2885, CAPITALS), **_run(2911, CAPITALS.lower()),
    **_run(2937, "ΑΒΓΔΕΖΗΘΙΚΛΜΝΞΟΠΡΣΤΥΦΧΨΩ"), **_run(3002, ITALIC_CAPS), **_run(3028, ITALIC_SMALL),
    **_run(3080, ITALIC_GREEK),
    # script-script size
    **_run(3116, "0123456789+−"), **_run(3250, ITALIC_CAPS), **_run(3276, ITALIC_SMALL),
    # signs, and brackets, roots and integrals in their larger sizes
    17: "N", 958: "√", 1436: "⇒", 1499: "∗", 1516: "∫", 2998: "∞", 4593: "′",
    **_run(3397, "+−±"), **_run(3404, "=≠≈<>≤≥"), 3415: "/", 3417: "/", **_run(3435, "((("), **_run(3439, ")))"),
    3493: "√", 3495: "√", 3496: "√", 3505: "∫",
    **_run(4666, "(){}[]()"), 4678: "(", 4679: ")", 4682: "{", 4684: "(", 4685: ")",
}
# What Office's maps say wrong, by glyph: the n-ary signs (OFFICE_NARY), and an
# upright σ an earlier swap by character made a ∑.
OFFICE_FIXED = {592: "σ", 962: "∏", 963: "∑", 3533: "∑", 3537: "∏"}
OFFICE_GLYPHS |= OFFICE_FIXED
# TeX's big delimiters by glyph name, for a CMEX font embedded without a
# ToUnicode map, whose names (parenleftBigg) pdftotext cannot read.
CMEX_NAMES = {"parenleft": "(", "parenright": ")", "bracketleft": "[", "bracketright": "]", "braceleft": "{",
              "braceright": "}", "floorleft": "⌊", "floorright": "⌋", "ceilingleft": "⌈", "ceilingright": "⌉",
              "angbracketleft": "⟨", "angbracketright": "⟩", "slash": "/", "backslash": "\\", "radical": "√",
              "summation": "∑", "product": "∏", "integral": "∫"}


PDF_OBJECT = re.compile(rb"(?<!\d)(\d+)\s+\d+\s+obj\b")
HEX = re.compile(rb"<([0-9A-Fa-f]*)>")


def _pdf_objects(data: bytes) -> dict:
    """A PDF's objects by number, each as the bytes between obj and endobj,
    those packed in object streams included. The last definition of a number
    is the live one."""
    objects = {}
    for m in PDF_OBJECT.finditer(data):
        end = data.find(b"endobj", m.end())
        start = data.find(b"stream", m.end(), end)
        length = start > 0 and re.search(rb"/Length\s+(\d+)(?!\s+\d+\s+R)", data[m.end():start])
        if length:  # a stream's bytes may hold "endobj"
            end = data.find(b"endobj", start + int(length.group(1)))
        objects[int(m.group(1))] = data[m.end():end]
    for body in list(objects.values()):
        if not re.search(rb"/Type\s*/ObjStm", body) or (raw := _pdf_stream(body)) is None:
            continue
        try:
            first = int(re.search(rb"/First\s+(\d+)", body).group(1))
            head = list(map(int, raw[:first].split()))
        except (AttributeError, ValueError):
            continue
        places = [(head[i], first + head[i + 1]) for i in range(0, len(head) - 1, 2)]
        for (num, at), (_, nxt) in zip(places, places[1:] + [(0, len(raw))]):
            objects.setdefault(num, raw[at:nxt])
    return objects


def _pdf_stream(body: bytes) -> bytes | None:
    """An object's stream, inflated; None for one in another filter."""
    at = body.find(b"stream")
    if at < 0:
        return None
    raw = body[at + 6:body.rfind(b"endstream")].removeprefix(b"\r").removeprefix(b"\n")
    if b"/Filter" not in body[:at]:
        return raw
    if not re.search(rb"/Filter\s*\[?\s*/FlateDecode\s*\]?", body[:at]):
        return None
    try:
        return zlib.decompressobj().decompress(raw)
    except zlib.error:
        return None


def _utf16(hex_digits: bytes) -> str:
    try:
        return bytes.fromhex(hex_digits.decode()).decode("utf-16-be", "replace")
    except ValueError:  # an odd number of digits: a broken map, read as broken text is
        return "\ufffd"


def _cmap_entries(cmap: bytes) -> dict:
    """A ToUnicode map's one-byte codes and what they stand for."""
    entries = {}
    for block in re.findall(rb"beginbfchar(.*?)endbfchar", cmap, re.S):
        for code, uni in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]*)>", block):
            entries[int(code, 16)] = _utf16(uni)
    for block in re.findall(rb"beginbfrange(.*?)endbfrange", cmap, re.S):
        for lo, hi, to in re.findall(rb"<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*(<[0-9A-Fa-f]*>|\[[^\]]*\])", block):
            lo, hi = int(lo, 16), int(hi, 16)
            if to.startswith(b"["):
                entries.update((lo + i, _utf16(u)) for i, u in enumerate(HEX.findall(to)))
            elif len(start := _utf16(to[1:-1])) == 1:
                entries.update((code, chr(ord(start) + code - lo)) for code in range(lo, hi + 1))
    return entries


def _cmap(entries: dict, width: int = 1) -> bytes:
    """A ToUnicode map of codes width bytes long (2 for a CID font's)."""
    lines = [b"/CIDInit /ProcSet findresource begin", b"12 dict begin", b"begincmap",
             b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def",
             b"/CMapName /Adobe-Identity-UCS def", b"/CMapType 2 def",
             b"1 begincodespacerange", b"<%s> <%s>" % (b"00" * width, b"FF" * width), b"endcodespacerange"]
    items = sorted(entries.items())
    for i in range(0, len(items), 100):  # a bfchar block holds at most 100
        lines.append(b"%d beginbfchar" % len(items[i:i + 100]))
        lines += [b"<%0*X> <%s>" % (2 * width, code, uni.encode("utf-16-be").hex().upper().encode())
                  for code, uni in items[i:i + 100]]
        lines.append(b"endbfchar")
    lines += [b"endcmap", b"CMapName currentdict /CMap defineresource pop", b"end", b"end"]
    return b"\n".join(lines) + b"\n"


def _tex_maps(data: bytes) -> bytes:
    """A PDF with the ToUnicode maps of TeX's CMEX, CMSY and MSBM fonts
    completed from TEX_GLYPHS and PIECES, and Cambria Math's ∏ and ∑ put
    right (OFFICE_NARY), added as an incremental update: the
    new maps go after the file's last byte, under the same object numbers, so
    nothing drawn changes and the original bytes stay as they were, ahead of
    OWN_UPDATE, where a later version can cut back to them (_original). The PDF
    unchanged when it has no such map to complete, is encrypted or signed (an
    update would show as tampering), or cannot be read this way. A completed
    PDF comes back unchanged, so a second pass adds nothing."""
    try:
        at = int(re.findall(rb"startxref\s+(\d+)", data[-2048:])[-1])
    except IndexError:
        return data
    end = data.find(b"stream", at) if data[at:at + 4] != b"xref" else data.find(b">>", data.find(b"trailer", at))
    trailer = data[at:end + 2]
    if b"/Encrypt" in trailer or b"/ByteRange" in data or not (size := re.search(rb"/Size\s+(\d+)", trailer)):
        return data
    objects, kinds, unmapped = _pdf_objects(data), {}, {}
    for num, body in objects.items():
        name = re.search(rb"/Type\s*/Font.*?/BaseFont\s*/([^\s/<>\[\]()]+)|/BaseFont\s*/([^\s/<>\[\]()]+).*?/Type\s*/Font", body, re.S)
        ref = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", body)
        font = (name.group(1) or name.group(2)).decode("latin-1") if name else ""
        if name and not ref and TEX_EXTENSION.search(font) and re.search(rb"/Subtype\s*/Type1", body):
            unmapped[num] = body  # a CMEX font with no map at all: _cmex_map
        if name and ref:
            # Cambria Math, also when a PDF maker named it plain Cambria; the
            # glyph table only where code is glyph (Identity-H)
            office = ((CAMBRIA, OFFICE_NARY), (re.compile("Cambria"), OFFICE_GLYPHS)) if b"/Identity-H" in body else ()
            for pattern, table in TEX_GLYPHS + office + ((CAMBRIA, OFFICE_NARY),):
                if pattern.search(font):
                    kinds.setdefault(int(ref.group(1)), set()).add(id(table))
                    break
    tables = {id(table): table for _, table in TEX_GLYPHS}
    maps = {}
    for num, (kind, *more) in ((n, tuple(k)) for n, k in kinds.items()):
        if more or num not in objects or (cmap := _pdf_stream(objects[num])) is None:
            continue  # shared by fonts of different kinds, or unreadable
        entries = given = _cmap_entries(cmap)
        if kind in (id(OFFICE_NARY), id(OFFICE_GLYPHS)):  # by what the map says, not by code
            # PowerPoint maps each letter past U+FFFF (𝜋, 𝐴, Cambria Math's italics) to it
            # twice, so every text tool reads 𝜋𝜋: one is the letter
            entries = {code: uni[0] if len(uni) == 2 and uni[0] == uni[1] and ord(uni[0]) > 0xFFFF else uni
                       for code, uni in entries.items()}
            named = [code for code in entries if code in OFFICE_GLYPHS and code not in OFFICE_FIXED]
            if len(named) >= 3 and all(entries[code] == OFFICE_GLYPHS[code] for code in named):
                # Cambria Math by its glyph order: what the map leaves out, and what it says wrong
                done = OFFICE_GLYPHS | entries | OFFICE_FIXED
            elif kind == id(OFFICE_NARY):
                done = {code: OFFICE_NARY.get(uni, uni) for code, uni in entries.items()}
            else:
                done = entries  # another Cambria, a text face: its σ is a σ
        else:
            done = _completed(entries, tables[kind])
        if done != given:
            space = re.search(rb"begincodespacerange\s*<([0-9A-Fa-f]+)>", cmap)
            maps[num] = _cmap(done, len(space.group(1)) // 2 if space else 1)
    # A CMEX font with no map gets one, as a new object its font now names.
    fonts, last = {}, int(size.group(1))
    for num, body in unmapped.items():
        if (cmap := _cmex_map(body, objects)):
            maps[last] = cmap
            fonts[num] = body.strip().replace(b"<<", b"<</ToUnicode %d 0 R" % last, 1)
            last += 1
    if not maps:
        return data
    update, places = bytearray(OWN_UPDATE), {}
    for num, cmap in sorted(maps.items()):
        packed = zlib.compress(cmap)
        places[num] = len(data) + len(update)
        update += b"%d 0 obj\n<< /Length %d /Filter /FlateDecode >>\nstream\n%s\nendstream\nendobj\n" % (
            num, len(packed), packed)
    for num, body in sorted(fonts.items()):
        places[num] = len(data) + len(update)
        update += b"%d 0 obj\n%s\nendobj\n" % (num, body)
    xref = len(data) + len(update)
    update += b"xref\n0 1\n0000000000 65535 f \n"
    update += b"".join(b"%d 1\n%010d 00000 n \n" % (num, place) for num, place in sorted(places.items()))
    keep = b" ".join(m.group(0) for key in (rb"/Root\s+\d+\s+\d+\s+R", rb"/Info\s+\d+\s+\d+\s+R", rb"/ID\s*\[[^\]]*\]")
                     if (m := re.search(key, trailer)))
    update += b"trailer\n<< /Size %d %s /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (last, keep, at, xref)
    return data + bytes(update)


def _completed(entries: dict, table: dict) -> dict:
    """A TeX font's map with what table says its codes stand for, where the
    map has a code missing, as its own letter or as a private-use piece."""
    done = dict(entries)
    for code, symbol in ((ord(c), s) for c, s in table.items()):
        if entries.get(code, chr(code)) == chr(code) or entries[code] in PIECES:
            done[code] = symbol
    done.update([(code, PIECES[uni]) for code, uni in done.items() if uni in PIECES])
    return done


def _cmex_map(body: bytes, objects: dict) -> bytes | None:
    """A ToUnicode map for a CMEX font embedded without one: each code it has
    a glyph for, by the glyph's name where its encoding gives one
    (parenleftBigg is a big "("), else by TeX's own code (OMX). None when it
    names none."""
    first = re.search(rb"/FirstChar\s+(\d+)", body)
    widths = re.search(rb"/Widths\s*(\[[^\]]*\]|(\d+)\s+\d+\s+R)", body)
    if not (first and widths):
        return None
    listed = objects.get(int(widths.group(2)), b"") if widths.group(2) else widths.group(1)
    codes = [int(first.group(1)) + i for i, w in enumerate(re.findall(rb"-?\d+(?:\.\d+)?", listed)) if float(w) > 0]
    encoding = re.search(rb"/Encoding\s*(\d+)\s+\d+\s+R|/Encoding\s*(<<.*?>>|/\w+)", body, re.S)
    encoding = (objects.get(int(encoding.group(1)), b"") if encoding.group(1) else encoding.group(2)) if encoding else None
    differences = re.search(rb"/Differences\s*\[(.*?)\]", encoding or b"", re.S)
    names, code = {}, 0
    for number, name in re.findall(rb"(\d+)|/([^\s/\[\]<>()]+)", differences.group(1) if differences else b""):
        if number:
            code = int(number)
        else:
            names[code], code = name.decode("latin-1"), code + 1
    done = {}
    for code in codes:
        if code in names:
            symbol = CMEX_NAMES.get(re.sub(r"(big|Big|bigg|Bigg)$", "", names[code]))
        else:  # TeX's own code, unless the encoding moved the font's glyphs elsewhere
            symbol = OMX.get(chr(code)) if encoding is None else None
        if symbol:
            done[code] = symbol
    # as _tex_maps completes a map it has, so a second pass changes nothing
    return _cmap(_completed(done, OMX)) if done else None


def _unmapped_fonts(data: bytes) -> set[str]:
    """The fonts of a PDF whose ToUnicode map names under half of the
    characters they have glyphs for, as PowerPoint for the Mac embeds Cambria
    Math: text tools then write their codes, so L^Σ_{CPA−0} reads L^8_{6!7$0}.
    Its glyphs carry no names to recover them by. Simple fonts only, by name,
    and only those with no /Encoding: with one, text tools fall back on it and
    read a text font right."""
    objects, found = _pdf_objects(data), set()
    for body in objects.values():
        name = re.search(rb"/BaseFont\s*/([^\s/<>\[\]()]+)", body)
        ref = re.search(rb"/ToUnicode\s+(\d+)\s+\d+\s+R", body)
        first = re.search(rb"/FirstChar\s+(\d+)", body)
        widths = re.search(rb"/Widths\s*(\[[^\]]*\]|(\d+)\s+\d+\s+R)", body)
        if not (name and ref and first and widths and b"/Font" in body) or b"/Encoding" in body:
            continue
        listed = objects.get(int(widths.group(2)), b"") if widths.group(2) else widths.group(1)
        codes = {int(first.group(1)) + i for i, w in enumerate(re.findall(rb"-?\d+(?:\.\d+)?", listed))
                 if float(w) > 0} - {32}
        cmap = _pdf_stream(objects.get(int(ref.group(1)), b""))
        if len(codes) >= 4 and cmap is not None and 2 * len(codes & set(_cmap_entries(cmap))) < len(codes):
            found.add(name.group(1).decode("latin-1"))
    return found


def _font_pages(xml: str, families: set) -> set[int]:
    """The pages of pdftohtml's XML with text set in any of these fonts."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return set()
    ids = {f.get("id") for f in root.iter("fontspec") if f.get("family") in families}
    return {int(page.get("number")) for page in root.findall("page")
            if any(t.get("font") in ids and "".join(t.itertext()).strip() for t in page.iter("text"))}


OWN_UPDATE = b"\n%dtumcp font maps\n"  # a comment that starts _tex_maps's update


def _original(data: bytes) -> bytes:
    """A saved PDF as DTU Learn sent it: its bytes up to dtumcp's first
    update, _tex_maps's or _rotated's. One saved before updates were marked
    comes back as it is."""
    at = min((at for mark in (OWN_UPDATE, ROTATION) if (at := data.find(mark)) >= 0), default=len(data))
    return data[:at]


ROTATION = b"\n%dtumcp rotation\n"  # a comment that starts _rotated's update


def _rotated(data: bytes, turns: dict) -> bytes:
    """A PDF with pages turned clockwise, turns being {page number: degrees,
    a multiple of 90}, as an incremental update after ROTATION that sets
    each page's /Rotate: the pages as drawn, poppler's text and every
    viewer follow it. An earlier _rotated update is cut off first, so the
    turns are from the PDF as it was without one, and none leaves it so.
    The PDF unchanged when it is encrypted or signed, or its pages cannot
    be found this way. Raises ValueError for a page it does not have."""
    at = data.find(ROTATION)
    data = data[:at] if at >= 0 else data
    turns = {n: t % 360 for n, t in turns.items() if t % 360}
    try:
        at = int(re.findall(rb"startxref\s+(\d+)", data[-2048:])[-1])
    except IndexError:
        return data
    end = data.find(b"stream", at) if data[at:at + 4] != b"xref" else data.find(b">>", data.find(b"trailer", at))
    trailer = data[at:end + 2]
    if not turns or b"/Encrypt" in trailer or b"/ByteRange" in data or not (size := re.search(rb"/Size\s+(\d+)", trailer)) \
            or not (root := re.search(rb"/Root\s+(\d+)\s+\d+\s+R", trailer)):
        return data
    objects = _pdf_objects(data)
    catalog = re.search(rb"/Pages\s+(\d+)\s+\d+\s+R", objects.get(int(root.group(1)), b""))
    pages = _page_list(objects, int(catalog.group(1)), 0, set()) if catalog else []
    if not pages:
        return data
    if late := [n for n in turns if not 1 <= n <= len(pages)]:
        raise ValueError(f"it has {len(pages)} pages, not page {late[0]}")
    update, places = bytearray(ROTATION), {}
    for n, turn in sorted(turns.items()):
        num, inherited = pages[n - 1]
        body = objects[num].strip()
        own = re.search(rb"/Rotate\s+(-?\d+)", body)
        rotate = ((int(own.group(1)) if own else inherited) + turn) % 360
        body = body[:own.start()] + b"/Rotate %d" % rotate + body[own.end():] if own \
            else body.replace(b"<<", b"<< /Rotate %d " % rotate, 1)
        places[num] = len(data) + len(update)
        update += b"%d 0 obj\n%s\nendobj\n" % (num, body)
    xref = len(data) + len(update)
    update += b"xref\n0 1\n0000000000 65535 f \n"
    update += b"".join(b"%d 1\n%010d 00000 n \n" % (num, place) for num, place in sorted(places.items()))
    keep = b" ".join(m.group(0) for key in (rb"/Root\s+\d+\s+\d+\s+R", rb"/Info\s+\d+\s+\d+\s+R", rb"/ID\s*\[[^\]]*\]")
                     if (m := re.search(key, trailer)))
    update += b"trailer\n<< /Size %s %s /Prev %d >>\nstartxref\n%d\n%%%%EOF\n" % (size.group(1), keep, at, xref)
    return data + bytes(update)


def _page_list(objects: dict, num: int, rotate: int, seen: set) -> list:
    """The pages under a page tree node, in order, as (object number, the
    /Rotate it inherits from the nodes above it)."""
    body = objects.get(num, b"")
    if num in seen or not body:  # a loop, or a node it does not have
        return []
    seen.add(num)
    if own := re.search(rb"/Rotate\s+(-?\d+)", body):
        rotate = int(own.group(1))
    if not (kids := re.search(rb"/Kids\s*\[([^\]]*)\]", body)):
        return [(num, rotate)] if re.search(rb"/Type\s*/Page(?![s\w])", body) else []
    return [page for kid in re.findall(rb"(\d+)\s+\d+\s+R", kids.group(1))
            for page in _page_list(objects, int(kid), rotate, seen)]


def _save(dest: Path, content: bytes) -> None:
    """Write a downloaded file. A PDF set in TeX's fonts gets its symbols'
    maps completed (_tex_maps), kept only when poppler reads it with as many
    pages as before. Done to every PDF as it is saved, so two downloads of one
    file stay byte for byte alike for _dedupe_linked."""
    dest.write_bytes(content)
    if dest.suffix.lower() != ".pdf":
        return
    try:
        patched = _tex_maps(content)
    except Exception:  # best effort: the file as sent is kept
        return
    if patched is content:
        return
    pages = re.compile(r"^Pages:\s+(\d+)", re.M)
    # A name of its own, so two writers of one file never share a .part.
    fd, name = tempfile.mkstemp(prefix=dest.name + ".", suffix=".part", dir=dest.parent)
    part = Path(name)
    with os.fdopen(fd, "wb") as f:
        f.write(patched)
    before = pages.search(_poppler("pdfinfo", dest))
    after = pages.search(_poppler("pdfinfo", part))
    try:
        if before and after and before.group(1) == after.group(1):
            part.replace(dest)  # refused on Windows while the PDF is open: the file as sent stays
    except OSError:
        pass
    finally:
        part.unlink(missing_ok=True)


# TeX's math fonts (Computer Modern, AMS, Fraktur, script) and any font named
# for math, which covers Cambria Math, STIX, New Computer Modern (Typst's) and
# Latin Modern.
TEX_EXTENSION = re.compile(r"CMEX|LMMathExtension")  # TeX's big operators and delimiters
MATH_FONT = re.compile(r"CMMI|CMSY|CMEX|CMBSY|MSAM|MSBM|EUFM|EUSM|RSFS|Math", re.I)


def _math_letters(text: str) -> bool:
    """Whether a run is mostly Unicode's math letters (𝑥, 𝜎, U+1D400 to
    U+1D7FF), which only math sets. Word and PowerPoint write their formulas
    in them, in a font some PDF makers embed as plain Cambria, not Cambria
    Math, so its name alone misses them."""
    chars = "".join(text.split())
    return bool(chars) and 2 * sum(0x1D400 <= ord(c) <= 0x1D7FF for c in chars) >= len(chars)


def _math_pages(xml: str) -> tuple[set[int], int]:
    """The pages of pdftohtml's XML that hold math, and how many pages it has.
    A page holds math when 20 or more of its characters are set in math fonts
    or as math letters (_math_letters), or when it has a displayed formula,
    which _displayed tells. A lone $n$ in a sentence or a list bullet, which
    LaTeX takes from a math font, is neither."""
    try:
        root = ET.fromstring(xml)
    except ET.ParseError:
        return set(), 0
    math = {f.get("id") for f in root.iter("fontspec") if MATH_FONT.search(f.get("family") or "")}
    pages = root.findall("page")
    return {
        int(page.get("number")) for page in pages
        if sum(len("".join("".join(t.itertext()).split()))
               for t in page.iter("text")
               if t.get("font") in math or _math_letters("".join(t.itertext()))) >= 20
        or _displayed(page, math)
    }, len(pages)


def _displayed(page, math: set) -> bool:
    """Whether a pdftohtml page has a displayed formula: a line with text in a
    math font or math letters that starts a tenth of the page's width or more
    right of the page's left margin, as a centred formula does and body text,
    a list item or its next line does not. The top and bottom 8% are left out:
    a slide's running head can name a section in a math font."""
    try:
        width, height = int(page.get("width")), int(page.get("height"))
        runs = sorted((int(t.get("top")), int(t.get("height")), int(t.get("left")),
                       (t.get("font") in math and bool("".join(t.itertext()).strip()))
                       or _math_letters("".join(t.itertext())))
                      for t in page.iter("text"))
    except (TypeError, ValueError):
        return False
    lines = []  # [top, height, left, has math]
    for top, h, left, is_math in runs:
        # A sub- or superscript sits within its line's height.
        if not lines or top > lines[-1][0] + max(lines[-1][1], h) * 0.6:
            lines.append([top, h, left, is_math])
        else:
            lines[-1][2] = min(lines[-1][2], left)
            lines[-1][3] = lines[-1][3] or is_math
    lines = [line for line in lines if 0.08 * height <= line[0] <= 0.92 * height]
    if not lines:
        return False
    margin = min(left for _, _, left, _ in lines)
    return any(is_math and left >= margin + 0.1 * width for _, _, left, is_math in lines)


BIG_OPERATORS = set("∑∏∫⋃⋂⨁⨂⨀⨄⋀⋁∐∮⨆")
PRIMES = ("′", "′′", "″", "‴")  # set beside their letter, never as scripts
# Pieces of tall delimiters, which pdftohtml gives boxes of the wrong height,
# as it does every glyph of TeX's big-symbol font.
DELIMITER_PIECES = set("⎛⎜⎝⎞⎟⎠⎡⎢⎣⎤⎥⎦⎧⎨⎩⎪⎫⎬⎭⎮⏐")
ACCENTS = (("¯", "̄"), ("˜", "̃"), ("ˆ", "̂"), ("˙", "̇"))
MATH_TEXT = ".math.json"  # beside a PDF: its math pages' rebuilt text
FIGURES = ".figures"  # beside a PDF: a folder of its figures, cut out of its pages (_figure_pages)
MARKER = re.compile(r"\[(?:Figure|Chart|Table): [^\]\n]*\]")  # a figure's, as _with_figure and _scan_text write it
# for a PDF with figures marked (_with_figure), with the folder of their pictures
FIGURE_NOTE = ("A figure, chart or table that is a picture is marked where it stands, as [Figure: file], "
               "[Chart: file] or [Table: file], before its caption; the file, in {folder}, is that figure "
               "cut out of the page, to open when the figure matters. ")
MATH_NOTATION = (" On pages with math, formulas are written out from their layout: x_{i} is a "
                 "subscript, x^{2} a superscript, (a)/(b) a fraction, ∑_{i=1}^{n} a sum with its limits. "
                 "A displayed formula between $$ and $$ is LaTeX read from the page's image by a model: "
                 "usually right, but it can drop a term or misread a symbol, so look at the page before "
                 "relying on a formula's exact form.")
# with MATH_NOTATION, for a PDF TeX did not make (_from_tex): formulas._on_figure cannot tell its figures
MATH_FIGURES = (" This PDF was not made with TeX (it is from PowerPoint, Word, a scanner or the like), so a "
                "diagram with labels, or a logo, can come out as a $$ formula too.")


def _script(text: str, kind: str) -> str:
    text = text.strip()
    return f"{kind}{text}" if len(text) == 1 else f"{kind}{{{text}}}"


def _nest(runs: list) -> str:
    """Runs of one formula part, in left order, as text: those smaller than
    the part's largest are its scripts, _{..} below its middle and ^{..}
    above, nested the same way inside, so e^{−1/(2ϵ^2)}. A prime stays put."""
    if not runs:
        return ""
    top = max(r["size"] for r in runs)
    base = [r for r in runs if r["size"] >= 0.85 * top] or runs
    middle = sum(r["mid"] for r in base) / len(base)
    out, group, kind, roots = "", [], None, []  # roots: where open drawn roots' bars end
    for r in runs + [None]:
        small = r is not None and r["size"] < 0.85 * top and r["text"].strip() not in PRIMES and not r.get("cover")
        here = ("_" if r["mid"] > middle else "^") if small else None
        if group and (here != kind or not small):
            out += _script(_nest(group), kind)
            group = []
        while roots and (r is None or not group and not small and r["left"] > roots[-1] - 0.2 * r["size"]):
            out += ")"
            roots.pop()
        if r is None:
            break
        if small:
            group.append(r)
            kind = here
        else:
            out += r["text"] + ("(" if r.get("cover") else "")
            if r.get("cover"):
                roots.append(r["cover"])
    return re.sub(r"√\(([^\s()])\)", r"√\1", re.sub(r"\s+", " ", out).strip())


def _rebuild_page(page, fonts: dict, rules: list, scale: float, delimiters: list = (), words: list = (),
                  read=None) -> str:
    """A page of pdftohtml's XML as text with its formulas written out, where
    pdftotext puts each script, limit and fraction part on a line of its own:
    a subscript as x_{i}, a superscript as x^{2} (_nest), a fraction as
    (a)/(b) when a rule (from the SVG, in points; scale turns them into
    pdftohtml's pixels) has text right above and right below it, and a big
    operator's limits as ∑_{lower}^{upper}. Brackets Word and PowerPoint
    draw as outlines (delimiters, from the SVG in points as the rules are)
    go back into the formula they are beside. pdftotext -bbox's words, in
    pixels as (left, top, right, bottom, text), place what falls inside one
    of pdftohtml's runs. Lines keep their place across the page, as
    pdftotext -layout's do. read, when given, gives the displayed formulas
    found on the page's image (formulas._reader), told the sentences to
    paint out of them (_sentences): see _read_formulas."""
    runs = []
    # A font that sets math letters anywhere on the page is a math font, its
    # digits and signs too, as Office's Cambria Math when named plain Cambria.
    math_fonts = {fonts.get(t.get("font"), (0, ""))[1] for t in page.iter("text") if _math_letters("".join(t.itertext()))}
    for t in page.iter("text"):
        text = "".join(t.itertext())
        try:
            top, left, width, height = (int(t.get(k)) for k in ("top", "left", "width", "height"))
        except (TypeError, ValueError):
            continue
        if not text.strip() or height == 0:  # size 0: no reader sees it (_hidden_text)
            continue
        size, family = fonts.get(t.get("font"), (0, ""))
        if re.search(r"CMSY|LMMathSymbols", family):  # TeX's ↦ is CMSY's \mapstochar, read as 7, and →
            text = text.replace("7→", "↦")
        big = text.strip() in BIG_OPERATORS
        runs.append(dict(text=text, top=top, left=left, right=left + width, w=width, h=height,
                         # CMEX's tall brackets and operators hang well below their short box
                         mid=top + (0.75 * size if TEX_EXTENSION.search(family) and (big or text.strip() in "()[]{}⟨⟩⌊⌋⌈⌉")
                                    else height / 2), size=size, big=big,
                         math=bool(MATH_FONT.search(family)) or family in math_fonts,
                         piece=not big and (set(text.strip()) <= DELIMITER_PIECES or bool(TEX_EXTENSION.search(family)))))
    # A / set over a sign strikes it out, as TeX writes ∉: ∈ with / on it.
    for r in [r for r in runs if r["text"].strip() == "/"]:
        sign = next((b for b in runs if b is not r and b["text"].strip() in "∈∋=≡<>≤≥⊂⊃⊆⊇∼≃≅≈|∃" and b["text"].strip()
                     and b["left"] - 3 <= r["left"] and r["right"] <= b["right"] + 3
                     and b["top"] < r["top"] + r["h"] and r["top"] < b["top"] + b["h"]), None)
        if sign:
            sign["text"] = sign["text"].replace(sign["text"].strip(),
                                                unicodedata.normalize("NFC", sign["text"].strip() + "̸"))
            runs.remove(r)
    if not runs:
        return ""

    def boxes(r):  # the run's words, where pdftotext -bbox's spell out its text
        found = sorted((w for w in words if r["top"] <= (w[1] + w[3]) / 2 <= r["top"] + r["h"]
                        and r["left"] - 3 <= w[0] and w[2] <= r["right"] + 3), key=lambda w: w[0])
        return found if "".join(w[4] for w in found) == "".join(r["text"].split()) else None

    def apart(a, b) -> bool:
        """Whether pdftotext -bbox ends a word where text run a ends and starts
        another where b starts: Word sets each word as a run of its own, a
        justified line's spaces narrower than the gap the rebuild takes for one.
        Not after a script, whose word pdftotext ends there too (x_3), not
        x_3 )), nor beside a fraction this rebuild wrote: 1/2(a+b), not 1/2 (a+b)."""
        level = lambda w, r: r["top"] <= (w[1] + w[3]) / 2 <= r["top"] + r["h"]
        end, start = a["text"].rstrip()[-1:], b["text"].lstrip()[:1]
        return (not any(r.get(k) for r in (a, b) for k in ("math", "fraction")) and not a.get("kind")
                # between words, not into a call or a sum: Challenge(), +1, (sum
                and (end.isalnum() or end in ".,;:!?)]}\"'’”") and (start.isalnum() or start in "\"'‘“")
                and any(abs(w[2] - a["right"]) <= 2 and level(w, a) for w in words)
                and any(abs(w[0] - b["left"]) <= 2 and level(w, b) for w in words))

    sizes = Counter()
    for r in runs:
        sizes[r["size"]] += len(r["text"])
    body = sizes.most_common(1)[0][0]
    # A big operator pdftohtml ran into the text before it (= 1 − ∏) stands
    # alone, about as wide as the type is tall, so its limits find it; one in
    # a script stays in it.
    for r in [r for r in runs if len(r["text"].strip()) > 1 and r["text"].rstrip()[-1] in BIG_OPERATORS
              and r["size"] >= 0.85 * body]:
        text, wide = r["text"].rstrip(), min(r["w"], r["size"])
        runs.remove(r)
        runs += [dict(r, text=text[:-1].rstrip(), right=r["right"] - wide, w=r["w"] - wide),
                 dict(r, text=text[-1], left=r["right"] - wide, w=wide, big=True, piece=False,
                      spaced=text[-2].isspace())]
    touch = max(3, 0.15 * body)  # the most a script sits right of its base, or into an italic one
    # TeX's √ hangs below its box, which sits up to half a line high: it
    # goes with the text it covers, right after it.
    for r in (r for r in runs if r["text"].strip() == "√"):
        under = [b for b in runs if b is not r and -touch <= b["left"] - r["right"] <= touch
                 and r["top"] <= b["top"] < r["top"] + r["h"]]
        if under:
            shift = min(under, key=lambda b: b["left"])["mid"] - r["mid"]
            r["top"], r["mid"] = r["top"] + shift, r["mid"] + shift
    for r in runs:
        # Small beside the page's text, or beside the larger text it follows,
        # overlapping it up or down: a slide's smaller
        # or larger formulas' scripts, an operator's limits set beside it.
        r["small"] = not r["big"] and not r["piece"] and (r["size"] < 0.85 * body or any(
            r["size"] < 0.85 * b["size"] and -touch <= r["left"] - b["right"] <= touch
            and b["top"] < r["top"] + r["h"] and r["top"] < b["top"] + b["h"] for b in runs))
    # Body text's line height, the most common: a slide's title, twice as
    # tall, or a tall symbol would join lines.
    line_h = Counter(r["h"] for r in runs if r["size"] == body and not r["big"] and not r["piece"]).most_common(1)
    line_h = line_h[0][0] if line_h else 16

    # Brackets drawn as outlines (_delimiters), each beside a formula's text:
    # one inside a run, which pdftohtml spans across the gap it leaves, goes
    # in between the run's words it falls between (boxes), else at the space
    # nearest where it falls; the rest join the lines as pieces do.
    for char, x0, y0, x1, y1, *cover in ((c, *(v * scale for v in box)) for c, *box in delimiters):
        if not y1 - y0 <= 3 * line_h:
            continue
        centre = (x0 + x1) / 2
        beside = [r for r in runs if y0 <= r["mid"] <= y1 and not r["piece"]
                  and r["left"] - body <= centre <= r["right"] + body]
        if not any(r["math"] for r in beside):
            continue
        inside = next((r for r in beside if r["left"] < centre < r["right"]), None)
        if inside:
            text = inside["text"]
            if (found := boxes(inside)):
                letters, at = sum(len(w[4]) for w in found if (w[0] + w[2]) / 2 < centre), 0
                while letters and at < len(text):  # just after the last letter before it
                    letters -= not text[at].isspace()
                    at += 1
            else:
                at = round((centre - inside["left"]) / inside["w"] * len(text))
                at = min((i for i, c in enumerate(text) if c == " "), key=lambda i: abs(i - at), default=at)
            if char in "([{√":  # an opening bracket, or a root, hugs what follows
                at += len(text[at:]) - len(text[at:].lstrip())
            inside["text"] = text[:at] + char + text[at:]
        else:
            # Sized as the text it is next to, it goes where that goes, never as a script.
            # by the full-size text nearest it, not a limit set small under a lim
            beside = min([r for r in beside if not r["small"]] or beside,
                         key=lambda r: min(abs(r["left"] - x1), abs(r["right"] - x0)))
            runs.append(dict(text=char, top=y0, left=x0, right=x1, w=x1 - x0, h=y1 - y0, mid=(y0 + y1) / 2,
                             size=beside["size"], big=False, math=True, piece=not beside["small"],
                             small=beside["small"], beside=beside, bracket=True, **({"cover": cover[0]} if cover else {})))
    for r in runs:  # smaller text right after a drawn bracket is its script: {0,1}^λ; after a root, its radicand
        r["small"] = r["small"] or not r["big"] and not r.get("bracket") and any(
            b.get("bracket") and not b.get("cover") and r["size"] < 0.85 * b["size"] and -touch <= r["left"] - b["right"] <= touch
            and b["top"] < r["top"] + r["h"] and r["top"] < b["top"] + b["h"] for b in runs)

    # Small text touching full-size text beside it, overlapping it: its script.
    scripts = lambda r: r["small"] and any(
        not (b["small"] or b["big"] or b["piece"]) and -touch <= r["left"] - b["right"] <= touch
        and b["top"] < r["top"] + r["h"] and r["top"] < b["top"] + b["h"] for b in runs)
    # Fractions first, shorter rules first, so an inner one is a single run by
    # the time its outer rule is looked at. Text on one side only is an
    # overline, an underline or a root; text with gaps as wide as a table's
    # columns is a table; a bar over a tenth as thick as its text is tall is a
    # piece of TeX's \underbrace, not a fraction's (Office's are a sixteenth).
    # Three or more long rules spanning the same width are a table's lines;
    # short ones, stacked fractions or bars over letters in a column.
    spans = Counter((round(x0), round(x1)) for x0, x1, *_ in rules)
    for x0, x1, y, thick in sorted(((x0 * scale, x1 * scale, y * scale, (rest or [0])[0] * scale)
                                    for x0, x1, y, *rest in rules
                                    if spans[round(x0), round(x1)] < 3 or (x1 - x0) * scale <= 6 * body),
                                   key=lambda r: r[1] - r[0]):
        # A bar from where TeX's √ ends is the root's, over what it covers; a
        # drawn root (_radical) has its bar in its outline.
        if any(r["text"].strip() == "√" and not r.get("bracket") and abs(r["right"] - x0) <= touch
               and r["top"] - line_h <= y <= r["top"] + r["h"] for r in runs):
            continue
        inside = [r for r in runs if not r.get("taken") and x0 - 3 <= r["left"] <= x1 and r["right"] <= x1 + 0.6 * body]
        # A short bar through the top of the box of the text under it, above
        # its letters, is a bar over them, as TeX's x̄_1 for not x_1; a
        # fraction's bar sits above its denominator's box, or under a
        # numerator centred on it.
        over = [r for r in inside if r["top"] + 1 <= y <= r["top"] + 0.4 * r["h"] and r["right"] <= x1 + 2]
        if over and x1 - x0 <= 6 * body and sum(r["w"] for r in over) >= 0.5 * (x1 - x0) and not any(
                x0 <= (a["left"] + a["right"]) / 2 <= x1 and y - 0.6 * line_h <= a["top"] + a["h"] <= y + 2
                and a["top"] < y for a in inside if not any(a is r for r in over) and not scripts(a)):
            for r in over:
                mark = "̄" if len(r["text"].strip()) == 1 else "̅"
                r["text"] = "".join(c if c.isspace() else c + mark for c in r["text"])
            continue
        above = [r for r in inside if y - 1.6 * line_h <= r["top"] + r["h"] <= y + 2 and r["top"] < y]
        below = [r for r in inside if y - 2 <= r["top"] <= y + 1.2 * line_h]
        if not above or not below:
            continue
        near_above = max(r["top"] + r["h"] for r in above)
        near_below = min(r["top"] for r in below)
        num = [r for r in above if r["top"] + r["h"] >= near_above - 0.6 * line_h]
        den = [r for r in below if r["top"] <= near_below + 0.6 * line_h]
        # and the scripts of what they keep, small, right after it and
        # overlapping it up or down: the 2 of P_0^2, which its 0 sets further
        # from the bar than the cut.
        for part, side in ((num, above), (den, below)):
            part += [r for r in side if r["small"] and not any(r is p for p in part) and any(
                -touch <= r["left"] - p["right"] <= touch
                and p["top"] < r["top"] + r["h"] and r["top"] < p["top"] + p["h"] for p in part)]
        num, den = (sorted(part, key=lambda r: r["left"]) for part in (num, den))
        # Both parts are centred on the bar: text at one end of a rule, as a
        # sum's total under its last row or a □ ending a proof, is not one.
        centred = lambda part: abs((part[0]["left"] + part[-1]["right"]) / 2 - (x0 + x1) / 2) <= 0.25 * (x1 - x0) + 3
        if {id(r) for r in num} & {id(r) for r in den} or any(
                b["left"] - a["right"] > 1.5 * body for part in (num, den) for a, b in zip(part, part[1:])) or (
                thick > 0.1 * max(r["size"] for r in num + den)) or not (centred(num) and centred(den)):
            continue
        wrap = lambda part: part if len(part) == 1 or re.fullmatch(r"\d+(\.\d+)?", part) else f"({part})"
        for r in num + den:
            r["taken"] = True
        size = max(r["size"] for r in num + den)
        left, right = min(r["left"] for r in num + den), max(r["right"] for r in num + den)
        runs.append(dict(text=f"{wrap(_nest(num))}/{wrap(_nest(den))}", top=min(r["top"] for r in num),
                         left=left, right=right, w=right - left, mid=y, size=size,
                         h=max(r["top"] + r["h"] for r in den) - min(r["top"] for r in num),
                         small=size < 0.85 * body, big=False, piece=False, fraction=True))

    # A displayed operator's limits: small text centred right over or under it,
    # unless it is the script of text it touches, as the n of X_n above a ∑.
    for op in (r for r in runs if r["big"]):
        centre = (op["left"] + op["right"]) / 2
        op["over"], op["under"] = [], []
        for r in runs:
            if not r["small"] or r.get("taken") or abs((r["left"] + r["right"]) / 2 - centre) > max(op["w"], r["w"]) * 0.6:
                continue
            if scripts(r):
                continue
            if op["top"] - 1.6 * line_h <= r["top"] + r["h"] <= op["top"] + 4:
                op["over"].append(r)
                r["taken"] = True
            elif op["top"] + 0.5 * line_h <= r["top"] <= op["top"] + 2.6 * line_h:
                op["under"].append(r)
                r["taken"] = True
        # A limit wider than the operator, X:∥X∥=n under a ∑, goes on in small
        # text beside it, TeX's thin spaces apart, with its own scripts.
        for side in (op["over"], op["under"]):
            grew = True
            while grew:
                grew = False
                for r in runs:
                    gap = max(touch, 0.5 * r["size"])
                    if r["small"] and not r.get("taken") and not r.get("fraction") and any(
                            s["top"] < r["top"] + r["h"] and r["top"] < s["top"] + s["h"]
                            and (-touch <= r["left"] - s["right"] <= gap or -touch <= s["left"] - r["right"] <= gap)
                            for s in side):
                        side.append(r)
                        r["taken"] = grew = True

    # Lines from ordinary full-size text; operators and delimiters, whose boxes
    # are wrong, join the nearest one, a stacked piece only when it is close.
    lines = []
    for r in sorted((r for r in runs if not (r["small"] or r["big"] or r["piece"] or r.get("taken"))), key=lambda r: r["mid"]):
        if lines and abs(r["mid"] - lines[-1]["mid"]) <= 0.75 * line_h:
            lines[-1]["runs"].append(r)
            lines[-1]["mid"] = sum(x["mid"] for x in lines[-1]["runs"]) / len(lines[-1]["runs"])
        else:
            lines.append({"mid": r["mid"], "runs": [r]})
    for r in (r for r in runs if (r["big"] or r["piece"]) and not r.get("taken")):
        near = next((line for line in lines if any(x is r.get("beside") for x in line["runs"])), None) or min(
            lines, key=lambda line: abs(line["mid"] - r["mid"]), default=None)
        whole = r["big"] or not set(r["text"].strip()) <= DELIMITER_PIECES
        gap = abs(near["mid"] - r["mid"]) if near else 1e9
        if gap <= 1.5 * line_h and (whole or gap <= 0.6 * line_h):
            near["runs"].append(r)
        else:
            lines.append({"mid": r["mid"], "runs": [r]})
    lines.sort(key=lambda line: line["mid"])
    # Scripts: small text touching text on the nearest line with text near it
    # across, not one in another column. Other small text (a label, a
    # footnote) makes lines of its own.
    for r in sorted((r for r in runs if r["small"] and not r.get("taken")), key=lambda r: r["left"]):
        column_lines = [line for line in lines if any(b["left"] - 2 * body <= r["left"] <= b["right"] + 2 * body
                                                      for b in line["runs"])]
        near = min(column_lines or lines, key=lambda line: abs(line["mid"] - r["mid"]), default=None)
        # A limit set beside its operator, as Word and PowerPoint set inline
        # ones, goes with the operator's line, though tall ones put it nearer
        # the line above.
        op = next((b for b in runs if b["big"] and -touch <= r["left"] - b["right"] <= touch
                   and abs(b["mid"] - r["mid"]) <= 1.5 * line_h), None)
        near = next((line for line in lines if any(x is op for x in line["runs"])), near)
        if (home := next((line for line in lines if any(x is r.get("beside") for x in line["runs"])), None)):
            home["runs"].append(r)  # a drawn bracket goes with the text it is beside
            continue
        # An opening bracket carries no script: text touching one starts inside
        # it, as inside one in a script, n(n−1)/2 in {0,1}^{n(n−1)/2}, the
        # script goes on. A script after a tall bracket sits higher or lower than one after a letter.
        # A script it follows overlaps it up or down, where a diagram's label
        # below a formula does not. Larger text it follows says which it is,
        # since a line can hold two columns' rows, unless it sits level with
        # it, as TeX's ℕ_0 does, or its box is taller than its type, as a big
        # symbol's is; TeX's symbol boxes are too rough to ask more. Office
        # leaves a wider gap after a ∑ or ∏ set in a script and its limits,
        # before the summand (the i of e^{∑_{i=1}^{q−1} i}).
        limit = lambda b: b.get("kind") and any(
            x["text"].rstrip()[-1:] in BIG_OPERATORS and -touch <= b["left"] - x["right"] <= touch
            for x in near["runs"])
        root = max((b for b in near["runs"] if not (b.get("kind") or b["big"] or b.get("fraction"))
                    and b["right"] <= r["left"] + touch),
                   key=lambda b: b["right"], default=None) if near else None
        # A prime sits as far out after an italic capital (TeX's V′).
        wide = 2 * touch if r["text"].strip() in PRIMES else touch
        base = [b for b in near["runs"] if -touch <= r["left"] - b["right"] <= (2 * touch if limit(b) else wide)
                and (not b.get("kind") or b["top"] < r["top"] + r["h"] and r["top"] < b["top"] + b["h"])
                and (b.get("kind") or not b["text"].rstrip().endswith(tuple("([{⟨⌊⌈")))
                # smaller than the text it follows, a caption set small goes on
                # as text; a fraction's parts in a line are script size already
                and not b.get("cover")  # a drawn root's radicand is no script of it
                and (b.get("kind") or b["big"] or b.get("bracket") or b.get("fraction")
                     or r["size"] < 0.85 * b["size"])
                # and it goes on a script only while smaller than the letter
                # the script hangs from: x_1 + x̄_2 in a caption, not x_{1+x̄_2}
                and not (b.get("kind") and root and r["size"] >= 0.85 * root["size"])
                # an inline fraction's script clears its bar, where cos in 5/4 cos θ/2
                # sits across it; after one in a script, the script goes on
                and not (b.get("fraction") and not b.get("kind") and r["top"] < b["mid"] < r["top"] + r["h"])] if near else []
        r["summand"] = any(r["left"] - b["right"] > touch for b in base)
        # A small fraction whose bar is level with the line's middle is in the
        # line, A = G/(tρv), not a script; a script's sits half a line or more
        # higher or lower: e^{−1/2}.
        inline = bool(r.get("fraction") and near and abs(r["mid"] - near["mid"]) <= 0.2 * line_h)
        if base and not r.get("bracket") and not inline and abs(near["mid"] - r["mid"]) <= 1.5 * line_h:
            mid = next((b["mid"] for b in base if not b.get("kind") and r["size"] < 0.85 * b["size"]
                        and b["h"] <= 1.2 * b["size"] and abs(r["mid"] - b["mid"]) > 0.15 * b["h"]), near["mid"])
            r["kind"] = "_" if r["mid"] > mid else "^"
            near["runs"].append(r)
        elif near and abs(near["mid"] - r["mid"]) <= line_h and (r.get("fraction") or any(
                -touch <= r["left"] - b["right"] <= touch  # overlapping it, unless its box is CMEX's short one
                and (b["piece"] or b["big"] or r["text"].strip() in PRIMES
                     or b["top"] < r["top"] + r["h"] and r["top"] < b["top"] + b["h"])
                for b in near["runs"])):
            near["runs"].append(r)  # a smaller fraction, or text just inside a bracket: in the line
        elif (own := next((line for line in lines if line.get("own") and abs(line["mid"] - r["mid"]) <= 0.6 * r["h"]), None)):
            own["runs"].append(r)
        else:
            lines.append({"mid": r["mid"], "runs": [r], "own": True})
    lines.sort(key=lambda line: line["mid"])

    column = body * 0.45  # pixels to a character, near pdftotext -layout's spacing
    # Two columns of text, as a paper's or a slide's: each line's runs either
    # side of the gutter read as lines of their own, the left column's before
    # the right's, between the lines that cross it (a title, a wide figure's
    # caption), as pdftotext reads them; one line across both columns mixed them.
    gutter = _gutter(lines, column)
    if gutter is not None:
        split = []
        for line in lines:
            sides = [[r for r in line["runs"] if ((r["left"] + r["right"]) / 2 > gutter) == right] for right in (0, 1)]
            if all(sides) and not any(r["left"] < gutter < r["right"] for r in line["runs"]):
                split += [dict(line, runs=side) for side in sides]
            else:
                split.append(line)
        lines = split
        margin = min(r["left"] for line in lines for r in line["runs"])
        inner = min((r["left"] for line in lines for r in line["runs"] if r["left"] > gutter), default=gutter)
        for line in lines:
            if min(r["left"] for r in line["runs"]) > gutter:
                line["origin"] = inner - margin  # the right column's text starts at the left margin too
    crossing = sorted(line["mid"] for line in lines if gutter is not None
                      and min(r["left"] for r in line["runs"]) < gutter < max(r["right"] for r in line["runs"]))

    def place(x0, x1, y) -> tuple:  # where text from x0 to x1 at height y comes in reading order
        if gutter is None:
            return 0, 0, y
        band = 2 * sum(m < y for m in crossing)
        return (band + 1, 0, y) if x0 < gutter < x1 else (band, int((x0 + x1) / 2 > gutter), y)
    for line in lines:
        line["key"] = place(min(r["left"] for r in line["runs"]), max(r["right"] for r in line["runs"]), line["mid"])
    lines.sort(key=lambda line: line["key"])
    out = []
    for line in lines:
        text, end, group, last, roots, prev = "", None, [], None, [], None  # roots: where open drawn roots' bars end
        for r in sorted(line["runs"], key=lambda r: (r["left"], r["top"])) + [None]:
            kind = r and (None if r["text"].strip() in PRIMES else r.get("kind"))
            if group and (r is None or kind != group[0]["kind"] or r["left"] - end > 3 and not r.get("summand")):
                if group[0]["kind"] == "^" and last and last.get("fraction") and text.endswith(last["text"]):
                    # a fraction's script is the whole fraction's: (1/2)^n, not 1/2^n
                    text = f"{text[:-len(last['text'])]}({last['text']})"
                text += _script(_nest(group), group[0]["kind"])
                group, last = [], None
            # a drawn root's bar covers what it applies to: √((a+x)/(a−x)), not √(a+x)/(a−x)
            while roots and (r is None or not group and r["left"] > roots[-1] - 0.2 * r["size"]):
                text += ")"
                roots.pop()
            if r is None:
                break
            if kind:
                group.append(r)
            else:
                at = round((r["left"] - line.get("origin", 0)) / column)
                if not text:
                    text = " " * at
                elif (r["left"] - end > 0.2 * r["size"] or r.get("spaced") or r.get("fraction") and text[-1:].isdigit()
                      and r["text"][:1].isdigit() or prev and r["left"] > end and apart(prev, r)
                      ) and r["text"].strip() not in PRIMES and not text.endswith("√("):
                    # 135000 6/12, not 1350006/12; a root's bracket hugs what it covers
                    text += " " * max(1, at - len(text)) if r["left"] - end > 2 * column else " "
                if roots and r["left"] < roots[-1] < r["right"] - 0.2 * r["size"]:
                    # a run that goes on past the root's bar, as 2πr = K: the bracket closes
                    # between its words, where its word boxes put the bar's end, else at the space nearest it
                    if (found := boxes(r)):
                        letters, at = sum(len(w[4]) for w in found if (w[0] + w[2]) / 2 < roots[-1]), 0
                        while letters and at < len(r["text"]):
                            letters -= not r["text"][at].isspace()
                            at += 1
                    else:
                        at = round((roots[-1] - r["left"]) / r["w"] * len(r["text"]))
                        at = min((i for i, c in enumerate(r["text"]) if c == " "), key=lambda i: abs(i - at), default=0)
                    if 0 < at < len(r["text"]):
                        text += r["text"][:at] + ")"
                        r = dict(r, text=r["text"][at:])
                        roots.pop()
                text += r["text"] + ("(" if r.get("cover") else "")
                if r.get("cover"):
                    roots.append(r["cover"])
                last = r
                if r["big"] and (r.get("under") or r.get("over")):
                    for side, mark in (("under", "_"), ("over", "^")):
                        if r[side]:
                            text += _script(_nest(sorted(r[side], key=lambda x: x["left"])), mark)
                    text += " "
            end, prev = r["right"], r
        for accent, combining in ACCENTS:  # a bar or tilde over a letter, set apart
            text = re.sub(f"(\\w){accent}|{accent}\\s?(\\w)", lambda m, c=combining: (m.group(1) or m.group(2)) + c, text)
        # TeX's \not is a stroke of its own before = or ∈, so it lands on the
        # space: on the sign it strikes it is ≠ or ∉.
        text = re.sub("̸\\s?(\\S)", lambda m: unicodedata.normalize("NFC", m.group(1) + "̸"), text)
        text = re.sub(r"√\(([^\s()])\)", r"√\1", text)  # one symbol needs no brackets: √W
        out.append(DOLLARS.sub("$ ", text.rstrip()))
    if read:
        maths = [tuple(v / scale for v in (r["left"], r["top"], r["right"], r["top"] + r["h"]))
                 for line in lines for r in line["runs"] if _maths(r)]
        out = _read_formulas(lines, out, read(_sentences(lines, scale), maths), scale, column, place)
    return "\n".join(out)


def _maths(r) -> bool:
    """Whether a run is set as math: math letters, a big operator, a drawn
    bracket's piece or a fraction."""
    return bool(r.get("math") or r["big"] or r["piece"] or r.get("bracket") or r.get("fraction"))


def _sentences(lines: list, scale: float) -> list:
    """The boxes, in points, of the words of lines that are mostly text, for
    formulas._reader to paint out of a formula's crop: on a slide the line
    above a formula can sit right on it. Mostly text: more letters in text
    fonts than math letters and math signs (= × ⎡). The math in such a line
    stays, as a numerator Word sets level with the sentence above."""
    return [tuple(v / scale for v in (r["left"], r["top"], r["right"], r["top"] + r["h"]))
            for line in lines if _prose(line) for r in line["runs"] if not _maths(r)]


def _prose(line) -> bool:
    """Whether a line is mostly text: more letters in text fonts than math
    letters and math signs (= × ⎡), at least three of them."""
    votes = [_maths(r) if c.isalpha() else True for r in line["runs"] for c in r["text"]
             if c.isalpha() or unicodedata.category(c) == "Sm" or c in DELIMITER_PIECES]
    return len(votes) >= 3 and 2 * sum(votes) < len(votes)


def _spelled(latex: str, runs: list) -> str:
    """LaTeX with each word of four letters or more that the text layer's
    runs under its box (runs) do not have, but have one, and only one, word
    a letter off from, spelled as they do: the reader's lhen for then,
    KeyGer for KeyGen. Command names stay."""
    known = {w for r in runs for w in re.findall(r"[A-Za-z]{4,}", r["text"])}

    def spelled(m):
        near = {k for k in known if len(k) == len(m[0]) and sum(a != b for a, b in zip(k, m[0])) == 1}
        return near.pop() if m[0] not in known and len(near) == 1 else m[0]
    return re.sub(r"(?<![\\A-Za-z])[A-Za-z]{4,}(?![A-Za-z])", spelled, latex)


EQUATION_NUMBER = re.compile(r"\(\s*[A-Z]?\d+(?:\.\d+)*[a-z]?\s*\)")  # (7), (2.13), (A1), (3b)


GUTTER_LINES = 5  # lines, at least, that a gap between two columns of text runs down (_gutter)


def _gutter(lines: list, column: float) -> float | None:
    """Where a page set in two columns parts them, in pdftohtml's pixels, or
    None: the middle of a gap wider than two characters (column, pixels to
    one) that GUTTER_LINES or more lines have at the same place across, twice
    as many as the lines with text across it (a title, a caption), with a
    quarter or more of those lines' letters either side, mostly prose (half
    or more in words of 3 letters or more, not in a math font: not a table
    of numbers), each side's text a quarter or more of the text's
    width across, and the gap in the middle half of it, the only wide one in
    those lines. A table's columns, a
    one-column page's equation numbers or labels beside formulas (Energy
    release rate  G = −dΠ/dA) are not columns of text."""
    rows = [sorted((r for r in line["runs"] if r["text"].strip()), key=lambda r: r["left"]) for line in lines]
    rows = [row for row in rows if row]
    if len(rows) < GUTTER_LINES:
        return None
    left, right = min(row[0]["left"] for row in rows), max(max(r["right"] for r in row) for row in rows)
    wide = [sum(b["left"] - a["right"] > 2 * column for a, b in zip(row, row[1:])) for row in rows]
    best = None
    for row in rows:
        for a, b in zip(row, row[1:]):
            x = (a["right"] + b["left"]) / 2
            if b["left"] - a["right"] <= 2 * column or not left + 0.25 * (right - left) <= x <= right - 0.25 * (right - left):
                continue
            # a table's row has a gap at each of its columns; a row of two columns of text, the one
            parted = [row for row, gaps in zip(rows, wide) if gaps == 1 and any(r["right"] < x for r in row)
                      and any(r["left"] > x for r in row) and not any(r["left"] < x < r["right"] for r in row)]
            across = sum(any(r["left"] < x < r["right"] for r in row) for row in rows)
            letters = [sum(len(r["text"].strip()) for row in parted for r in row if (r["left"] > x) == side) for side in (0, 1)]
            prose = [sum(len(w) for row in parted for r in row if (r["left"] > x) == side and not r.get("math")
                         for w in re.findall(r"[^\W\d_]{3,}", r["text"])) for side in (0, 1)]
            spans = [max((r["right"] for row in parted for r in row if (r["left"] > x) == side), default=0)
                     - min((r["left"] for row in parted for r in row if (r["left"] > x) == side), default=0) for side in (0, 1)]
            if (len(parted) >= max(GUTTER_LINES, 2 * across) and min(letters) >= 0.25 * sum(letters)
                    and min(spans) >= 0.25 * (right - left) and all(p >= 0.5 * n for p, n in zip(prose, letters))
                    and (best is None or len(parted) > best[0])):
                best = len(parted), x
    return best and best[1]


def _read_formulas(lines: list, out: list, found: list, scale: float, column: float,
                   place=lambda x0, x1, y: (0, 0, y)) -> list:
    """_rebuild_page's lines of text (out, one for each of its lines) with
    each displayed formula found on the page's image (found: (box in points,
    LaTeX), formulas._reader) as $$LaTeX$$ in place of the lines it covers:
    those with most of their runs' width inside its box, a run inside when
    its middle is (lines are in pdftohtml's pixels, scale per point), but a
    line of text most of whose words the LaTeX lacks (_prose). A
    formula that covers no line, as one drawn rather than set in text, goes
    in as a line of its own where its top falls. An equation number the box
    stops short of, as (7) at the page's right edge, goes after the formula,
    as the reader puts one inside its box (formulas._numbered). place gives
    where a box comes in the page's reading order, as _rebuild_page's lines'
    keys do: a column's lines before the next column's."""
    out = [(line.get("key", (0, 0, line["mid"])), text) for line, text in zip(lines, out)]
    boxes = [tuple(v * scale for v in box) for box, _ in found]

    def share(line, box):  # how much of the line's runs' width lies inside the box
        x0, y0, x1, y1 = box
        return sum(r["w"] for r in line["runs"] if x0 <= (r["left"] + r["right"]) / 2 <= x1 and y0 <= r["mid"] <= y1) / (
            sum(r["w"] for r in line["runs"]) or 1)
    # each line to the formula that covers most of it, when that is more than half
    owner = [max(range(len(boxes)), key=lambda k: share(line, boxes[k]), default=None) for line in lines]
    owner = [k if k is not None and share(line, boxes[k]) > 0.5 else None for line, k in zip(lines, owner)]

    def unread(line, k) -> bool:  # a line of text most of whose words in the box its reading lacks
        x0, y0, x1, y1 = boxes[k]
        said = re.sub(r"[^a-z]", "", found[k][1].lower())
        words = [w.lower() for r in line["runs"] if not _maths(r) and x0 <= (r["left"] + r["right"]) / 2 <= x1
                 for w in re.findall(r"[A-Za-z]{3,}", r["text"])]
        return _prose(line) and bool(words) and 2 * sum(w not in said for w in words) > len(words)
    # such a line stays, as a sentence the box takes in but the reading left out (a label beside it goes with it)
    owner = [k if k is not None and not unread(line, k) else None for line, k in zip(lines, owner)]
    for k, ((x0, y0, x1, y1), (_, latex)) in enumerate(zip(boxes, found)):
        covered = [i for i, o in enumerate(owner) if o == k]
        numbers = [r["text"].strip() for i in covered for r in lines[i]["runs"]
                   if (r["left"] + r["right"]) / 2 > x1 and EQUATION_NUMBER.fullmatch(r["text"].strip())]
        if numbers and not re.search(r"\\(qquad|tag)\s*\{?\s*\([^()]*\)\s*\}?\s*$", latex):  # none read in the box
            latex += r"\qquad " + numbers[0]
        # the words of its lines beside the box, which the crop left out: a label before it, as
        # Potential energy of load:, or words after it (an equation number has its place above);
        # not math, which is the formula's own text where the box sits off the text layer's,
        # nor what lies in a formula's box, as a unit of another formula on the same line
        runs = [r for i in covered for r in sorted(lines[i]["runs"], key=lambda r: r["left"])
                if r["text"].strip() and not _maths(r) and not any(
                    b[0] <= (r["left"] + r["right"]) / 2 <= b[2] and b[1] <= r["mid"] <= b[3] for b in boxes)]
        before = [r for r in runs if (r["left"] + r["right"]) / 2 < x0]
        after = [r for r in runs if (r["left"] + r["right"]) / 2 > x1 and not EQUATION_NUMBER.fullmatch(r["text"].strip())]
        words = lambda side: " ".join(r["text"].strip() for r in side)
        latex = _spelled(latex, [r for line in lines for r in line["runs"]
                                 if x0 <= (r["left"] + r["right"]) / 2 <= x1 and y0 <= r["mid"] <= y1])
        origin = lines[covered[0]].get("origin", 0) if covered else 0
        text = (" " * max(0, round((min([x0] + [r["left"] for r in before]) - origin) / column))
                + (words(before) + "  " if before else "")
                + f"$${latex}$$" + ("  " + words(after) if after else ""))
        if covered:
            for i in covered:
                out[i] = (out[i][0], text if i == covered[0] else None)
        else:
            out.append((place(x0, x1, y0), text))
    return [text for _, text in sorted((item for item in out if item[1] is not None), key=lambda item: item[0])]


WORD_BOX = re.compile(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>')


def _word_boxes(bbox: str) -> list:
    """pdftotext -bbox's words, per page: (page width, [(left, top, right,
    bottom, text)]), in points."""
    return [(float(m.group(1)) if (m := re.match(r'\s*width="([\d.]+)"', page)) else 0.0,
             [(*map(float, w[:4]), unescape(w[4])) for w in WORD_BOX.findall(page)])
            for page in re.split(r"<page\b", bbox)[1:]]


def _write_math_text(path: Path, xml: str, math: set, rules: list, width: float, delimiters: list = (),
                     words: list = (), figures: list = (), step=lambda: None, scans=(), layouts=None,
                     placed=None) -> None:
    """Rebuild the math pages of a PDF (_rebuild_page) and keep them in a file
    beside it, for _numbered_pages. A page whose rebuild has fewer letters
    than pdftotext's text is left out: pdftohtml skips text it cannot place,
    such as a scan's hidden OCR layer. The file holds the PDF's size, so a
    PDF downloaded again without it is not read with stale pages. words are
    _word_boxes's, figures _drawing_pages's figure boxes; step() is called
    after each math page. A scanned page (scans, _scanned) has no text to
    rebuild: its words are read from its image (textocr) and its displayed
    formulas as on a rebuilt page (_scan_text). layouts are the pages' layouts
    worked out already (_figure_pages), by page number, and placed their
    figures, which a scan's text marks in place (_scan_text). A scan's lines
    and formulas are kept with their boxes in points too, under "scans", in
    reading order (_scan_pieces), for show_pdf's viewer to lay over its
    image: a scan has no words of its own to select."""
    side = path.with_name(path.name + MATH_TEXT)
    layouts, placed = layouts or {}, placed or {}
    pages, spots = {}, {}
    try:
        root = ET.fromstring(xml) if math and width else None
    except ET.ParseError:
        root = None
    if root is not None:
        fonts = {f.get("id"): (int(f.get("size") or 0), f.get("family") or "") for f in root.iter("fontspec")}
        plain = (_pdf_text(path) or "").removesuffix("\f").split("\f")
        for n, hidden in _hidden_text(xml):  # the rebuild leaves it out too
            if 0 < n <= len(plain):
                plain[n - 1] = plain[n - 1].replace(hidden, "")
        # ↦ stands for pdftotext's 7→ (_rebuild_page). Unicode's math letters (𝑥, 𝜆) are not
        # counted: PowerPoint wraps each in an /ActualText that pdftotext takes and pdftohtml
        # does not, doubled and often naming the wrong one (𝑖𝑖 over a 𝑗), so they never agree.
        letters = lambda text: Counter(c for c in text.replace("↦", "7") if c.isalnum() and not 0x1D400 <= ord(c) <= 0x1D7FF)
        for page in root.findall("page"):
            n = int(page.get("number"))
            if n not in math:
                continue
            if n <= len(rules) and n <= len(plain):
                scale = int(page.get("width") or 0) / width
                points, boxes = words[n - 1] if n <= len(words) else (0.0, [])
                px = int(page.get("width") or 0) / points if points else 0
                rebuild = lambda read=None: _rebuild_page(
                    page, fonts, rules[n - 1], scale, delimiters[n - 1] if n <= len(delimiters) else (),
                    [(x0 * px, y0 * px, x1 * px, y1 * px, t) for x0, y0, x1, y1, t in boxes], read)
                text = rebuild()
                # the letters are counted before the displayed formulas are read: \sigma has no σ
                if text and sum((letters(plain[n - 1]) - letters(text)).values()) < 2:
                    read = _reader(path, n, figures[n - 1] if n <= len(figures) else (), layouts.get(n))
                    pages[str(n)] = rebuild(read) if read else text
            step()
    for n in sorted(set(scans) - set(math)):
        read = _reader(path, n, (), layouts.get(n))
        lines, found, figures = _scan_lines(path, n), read() if read else [], placed.get(n, ())
        if text := _scan_text(lines, found, figures):
            pages[str(n)] = text
            spots[str(n)] = [[*(round(v, 1) for v in box), text] for box, text in _scan_pieces(lines, found, figures)
                             if (box, text) not in figures]
        step()
    if pages:
        side.write_text(json.dumps({"size": path.stat().st_size, "pages": pages, **({"scans": spots} if spots else {})},
                                   ensure_ascii=False), encoding="utf-8")
    else:
        side.unlink(missing_ok=True)


def _scan_pieces(lines: list, found: list, figures=()) -> list:
    """What _scan_text sets out of a scanned page, as (box, text) in reading
    order (_reading_order): the lines read but those in a formula's or a
    drawn figure's box, the formulas as $$LaTeX$$ and the figures' markers."""
    def within(box, formula):
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        return formula[0] <= x <= formula[2] and formula[1] <= y <= formula[3]
    drawn = [f for f, marker in figures if not marker.startswith("[Table:")]
    pieces = [(box, DOLLARS.sub("$ ", text)) for box, text in lines
              if not any(within(box, f) for f in [f for f, _ in found] + drawn)]
    return _reading_order(pieces + [(box, f"$${latex}$$") for box, latex in found] + list(figures))


def _scan_text(lines: list, found: list, figures=()) -> str:
    """A scanned page's text from its image: the lines textocr read ((box,
    text)), but those whose middle lies in a displayed formula's box (found,
    formulas._reader) or a figure's (figures, (box, marker) as _figure_pages
    gives them: its labels and ticks; a table's are its content and stay),
    the formulas as $$LaTeX$$ and the figures' markers, each on a line of
    its own; in reading order (_reading_order), a row's pieces left to right
    on one line, as an equation number beside its formula; one that
    formula's LaTeX holds already, as \\qquad (2.25), is left out."""
    markers = {marker for _, marker in figures}
    rows = []  # [top, bottom, pieces]
    for box, text in _scan_pieces(lines, found, figures):
        if text in markers:  # a line of its own, which nothing joins
            rows.append([float("inf"), float("-inf"), [(box, text)]])
        elif rows and rows[-1][0] <= (box[1] + box[3]) / 2 <= rows[-1][1]:
            rows[-1][2].append((box, text))
        else:
            rows.append([box[1], box[3], [(box, text)]])
    bare = lambda text: re.sub(r"\s", "", text)
    out = []
    for _, _, row in rows:
        latex = "".join(bare(text) for _, text in row if text.startswith("$$"))
        out.append(" ".join(text for _, text in sorted(row, key=lambda p: p[0][0])
                            if text.startswith("$$") or not latex or bare(text) not in latex))
    return "\n".join(out)


def _reading_order(found: list) -> list:
    """What was read off a scanned page, as (box, text), top to bottom; in
    two columns, as a book's two pages scanned as one, the left one's first:
    the columns split at the widest gap across that no box spans."""
    found = sorted(found, key=lambda f: f[0][0])
    gaps, reach = [], float("-inf")
    for i in range(1, len(found)):
        reach = max(reach, found[i - 1][0][2])
        if found[i][0][0] > reach:
            gaps.append((found[i][0][0] - reach, i))
    cut = max(gaps)[1] if gaps else len(found)
    top = lambda f: (f[0][1], f[0][0])
    return sorted(found[:cut], key=top) + sorted(found[cut:], key=top)


def _math_text(path: Path, part: str = "pages") -> dict:
    """The rebuilt math pages kept beside a PDF, by page number as a string;
    none when there are none or the PDF has changed since. part "scans": its
    scanned pages' lines and formulas with their boxes (_write_math_text)."""
    try:
        kept = json.loads(path.with_name(path.name + MATH_TEXT).read_text(encoding="utf-8"))
        return (kept.get(part) or {}) if kept.get("size") == path.stat().st_size else {}
    except (OSError, ValueError, KeyError, TypeError):
        return {}


SVG = "{http://www.w3.org/2000/svg}"
SVG_HIDDEN = {SVG + tag for tag in ("defs", "clipPath", "mask", "pattern", "symbol")}
NUMBER = re.compile(r"-?\d*\.?\d+(?:e-?\d+)?")


def _figure_shape(path) -> tuple | None:
    """An SVG path that draws part of a figure: one with a slanted line, or one
    of curves alone (a circle, an ellipse). Returns its shape placed at the
    origin, to know it again elsewhere, and its box on the page. A path of
    level and upright lines (a rule, a table line, a box, rounded or not) is
    None."""
    m = [float(x) for x in NUMBER.findall(path.get("transform", ""))]
    a, b, c, d, e, f = m if len(m) == 6 else (1, 0, 0, 1, 0, 0)
    steps = re.findall(r"([MLCZ])([^MLCZ]*)", path.get("d", ""))
    drawn = not any(op == "L" for op, _ in steps) and any(op == "C" for op, _ in steps)
    points, prev = [], None
    for op, args in steps:
        xy = [float(x) for x in NUMBER.findall(args)]
        for x, y in zip(xy[::2], xy[1::2]):
            point = (a * x + c * y + e, b * x + d * y + f)
            if op == "L" and prev and abs(point[0] - prev[0]) > 0.5 and abs(point[1] - prev[1]) > 0.5:
                drawn = True
            points.append(point)
            prev = point
    if not drawn or not points:
        return None
    xs, ys = [x for x, _ in points], [y for _, y in points]
    box = (min(xs), min(ys), max(xs), max(ys))
    return tuple((round(x - box[0]), round(y - box[1])) for x, y in points), box


def _line(path) -> tuple | None:
    """An SVG path's extent in points, (left, top, right, bottom), whether it
    is filled and whether its stroke is thin, or None for no points."""
    m = [float(x) for x in NUMBER.findall(path.get("transform", ""))]
    a, b, c, d, e, f = m if len(m) == 6 else (1, 0, 0, 1, 0, 0)
    xy = [float(v) for v in NUMBER.findall(path.get("d", ""))]
    points = [(a * x + c * y + e, b * x + d * y + f) for x, y in zip(xy[::2], xy[1::2])]
    if not points:
        return None
    xs, ys = [x for x, _ in points], [y for _, y in points]
    try:
        stroke = bool(path.get("stroke")) and float(path.get("stroke-width") or 1) * max(abs(a), abs(d)) <= 1.5
    except ValueError:
        stroke = False
    return min(xs), min(ys), max(xs), max(ys), path.get("fill", "none") != "none", stroke


def _rule(path) -> tuple | None:
    """An SVG path that is a thin level rule, as TeX draws a fraction bar, an
    overline or a table line: (left, right, y, thickness) in points, or None."""
    if not (line := _line(path)):
        return None
    left, top, right, bottom, filled, stroke = line
    width, height = right - left, bottom - top
    # Word and PowerPoint's fraction bars thicken with the type: 1.7 points at 28.
    if width >= 3 and ((filled and (height <= 1.2 or height <= min(3, width / 3))) or (stroke and height <= 0.3)):
        return left, right, (top + bottom) / 2, height
    return None


def _upright(path) -> tuple | None:
    """An SVG path that is a thin upright line, as a box's side: (x, top,
    bottom) in points, or None."""
    if not (line := _line(path)):
        return None
    left, top, right, bottom, filled, stroke = line
    if bottom - top >= 3 and ((filled and right - left <= 1.2) or (stroke and right - left <= 0.3)):
        return (left + right) / 2, top, bottom
    return None


def _boxed(rule: tuple, uprights: list) -> bool:
    """Whether a rule is a box's top or bottom, as of a boxed answer: an
    upright line meets it at both ends. A fraction bar has none."""
    x0, x1, y = rule[:3]
    return all(any(abs(x - end) <= 1 and top - 1 <= y <= bottom + 1 for x, top, bottom in uprights)
               for end in (x0, x1))


def _delimiters(path) -> list:
    """The brackets a filled SVG path draws, one per part (_delimiter), as
    (char, left, top, right, bottom) in points; none unless every part is
    one. Word and PowerPoint draw a formula's pair of braces as one path."""
    if path.get("fill", "none") == "none" or path.get("stroke"):
        return []
    m = [float(x) for x in NUMBER.findall(path.get("transform", ""))]
    a, b, c, d, e, f = m if len(m) == 6 else (1, 0, 0, 1, 0, 0)
    found = []
    for part in re.split(r"(?=M)", path.get("d", "")):
        xy = [float(v) for v in NUMBER.findall(part)]
        points = [(a * x + c * y + e, b * x + d * y + f) for x, y in zip(xy[::2], xy[1::2])]
        if len(points) < 2:  # nothing, or a closed path's closing moveto
            continue
        if not "C" in part and (root := _radical(points)):
            found.append(root)
            continue
        if len(points) < 4 or not (char := _delimiter(points, "C" in part)):
            return []
        found.append((char, min(x for x, _ in points), min(y for _, y in points),
                      max(x for x, _ in points), max(y for _, y in points)))
    return found


def _radical(points: list) -> tuple | None:
    """A root sign Word or PowerPoint draws as one straight-edged outline: a
    bar along its top that runs to its right end, a stroke down from where
    the bar starts to its lowest point, and a hook on its left at mid-height.
    As ("√", left, top, right, bottom, end) in points, right where the bar
    starts, so the sign stands before what the bar covers, and end where the
    bar ends. None for any other shape."""
    xs, ys = [x for x, _ in points], [y for _, y in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    w, h = x1 - x0, y1 - y0
    if len(points) < 6 or h < 6 or w < 0.4 * h:
        return None
    near = max(0.6, 0.06 * h)
    top = [x for x, y in points if y - y0 <= near]
    bottom = [x for x, y in points if y1 - y <= near]
    corner = min(top)
    hook = min(points)  # the leftmost point
    edges = list(zip(points, points[1:] + points[:1]))
    ink = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)) / 2 / (w * h)
    if (max(top) >= x1 - near and max(top) - corner >= 0.15 * w and x0 + near < min(bottom)
            and max(bottom) < corner and y0 + 0.3 * h <= hook[1] <= y1 - 0.1 * h and ink < 0.35):
        return "√", x0, y0, corner, y1, x1
    return None


def _delimiter(points: list, curved: bool) -> str | None:
    """The bracket a filled outline draws, as Word and PowerPoint draw the
    ones that grow to fit a formula instead of setting them in Cambria Math:
    "(", ")", "[", "]", "{", "}" or "|"; None for any other shape. It is tall
    and narrow and its ink a thin stroke, unlike a letter's. An opening one
    reaches out to the right at its ends; a parenthesis hugs its outer side
    over its middle, where a brace only touches it at its point."""
    xs, ys = [x for x, _ in points], [y for _, y in points]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    w, h = x1 - x0, y1 - y0
    if h < 6 or h < 2 * w or w <= 0:  # w 0: a zero-width rule draws nothing
        return None
    edges = list(zip(points, points[1:] + points[:1]))
    ink = abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in edges)) / 2 / (w * h)
    if not curved and ink > 0.8 and w <= 0.25 * h:
        return "|"
    if ink > 0.55:
        return None
    if not curved and all(min(abs(a[0] - b[0]), abs(a[1] - b[1])) < 0.1 for a, b in edges):
        stems = [a[0] for a, b in edges if abs(a[1] - b[1]) >= 0.8 * h]  # a bracket's upright, not a T's
        side = sum(stems) / len(stems) - (x0 + x1) / 2 if stems else 0
        return None if abs(side) < 0.25 * w else "[" if side < 0 else "]"

    def across(y):  # the middle of where the outline crosses height y
        cuts = [a[0] + (y - a[1]) * (b[0] - a[0]) / (b[1] - a[1]) for a, b in edges if min(a[1], b[1]) <= y < max(a[1], b[1])]
        return sum(cuts) / len(cuts) if cuts else None

    middle, top, bottom = across((y0 + y1) / 2), across(y0 + 0.05 * h), across(y1 - 0.05 * h)
    if None in (middle, top, bottom) or abs(lean := ((top + bottom) / 2 - middle) / w) < 0.2:
        return None
    outer = [y for x, y in points if (x - x0 if lean > 0 else x1 - x) <= 0.15 * w]
    kind = "()" if (max(outer) - min(outer)) / h > 0.25 else "{}" if curved else "[]"
    return kind[lean < 0]


def _drawing_pages(svg: Path) -> tuple[set[int], list, float, list, list]:
    """The pages of pdftocairo's SVG with a vector figure: their figure paths,
    less any shape that sits on more than half the pages wherever it is (the
    slide template's), spanning 20 points or more. A figure of level and
    upright lines alone, such as a grid or a number line, is not found. Also,
    for _rebuild_page, each page's thin level rules but a box's (_boxed), the
    page width, each page's drawn brackets (_delimiter) as (char, left,
    top, right, bottom), in points, and each page's figure paths' boxes, for
    formulas._reader to know a figure from a formula. Read as a stream: the
    SVG of a long deck is as big as the PDF."""
    pages, rules, delimiters, uprights, hidden, width = [], [], [], [], 0, 0.0
    try:
        for event, el in ET.iterparse(svg, events=("start", "end")):
            if event == "start" and el.tag == SVG + "svg" and not width:
                m = NUMBER.match(el.get("width") or "")
                width = float(m.group()) if m else 0.0
            if el.tag in SVG_HIDDEN:
                hidden += 1 if event == "start" else -1
            elif event == "start" and el.tag == SVG + "page":
                for kept in (pages, rules, delimiters, uprights):
                    kept.append([])
            elif event == "end" and el.tag == SVG + "path" and not hidden:
                if not pages:  # a one-page SVG has no <page>
                    for kept in (pages, rules, delimiters, uprights):
                        kept.append([])
                if (drawn := _delimiters(el)):
                    delimiters[-1] += drawn
                elif (shape := _figure_shape(el)):
                    pages[-1].append(shape)
                elif (rule := _rule(el)):
                    rules[-1].append(rule)
                elif (side := _upright(el)):
                    uprights[-1].append(side)
            if event == "end":
                el.clear()
    except ET.ParseError:
        return set(), [], 0.0, [], []
    rules = [[r for r in page if not _boxed(r, sides)] for page, sides in zip(rules, uprights)]
    on = Counter(key for shapes in pages for key in {k for k, _ in shapes})
    found, figures = set(), []
    for n, shapes in enumerate(pages, 1):
        own = [box for key, box in shapes if len(pages) <= 2 or on[key] <= len(pages) / 2]
        figures.append(own)
        if own and max(max(b[2] for b in own) - min(b[0] for b in own),
                       max(b[3] for b in own) - min(b[1] for b in own)) >= 20:
            found.add(n)
    return found, rules, width, delimiters, figures


def _picture_pages(listing: str, pages: int) -> set[int]:
    """The pages of a pdfimages listing that hold a figure. Masks, pictures
    drawn smaller than half a square inch (a logo strip, an icon) and any
    picture drawn on more than half the pages (a slide background) do not
    count. Drawn diagrams and typeset math are not pictures, so pdfimages never
    lists them."""
    on = {}  # picture -> pages it is drawn on
    for line in listing.splitlines()[2:]:  # past the header and its rule
        cols = line.split()
        if len(cols) < 14 or cols[2] != "image" or not (cols[0] + cols[3] + cols[4]).isdigit():
            continue
        # An inline picture has "[inline]" where others have the object number
        # and generation, one column less before x-ppi and y-ppi.
        inline = not cols[10].isdigit()
        ppi = cols[11:13] if inline else cols[12:14]
        if not all(p.isdigit() and int(p) for p in ppi):
            continue
        if int(cols[3]) / int(ppi[0]) * int(cols[4]) / int(ppi[1]) < 0.5:
            continue
        # The object number names a picture reused across pages; an inline one is its own.
        key = line if inline else cols[10]
        on.setdefault(key, set()).add(int(cols[0]))
    return {p for drawn in on.values() if len(drawn) <= max(2, pages / 2) for p in drawn}
