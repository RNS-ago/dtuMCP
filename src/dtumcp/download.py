"""Downloading courses and terms, in the background, with a status line."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
from datetime import datetime
from collections import Counter
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from itertools import count
from pathlib import Path
from urllib.parse import quote

import anyio
from mcp.server.mcpserver import Context

from .app import DOWNLOADS, LE, RUN
from .client import _client, _get
from .courses import _copy, _stored_marks
from .pdfmath import MARKER, _math_count, _math_text, _original, _page_marks, _rotated, _save, _tex_maps
from .files import (
    REFERENCE, _course_name, _d2l_file, _dedupe_linked, _file_topics, _relink, _safe,
    _save_attachment, _save_linked, _save_topic, _stem,
)
from .index_page import _index_html, _search_entry, _search_pages, _write_landing
from .search import _index, _sync_index
from . import formulas, layout, tasks, textocr


def _course(ou: int, ctx: Context | None = None) -> dict:
    """A course's offline copy, downloading the course first if it has none.
    Course material is read from the copy once it exists, so the first read
    of a course is slow and every later one is local. For an MCP client the
    download goes through _background, as download_course's does: it shares
    a download already running and leaves a long one in the background."""
    copy = _copy(ou)
    if copy is None:
        if ctx is None:
            _download(ou)
        else:
            # collect=False: a read has no room for other downloads' summaries,
            # so they wait in _waiting for a download tool to give them.
            note = _background(f"course {ou}", f"course {ou}", f"download_course({ou})",
                               lambda report: _summary([_download(ou, report=report)]), ctx, collect=False)
            if _copy(ou) is None:  # still running, or another download is
                raise RuntimeError(f"Course {ou} has no offline copy yet. {note}")
        copy = _copy(ou)
    return copy


# Claude Desktop gives up on a tool call after 140 s, progress or not, and a
# term's download takes minutes. So an MCP call waits this long and then
# leaves the download running; calling again picks it up.
JOB_WAIT = 110
# A finished download's summary waits this long for the call that collects
# it. Later, a call with its key is a new request (a refresh days on, after
# reads used the copy without collecting it), so it downloads again.
JOB_KEEP = 600
_job = {}  # the download running in the background, if any
_waiting = {}  # finished downloads nobody has collected yet, by key
_job_lock = threading.Lock()  # MCP runs sync tools in parallel threads
_course_locks = {}  # one per org unit id: two downloads of a course write the same files


def _start(key: str, label: str, call: str, work) -> dict:
    """Start work(report) in a thread as the background job. Called holding _job_lock."""
    job = {"key": key, "label": label, "call": call, "last": "", "start": time.monotonic(),
           "done": threading.Event()}

    def run():
        try:
            job["result"] = work(lambda text: job.__setitem__("last", text))
        except Exception as e:  # handed to the call that collects it
            job["error"] = e
        finally:
            job["ended"] = time.monotonic()
            job["done"].set()

    _job["now"] = job
    threading.Thread(target=run, daemon=True).start()
    return job


def _background(key: str, label: str, call: str, work, ctx: Context | None, collect: bool = True) -> str:
    """Run work(report) -- a download -- and return what it returns. From
    the command line it simply runs. For an MCP client it runs in a thread,
    one at a time, and the call waits up to JOB_WAIT seconds for it; if it
    is still going, the call says so and the next call with the same key
    waits on, and returns its summary once done. A finished download nobody
    collected does not block another key: it moves to _waiting, where a call
    with its key gets its summary, and a collect call puts every waiting
    summary ahead of its own. A summary left uncollected past JOB_KEEP
    seconds is dropped."""
    if ctx is None:
        return work(lambda text: None)
    with _job_lock:
        stale = lambda j: j["done"].is_set() and time.monotonic() - j["ended"] > JOB_KEEP
        if _job.get("now") and stale(_job["now"]):
            _job.pop("now")
        for old in [k for k, w in _waiting.items() if stale(w)]:
            del _waiting[old]
        job, earlier = _job.get("now"), ""
        if job and job["key"] != key and job["done"].is_set():
            _waiting[job["key"]] = _job.pop("now")
            job = None
        if not job and key in _waiting:  # finished, not yet collected: its result, once
            job = _waiting.pop(key)
        if collect:
            earlier = "".join(
                f"The earlier download of {w['label']} failed: {w['error']}\n\n" if "error" in w
                else f"The earlier download of {w['label']} finished:\n{w['result']}\n\n"
                for w in _waiting.values())
            _waiting.clear()
        if job and job["key"] != key:
            return (f"{earlier}Another download, {job['label']}, is still running. Wait for it with "
                    f"{job['call']} before starting this one.")
        if not job:
            job = _start(key, label, call, work)
    # Run as an MCP task, the call has no client deadline to beat.
    wait = JOB_WAIT if tasks.current.get() is None else float("inf")
    report, sent, until = _reporter(ctx), None, time.monotonic() + wait
    while not job["done"].wait(1) and time.monotonic() < until:
        if job["last"] != sent:
            sent = job["last"]
            report(sent)
    if not job["done"].is_set():
        return (f"{earlier}The download of {label} is still running after {int(time.monotonic() - job['start'])} s"
                f"{': ' + job['last'].strip() if job['last'].strip() else ''}. It goes on in the background. "
                f"Call {call} again for its progress, and its summary once it is done.")
    with _job_lock:
        if _job.get("now") is job:  # a parallel call may have collected it already
            _job.pop("now")
    if "error" in job:
        if earlier:
            raise RuntimeError(f"{earlier}{job['error']}") from job["error"]
        raise job["error"]
    return earlier + job["result"]


COLUMNS = ("files", "pictures", "announcements", "links", "videos", "broken")


def _code(name: str) -> str:
    """The course number a course name starts with, to label its summary row."""
    found = re.match(r"\d{5}\b", name)
    return found.group() if found else name[:20]


def _summary(rows: list) -> str:
    """What the download tools end with: a row of counts per course, then
    what went wrong, formula reading that could not start too, then where to browse. rows are _download's results;
    a course that failed outright has None for counts."""
    width = max(len(code) for code, _, _ in rows)
    table = [" " * width + "".join(f"  {c}" for c in COLUMNS)]
    table += [
        code.ljust(width) + "".join(f"  {counts[c]:>{len(c)}}" for c in COLUMNS)
        for code, counts, _ in rows if counts
    ]
    out = [f"  {line}" for line in table] if len(table) > 1 else []
    problems = [
        line
        for code, _, found in rows for head, details in found
        for line in [f"  ✗ {code}: {head}", *(f"      {d}" for d in details)]
    ]
    # silent otherwise: math pages saved without their $$ formulas, scans without their words
    if missing := formulas._missing or textocr._missing:
        problems.append(f"  ✗ Page images were not read, so math pages have no $$ formulas and scanned pages "
                        f"no text ({missing}). Fix that (a missing module: install dtumcp again, with "
                        f"uv tool install --reinstall), then run {RUN} reprocess --force.")
    elif layout._missing:  # formulas are still found, by the detector alone
        problems.append(f"  ✗ The page layout model could not be had ({layout._missing}), so some displayed "
                        f"formulas are missed and labels in figures read as formulas. Fix that, then run "
                        f"{RUN} reprocess --force.")
    # shortcut: the lists are the process's, so two runs at once in one MCP server share them; per run if that matters
    failed = [*formulas._failed, *textocr._failed]
    formulas._failed.clear(), textocr._failed.clear()
    if failed:
        name, page, error = failed[0]
        pages = len({(n, p) for n, p, _ in failed})
        problems.append(f"  ✗ {pages} page image{'s' if pages > 1 else ''} could not be read, so "
                        f"{'they lack' if pages > 1 else 'it lacks'} $$ formulas or scanned text (first: {name} "
                        f"page {page}, {error}). Fix that, then run {RUN} reprocess --force.")
    if problems:
        out += ["", *problems]
    out += ["", f"  Open {DOWNLOADS / 'index.html'} to see every course."]
    return "\n".join(out).lstrip("\n")


def _status(*parts: tuple[str, str], keep: bool = False) -> None:
    """Rewrite the live status line on stderr, or leave it behind with keep.
    parts are (SGR colour code, text) pairs, cut to the terminal's width.
    Only on a terminal: under an MCP client stderr goes to a log, where a line
    per file would only fill it."""
    if not sys.stderr.isatty():
        return
    room, line = shutil.get_terminal_size().columns - 1, ""
    for colour, text in parts:
        text = text[:room]
        room -= len(text)
        line += f"\033[{colour}m{text}\033[0m" if colour and not os.environ.get("NO_COLOR") else text
    print("\r\033[K" + line, end="\n" if keep else "", file=sys.stderr, flush=True)


def _reporter(ctx: Context | None):
    """Send each status line to an MCP client as a progress notification too,
    or as an MCP task's statusMessage. A no-op from the CLI, and in the SDK
    when the client asked for none."""
    if ctx is None:
        return lambda text: None
    if task := tasks.current.get():
        return partial(tasks.progress, task)
    # The spec wants progress to rise with every notification. The counts
    # restart each step, so they ride in the message and this only ticks.
    ticks = count(1)
    # Tools run in an anyio worker thread; the notification goes out on the
    # event loop.
    return lambda text: anyio.from_thread.run(partial(ctx.report_progress, next(ticks), None, text))


def _each(pool, fn, items, phase: str, say) -> list:
    """pool.map that reports "phase 12/245" through say as results come in."""
    items, out = list(items), []
    say(phase, 0, len(items))
    for result in pool.map(fn, items):
        out.append(result)
        say(phase, len(out), len(items))
    return out


def _marks_each(pool, paths: list, phase: str, say) -> list:
    """_page_marks of each PDF, counted by page as "phase 12/245": each page's
    layout (its figures) and its displayed formulas take most of the time,
    and one long lecture takes minutes. Their pages are counted first
    (_math_count, pdftohtml alone: well under a second for a course)."""
    paths = list(paths)
    total = sum(pool.map(_math_count, paths))
    done, lock = [0], threading.Lock()

    def step():
        with lock:
            done[0] += 1
            # the layout's formula pages (pdfmath._marks) are found on the way, past the count
            say(phase, min(done[0], total), total)
    say(phase, 0, total)
    return list(pool.map(lambda path: _page_marks(path, step), paths))


def _download(ou: int, prefix: str = "", report=lambda text: None, force: bool = False) -> tuple:
    """download_course's work, for one org unit id. prefix leads the status
    line, so a term download can say which course of how many it is on.
    report gets the same line as plain text, for _reporter. Returns a row
    for _summary: the course number, its counts and its problems. Two
    downloads of one course in this process take turns. force builds the
    copy afresh, so files the course no longer has go too."""
    with _course_locks.setdefault(ou, threading.Lock()):
        try:
            return _fetch_course(ou, prefix, report, force)
        finally:  # a forced download that failed leaves its half-built copy here
            shutil.rmtree(_staging(ou), ignore_errors=True)
            try:
                _staging(ou).parent.rmdir()
            except OSError:
                pass  # absent, or another course's forced download is using it


def _staging(ou: int):
    """Where a forced download builds its copy, a level deeper than _copies
    looks, so the old copy is the one read until the new one is whole."""
    return DOWNLOADS / "_partial" / str(ou)


def _without_hidden(texts: list, hidden: list) -> None:
    """Take text set at size 0 (_hidden_text, as [page, text] pairs) out of
    a file's search text, a string per page, in place."""
    for n, text in hidden:
        if 0 < n <= len(texts or ()):
            texts[n - 1] = texts[n - 1].replace(" ".join(text.split()), "").strip()


