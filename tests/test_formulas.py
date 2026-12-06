"""Tests for dtumcp.formulas and the rebuild's use of it (_read_formulas)."""
from pathlib import Path

from _package import mod


def test_tidy():
    # Pix2Text's tokens apart by spaces, tidied: a command name keeps the
    # space before a letter, and \  (a space it means) stays.
    got = mod._tidy(r"V ( i , s ) \ = \ \operatorname* { m i n } \{ x \in A \} \ . a ^ { - 1 }")
    assert got == r"V(i,s)\ =\ \operatorname*{min}\{x\in A\}\ .a^{-1}", got
    # % as Pix2Text reads it, in each of its spellings
    for read in (r"1 2 . 6 { \mathcal Y } _ { 0 }", r"1 2 . 6 { { \cal Y } _ { 0 } }", r"1 2 . 6 \mathcal { Y } _ { 0 }"):
        assert mod._tidy(read).replace("{", "").replace("}", "") == r"12.6\%", mod._tidy(read)
    # \fbox takes text, \boxed math; \hfill is layout MathJax does not know
    assert mod._tidy(r"\fbox { \frac { a } { b } }") == r"\boxed{\frac{a}{b}}"
    assert mod._tidy(r"\begin{matrix} { N = p \hfill } \\ \end{matrix}") == r"\begin{matrix}{N=p}\\\end{matrix}"


def test_balanced():
    assert mod._balanced(r"\frac{a}{b}") == r"\frac{a}{b}"
    for broken in (r"\frac{a}{b", r"a}{", r"\begin{array}x\end{matrix}", r"\left( x", r"x \right)",
                   r"\left( x \right) \middle|", "",
                   # nothing read: command names alone, an empty array
                   r"\P", r"\begin{array}{c|c}{}&{}\end{array}",
                   # a figure taken for a formula
                   r"\frac{P}{777777777776\sigma}"):
        assert mod._balanced(broken) is None, broken
    # \leftarrow is no \left
    assert mod._balanced(r"k\leftarrow K") == r"k\leftarrow K"
    # the bar of Pr[ b = b' | ... ] written as \left| is put right
    got = mod._balanced(r"\left[b=b'\left|\begin{array}{l}x\end{array}\right]")
    assert got == r"\left[b=b'\middle|\begin{array}{l}x\end{array}\right]", got


def test_read_formulas():
    # Each formula found on the page's image replaces the lines it covers
    # (most of their runs' width inside its box, which comes in points: the
    # page is in pixels at zoom 1.5 here); a sentence it only touches stays,
    # and a formula covering no line, drawn rather than set in text, goes in
    # where its top falls, an equation number past its box after it, and a
    # label beside a box, which its crop left out, before it; a sentence in
    # the box whose words the LaTeX lacks stays.
    # Nothing found: the rebuild's text as it was.
    def run(top, left, width, font, text):
        return f'<text top="{top}" left="{left}" width="{width}" height="16" font="{font}">{text}</text>'
    page = mod.ET.fromstring("<page number='1' width='900' height='1200'>" + "".join([
        run(100, 100, 300, 0, "Hence it is seen that"),
        run(140, 300, 60, 1, "x = y"),
        run(140, 800, 30, 0, "(3)"),
        run(162, 300, 60, 1, "z = w"),
        run(182, 300, 300, 0, "a sentence read into neither"),
        run(200, 100, 600, 0, "which ends the proof, a sentence the box only touches the end of"),
        run(300, 100, 300, 0, "More text $$5"),  # the page's own $$, set apart
        run(400, 100, 150, 0, "Total energy:"),
        run(400, 400, 200, 1, "E = U + W"),
    ]) + "</page>")
    fonts = {"0": (18, "AB+CMR12"), "1": (18, "AB+CMMI12")}
    found = [((290 / 1.5, 135 / 1.5, 640 / 1.5, 203 / 1.5), r"\begin{gathered}x=y\\z=w\end{gathered}"),
             ((100 / 1.5, 240 / 1.5, 300 / 1.5, 280 / 1.5), r"\int f"),
             ((390 / 1.5, 395 / 1.5, 610 / 1.5, 420 / 1.5), r"E=U+W")]
    lines = [" ".join(line.split()) for line in mod._rebuild_page(page, fonts, [], 1.5, read=lambda sentences, maths: found).splitlines()]
    assert lines == ["Hence it is seen that", r"$$\begin{gathered}x=y\\z=w\end{gathered}\qquad (3)$$",
                     "a sentence read into neither",
                     "which ends the proof, a sentence the box only touches the end of", r"$$\int f$$", "More text $ $5",
                     "Total energy: $$E=U+W$$"], lines
    assert mod._rebuild_page(page, fonts, [], 1.5, read=lambda sentences, maths: []) == mod._rebuild_page(page, fonts, [], 1.5)


