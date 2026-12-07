"""The search index over the saved courses."""

import json
from collections import Counter
import re
import sqlite3
import unicodedata
from contextlib import closing
from functools import partial
from itertools import count
from pathlib import Path
from urllib.parse import unquote

from .app import DOWNLOADS
from .client import _number
from .courses import _copies, _copy
from .files import _linked_path
from .pdfmath import FIGURES, _math_text


# Course search: one SQLite full-text (FTS5) index over every saved course,
# _search.sqlite in DOWNLOADS, with a row per page of a PDF and one per other
# entry. It is filled from the _search.js each download writes, which the
# offline pages go on searching by themselves, and brought up to date before
# every search: a course whose record changed since it was indexed is indexed
# again, and one whose folder is gone is dropped.
INDEX_VERSION = 6  # 5: a formula's \frac{a}{b} as a / b (_infix); 6: figures by their captions (_figures_of)
INDEX_SCHEMA = (
    "DROP TABLE IF EXISTS courses",
    "DROP TABLE IF EXISTS docs",
    "DROP TABLE IF EXISTS pages",
    "DROP TABLE IF EXISTS formulas",
    # The displayed formulas read from PDF pages (formulas.py, kept in each
    # PDF's .math.json), each with its words (_math_words), for search_formulas.
    "CREATE TABLE formulas (doc INTEGER, page INTEGER, latex TEXT, words TEXT)",
    "CREATE INDEX formulas_doc ON formulas (doc)",
    "CREATE TABLE courses (ou INTEGER PRIMARY KEY, name TEXT, folder TEXT, mtime REAL)",
    # figure: a figure's page and picture, {"page": 3, "file": its path in the course's folder}, as JSON
    "CREATE TABLE docs (id INTEGER PRIMARY KEY, ou INTEGER, title TEXT, place TEXT, kind TEXT,"
    " target TEXT, broken INTEGER, pages INTEGER, figure TEXT)",
    "CREATE INDEX docs_ou ON docs (ou)",
    # parts holds the word parts of body the tokenizer does not split out (see
    # _parts); title and place hold their own, so a page's text is body and
    # parts alone, and a word only in the title names no page.
    # Every search word is a prefix, and one of two or three letters ("co",
    # "the") would otherwise merge the entries of every word it starts, for
    # the search and again for each snippet: 1 s for "co" over 32 courses
    # becomes 0.2 s, for 40% more index.
    "CREATE VIRTUAL TABLE pages USING fts5(title, place, body, parts, doc UNINDEXED, page UNINDEXED,"
    " prefix='2 3')",
    f"PRAGMA user_version = {INDEX_VERSION}",
)
# bm25's weights for a match in the title, the units above it, the text and
# the word parts: a word in a title says more about a page than one in it.
INDEX_WEIGHTS = "8.0, 3.0, 1.0, 0.5"


def _humps(word: str) -> list[str]:
    """A word cut where a joined-up name starts a new part, lower case to
    upper ("Hamilton", "Cycle"), and between digits and letters ("3", "SAT")."""
    cuts = [i for i in range(1, len(word))
            if (word[i - 1].islower() and word[i].isupper()) or word[i - 1].isdigit() != word[i].isdigit()]
    return [word[a:b] for a, b in zip([0, *cuts], [*cuts, len(word)])]


def _parts(text: str) -> str:
    """The words in text the tokenizer would not find by themselves, so a
    search finds them: the parts of a joined-up name or of a number with
    letters ("Cycle" in "HamiltonCycle", "SAT" in "3SAT"), and a hyphenated
    word written as one ("3SAT" for "3-SAT"), which a search word with its
    hyphens dropped meets."""
    out = []
    for word in re.findall(r"[^\W_]+(?:[-‐][^\W_]+)*", text):
        pieces = re.split(r"[-‐]", word)
        if len(pieces) > 1:
            out.append("".join(pieces))
        for piece in pieces:
            if len(humps := _humps(piece)) > 1:
                out += humps
    return " ".join(out)


def _terms(query) -> list[tuple[str, str]]:
    """query's words, at most 12, each with its FTS5 term: the word's hyphens
    dropped, as _parts joins hyphenated words, what is left cut where the
    tokenizer cuts it, and matched at the start of a word, except a word that
    ends in one letter or digit, which as a prefix would match nearly every
    page ("O(n)" is the word o then the word n)."""
    terms = []
    for word in str(query).split():
        tokens = re.findall(r"[^\W_]+", re.sub(r"(?<=[^\W_])[-‐](?=[^\W_])", "", word))
        if tokens:
            terms.append((word, '"' + " ".join(tokens) + '"' + "*" * (len(tokens[-1]) > 1)))
    return terms[:12]