def _sayer(name: str, prefix: str, report):
    """The status line of one course's download or reprocess, as say(what, done, total)."""
    def say(what, done=0, total=0):
        bar, tally = [], f" {done}/{total}" if total else ""
        if total:
            filled = 12 * done // total
            bar = [("36", "█" * filled), ("2", "░" * (12 - filled) + " ")]
        # Counts first: a long course name is what gets cut.
        _status(("2", "    " + prefix), *bar, ("1", what + tally), ("2", " · "), ("", name))
        report(f"{prefix}{what}{tally} · {name}")
    return say


def _fetch_course(ou: int, prefix: str, report, force: bool = False) -> tuple:
    name = _course_name(ou)
    say = _sayer(name, prefix, report)
    say("reading the course")
    modules = _get(f"/d2l/api/le/{LE}/{ou}/content/toc").get("Modules")
    news = _get(f"/d2l/api/le/{LE}/{ou}/news/")
    jobs = list(_file_topics(modules))
    atts = [(n["Id"], a) for n in news for a in n.get("Attachments") or []]

    final = DOWNLOADS / _safe(name)
    root = _staging(ou) if force else final
    # Each file's SHA-256 as DTU Learn sent it. One the last download saved
    # alike, with this processing, is left on disk as it is and not read
    # again: the rest of the course is done anew (fresh, for _process).
    before = None if force else _copy(ou)
    known = {(before["root"] / rel).resolve(): digest for rel, digest in (before.get("sent") or {}).items()} \
        if before and before.get("processing") == PROCESSING else {}
    sent, fresh = {}, set()

    def kept(dest, content):
        sent[dest] = digest = hashlib.sha256(content).hexdigest()
        if known.get(dest.resolve()) == digest and dest.exists():
            return True
        fresh.add(dest.resolve())
        return False
    shutil.rmtree(_staging(ou), ignore_errors=True)  # left by a process that died mid-download
    root.mkdir(parents=True, exist_ok=True)
    # ponytail: eight at a time; a course is a few hundred files at most, so
    # nothing here needs a rate limiter or a resumable queue.
    with _client() as c, ThreadPoolExecutor(max_workers=8) as pool:
        # Saved by title, so titles one unit shares (also once cut to length,
        # or differing only in case) get their topic ids too.
        place = [tuple(p.lower() for p in parents) + (_stem(t.get("Title", ""), Path(t.get("Url") or "").suffix).lower(),)
                 for parents, t in jobs]
        shared = Counter(place)
        tasks = [partial(_save_topic, c, ou, root, *job, shared[at] > 1, kept=kept) for job, at in zip(jobs, place)]
        tasks += [partial(_save_attachment, c, ou, root, *job, kept=kept) for job in atts]
        results = _each(pool, lambda task: task(), tasks, "files", say)
        keys = [t["TopicId"] for _, t in jobs] + [(nid, a["FileId"]) for nid, a in atts]
        files = {key: p for key, (p, _) in zip(keys, results) if p}
        refs = set()

        def fetch_linked(pages):
            # The index and every saved HTML page can show pictures and link to
            # files in D2L's file area. Fetch each of those once.
            refs.update(url for html in pages.values() for m in REFERENCE.finditer(html)
                        if (url := _d2l_file(m.group(2))))
            return dict(_each(pool, lambda url: _save_linked(c, root, url, kept), refs, "pictures and linked files", say))

        linked = _process(root, ou, name, modules, news, files, fetch_linked, pool, say,
                          {"saved": f"{datetime.now():%Y-%m-%d %H:%M}"}, fresh if known else None, sent)
    if root != final:
        # The whole new copy takes the old one's place; the old one goes only then.
        old = root.with_name(f"{ou}.old")
        shutil.rmtree(old, ignore_errors=True)
        if final.exists():
            final.rename(old)
        try:
            root.rename(final)
        except OSError:
            if old.exists():
                old.rename(final)  # the old copy back, or the course would have none
            raise
        shutil.rmtree(old, ignore_errors=True)
    _finish(name, prefix, say)
    problems = []
    failed = [err for p, err in results if err]
    if failed:
        problems.append((f"{len(failed)} files failed", failed))
    if len(refs) > len(linked):
        problems.append((f"{len(refs) - len(linked)} pictures or linked files could not be "
                         "fetched; the pages link to them online", []))
    return _code(name), _counts(modules, news, files, linked), problems