def test_detect():
    # The detector's output, in the letterboxed image (768 on the long side:
    # a 1536 x 768 page halves), back in the page's pixels: displayed
    # formulas scored over 0.25, of two overlapping the higher scored; an
    # inline one and a low-scored one left out; a box around another, the
    # one inside kept.
    import numpy as np
    from PIL import Image
    rows = [(100, 50, 40, 20, .1, .9), (101, 50, 40, 20, .1, .8), (300, 100, 50, 10, .9, .1), (500, 200, 20, 20, .05, .2),
            (400, 300, 60, 20, .2, .7), (400, 300, 120, 80, .1, .95)]

    class Session:
        def run(self, names, feed):
            assert feed["images"].shape == (1, 3, 384, 768), feed["images"].shape
            return [np.array(rows, dtype=np.float32).T[None]]
    mod._loaded = lambda: (None, None, None, Session())
    got = mod._detect(Image.new("RGB", (1536, 768), "white"))
    assert got == [(160.0, 80.0, 240.0, 120.0), (740.0, 580.0, 860.0, 620.0)], got


def test_leftover():
    # the lines of a box around another, above and below it, each a box; the
    # rows of the one inside and REACH around it are left out
    import numpy as np
    grey = np.full((300, 200), 255, dtype=np.int16)
    grey[20:40, 30:150] = 0     # a line above
    grey[100:140, 30:150] = 0   # the formula inside
    grey[150:155, 30:150] = 0   # a script of it, within REACH: its
    grey[200:215, 30:90] = 0    # a line below, with a fraction's gap
    grey[220:235, 30:90] = 0
    grey[260:265, 30:90] = 0    # a speck, under LINE_HEIGHT
    got = mod._leftover(grey, (10, 10, 190, 290), [(30, 100, 150, 140)])
    assert got == [(10, 20.0, 190, 40.0), (10, 200.0, 190, 235.0)], got


def test_grown():
    # a box that cuts a formula's ink grows to take it in, and no further than REACH
    import numpy as np
    grey = np.full((100, 200), 255, dtype=np.int16)
    grey[20:41, 30:61] = 0  # the formula
    assert mod._grown(grey, (35, 25, 55, 35), 255.0) == (30, 20, 61, 41)
    grey[:, 100:200] = 0  # ink as far as the edge: REACH pixels at most
    assert mod._grown(grey, (120, 40, 140, 60), 255.0) == (120 - mod.REACH, 40 - mod.REACH, 140 + mod.REACH, 60 + mod.REACH)


def test_reader_off():
    # DTU_FORMULA_OCR=0 (as the tests set it): no model, no reader, the rebuild's text stands
    assert mod._reader(Path("x.pdf"), 1) is None


def test_decoder():
    # byte-level BPE: Ġ is a space's stand-in, Ã© the bytes of é; special tokens are left out
    decode = mod._decoder({"model": {"vocab": {"<s>": 1, "</s>": 2, "a": 5, "Ġ^": 6, "Ã©": 7}},
                           "added_tokens": [{"id": 1, "special": True}, {"id": 2, "special": True}]})
    assert decode([1, 5, 6, 7, 2]) == "a ^é", decode([1, 5, 6, 7, 2])