def _index() -> sqlite3.Connection:
    """The search index, made or remade when it is missing or of an older layout."""
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    # Autocommit, with transactions begun by hand: the MCP server, the
    # plugin's search process and the command line may all write it at once.
    db = sqlite3.connect(DOWNLOADS / "_search.sqlite", timeout=60, isolation_level=None)
    db.execute("PRAGMA journal_mode = WAL")  # searches read while a course is indexed
    if db.execute("PRAGMA user_version").fetchone()[0] != INDEX_VERSION:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] != INDEX_VERSION:
            for statement in INDEX_SCHEMA:
                db.execute(statement)
        db.execute("COMMIT")
    return db


def _drop_course(db: sqlite3.Connection, ou: int) -> None:
    db.execute("DELETE FROM pages WHERE doc IN (SELECT id FROM docs WHERE ou = ?)", (ou,))
    db.execute("DELETE FROM formulas WHERE doc IN (SELECT id FROM docs WHERE ou = ?)", (ou,))
    db.execute("DELETE FROM docs WHERE ou = ?", (ou,))
    db.execute("DELETE FROM courses WHERE ou = ?", (ou,))


def _index_course(db: sqlite3.Connection, ou: int, record: Path, mtime: float) -> None:
    """Index one saved course afresh, in one transaction, so a search sees
    the old rows or the new, never half of them."""
    copy = json.loads(record.read_text(encoding="utf-8")) | {"root": record.parent}
    entries = _search_docs(copy)
    if entries is None:  # indexed with nothing for now, and read again on the next search
        entries, mtime = [], 0
    db.execute("BEGIN IMMEDIATE")
    try:
        if db.execute("SELECT 1 FROM courses WHERE ou = ? AND mtime = ?", (ou, mtime)).fetchone():
            db.execute("ROLLBACK")  # another process indexed it while this one read
            return
        _drop_course(db, ou)
        db.execute("INSERT INTO courses VALUES (?, ?, ?, ?)", (ou, copy["name"], record.parent.name, mtime))
        for e in entries:
            starts = e["pages"] or [0]
            doc = db.execute(
                "INSERT INTO docs (ou, title, place, kind, target, broken, pages) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ou, e["title"], e["where"], e["kind"], json.dumps(e["target"]), e["broken"], len(starts)),
            ).lastrowid
            for page, latex in _formulas_of(copy, e["target"]):
                db.execute("INSERT INTO formulas VALUES (?, ?, ?, ?)", (doc, page, latex, " ".join(_math_words(latex))))
            for page, name, caption, file in _figures_of(copy, e["target"]):
                figure = db.execute(
                    "INSERT INTO docs (ou, title, place, kind, target, broken, pages, figure) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (ou, f"{name} on page {page} of {e['title']}", e["where"], "figure", json.dumps(e["target"]),
                     e["broken"], 1, json.dumps({"page": page, "file": file})),
                ).lastrowid
                # its caption alone: by its PDF's title or units, every figure of the PDF would match
                db.execute("INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?)", ("", "", caption, _parts(caption), figure, 1))
            text = e["text"]
            for n, (a, b) in enumerate(zip(starts, [*starts[1:], len(text)]), 1):
                body = text[a:b].strip()
                db.execute("INSERT INTO pages VALUES (?, ?, ?, ?, ?, ?)",
                           (f"{e['title']} {_parts(e['title'])}", f"{e['where']} {_parts(e['where'])}",
                            body, _parts(body), doc, n))
        db.execute("COMMIT")
    except BaseException:
        db.execute("ROLLBACK")
        raise


def _sync_index(db: sqlite3.Connection) -> None:
    """Bring the index up to date with the saved courses: download_course
    writes a course's record last, so a record newer than its index means
    the course was downloaded again."""
    # Oldest first, so the newest wins, as in _copy. A copy of a record
    # ("_course-1 - Copy.json") is no course's.
    newest = {int(m[1]): p for p in _copies() if (m := re.fullmatch(r"_course-(\d+)\.json", p.name))}
    indexed = dict(db.execute("SELECT ou, mtime FROM courses"))
    for ou in indexed.keys() - newest.keys():
        db.execute("BEGIN IMMEDIATE")
        _drop_course(db, ou)
        db.execute("COMMIT")
    for ou, record in newest.items():
        if indexed.get(ou) != (mtime := record.stat().st_mtime):
            _index_course(db, ou, record, mtime)