# Which processing made a course's saved copy, kept in its record. Bump it
# when a change alters what _process or _resave makes of the same files, so
# dtumcp update reprocesses the courses an older version saved.
PROCESSING = 10  # 2: displayed formulas read from the page image (formulas.py); 3: equation
# numbers read apart, topic files no longer named Lecture01.pdf.pdf (_stem; a copy saved before keeps those names until download_course --force); 4: of nested formula boxes, the inner ones;
# 5: a page's own $$ set apart, \fbox read as \boxed (pdfmath.DOLLARS, formulas._tidy)
# 6: the displayed formulas of scanned pages, with no text layer (pdfmath._scanned)
# 7: the words of scanned pages too (textocr)
# 8: displayed formulas found by the page's layout too, figures told by it (layout.py, formulas._found);
# the words beside a formula's box, or in it but not read, kept; one-letter slips spelled as the text layer has them (pdfmath)
# 9: every page's figures marked in its text and cut out beside the PDF (pdfmath._figure_pages, layout._figures)
# 10: pages whose layout has a displayed formula read as math pages too; two columns of text read one after the other,
# and words Word sets apart by a narrow space kept apart (pdfmath._gutter, _rebuild_page)


def _with_scans(pages: list, path: Path, marks: dict | None) -> list:
    """A PDF's search text, a string a page, with its scanned pages' (marks)
    words and formulas as read from their images (.math.json), less their
    figures' markers: pdftotext has nothing for them."""
    scans = (marks or {}).get("scanned")
    if not scans:
        return pages
    read = _math_text(path)
    pages = list(pages) + [""] * (max(scans) - len(pages))
    for n in scans:
        if str(n) in read:
            pages[n - 1] = " ".join(MARKER.sub("", read[str(n)]).split())  # its figures' markers are not words
    return pages