def test_reader(tmp_path):
    # read renders the page once, at 150 dpi, grows each detected box to its
    # ink, and gives the box in points with the model's LaTeX; when the crop
    # as cut gives nothing usable, the cleaned crop gets a second go. A
    # stand-in detector and model here.
    content = b"0 g 100 100 80 30 re f"  # the formula: 100-180 pt across, 170-200 pt from the top
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
               b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 300] /Contents 4 0 R >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content)]
    out, places = bytearray(b"%PDF-1.4\n"), []
    for num, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (num, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % p for p in places)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    pdf = tmp_path / "page.pdf"
    pdf.write_bytes(bytes(out))
    seen = []
    mod._loaded = lambda: ("encoder", "decoder", "tokenizer", "detector")
    mod._detect = lambda image: [(200, 360, 380, 400)]  # in pixels, cutting the formula's bottom
    mod._recognise = lambda image: seen.append(image.size) or ("x ^ { 2 }" if len(seen) == 1 else None)
    read = mod._reader(pdf, 1)
    (box, latex), = read()
    assert latex == "x^{2}" and len(seen) == 1, (latex, seen)
    assert box[3] > 200 * 72 / 150 + 3 and box[3] <= 200.5 * 72 / 72 and box[0] == 200 * 72 / 150, box  # grown to 200 pt
    assert read() is read()  # worked out once
    # nothing usable as cut: the second try, on the cleaned crop, is what counts
    seen.clear()
    mod._read.clear()  # the same crops: read afresh, not from the cache
    mod._recognise = lambda image: seen.append(image.size) or ("\\ \\ \\" if len(seen) == 1 else "y")
    # and its box is the ink it kept (100-180 pt across), not the detector's, as lines it cut off are not read
    (cleaned, latex), = mod._reader(pdf, 1)()
    assert latex == "y" and len(seen) == 2 and abs(cleaned[0] - 100) < 0.5 and abs(cleaned[2] - 180) < 0.5, (cleaned, seen)
    # a sentence's line cut by the box's top is painted out (163-164.5 pt, a word 156-168 pt);
    # a word on the formula's own rows stays, however far it reaches sideways
    content = b"0 g 100 100 80 30 re f 100 134.5 80 1.5 re f"
    stream = b"<< /Length %d >>\nstream\n%s\nendstream" % (len(content), content)
    pdf.write_bytes(bytes(out).replace(objects[3], stream).replace(b"startxref\n%d" % xref, b"startxref\n%d" % (xref + len(stream) - len(objects[3]))))
    import numpy as np
    crops = []
    mod._detect = lambda image: [(200, 344, 380, 400)]
    mod._read.clear()
    mod._recognise = lambda image: crops.append(np.asarray(image.convert("L"))) or "y"
    mod._reader(pdf, 1)([(100, 156, 180, 168), (40, 172, 180, 198)])
    assert crops[0][:13].min() > 128 and crops[0][20:].min() < 50, (crops[0][:13].min(), crops[0][20:].min())
    # a figure path filling the detector's box (96-182 by 173-192 pt) makes it a figure, never read;
    # an arrow crossing it, reaching outside, does not
    mod._recognise = lambda image: "y"
    assert mod._reader(pdf, 1, [(100, 175, 180, 190)])() == []
    assert len(mod._reader(pdf, 1, [(50, 100, 150, 190)])()) == 1
    # nor do symbols drawn as outlines, each smaller than a letter, however many
    assert len(mod._reader(pdf, 1, [(x, 175, x + 8, 183) for x in range(100, 180, 8)])()) == 1
    # the same crop again, in another page's reader: read once, from the cache after
    mod._read.clear()
    calls = []
    mod._recognise = lambda image: calls.append(1) or "z"
    assert mod._reader(pdf, 1)() == mod._reader(pdf, 1)() and len(calls) == 1, calls


def test_cleaned():
    # a band of ink at the top edge, shorter than the formula's, goes; then the crop is cut to its ink
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (200, 80), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 0, 40, 5), fill="black")  # a fragment of the line above
    draw.rectangle((50, 30, 150, 70), fill="black")  # the formula
    cleaned, kept = mod._cleaned(image)
    assert cleaned.size == (101 + 16, 41 + 16) and kept == (50, 30, 151, 71), (cleaned.size, kept)
    assert mod._cleaned(Image.new("RGB", (50, 20), "white")) is None  # no ink


def test_sentences():
    # the words of a line of text, in points, for the reader to paint out; its math stays,
    # and a line of math gives none
    def run(top, left, width, font, text):
        return f'<text top="{top}" left="{left}" width="{width}" height="16" font="{font}">{text}</text>'
    page = mod.ET.fromstring("<page number='1' width='900' height='1200'>" + "".join([
        run(100, 100, 200, 0, "The area is calculated"), run(100, 320, 20, 1, "h"),
        run(140, 300, 120, 1, "x = y + z"),
    ]) + "</page>")
    fonts = {"0": (18, "AB+CMR12"), "1": (18, "AB+CMMI12")}
    told = []
    mod._rebuild_page(page, fonts, [], 1.5, read=lambda sentences, maths: told.append(sentences) or [])
    assert told == [[(100 / 1.5, 100 / 1.5, 300 / 1.5, 116 / 1.5)]], told