def _search_docs(copy: dict) -> list[dict] | None:
    """A saved course's search entries as download_course wrote them, each with
    what it points at, as {"topic": id}, {"unit": id}, {"news": id},
    {"attachment": "news id/file id"} or {"linked": path}, and whether its
    topic is broken. Entries pointing at nothing the copy knows are left out.
    None when _search.js is there but cannot be read now (locked, or half
    written by another process)."""
    try:
        script = (copy["root"] / "_search.js").read_text(encoding="utf-8")
        docs = json.loads(script[script.index("=") + 1:].strip().removesuffix(";"))
    except FileNotFoundError:
        return []  # a course saved before the search existed: downloading it again adds one
    except (OSError, ValueError):
        return None
    by_path = {saved: {"attachment": key} if "/" in key else {"topic": int(key)}
               for key, saved in (copy.get("files") or {}).items()}
    for saved in (copy.get("linked") or {}).values():
        by_path.setdefault(saved, {"linked": saved})
    by_url, broken = {}, set()

    def walk(modules):
        for m in modules or []:
            for t in m.get("Topics") or []:
                if t.get("Url"):
                    by_url[t["Url"]] = t["TopicId"]
                if t.get("IsBroken"):
                    broken.add(t["TopicId"])
            walk(m.get("Modules"))

    walk(copy.get("modules"))

    def target(href: str):
        if anchor := re.fullmatch(r"#([un])(\d+)", href):
            return {"unit" if anchor[1] == "u" else "news": int(anchor[2])}
        if lesson := re.search(r"/d2l/le/lessons/\d+/topics/(\d+)", href):
            return {"topic": int(lesson[1])}
        if href in by_url:
            return {"topic": by_url[href]}
        return by_path.get(unquote(href))

    entries = []
    for doc in docs:
        if not (to := target(doc.get("h", ""))):
            continue
        entries.append({"title": doc.get("t", ""), "where": doc.get("u", ""), "kind": doc.get("k", ""),
                        "text": doc.get("x", ""), "pages": doc.get("p"), "target": to,
                        "broken": to.get("topic") in broken})
    return entries


def _kinds(kind: str, title: str, target: str) -> set[str]:
    """The kinds a search item can be asked for by (search_courses' kind):
    the first word of the kind it shows, lowercased (pdf, xlsx, unit,
    announcement, link, video, file for a broken one), an attachment's file
    extension too, and linked for a file the course's pages link to."""
    found = {re.split(r"[\s,·]+", kind.strip())[0].lower()}
    if "attachment" in found and "." in title:
        found.add(title.rsplit(".", 1)[1].lower())
    if '"linked"' in target:
        found.add("linked")
    return found


def _kind_list(kind: str | list[str]) -> set[str]:
    """search_courses' kind as the set it asks for: a list, or words or a
    comma list in one string, a leading dot and case ignored; empty for
    every kind."""
    text = " ".join(kind) if isinstance(kind, (list, tuple)) else kind or ""
    return {k.lower().lstrip(".") for k in re.split(r"[\s,]+", text) if k.strip(" .")}


