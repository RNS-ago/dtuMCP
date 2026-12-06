"""Tests for dtumcp.textocr: the words of scanned pages."""
import numpy as np

from _package import mod


def test_regions():
    # 8-connected regions of a mask, as boxes (x0, y0, x1, y1, exclusive): a diagonal joins,
    # a gap parts, and a U whose arms meet only at the bottom is one region
    mask = np.zeros((6, 10), bool)
    mask[0, 0] = mask[1, 1] = True
    mask[0:3, 4] = mask[0:3, 6] = mask[2, 4:7] = True
    mask[5, 9] = True
    assert sorted(mod._regions(mask)) == [[0, 0, 2, 2], [4, 0, 7, 3], [9, 5, 10, 6]]


def test_lines():
    # A sure region becomes a box grown as RapidOCR's unclip grows a rectangle, back on the
    # page's scale; a faint one, or one under 3 pixels across, does not
    prob = np.zeros((40, 100), np.float32)
    prob[10:20, 10:50] = 0.9
    prob[30:38, 60:90] = 0.4
    prob[2:3, 80:95] = 0.9  # 2 pixels tall once dilated
    (box, affine, crop), = mod._lines(prob, 2.0, 2.0, (1000, 1000))
    grow = 41 * 11 * 1.6 / (2 * (41 + 11))  # dilated by one pixel each way first
    assert np.allclose(box, ((10 - grow) * 2, (10 - grow) * 2, (51 + grow) * 2, (21 + grow) * 2), atol=1), box  # the crop a whole number of pixels
    assert np.allclose(affine, (1, 0, (10 - grow) * 2, 0, 1, (10 - grow) * 2)) and crop == (round((41 + 2 * grow) * 2), round((11 + 2 * grow) * 2))
    # A line a scan has slanted, 1 down in 20, is cut out along its slant: as tall as the line, not its drift
    prob = np.zeros((60, 220), np.float32)
    for x in range(10, 210):
        prob[20 + x // 20:28 + x // 20, x] = 0.9
    (box, affine, crop), = mod._lines(prob, 1.0, 1.0, (1000, 1000))
    assert abs(affine[3] - 0.05 / np.hypot(1, 0.05)) < 0.005, affine
    assert crop[1] < 9 + 2 * 9 and box[3] - box[1] > 9 + 10, (crop, box)


def test_decode():
    # CTC: the best character a step, repeats merged unless a blank parts them, blanks dropped
    chars = ["", "a", "b", " "]
    steps = np.array([[0.1, 0.8, 0.05, 0.05], [0.1, 0.8, 0.05, 0.05], [0.9, 0.05, 0.03, 0.02],
                      [0.1, 0.7, 0.1, 0.1], [0.1, 0.1, 0.6, 0.2]], np.float32)
    text, score = mod._ctc(steps, chars)
    assert text == "aab" and abs(score - (0.8 + 0.7 + 0.6) / 3) < 1e-6
    assert mod._ctc(np.array([[1.0, 0, 0, 0]], np.float32), chars) == ("", 0.0)


def test_read_off():
    # The models off (DTU_FORMULA_OCR=0, as in the tests): nothing read, no download
    assert mod._scan_lines("x.pdf", 1) == []


def test_read_box(monkeypatch):
    # The box goes on a white page of at least MIN_SIDE a side, unscaled, and
    # its lines come back as one, top to bottom, left to right.
    from PIL import Image
    from dtumcp import textocr
    seen = []
    monkeypatch.setattr(textocr, "_loaded", lambda: ("detector", "recogniser", []))
    monkeypatch.setattr(textocr, "_read_image", lambda image: seen.append(image.size) or [
        ((0, 30, 50, 40), "tip"), ((60, 2, 90, 12), "crack"), ((0, 1, 50, 11), "Fig. 3"), ((55, 31, 90, 41), "field")])
    assert textocr.read_box(Image.new("RGB", (900, 600), "white"), (100, 100, 900, 140)) == "Fig. 3 crack tip field"
    assert seen == [(804, textocr.MIN_SIDE)], seen  # 4 px round the box, cut at the image's edge
    monkeypatch.setattr(textocr, "_loaded", lambda: None)
    assert textocr.read_box(Image.new("RGB", (10, 10)), (0, 0, 5, 5)) == ""