def test_trimmed():
    # a line of text the box cut into, running off the crop's side, goes; a numerator within the formula's width stays
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (200, 80), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 60, 6), fill="black")  # the sentence above, cut by the box
    draw.rectangle((40, 20, 160, 70), fill="black")  # the formula
    assert mod._trimmed(image)[1] == (0, 18, 200, 80) and mod._trimmed(image)[0].size == (200, 62)  # from 2 px above the formula
    numerator = Image.new("RGB", (200, 80), "white")
    draw = ImageDraw.Draw(numerator)
    draw.rectangle((90, 0, 110, 6), fill="black")  # its own numerator, cut at the top
    draw.rectangle((40, 20, 160, 70), fill="black")
    assert mod._trimmed(numerator) == (numerator, (0, 0, 200, 80))
    # the tip of a descender left above the formula, 1 row high and 8 rows off it, goes too
    tip = Image.new("RGB", (200, 80), "white")
    draw = ImageDraw.Draw(tip)
    draw.rectangle((50, 10, 54, 10), fill="black")
    draw.rectangle((40, 20, 160, 70), fill="black")
    assert mod._trimmed(tip)[1] == (0, 18, 200, 80), mod._trimmed(tip)[1]


def test_numbered():
    # an equation number at the margin, far right of a short formula, is cut off to be read alone;
    # a formula's own wide gap before a long part is not
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (900, 60), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((10, 10, 200, 50), fill="black")  # the formula
    draw.rectangle((860, 20, 885, 40), fill="black")  # (1)
    formula, number = mod._numbered(image)
    assert formula.size == (206, 60) and number.size == (42 + 2 * 37, 37 + 2 * 18), (formula.size, number.size)  # tight, then margins
    draw.rectangle((700, 10, 885, 50), fill="black")  # now a wide part, not a number
    assert mod._numbered(image) == (image, None)
    draw.rectangle((700, 10, 885, 50), fill="white")
    draw.rectangle((860, 20, 885, 40), fill="black")
    formula, number = mod._numbered(image, whole=False)  # a number the box cut through: left out
    assert formula.size == (206, 60) and number is None, (formula.size, number)


def test_found(monkeypatch):
    # The layout's displayed formulas and the detector's, less the
    # detector's in a picture (a figure's label): of two overlapping, the
    # layout's, unless the detector's takes it in whole, as an aligned block
    # whose lines the layout boxed one by one.
    from dtumcp import layout
    monkeypatch.setattr(layout, "_layout", lambda image: [
        ("text", (0, 0, 500, 40), .9), ("display_formula", (100, 100, 300, 150), .9), ("image", (0, 400, 500, 600), .9),
        ("display_formula", (100, 700, 300, 730), .9), ("display_formula", (100, 740, 300, 770), .9)])
    monkeypatch.setattr(mod.formulas, "_detect", lambda image: [
        (130, 98, 290, 152), (100, 200, 300, 240), (50, 450, 120, 480), (95, 695, 305, 775)])
    assert mod._found(None) == [(100, 100, 300, 150), (100, 200, 300, 240), (95, 695, 305, 775)]
    # A formula set in the picture, its box mostly the text layer's math
    # (boxes in points, the page at 150 dpi), stays; a layout formula that
    # took in a sentence's words beside the detector's box gives way to it.
    pt = lambda *box: tuple(v * 72 / 150 for v in box)
    monkeypatch.setattr(layout, "_layout", lambda image: [
        ("image", (0, 400, 500, 600), .9), ("display_formula", (100, 800, 600, 900), .9)])
    monkeypatch.setattr(mod.formulas, "_detect", lambda image: [
        (50, 450, 120, 480), (200, 500, 400, 530), (100, 800, 300, 900)])
    assert mod._found(None, [pt(450, 840, 550, 860)], [pt(205, 502, 395, 528)]) == [
        (200, 500, 400, 530), (100, 800, 300, 900)]
    assert mod._found(None) == [(100, 800, 600, 900)]
    # A layout block over two of the detector's lines gives way to them.
    monkeypatch.setattr(layout, "_layout", lambda image: [("display_formula", (100, 100, 500, 300), .9)])
    monkeypatch.setattr(mod.formulas, "_detect", lambda image: [(110, 110, 480, 180), (110, 220, 480, 290)])
    assert mod._found(None) == [(110, 110, 480, 180), (110, 220, 480, 290)]
    # Of two all but the same boxes, the detector's.
    monkeypatch.setattr(layout, "_layout", lambda image: [("display_formula", (100, 100, 500, 200), .9)])
    monkeypatch.setattr(mod.formulas, "_detect", lambda image: [(103, 101, 497, 201)])
    assert mod._found(None) == [(103, 101, 497, 201)]
    # The layout's inner box of a formula it boxed whole goes with it.
    monkeypatch.setattr(layout, "_layout", lambda image: [
        ("display_formula", (100, 100, 500, 200), .9), ("display_formula", (110, 110, 300, 190), .9)])
    monkeypatch.setattr(mod.formulas, "_detect", lambda image: [])
    assert mod._found(None) == [(100, 100, 500, 200)]