def _search(query, only: int = 0, limit: int = 15, partial: bool = True, hide_broken: bool = True,
            kinds: set | tuple = (), item: str = "") -> dict:
    """The saved courses searched for query's words, ranked. A course
    material item (a file, a unit's text, an announcement) ranks by how many
    of the words it has, then by its best page: how many of the words that
    one page holds, then its BM25 score, which weighs a word by how rare it
    is across the courses and a page by how short it is, so a short slide
    on the subject beats a book that mentions it often. Without partial,
    only items with every word. Returns total and complete (how many matched,
    and with every word) and the first limit hits, as the plugin's view
    shows them: the item, its course, what it points at, its best PDF page
    and others as good, the words it lacks, and a snippet split so that its
    odd parts are matches, or, for an item with none of the words in its
    text, only: where they are ("title", "unit path" or both). kinds keeps to items of those kinds (_kinds);
    kinds counts the matches of each kind before that, for the view's
    filter. item keeps to one item and its figures, by its target as the
    index keeps it (_item_scope)."""
    terms = _terms(query)
    if not terms:
        return {"total": 0, "complete": 0, "hits": [], "kinds": {}}
    anything = " OR ".join(term for _, term in terms)
    with closing(_index()) as db:
        _sync_index(db)
        # One snapshot for every read below (WAL), so a course another process
        # indexes meanwhile is seen whole or not at all. Closing ends it.
        db.execute("BEGIN")
        courses = {ou: (name, mtime, folder) for ou, name, mtime, folder in db.execute(
            "SELECT ou, name, mtime, folder FROM courses")}
        docs = {row[0]: row for row in db.execute(
            "SELECT id, ou, title, place, kind, target, broken, pages, figure FROM docs WHERE 1"
            + " AND ou = ?" * bool(only) + " AND target = ?" * bool(item),
            (*[only] * bool(only), *[item] * bool(item)))}
        rows = {rowid: [doc, page, score, set()] for rowid, doc, page, score in db.execute(
            f"SELECT rowid, doc, page, bm25(pages, {INDEX_WEIGHTS}) FROM pages WHERE pages MATCH ?", (anything,))
            if doc in docs and not (hide_broken and docs[doc][6])}
        for i, (_, term) in enumerate(terms):
            for (rowid,) in db.execute("SELECT rowid FROM pages WHERE pages MATCH ?", (term,)):
                if rowid in rows:
                    rows[rowid][3].add(i)
        # Rows whose own text has a word: every page of an item repeats its
        # title and units, so a word found only there names no page.
        in_text = {rowid for (rowid,) in db.execute(
            "SELECT rowid FROM pages WHERE pages MATCH ?", (f"{{body parts}} : ({anything})",))}
        by_doc = {}
        for rowid, (doc, page, score, words) in rows.items():
            by_doc.setdefault(doc, []).append((len(words), score, page, rowid, words, rowid in in_text))
        found = []
        for doc, pages in by_doc.items():
            words = set().union(*(p[4] for p in pages))
            if partial or len(words) == len(terms):
                pages.sort(key=lambda p: (-p[0], not p[5], p[1]))  # most of the words, in the text, best score
                found.append((len(words), pages[0][0], pages[0][1], doc, pages, words))
        found.sort(key=lambda f: (-f[0], -f[1], f[2]))
        # Counted before kinds keeps to some, so the view's filter can offer
        # every kind there is; an item counts under each kind it answers to.
        of = {f[3]: _kinds(docs[f[3]][4], docs[f[3]][2], docs[f[3]][5]) for f in found}
        counts = Counter(k for f in found for k in of[f[3]])
        if kinds:
            found = [f for f in found if of[f[3]] & set(kinds)]
        hits = []
        for _, on_page, _, doc, pages, words in found[:limit]:
            _, ou, title, place, kind, target, _, count, figure = docs[doc]
            name, mtime, folder = courses[ou]
            hit = {"ou": ou, "course": name, "saved": mtime * 1000, "title": title, "where": place,
                   "kind": kind, "target": json.loads(target), "pageCount": count}
            if figure:  # its PDF's page, and its picture
                figure = json.loads(figure)
                hit["page"], hit["figure"] = figure["page"], str(DOWNLOADS / folder / figure["file"])
            if missing := [word for i, (word, _) in enumerate(terms) if i not in words]:
                hit["missing"] = missing
            if count > 1 and pages[0][5]:
                hit["page"] = pages[0][2]
                if also := sorted([p[2] for p in pages[1:] if p[0] == on_page and p[5]][:5]):
                    hit["also"] = also
            hit["row"] = pages[0][3]
            if not any(p[5] for p in pages):
                hit["only"] = True  # set to where the words are, below
            hits.append(hit)
        # The hits' snippets in one query rather than one each.
        rows = [hit.pop("row") for hit in hits]
        marks = ", ".join("?" * len(rows))
        snippets = dict(db.execute(
            "SELECT rowid, snippet(pages, 2, char(2), char(3), '…', 32) FROM pages "
            f"WHERE pages MATCH ? AND rowid IN ({marks})", (anything, *rows)))
        # An item whose words are only in its title or units has no snippet,
        # as its text's opening would read as the match; it says where they are.
        in_column = {column: {r for (r,) in db.execute(
            f"SELECT rowid FROM pages WHERE pages MATCH ? AND rowid IN ({marks})",
            (f"{{{column}}} : ({anything})", *rows))} for column in ("title", "place")}
        for hit, row in zip(hits, rows):
            if "only" in hit:
                hit["only"] = " and ".join(name for column, name in (("title", "title"), ("place", "unit path"))
                                           if row in in_column[column])
            elif snippet := snippets.get(row):
                hit["snippet"] = re.split("[\x02\x03]", snippet)
    return {"total": len(found), "complete": sum(1 for f in found if f[0] == len(terms)), "hits": hits,
            "kinds": dict(counts.most_common())}


