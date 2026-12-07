"""Tests for show_pdf and its viewer, an MCP App, through an MCP client."""
import base64
import json
from pathlib import Path

import anyio
from mcp.client.client import Client

from _package import mod


def _pdf(path: Path, pages: int, rotate: int = 0, text: bytes = b"BT /F1 24 Tf 72 742 Td (Hello world) Tj ET") -> Path:
    """A PDF of A4 pages, each saying Hello world in its top left corner, its
    pages turned by rotate degrees; text, the pages' content."""
    kids = " ".join(f"{5 + i} 0 R" for i in range(pages))
    objects = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [%s] /Count %d >>" % (kids.encode(), pages),
               b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
               b"<< /Length %d >>\nstream\n%s\nendstream" % (len(text), text)]
    objects += [b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Rotate %d /Contents 4 0 R "
                b"/Resources << /Font << /F1 3 0 R >> >> >>" % rotate] * pages
    out, places = bytearray(b"%PDF-1.4\n"), []
    for num, body in enumerate(objects, 1):
        places.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (num, body)
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % p for p in places)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    path.write_bytes(bytes(out))
    return path


def test_show_pdf_and_viewer(tmp_path):
    pdf = _pdf(tmp_path / "notes.pdf", 2)
    mod._resolve = int
    mod._copy = lambda ou: {"root": tmp_path} if ou == 7 else None
    mod._pdf_file = lambda ou, copy, topic_id, linked: (pdf, "Notes")
    # one figure with its box, one stored before boxes were
    mod._stored_marks = lambda path: {"figures": [[2, "Figure", "Hello there", "p2-1.jpg", [0.1, 0.05, 0.3, 0.15]],
                                                  [1, "Chart", "Old", "p1-1.jpg"],
                                                  [2, "Table", "", "p2-2.jpg", [0, 0, 1, 0.95]]]}  # the whole scan

    async def run():
        async with Client(mod.mcp) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            assert tools["show_pdf"].meta == {"ui": {"resourceUri": mod.VIEWER}}
            assert tools["view_pdf_page"].meta["ui"]["visibility"] == ["app"]

            (page,) = (await client.read_resource(mod.VIEWER)).contents
            assert page.mime_type == "text/html;profile=mcp-app" and "ui/initialize" in page.text
            assert page.meta == {"ui": {"preferredDisplayMode": "fullscreen"}}

            said = await client.call_tool("show_pdf", {"org_unit_id": 7, "topic_id": 1, "page": 2})
            assert not said.is_error and "page 2 of 2 of 'Notes'" in said.content[0].text, said
            sc = said.structured_content
            assert sc["org_unit_id"] == 7 and len(sc["view_id"]) == 6 and sc["opened"] > 1.7e12, said

            got = await client.call_tool("view_pdf_page", {"org_unit_id": 7, "topic_id": 1, "page": 2})
            (image,) = got.content
            assert image.mime_type == "image/jpeg" and base64.b64decode(image.data)[:2] == b"\xff\xd8"
            found = got.structured_content
            assert {k: found[k] for k in ("page", "pages", "title")} == {"page": 2, "pages": 2, "title": "Notes"}
            assert [w[4] for w in found["words"]] == ["Hello", "world"], found["words"]
            assert found["figures"] == [[0.1, 0.05, 0.3, 0.15, "Figure", "Hello there", "p2-1.jpg"]], found
            left, top, right, bottom = found["words"][0][:4]
            assert 0.1 < left < right < 0.3 and 0 < top < bottom < 0.15, found["words"]

            # viewed_page, by the view id show_pdf gives: what show_pdf opened, then a
            # page the user turned to and what they selected; a page a view loads by
            # itself changes nothing. A second chat's viewer is kept apart.
            mine = said.structured_content["view_id"]
            assert f'viewed_page(view_id="{mine}")' in said.content[0].text, said
            async def viewed(view_id=mine):
                return (await client.call_tool("viewed_page", {"view_id": view_id})).content[0].text
            assert "page 2 of 2 of 'Notes' (org_unit_id 7, topic_id 1)" in await viewed(), await viewed()
            await client.call_tool("view_pdf_page", {"org_unit_id": 7, "topic_id": 1, "page": 1})
            assert "page 2 of 2" in await viewed()
            await client.call_tool("view_pdf_page", {"org_unit_id": 7, "topic_id": 1, "page": 1, "view_id": mine})
            await client.call_tool("view_pdf_select", {"view_id": mine, "page": 1, "text": "Hello\n  world"})
            got = await viewed()
            assert 'page 1 of 2' in got and got.endswith('They selected on it: "Hello world"'), got
            await client.call_tool("view_pdf_select", {"view_id": mine, "page": 2, "text": "a page it is not on"})
            assert "is not on" not in await viewed()

            other = (await client.call_tool("show_pdf", {"org_unit_id": 7, "topic_id": 1, "page": 2})).structured_content["view_id"]
            await client.call_tool("view_pdf_select", {"view_id": other, "page": 2, "text": "elsewhere"})
            assert other != mine and "elsewhere" not in await viewed() and "page 1 of 2" in await viewed()
            assert "elsewhere" in await viewed(other)
            # Without an id: the viewer changed last, said to be maybe another chat's.
            got = await viewed("")
            assert "elsewhere" in got and "may be in another chat" in got, got
            assert "No viewer 'gone'" in await viewed("gone")
            mod.VIEWS_KEPT = 1
            await client.call_tool("view_pdf_page", {"org_unit_id": 7, "topic_id": 1, "page": 2, "view_id": mine})
            assert "No viewer" in await viewed(other) and "page 2 of 2" in await viewed()

            # A figure picked, or a part of the page marked, comes back as an image of it.
            async def picked(**what):
                await client.call_tool("view_pdf_select", {"view_id": mine, "page": 2, **what})
                return (await client.call_tool("viewed_page", {"view_id": mine})).content
            from PIL import Image
            import io
            (said, image) = await picked(figure="p2-1.jpg")
            assert 'picked the figure [Figure: p2-1.jpg] on it, captioned "Hello there", shown below.' in said.text, said
            assert 400 < max(Image.open(io.BytesIO(base64.b64decode(image.data))).size) <= mod.PART
            (said, image) = await picked(box=[0.5, 0.5, 0.75, 0.6])
            assert "marked a part of it, shown below." in said.text and image.mime_type == "image/jpeg", said
            assert len(await picked(figure="p1-1.jpg")) == 1  # no box stored: the words alone
            (said,) = await picked(box=[0.5, 0.5, 0.4, 0.6])  # a box the wrong way round is no mark
            assert "marked" not in said.text and "picked" not in said.text, said

            # The smallest step is taken when no other fits, rather than nothing.
            mod.VIEW_CHARS = 1
            assert (await client.call_tool("view_pdf_page", {"org_unit_id": 7, "page": 1})).content[0].type == "image"

            past = await client.call_tool("show_pdf", {"org_unit_id": 7, "page": 3})
            assert past.is_error and "pages 1 to 2, not 3" in past.content[0].text, past
            # No saved copy: say so, rather than start a download the viewer cannot wait for.
            none = await client.call_tool("view_pdf_page", {"org_unit_id": 8, "page": 1})
            assert none.is_error and "download_course(8)" in none.content[0].text, none

    mod.VIEWING = tmp_path / "_viewing.json"
    anyio.run(run)
    # LearnHarness's agents get neither: its own view shows PDFs.
    names = {t["name"] for t in json.loads(mod._tools_json())}
    assert "get_pdf_pages" in names and not names & {"show_pdf", "view_pdf_page", "view_pdf_select", "viewed_page"}


def test_page_words_on_a_turned_page(tmp_path):
    # pdftotext gives a turned page's words turned, but its size unturned.
    (word, *_), = [w for w in mod._page_words(_pdf(tmp_path / "turned.pdf", 1, rotate=90), 1) if w[4] == "Hello"]
    assert word > 0.7, mod._page_words(tmp_path / "turned.pdf", 1)  # the top left corner, turned right


def test_page_words_on_a_scan(tmp_path):
    # A scan has no words of its own: the lines and formulas read off its image stand in.
    scan = _pdf(tmp_path / "scan.pdf", 1, text=b"")
    assert mod._page_words(scan, 1) == []
    scan.with_name("scan.pdf.math.json").write_text(json.dumps({"size": scan.stat().st_size, "pages": {"1": "x"},
        "scans": {"1": [[59.5, 84.2, 297.5, 168.4, "$$x^2$$"]]}}))
    assert mod._page_words(scan, 1) == [[0.1, 0.1, 0.5, 0.2, "$$x^2$$"]]