def test_layout(monkeypatch):
    # The model's rows (class, score, box in the page's pixels, place in the
    # reading order) over SCORE, in that order, named by its labels; the page
    # goes in squeezed to SIZE x SIZE, with its scale each way.
    import numpy as np
    from PIL import Image
    from dtumcp import layout
    rows = [(2, .9, 0, 300, 100, 340, 5), (0, .4, 0, 0, 10, 10, 0), (1, .8, 0, 10, 100, 50, 1)]

    class Session:
        def run(self, names, feed):
            assert feed["image"].shape == (1, 3, 800, 800), feed["image"].shape
            assert feed["scale_factor"].tolist() == [[2.0, 1.0]], feed["scale_factor"]
            return [np.array(rows, dtype=np.float32)]
    monkeypatch.setattr(layout, "_loaded", lambda: (Session(), ["text", "header", "display_formula"]))
    got = layout._layout(Image.new("RGB", (800, 400), "white"))
    assert [(k, b) for k, b, _ in got] == [("header", (0.0, 10.0, 100.0, 50.0)), ("display_formula", (0.0, 300.0, 100.0, 340.0))], got


def test_spelled():
    # A word the reader got one letter off from the text layer under its box
    # takes the text layer's spelling; command names, words it has and words
    # with two near ones stay.
    runs = [{"text": "if c1 ≠ c2 then return 1"}, {"text": "KeyGen() Keys Kept"}]
    assert mod._spelled(r"\mathrm{if~lhen~return}\,\mathsf{KeyGer}()\,\mathrm{Keps}\,\mathrm{thin}", runs) == \
        r"\mathrm{if~then~return}\,\mathsf{KeyGen}()\,\mathrm{Keps}\,\mathrm{then}"


def test_figures():
    # Images and charts over SMALL of the page, and tables the text layer has
    # no words in (a picture of one), in reading order; each with the caption
    # nearest above or below it and across from it, unless a table is nearer.
    from dtumcp import layout
    blocks = [("image", (0, 0, 5, 5), .9),  # an icon
              ("image", (100, 100, 500, 400), .9), ("figure_title", (100, 410, 500, 430), .9),
              ("chart", (600, 100, 900, 400), .9),  # its caption is not across from it, nor too far
              ("figure_title", (100, 900, 500, 920), .9),
              ("table", (100, 500, 500, 600), .9), ("figure_title", (100, 470, 500, 490), .9),
              ("table", (600, 500, 900, 600), .9)]
    words = [(610, 510, 650, 520, "a"), (660, 510, 700, 520, "b"), (710, 510, 750, 520, "c")]
    got = layout._figures(blocks, (1000, 1000), words)
    assert got == [("Figure", (100, 100, 500, 400), (100, 410, 500, 430)), ("Chart", (600, 100, 900, 400), None),
                   ("Table", (100, 500, 500, 600), (100, 470, 500, 490))], got
    # a caption a table that is text is nearer to goes with neither
    blocks = [("image", (100, 100, 500, 400), .9), ("table", (100, 450, 500, 600), .9),
              ("figure_title", (100, 430, 500, 445), .9)]
    words = [(110 + 40 * i, 460, 140 + 40 * i, 470, "w") for i in range(5)]
    assert layout._figures(blocks, (1000, 1000), words) == [("Figure", (100, 100, 500, 400), None)]