FORMULA = re.compile(r"\$\$(.+?)\$\$")  # a displayed formula read from the page image, in a rebuilt page


def _formulas_of(copy: dict, target: dict) -> list[tuple[int, str]]:
    """The displayed formulas read from a saved PDF's pages, as (page, LaTeX),
    for the search entry pointing at it; none for anything else."""
    key = target.get("topic", target.get("attachment"))
    saved = (copy.get("files") or {}).get(str(key)) if key is not None else target.get("linked")
    if not saved or not saved.lower().endswith(".pdf"):
        return []
    pages = _math_text(copy["root"] / saved)
    return [(int(n), latex) for n, text in sorted(pages.items(), key=lambda p: int(p[0]))
            for latex in FORMULA.findall(text)]


def _figures_of(copy: dict, target: dict) -> list[tuple[int, str, str, str]]:
    """The figures with a caption in a saved PDF (_page_marks' figures), as
    (page, name, caption, its picture's path in the course's folder), for
    the search entry pointing at the PDF; none for anything else."""
    key = target.get("topic", target.get("attachment"))
    key = str(key) if key is not None else target.get("linked")
    saved = (copy.get("files") or {}).get(key) if "linked" not in target else key
    if not saved:
        return []
    return [(n, name, caption, f"{saved}{FIGURES}/{file}")
            for n, name, caption, file, *_ in ((copy.get("marks") or {}).get(key) or {}).get("figures", ()) if caption]


# What a formula's words are made of (_math_words): Greek letters by name,
# signs by their LaTeX command's, LaTeX's commands by the same names, so that
# \sigma_{rr}, σ_rr and 𝜎_{𝑟𝑟} read alike.
SIGNS = {
    "∑": "sum", "∏": "prod", "∫": "int", "∮": "oint", "∂": "partial", "∇": "nabla", "∞": "infty", "√": "sqrt",
    "≤": "leq", "⩽": "leq", "≥": "geq", "⩾": "geq", "≠": "neq", "≈": "approx", "≡": "equiv", "∼": "sim",
    "→": "to", "⟶": "to", "←": "gets", "⟵": "gets", "↦": "mapsto", "⇒": "implies", "⟹": "implies",
    "⇔": "iff", "⟺": "iff", "↔": "iff", "∈": "in", "∉": "notin", "⊂": "subset", "⊆": "subseteq",
    "⊑": "sqsubseteq", "∪": "cup", "∩": "cap", "∅": "emptyset", "∀": "forall", "∃": "exists", "¬": "neg",
    "∧": "wedge", "∨": "vee", "⊕": "oplus", "⊗": "otimes", "×": "times", "⋅": "cdot", "·": "cdot",
    "∙": "cdot", "±": "pm", "∓": "mp", "∆": "delta", "−": "-", "′": "prime", "∗": "*", "⟨": "langle",
    "⟩": "rangle", "⊥": "bot", "⊤": "top", "⌊": "lfloor", "⌋": "rfloor", "⌈": "lceil", "⌉": "rceil",
    "∥": "parallel", "ℓ": "ell", "ℏ": "hbar", "≪": "ll", "≫": "gg", "∝": "propto", "…": "dots", "'": "prime",
}
SAME = {  # LaTeX commands written more than one way
    "rightarrow": "to", "longrightarrow": "to", "leftarrow": "gets", "longleftarrow": "gets",
    "Rightarrow": "implies", "Longrightarrow": "implies", "Leftrightarrow": "iff", "Longleftrightarrow": "iff",
    "leftrightarrow": "iff", "le": "leq", "ge": "geq", "ne": "neq", "varepsilon": "epsilon", "varphi": "phi",
    "vartheta": "theta", "varrho": "rho", "varpi": "pi", "varsigma": "sigma", "cfrac": "/", "dfrac": "/",
    "tfrac": "/", "frac": "/", "bigoplus": "oplus", "bigotimes": "otimes", "bigcup": "cup", "bigcap": "cap", "ast": "*",
    "mid": "|", "vert": "|", "lvert": "|", "rvert": "|", "cdots": "dots", "ldots": "dots", "vdots": "dots",
}
LAYOUT = set((  # LaTeX commands that set how a formula looks, not what it says: left out
    "left right middle big bigl bigr Big Bigl Bigr bigg biggl biggr Bigg Biggl Biggr mathrm mathbf mathit "
    "mathsf mathtt mathcal mathbb mathfrak mathscr boldsymbol bm text textit textbf textrm textsf texttt "
    "operatorname displaystyle textstyle scriptstyle scriptscriptstyle quad qquad hspace vspace kern mathord "
    "mathop mathrel mathbin limits nolimits hline phantom vphantom hphantom nulldelimiterspace label tag "
    "stackrel overset underset substack underbrace overbrace emph mbox hbox boxed lbrace rbrace colon"
).split())
GREEK = {c: unicodedata.name(c).split()[-1].lower() for c in map(chr, range(0x391, 0x3CA)) if unicodedata.name(c, "")}
GREEK |= {"ϕ": "phi", "ϑ": "theta", "ϵ": "epsilon", "ϱ": "rho", "ϖ": "pi", "ς": "sigma"}
# Words a formula spells out that stay whole; any other run of letters is
# single letters, as in Av, x_{ij} or a variable's name read off a slide.
MATH_NAMES = set(GREEK.values()) | set(SIGNS.values()) | set(SAME.values()) | set(
    "sin cos tan cot sinh cosh tanh arcsin arccos arctan exp log ln max min sup inf lim det gcd mod sqrt "
    "prime".split())