def _rotations() -> dict:
    """The turns rotate made, {org unit id: {saved path in the course's folder:
    {page: degrees clockwise}}}, all as text: kept beside the course folders,
    as a download saves DTU Learn's copy anew and --force replaces the folder."""
    try:
        return json.loads((DOWNLOADS / "_rotations.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _turn_saved(root: Path, ou: int, paths) -> None:
    """Turn these saved PDFs' pages as rotate recorded (_rotated), made from
    the file as it is without an earlier turn: so again after a download."""
    turns = _rotations().get(str(ou), {})
    for path in paths:
        if (pages := turns.get(path.relative_to(root).as_posix())) is None:
            continue
        data = path.read_bytes()
        try:
            turned = _rotated(data, {int(n): t for n, t in pages.items()})
        except ValueError:  # DTU Learn's copy now has fewer pages than were turned: left as sent
            continue
        if turned != data:
            part = path.with_name(path.name + ".turning")
            part.write_bytes(turned)
            part.replace(path)


def _process(root, ou: int, name: str, modules, news, files: dict, fetch_linked, pool, say, stamp: dict,
             fresh=None, sent=None) -> dict:
    """What a download does with a course's saved files, and a reprocess does
    again: their search text, the marks and rebuilt math of the PDFs, the
    index page, the files the pages link to (fetch_linked(pages) gives them,
    {url: path}), _search.js, and the record the reading tools answer from,
    with stamp's keys ({"saved": ...}) in it. files is {topic id or (news
    id, file id): path}. fresh, a set of resolved paths, limits the PDFs
    whose marks are worked out again to those (rotate's, or a download's new
    and changed files): the rest keep the record's. sent, {path: SHA-256 as
    DTU Learn sent it}, goes in the record for the next download. Returns
    the linked files, deduplicated."""

    def marks_of(paths, phase):
        again = [p for p in paths if fresh is None or p.resolve() in fresh or _stored_marks(p) is None]
        done = dict(zip(again, _marks_each(pool, again, phase, say)))
        return [done[p] if p in done else _stored_marks(p) for p in paths]
    _turn_saved(root, ou, [p for p in files.values() if p.suffix.lower() == ".pdf"])
    keys = list(files)
    found = _each(pool, _search_pages, files.values(), "search text", say)
    texts = dict(zip(keys, found))
    pdfs = [(key, p) for key, p in files.items() if p.suffix.lower() == ".pdf"]
    marks = dict(zip((key for key, _ in pdfs), marks_of([p for _, p in pdfs], "figures and math pages")))
    for key, found in marks.items():  # hidden text is left out of search too (_hidden_text)
        texts[key] = _with_scans(texts.get(key) or [], files[key], found)
        _without_hidden(texts.get(key), found.get("hidden", ()))
    index = {key: quote(p.relative_to(root).as_posix()) for key, p in files.items()}
    html, docs = _index_html(name, ou, modules, news, index, texts)
    pages = {root / "index.html": html}
    for p in files.values():
        if p.suffix.lower() in (".html", ".htm"):
            try:
                pages[p] = p.read_bytes().decode("utf-8")
            except UnicodeDecodeError:
                pass  # not ours to mangle; it keeps its online links
    saved_files = list(files.values())
    linked = _dedupe_linked({url: dest for url, dest in fetch_linked(pages).items() if dest}, saved_files)
    # Linked files have no topic, so they are searchable by their file name;
    # one that is a topic's file is found as that topic already. Two links
    # may reach one file, which is searched once.
    topic_files = set(saved_files)
    own = list(dict.fromkeys(d for d in linked.values() if d not in topic_files))
    # Linked PDFs get their marks now too, as topic PDFs do, so file_text
    # does not work them out again on every open (_stored_marks).
    own_pdfs = [d for d in own if d.suffix.lower() == ".pdf"]
    _turn_saved(root, ou, own_pdfs)
    linked_marks = dict(zip(own_pdfs, marks_of(own_pdfs, "figures and math pages of linked files")))

    def linked_text(dest):  # with its hidden text left out, as a topic's is
        found = _with_scans(_search_pages(dest), dest, linked_marks.get(dest))
        _without_hidden(found, (linked_marks.get(dest) or {}).get("hidden", ()))
        return found

    docs += [
        _search_entry(dest.name, quote(dest.relative_to(root).as_posix()),
                      dest.suffix[1:].upper() or "file", found)
        for dest, found in zip(own, _each(pool, linked_text, own, "search text of linked files", say))
        if found
    ]
    say("writing the pages")
    for page, html in pages.items():
        page.write_text(_relink(html, page, linked), encoding="utf-8")
    # A script file rather than JSON: a page opened from disk may load a
    # <script src> but not fetch() a file beside it.
    (root / "_search.js").write_text(
        f"window.SEARCH = {json.dumps(docs, ensure_ascii=False)};\n", encoding="utf-8"
    )
    # What the reading tools answer from once the course is saved: the tree
    # and announcements as D2L sent them, and where each saved file went,
    # keyed by topic id or by "news id/file id". Written last and swapped in
    # whole, so a copy exists only once everything above has been saved.
    key = lambda k: "/".join(map(str, k)) if isinstance(k, tuple) else str(k)
    record = {
        "ou": ou, "name": name, **stamp, "processing": PROCESSING,
        # each saved file's SHA-256 as DTU Learn sent it, {path: digest}, so the next download knows it (sent)
        "sent": {p.relative_to(root).as_posix(): d for p, d in (sent or {}).items() if p.is_relative_to(root)},
        "modules": modules, "news": news,
        "files": {key(k): p.relative_to(root).as_posix() for k, p in files.items()},
        # What each saved PDF's pages hold that their text loses, for
        # get_file's page headings: {"images": [3], "drawing": [5], "math": [...]}.
        # A linked PDF's are kept by its path, as "_linked/...": it has no topic.
        "marks": {key(k): found for k, found in marks.items()}
                 | {dest.relative_to(root).as_posix(): found for dest, found in linked_marks.items()},
        # Files the course's pages link to, by the link as the page has it:
        # a /content/ address, or a short link to a course file.
        "linked": {url: dest.relative_to(root).as_posix() for url, dest in linked.items()},
        # Videos are downloaded only on demand, by download_video; a refresh
        # keeps the ones still on disk.
        "videos": {
            topic: path for topic, path in ((_copy(ou) or {}).get("videos") or {}).items()
            if (root / path).exists()
        },
    }
    part = root / f"_course-{ou}.json.part"
    part.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    part.replace(root / f"_course-{ou}.json")
    return linked


def _finish(name: str, prefix: str, say) -> None:
    """After a course's copy is written: the landing page, the search index,
    and the course's status line left behind as one ✓ line."""
    _write_landing()
    # Indexed now rather than on the first search, which would wait for it.
    # A failure here costs nothing: the next search indexes the course.
    try:
        say("indexing for search")
        with closing(_index()) as db:
            _sync_index(db)
    except sqlite3.Error:
        pass
    _status(("32", "  ✓ "), ("2", prefix), ("", name), keep=True)


def _counts(modules, news, files: dict, linked: dict) -> dict:
    """A course's row of counts for _summary."""
    def topics(modules):
        for m in modules or []:
            yield from m.get("Topics") or []
            yield from topics(m.get("Modules"))

    kinds = Counter("broken" if t.get("IsBroken") else t.get("TypeIdentifier") for t in topics(modules))
    return {
        "files": len(files),
        "pictures": len(linked),
        "announcements": len(news),
        # Videos are ContentService topics; any other kind is a link of some sort.
        "videos": kinds["ContentService"],
        "broken": kinds["broken"],
        "links": sum(n for kind, n in kinds.items() if kind not in ("File", "ContentService", "broken")),
    }


def _resave(path) -> None:
    """A saved PDF put through _save again from its original bytes (_original),
    so its font maps are what the current _tex_maps makes of them, and none
    of an earlier version's; one that would come out the same is left untouched."""
    data = path.read_bytes()
    original = _original(data)
    if _tex_maps(original) != data:
        _save(path, original)


def _reprocess(ou: int, prefix: str = "", report=lambda text: None, fresh=None) -> tuple:
    """Work a saved course's files out again with the current code, as a
    download would, without asking DTU Learn: the PDFs' font maps (_resave),
    their marks and rebuilt math, the search text, the index page and the
    record. For when the processing has improved and the course has not
    changed; new or changed files on DTU Learn still need download_course.
    fresh, as _process's, reads only those PDFs again (rotate's), their
    font maps left as they are. Returns a row for _summary, as _download does."""
    with _course_locks.setdefault(ou, threading.Lock()):
        copy = _copy(ou)
        if copy is None:
            raise RuntimeError(f"Course {ou} has no saved copy to reprocess. Download it with download_course.")
        root, name = copy["root"], copy["name"]
        say = _sayer(name, prefix, report)
        key = lambda k: tuple(map(int, k.split("/"))) if "/" in k else int(k)
        files = {key(k): root / rel for k, rel in copy["files"].items() if (root / rel).exists()}
        linked = {url: root / rel for url, rel in (copy.get("linked") or {}).items() if (root / rel).exists()}
        with ThreadPoolExecutor(max_workers=8) as pool:
            pdfs = list(dict.fromkeys(p for p in [*files.values(), *linked.values()] if p.suffix.lower() == ".pdf"))
            if fresh is None:
                _each(pool, _resave, pdfs, "font maps", say)
            stamp = {"saved": copy.get("saved"), "processed": f"{datetime.now():%Y-%m-%d %H:%M}"}
            linked = _process(root, ou, name, copy["modules"], copy["news"], files, lambda pages: linked, pool, say, stamp,
                              fresh, {root / rel: d for rel, d in (copy.get("sent") or {}).items()})
        _finish(name, prefix, say)
        missing = len(copy["files"]) - len(files)
        problems = [(f"{missing} saved files are missing from the folder; download_course fetches them again", [])] \
            if missing else []
        return _code(name), _counts(copy["modules"], copy["news"], files, linked), problems