FRACTION = re.compile(r"\\[cdt]?frac(?![A-Za-z])")


def _infix(text: str) -> str:
    """LaTeX's fractions written as typed: \\frac{a}{W} as {a}/{W}, so
    search_formulas sees a/W in the order a query gives it. A fraction
    missing its parts is left to SAME."""
    def group(at: int) -> int | None:  # where the argument starting at (after spaces) ends
        while at < len(text) and text[at] == " ":
            at += 1
        if at >= len(text) or text[at] == "}":
            return None
        if text[at] == "{":
            depth = 0
            for end in range(at, len(text)):
                depth += {"{": 1, "}": -1}.get(text[end], 0)
                if not depth:
                    return end + 1
            return None
        m = re.compile(r"\\[A-Za-z]+|\\.|.").match(text, at)
        return m.end()
    while True:
        for m in FRACTION.finditer(text):
            a = group(m.end())
            b = a and group(a)
            if b:
                text = text[:m.start()] + "{" + text[m.end():a] + "}/{" + text[a:b] + "}" + text[b:]
                break
        else:
            return text


def _math_words(text: str) -> list[str]:
    """A formula, in LaTeX, Unicode or plain words, as the words search_formulas
    matches: σ_rr, \\sigma_{rr} and 𝜎_{𝑟𝑟} all give sigma _ r r. Letters run
    together are single letters but for the names in MATH_NAMES; signs and
    commands go by their LaTeX names (SIGNS, SAME); what only sets the look
    (LAYOUT, braces, brackets, spacing) is left out."""
    text = _infix(unicodedata.normalize("NFKC", text))  # 𝜎 σ, ℤ Z, ² 2
    text = re.sub(r"\\(begin|end)\{[^}]*\}(\{[lcr|]*\})?", " ", text)
    words = []
    for m in re.finditer(r"\\([A-Za-z]+)\*?|\\.|[^\W\d_]+|\d+(?:\.\d+)?|\S", text):
        token = m[0]
        if m[1]:
            if m[1] not in LAYOUT:
                words.append(SAME.get(m[1], m[1]).lower())
        elif token.startswith("\\"):
            if token == "\\%":
                words.append("%")
        elif token.isdigit() or token[0].isdigit():
            words.append(token)
        elif token.isalpha() and not (token in GREEK or token in SIGNS):
            # each name in it whole, longest first (cos in cosθ, sin before in), else letter by letter
            run, at = [GREEK.get(c, c).lower() for c in token], 0
            while at < len(run):
                size = next((n for n in range(min(6, len(run) - at), 1, -1) if "".join(run[at:at + n]) in MATH_NAMES), 1)
                words.append("".join(run[at:at + size]))
                at += size
        elif token in GREEK:
            words.append(GREEK[token])
        elif token in SIGNS:
            words += SIGNS[token].split()
        elif token in "=+-/^_<>|*!%":
            words.append(token)
    return words


def _formula_search(query: str, only: int = 0, limit: int = 10, item: str = "") -> tuple[int, list]:
    """The formulas read from the saved courses' PDFs most like query, best
    first, as (how many matched, [(match, ou, course, title, kind, where,
    target, page, LaTeX)]). Alike by their words and pairs of words in a
    row (_math_words), each weighed by how rare it is among the formulas
    searched (tf-idf, cosine): a rare symbol or a whole sequence counts for
    more than an = sign. item keeps to one PDF (_item_scope)."""
    import math

    def features(words):
        return Counter(words) + Counter(f"{a} {b}" for a, b in zip(words, words[1:]))
    asked = features(_math_words(query))
    if not asked:
        return 0, []
    with closing(_index()) as db:
        _sync_index(db)
        db.execute("BEGIN")
        rows = db.execute(
            "SELECT f.page, f.latex, f.words, d.ou, c.name, d.title, d.kind, d.place, d.target FROM formulas f "
            "JOIN docs d ON d.id = f.doc JOIN courses c ON c.ou = d.ou WHERE 1"
            + " AND d.ou = ?" * bool(only) + " AND d.target = ?" * bool(item),
            (*[only] * bool(only), *[item] * bool(item))).fetchall()
    found = [features(row[2].split()) for row in rows]
    seen = Counter(f for got in found for f in got)
    weight = {f: math.log((len(rows) + 1) / (seen[f] + 1)) + 1 for f in asked}
    norm = math.sqrt(sum((n * weight[f]) ** 2 for f, n in asked.items()))
    scored = []
    for row, got in zip(rows, found):
        dot = sum(n * weight[f] * got[f] * weight[f] for f, n in asked.items() if f in got)
        if dot:
            size = math.sqrt(sum((n * (math.log((len(rows) + 1) / (seen[f] + 1)) + 1)) ** 2 for f, n in got.items()))
            scored.append((dot / (norm * size), row))
    scored.sort(key=lambda s: -s[0])
    best = scored[0][0] if scored else 0
    scored = [s for s in scored if s[0] >= 0.5 * best]  # the near misses of a good match say nothing
    return len(scored), [(round(score, 2), ou, name, title, kind, place, json.loads(target), page, latex)
                         for score, (page, latex, _, ou, name, title, kind, place, target) in scored[:limit]]


def _course_scope(names: dict, org_unit_id) -> int:
    """The org unit id a search keeps to, from an org unit id or a DTU course
    number matched to the saved courses (names: {ou: name}); 0 for all."""
    only = org_unit_id = _number(org_unit_id or 0)
    if 0 < org_unit_id <= 99999:
        # A course number, as _resolve tells them apart, matched to the saved courses.
        code = f"{org_unit_id:05d}"
        matches = [ou for ou, name in names.items() if name.startswith(code + " ")]
        if len(matches) != 1:
            raise RuntimeError(
                f"Course {code} is downloaded for several terms: {', '.join(map(str, matches))}. "
                "Pass the org unit id." if matches else
                f"Course {code} is not downloaded. Run list_courses and download_course.")
        only = matches[0]
    return only


def _item_scope(db: sqlite3.Connection, only: int, topic_id: int | str = 0, linked: str = "") -> tuple[str, str]:
    """The item a search keeps to, from get_file's topic_id or linked (the
    _linked/... path or the link itself; linked first, as get_file takes
    them), as its target in the index and its name for the answer's text;
    ("", "") for every item."""
    if not (topic_id or linked):
        return "", ""
    if not only:
        raise RuntimeError("topic_id and linked name an item in one course: pass its org_unit_id too.")
    if linked:
        copy = _copy(only) or {}
        linked = _linked_path(copy, linked)
        # A linked file that is a topic's or attachment's file is saved and indexed as that one (_search_docs).
        key = next((key for key, saved in (copy.get("files") or {}).items() if saved == linked), None)
        target = {"linked": linked} if key is None else {"attachment": key} if "/" in key else {"topic": int(key)}
        name = f'linked file "{linked}"'
    else:
        target, name = {"topic": _number(topic_id)}, f"topic {_number(topic_id)}"
    # The item's own row, before its figures', which share its target.
    found = db.execute("SELECT title, broken FROM docs WHERE ou = ? AND target = ? ORDER BY id LIMIT 1",
                       (only, json.dumps(target))).fetchone()
    if not found:
        raise RuntimeError(f"No {name} among course {only}'s searchable items. course_contents lists its topic ids, "
                           'and search_courses gives the linked="_linked/..." path of a file its pages link to.')
    if found[1]:  # as get_file says of one
        raise RuntimeError(f"'{found[0]}' is marked broken in the course: it was copied from an earlier "
                           "offering without its file, and nobody but the teacher can fix that.")
    return json.dumps(target), name


def _ids(ou: int, target: dict) -> str:
    """What get_file and the others take to open a search hit's item."""
    (kind, key), = target.items()
    return {
        "topic": f"org_unit_id {ou}, topic_id {key}",
        "unit": f"org_unit_id {ou}, unit_id {key} (unit_info)",
        "attachment": f"org_unit_id {ou}, announcement attachment "
                      f"{str(key).replace('/', ', file ')} (get_announcement_attachment)",
        "news": f"org_unit_id {ou}, announcement {key} (list_announcements)",
    }.get(kind, f'org_unit_id {ou}, linked="{key}" (a file the course\'s pages link to: get_file)')


def _formula_answer(query: str, org_unit_id: int | str = 0, limit: int = 10,
                    topic_id: int | str = 0, linked: str = "") -> str:
    """search_formulas' text."""
    with closing(_index()) as db:
        _sync_index(db)
        names = dict(db.execute("SELECT ou, name FROM courses ORDER BY folder"))
        if not names:
            return "No course is downloaded yet, so there is nothing to search. download_course saves one."
        only = _course_scope(names, org_unit_id)
        item, item_name = _item_scope(db, only, topic_id, linked)
    total, hits = _formula_search(query, only, min(50, max(1, limit)), item)
    if not total:
        where = f"{item_name + ' of ' if item_name else ''}course {only}" if only else "the downloaded courses"
        return (f'No formula like "{query}" in {where}. '
                "Only displayed formulas read from PDF pages are here: search_courses finds the words around one.")
    shown = f"; the best {len(hits)} shown" if total > len(hits) else ""
    lines = [f"{total} formula{'' if total == 1 else 's'} like it, best first{shown}:"]
    for i, (score, ou, name, title, kind, place, target, page, latex) in enumerate(hits, 1):
        lines += ["", f"[{i}] $${latex}$$", f"    {title} ({kind}, page {page}) · match {score}",
                  f"    {' › '.join(filter(None, (name, place)))}", f"    {_ids(ou, target)}"]
    return "\n".join(lines)


def _search_answer(query, org_unit_id: int | str = 0, limit: int = 15, kind: str | list[str] = "",
                   topic_id: int | str = 0, linked: str = "") -> tuple[str, dict]:
    """search_courses' text, and the search it shows, for the plugin's tool card."""
    with closing(_index()) as db:
        _sync_index(db)
        names = dict(db.execute("SELECT ou, name FROM courses ORDER BY folder"))
        known = set().union(*(_kinds(*row) for row in db.execute("SELECT kind, title, target FROM docs")))
        kinds = _kind_list(kind)
        if kinds - known and names:
            raise RuntimeError(f"No item in the downloaded courses is of kind {', '.join(sorted(kinds - known))}. "
                               f"The kinds there are: {', '.join(sorted(known))}.")
        only = _course_scope(names, org_unit_id)
        item, item_name = _item_scope(db, only, topic_id, linked) if names else ("", "")
    found = _search(query, only, min(50, max(1, limit)), kinds=kinds, item=item)
    total, hits, complete = found["total"], found["hits"], found["complete"]
    if not total:
        if not names:
            return "No course is downloaded yet, so there is nothing to search. download_course saves one.", found
        saved = "; ".join(f"[{ou}] {name}" for ou, name in names.items())
        among = f" among items of kind {', '.join(sorted(kinds))}" if kinds else ""
        where = f"{item_name + ' of ' if item_name else ''}course {only}" if only else "the downloaded courses"
        return (f'No matches for "{query}"{among} in {where}. '
                f"Downloaded: {saved}."), found
    shown = f"; the best {len(hits)} shown" if total > len(hits) else ""
    if complete == total:
        lines = [f"{total} match{'' if total == 1 else 'es'}{shown}:"]
    elif complete:
        lines = [f"{complete} with every word, then {total - complete} with some of them, "
                 f"each saying which it lacks{shown}:"]
    else:
        lines = [f'Nothing has every word of "{query}". These have the most of them, each saying '
                 f"which it lacks; try the course's own words for those{shown}:"]
    for i, hit in enumerate(hits, 1):
        ids = _ids(hit["ou"], hit["target"])
        pages = ""
        if hit.get("page"):
            pages = f", page {hit['page']}" + (f"; also pages {', '.join(map(str, hit['also']))}" if "also" in hit else "")
        lacks = f" — lacks: {', '.join(hit['missing'])}" if "missing" in hit else ""
        if "only" in hit:
            lacks += f" — found in its {hit['only']} only, not its text"
        lines += ["", f"[{i}] {hit['title']} ({hit['kind']}{pages}){lacks}",
                  f"    {' › '.join(filter(None, (hit['course'], hit['where'])))}",
                  f"    {ids}"]
        if "figure" in hit:
            lines.append(f"    picture: {hit['figure']}")
        if "snippet" in hit:
            lines.append(f"    {''.join(hit['snippet'])}")
    return "\n".join(lines), found
