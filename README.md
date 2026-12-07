# dtuMCP

![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white)
![MCP server](https://img.shields.io/badge/MCP-server-0A7E61)
![DTU Learn](https://img.shields.io/badge/DTU%20Learn-Brightspace-990000)

MCP server for DTU Learn (D2L Brightspace): course trees, files as text, PDF
pages as images, announcements, assignments, the calendar, and full-text
search over offline copies of your courses.

DTU's Valence OAuth API needs an admin-registered application, so this server
signs in with your own browser session cookies instead.

## Contents

- [Install](#install)
  - [1. uv](#1-uv)
  - [2. poppler](#2-poppler)
  - [3. dtumcp](#3-dtumcp)
  - [4. Sign in](#4-sign-in)
- [Connect a client](#connect-a-client)
  - [Tell your agent to use it](#tell-your-agent-to-use-it)
  - [LearnHarness](#learnharness)
  - [claude.ai in the browser](#claudeai-in-the-browser)
- [MCP tools](#mcp-tools)
  - [Offline copies](#offline-copies)
  - [Search](#search)
  - [Terms](#terms)
- [Command line](#command-line)
  - [Command-line only](#command-line-only)
    - [Shell completion](#shell-completion)
    - [reprocess](#reprocess)
    - [rotate](#rotate)
    - [update](#update)
- [Test](#test)
- [License](#license)

## Install

> [!NOTE]
> Run these in a terminal, not from inside a client: the Microsoft Store build
> of Claude cannot set up Python for the programs it starts.

### 1. uv

[uv](https://docs.astral.sh/uv/getting-started/installation/) fetches Python
and the server's dependencies.

```bash
# Linux and macOS
curl -LsSf https://astral.sh/uv/install.sh | sh
```

```powershell
# Windows (PowerShell), or: winget install --id=astral-sh.uv -e
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

### 2. poppler

`pdftotext` and `pdftoppm` read PDF text and draw PDF pages. Without them,
`get_file` returns only a PDF's path, `get_pdf_pages` fails, and search finds
PDFs by title only.

| OS | Command |
| --- | --- |
| Debian, Ubuntu | `sudo apt install poppler-utils` |
| macOS | `brew install poppler` |
| Windows | `winget install --id oschwartz10612.Poppler -e` (or `scoop install poppler`) |

On Windows you can also unpack a
[poppler-windows](https://github.com/oschwartz10612/poppler-windows) release
and put its `bin` folder on `PATH`. Check with `pdftotext -v` in a new
terminal.

### 3. dtumcp

Open a new terminal so it finds `uv`, then:

```bash
uv tool install git+https://github.com/RNS-ago/dtuMCP
```

This puts a `dtumcp` command in `~/.local/bin` (`%USERPROFILE%\.local\bin` on
Windows). `dtumcp update` updates it later. With an SSH key at GitHub,
`uv tool install git+ssh://git@github.com/RNS-ago/dtuMCP` does the same.

To work on the code, run `uv tool install -e .` in a clone instead: `dtumcp`
then runs the clone's code, so a `git pull` or an edit takes effect at the
next start, and `dtumcp update` pulls for you. `uv run dtumcp` in the clone
also works in place of `dtumcp`. The code is the package in `src/dtumcp/`;
its `__init__.py` lists the modules.

### 4. Sign in

```bash
dtumcp login
```

Pick a browser from the list: your Firefox profiles, Chrome, or your default
browser. DTU Learn opens; sign in, press Enter in the terminal, and it prints
your course list. The cookies are saved to `~/.config/dtumcp/cookie` (mode
600; `%USERPROFILE%\.config\dtumcp\cookie` on Windows), which every client
reads, so one login covers them all.

> [!CAUTION]
> **That file is your DTU session.** Anyone who reads it is logged in as you.
> Keep it off shared machines and out of git.

Sessions expire after a few hours idle or at logout. When a tool says the
session was rejected, run `dtumcp login` again.

<details>
<summary>How each browser is read</summary>

- **Firefox** (regular, snap and flatpak on Linux; regular on Windows). The
  profile marked `(default)` is the one Firefox launches; `profiles.ini`'s
  `Default=1` often points at a stale one. Session cookies live only in
  memory and the session-restore file, which Firefox rewrites every ~15
  seconds: if `login` finds no cookie right after you sign in, wait and run it
  again. `DTU_FIREFOX_PROFILE` names a profile directory and skips the scan.
- **Chrome** opens in a window of its own, on a profile kept in
  `~/.config/dtumcp/chrome`. Chrome encrypts its cookie database, so `login`
  asks the running browser over its DevTools protocol, then closes the window.
  The profile keeps your sign-in, so keep it as private as the cookie file.
  While the window is open, other programs on this computer can reach its
  DevTools port.
- **Default browser** (Edge, Brave, LibreWolf, ...): `login` asks you to paste
  the cookies. Open the developer tools (F12), then Storage (Firefox) or
  Application (Chrome, Edge) → Cookies → `https://learn.inside.dtu.dk`, and
  copy `d2lSessionVal` and `d2lSecureSessionVal`.
- `DTU_COOKIE` set to a Cookie header overrides all of the above.

</details>

## Connect a client

Clients start the server over stdio, as a child process. Nothing listens on a
port.

> [!WARNING]
> Use the **absolute path** to `dtumcp`: an app launched from a desktop icon or
> the Start menu may not get your shell's `PATH`, and a bare `dtumcp` then fails
> with `spawn dtumcp ENOENT`. Find it with `command -v dtumcp`, or in PowerShell
> `(Get-Command dtumcp).Source` (usually `C:\Users\you\.local\bin\dtumcp.exe`).

**Claude Code** (CLI and VS Code extension):

```bash
claude mcp add --scope user dtu-learn -- "$(command -v dtumcp)"
```

```powershell
claude mcp add --scope user dtu-learn -- (Get-Command dtumcp).Source
```

**Cursor** and **Claude Desktop** take this JSON, with the path written out in
full (their variable support is unreliable on Windows). On Windows use
`"C:\\Users\\you\\.local\\bin\\dtumcp.exe"`: double every backslash, or use
forward slashes.

```json
{
  "mcpServers": {
    "dtu-learn": {
      "command": "/home/you/.local/bin/dtumcp"
    }
  }
}
```

- **Cursor**: `~/.cursor/mcp.json` (`%USERPROFILE%\.cursor\mcp.json`), or
  `.cursor/mcp.json` in one project. Then Customize → MCP and toggle
  `dtu-learn` on.
- **Claude Desktop**: Settings → Developer → Edit Config. Merge the block into
  the existing file, which also holds your preferences, and edit it with the
  app closed, since the app rewrites it. The file is at
  - Linux: `~/.config/Claude/claude_desktop_config.json`
  - macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
  - Windows: `%APPDATA%\Claude\claude_desktop_config.json`, or for the
    Microsoft Store install
    `%LOCALAPPDATA%\Packages\Claude_pzs8sxrjxfjjc\LocalCache\Roaming\Claude\claude_desktop_config.json`

> [!IMPORTANT]
> **Quit the client fully and reopen it after any change** to the config, to
> the code in `src/dtumcp/`, or by `dtumcp update`. A client starts the server
> once and keeps running the code it loaded.

### Tell your agent to use it

Having the tools is not the same as an agent reaching for them. Without
instructions it answers course questions from memory, invents org unit ids, or
calls material unreachable because a reply mentioned a file path.

The server carries those instructions itself, as the `dtu-learn` skill
([`src/dtumcp/dtu-learn/SKILL.md`](src/dtumcp/dtu-learn/SKILL.md)), and its
MCP instructions tell the agent to load it. A client that supports skills
from MCP servers, such as Claude Code (v2.1.331 or later, interactive
sessions), lists it as `/dtu-learn:dtu-learn` and loads it when a course comes
up. It updates with the server, so there is nothing to copy again when it
changes. It also covers the public course websites, which need no login and
are fetched with ordinary web tools.

> [!TIP]
> To make sure the agent reaches for it, and to say how you want to study,
> paste [`dtu-study-prompt.md`](dtu-study-prompt.md) into
> `~/.claude/CLAUDE.md` (`%USERPROFILE%\.claude\CLAUDE.md`), a Cursor rule or a
> Claude Desktop Project's custom instructions.

Its first paragraph sends the agent to the skill. The rest, keeping to your
course's notation and tutoring rather than lecturing, is a matter of taste:
change it as you like.
It stays in your instructions because a rule there outweighs one the agent
read from a tool, and a long conversation does not lose it.

A client that cannot load skills from a server gets the same text from the
`guide` tool, whose description asks the agent to call it first. Claude
Desktop is one: it passes the model the server's tools, but not its
instructions or resources.

### LearnHarness

[`src/dtumcp/plugins/learnharness/`](src/dtumcp/plugins/learnharness/README.md)
is a LearnHarness plugin: it gives the tutor agents these tools with their own
instructions, and adds a DTU Learn sidebar with a PDF viewer, course pages,
search and **Send to tutor**. `dtumcp install_learnharness` installs it.

### claude.ai in the browser

claude.ai only reaches remote MCP servers over public HTTPS, so this needs the
server in HTTP mode behind a tunnel.

> [!CAUTION]
> **The tunnel URL is a live door into your DTU account.** The cookies stay on
> your machine, but anyone with the URL can call every tool. The secret path is
> the only gate: make it long and random, never paste the URL anywhere, and stop
> the tunnel when you are done.

1. Install [`cloudflared`](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/)
   (Windows: `winget install --id Cloudflare.cloudflared`) and start a tunnel:

   ```bash
   cloudflared tunnel --url http://localhost:8000
   ```

2. Note the `https://<random>.trycloudflare.com` hostname it prints. In a
   second terminal, pick a secret path, print the connector URL and start the
   server:

   ```bash
   # Linux and macOS
   export DTU_MCP_PATH="/$(openssl rand -hex 16)/mcp"
   export DTU_ALLOWED_HOST='<random>.trycloudflare.com'
   echo "https://$DTU_ALLOWED_HOST$DTU_MCP_PATH"
   dtumcp
   ```

   ```powershell
   # Windows (PowerShell)
   $env:DTU_MCP_PATH = "/$([guid]::NewGuid().ToString('N'))/mcp"
   $env:DTU_ALLOWED_HOST = '<random>.trycloudflare.com'
   "https://$env:DTU_ALLOWED_HOST$env:DTU_MCP_PATH"
   dtumcp
   ```

3. On claude.ai: **Customize → Connectors → + → Add custom connector**, paste
   the full URL, leave the OAuth fields empty, click **Add**.

`DTU_ALLOWED_HOST` is required in HTTP mode: it keeps DNS rebinding protection
on. A quick tunnel gets a new hostname on every restart, so the connector URL
changes too; a named Cloudflare tunnel keeps one. Your machine has to stay
online.

## MCP tools

What an agent can call. Each also runs from the [command line](#command-line).

| Tool | What it returns |
| --- | --- |
| `guide` | How to use these tools, the same text as the `dtu-learn` skill, for clients that load no skills from a server |
| `list_courses` | Enrolled courses grouped by term, newest first |
| `course_contents(org_unit_id)` | Unit/topic tree, with their IDs and any external links |
| `unit_info(org_unit_id, unit_id)` | One unit's own text, plus its contents |
| `get_file(org_unit_id, topic_id, first_page=1, last_page=0, linked="", first_row=1, find="")` | A topic's content, whatever kind it is; for a PDF, from `first_page` to `last_page`. An Excel workbook reads with its sheets as pages, a row a line, each formula after its result; `first_row` goes on within a long sheet, and `find` gives only the rows with its words. `linked` reads a file the course's pages link to instead |
| `get_pdf_pages(org_unit_id, topic_id, first_page, last_page=0, linked="")` | Pages of a PDF topic, or a linked PDF, as images, for figures and notation |
| `show_pdf(org_unit_id, topic_id=0, page=1, linked="")` | Opens a PDF at a page in a viewer beside the chat, for the user: an MCP App, which Claude Desktop and claude.ai draw, and the user turns its pages. The viewer reads pages through `view_pdf_page`, which only it can call |
| `viewed_page(view_id="")` | The page the user last turned to in the viewer `show_pdf` named by `view_id`, and the words they selected on it, or an image of the figure they clicked or the part they marked; without an id, the viewer changed last |
| `list_assignments(org_unit_id)` | Assignment folders and due dates |
| `list_announcements(org_unit_id)` | Course announcements |
| `get_announcement_attachment(org_unit_id, news_id, file_id, first_page=1, last_page=0, first_row=1, find="")` | A file attached to an announcement, read like `get_file` |
| `search_courses(query, org_unit_id=0, limit=15, kind="", topic_id=0, linked="")` | Where words occur in the downloaded courses, with the ids and page to read next. `kind` keeps to kinds of item (`"pdf"`, `"xlsx pptx"`, `"unit"`, `"announcement"`, `"linked"`, ...); `topic_id` or `linked`, with `org_unit_id`, to one file |
| `search_formulas(query, org_unit_id=0, limit=10, topic_id=0, linked="")` | Displayed formulas in the downloaded PDFs like `query`, written in LaTeX, Unicode or plain words (`sigma_rr cos theta`), with the page to read next; `topic_id` or `linked`, with `org_unit_id`, keeps to one PDF |
| `calendar(days=7, org_unit_id=0)` | What is scheduled in the next `days` days |
| `download_course(org_unit_id, force=False)` | The whole course saved for offline use, with an `index.html` to browse it; `force` (`-f`, `--force` on the command line) replaces its folder with a fresh copy, keeping the old one if the download fails |
| `download_term(term="", force=False)` | Every course of a term saved the same way; the newest term if none is given |

- **Course numbers work as ids**: `course_contents 02231` is the same as
  `course_contents 326352`. A number offered in more than one term is
  ambiguous, so the error lists the offerings instead of picking one.
- **Material is read from an offline copy.** The first call about a course
  downloads it (a minute or two); later calls are local and keep working with
  an expired session or no network, when `list_courses` lists the saved
  courses. Run `download_course` again to update a copy. `calendar` and
  `list_assignments` always ask DTU Learn.
- **`get_file` answers by kind.** A file comes back as text where possible:
  PDF via `pdftotext` with each page headed `[Page n]`, `.docx`/`.pptx`/`.xlsx`
  unzipped (spreadsheets as cell values), and anything else that decodes as
  UTF-8. An HTML page comes back as stripped text, a link as its URL, a video
  as the address to watch it at. Text goes in the reply because some clients
  sandbox their file tools away from where the server saves files. A reply
  stops at about 25k tokens: a PDF's after the whole page that reaches it,
  with a note naming the page to go on from, which `first_page` asks for;
  other files mid-text.
- **PDF page headings say what the text lost**, as `[Page n, has images,
  drawing, math]`, so an agent knows which pages to look at:
  - *images*: a picture `pdfimages` lists, drawn at least half a square inch
    and on no more than half the pages (logos and slide backgrounds are left
    out).
  - *drawing*: a vector figure in `pdftocairo`'s SVG, found by its curves and
    slanted lines, less shapes on most pages (the slide template). A figure of
    level and upright lines alone, such as a grid or a number line, is missed.
  - *math*: 20 or more characters set in math fonts (TeX's, or any font named
    for math), or a displayed formula: a line with math that starts well right
    of the margin, as a centred formula does. Read with `pdftohtml`. A page
    where the layout model (below) finds a displayed formula is a math page
    too, such as a formula pasted into a slide as a picture.
  - *unreadable symbols*: text in a font whose character map names under half
    of its glyphs, as PowerPoint for the Mac embeds Cambria Math. Text tools
    then write its codes instead, so `L^Σ_{CPA−0}` reads `L^8_{6!7$0}`. Only
    the page image shows those symbols.
  - *hidden text left out*: sentences set at size 0, which no reader sees,
    such as a course's planted instructions to catch AI help. They are taken
    out of the page's text and of search.
- **Figures are marked where they stand.** The layout model (below) looks
  at every page, drawn at 150 dpi. Each image or chart covering at least
  0.5% of the page, and each table with no text layer in it (a picture of
  a table), goes in the text as `[Figure: p3-1.jpg]`, `[Chart: …]` or
  `[Table: …]`. The marker sits on its own line before the figure's
  caption when the text has the caption, or last on the page otherwise,
  with the caption. The file is the figure cut out of the page as a JPEG,
  in a folder beside the PDF (`Lecture01.pdf.figures/`), which `get_file`
  names. That is about 70 KB a figure, against about 2k tokens for the
  page from `get_pdf_pages`. The pass costs about 1 s a page, and math
  pages reuse its layout. A caption is the text layer's words in the
  layout's caption box; one set in a picture, or on a scan, is read off
  the image by the text recogniser. On a scan, the markers go in reading
  order, and the OCR'd ticks and labels inside a figure are left out of
  the text. `search_courses` finds a figure by its caption alone, as an
  item of kind `figure` that gives its page and the path of its picture.
  The course's record keeps each figure's box too, for `show_pdf`'s viewer;
  figures saved before that have none until their course is read again.

  These are worked out once per PDF while a course downloads (a few seconds
  for a long deck) and kept in its `_course-<id>.json`; a copy saved before
  works them out on each read until it is downloaded again.
- **Formulas on pages with math are written out.** `pdftotext` puts each
  subscript, limit and fraction part on a line of its own, so `z_{m−1}` reads
  as `zm−1`. The same pass rebuilds those pages from `pdftohtml`'s positions
  and font sizes and the fraction bars in the SVG: `x_{i}` for a subscript,
  `x^{2}` for a superscript, nested inside, `(a)/(b)` for a fraction and
  `∑_{i=1}^{n}` for a sum with its limits. The rebuilt pages go in a
  `<file>.pdf.math.json` beside the PDF, read by `get_file` in place of those
  pages. Two columns of text, as in a paper or a two-column slide, are read
  one after the other, as `pdftotext` reads them: a gap in the same place
  across five or more lines, with mostly words on both sides, parts them (a
  table, equation numbers or labels beside formulas do not). Words that Word
  sets as separate pieces with a narrow space between them stay apart, as
  `pdftotext` splits them. A page whose rebuild has fewer letters than `pdftotext`'s text, such
  as a scan whose hidden OCR layer `pdftohtml` skips, keeps `pdftotext`'s.
  Math letters (`𝑥`, `𝜆`) are not counted: PowerPoint wraps each in an
  `/ActualText` that `pdftotext` follows, doubled and often naming the wrong
  letter (`𝑖𝑖` over a `𝑗`). PowerPoint's character map doubles them too
  (`𝜋𝜋`), which dtumcp's own map for the font puts right, so every tool reads
  `𝜋`.
  Word and PowerPoint draw the brackets that grow to fit a formula, as in
  `{0,1}^λ` or `H(m)`, as shapes rather than characters, so no text tool sees
  them; the pass knows `( ) [ ] { } |` by their outlines in the SVG and puts
  them back next to the formula they enclose. A short bar through the top
  of the letters under it is a bar over them, as TeX's `x̄_1` for not `x_1`,
  and long rules of one width are a table's lines rather than fraction bars.
  TeX's `√`, set half a line high, goes with what it covers, and its `\not`
  and `\mapsto` come out as `≠`, `∉` and `↦`.
  Where no formula is read off the image (below), matrices, cases, aligned
  columns of equations and figures made of text keep their layout only
  roughly: look at those pages.
- **Displayed formulas are read from the page's image.** On a rebuilt
  page, [Pix2Text](https://github.com/breezedeus/Pix2Text)'s formula detector
  (MFD 1.5) and PaddlePaddle's layout model (PP-DocLayoutV3, of PaddleOCR-VL)
  find the formulas set apart from the text on the page drawn at 150 dpi,
  whatever made the PDF; the layout model also tells figures, logos and
  pictures apart, so their labels are not read as formulas. Pix2Text's
  recogniser (MFR 1.5) reads each formula as LaTeX, on the CPU. A formula goes in the page as `$$…$$` in place of the
  rebuilt lines it covers. It reads matrices, cases, roots and Word's drawn
  brackets, which the rebuild loses: on 98 benchmark formulas it had the
  symbols right on 97%, where the rebuild had 21%. A box that cuts the ink
  of a script or numerator grows to take it in; LaTeX whose braces,
  `\left`/`\right` or environments do not pair up, or that holds nothing
  but spacing, gets one more try on a cleaned crop, then is left out and the
  rebuild's text stands. Formulas within a line of text keep the rebuild's
  notation. It takes about 1.4 s a page and 0.8 s a formula: a 100-page set
  of lecture notes adds three to four minutes to its download. The models,
  about 330 MB, download into the data folder's `models/` on the first
  download that needs them, each file checked against its SHA-256; the
  recogniser's decoder is an export of the same weights with a KV cache,
  twice as fast. A scanned page, a picture with no text layer, has its
  displayed formulas read the same way and its words by PaddleOCR's
  PP-OCRv6 text detector and recogniser (about 31 MB more; Latin, Greek and
  math signs), about 2 s a page, in reading order, a book's left page
  first; its heading says `no text layer, read by OCR`. `DTU_FORMULA_OCR=0`
  turns all this off.
- **`get_pdf_pages`** draws pages with `pdftoppm` at 1568 pixels on the long
  side, the most a model takes in before scaling down. A page costs about 2k
  tokens against roughly 100 as text, so it takes at most 10 per call: read the
  text first, then ask for the pages that matter.
- **`show_pdf`** opens [MCP Apps](https://modelcontextprotocol.io/specification/draft/extensions/apps)'
  viewer (`ui://dtu-learn/pdf.html`), asking Claude to put it in its side
  panel. It reads pages from the saved copy only, as JPEGs of up to 1400
  pixels, smaller where a page would pass about 140k characters, past which
  Claude may not hand it to the viewer. Claude does not call tools inside a
  view from a local server, so it moves the user to another page by calling
  `show_pdf` again, which replaces the view in the side panel. The page's
  words (`pdftotext -bbox`) lie invisible over its image, so they can be
  selected and copied, and **Ask about selection** (or **page**) sends Claude
  a message naming the passage and the file, which Claude asks the user to
  allow or puts in their message box. A click picks one of the page's
  marked figures, and Ctrl+Shift with a drag marks any part of the page;
  what is picked can be moved and resized by its handles, and Esc lets go;
  **Ask about figure** (or **marked part**) then sends a message that
  points Claude to `viewed_page`, which gives that part of the page as an
  image, as Claude Desktop's chat cannot open the figure's file. The view's own context updates did
  not reach Claude in testing, so the server keeps the page the user turned
  to and their selection for `viewed_page`, in `_viewing.json` beside the
  courses: Claude Desktop sends the viewer's calls and the model's to two
  different `dtumcp` processes. Each viewer has an id that `show_pdf` gives
  the model, as no call says which chat it is from, so chats with a viewer
  each are kept apart; the last 20 viewers are kept. Every `show_pdf` call
  opens a new viewer and the older ones stay in the chat, so the viewers in a
  chat tell each other, over a `BroadcastChannel`, when `show_pdf` opened
  them, and all but the newest stop turning pages, as Claude's docs
  describe. A scan has no words of its own: the lines and formulas read
  off it lie over it instead, kept with their boxes in the `.math.json`
  beside the PDF, so selecting a formula gives its LaTeX. A scan saved
  before that has none to select until its course is read again.
  LearnHarness gets none of these tools: its own view
  shows PDFs.
- **`calendar`** covers every course of the newest term unless given one, in
  local time. D2L returns at most 100 events, so a long window is reported as
  capped.
- **Broken topics**, entries copied from an earlier offering without their
  file, are left out and counted on their unit's line:
  `# [1105457] Week 1 [2 broken topics not listed]`.

### Offline copies

`download_course` saves every file under `<course>/<unit>/` in the data folder,
named after its topic so a rerun overwrites (a title that already ends in the
file's extension, as `Lecture01.pdf`, does not get it twice). A rerun still
fetches every file, but one DTU Learn sends exactly as last time (by SHA-256,
kept in the course's record) is left as it is and its PDF not read again, so
updating a course costs only its new and changed files; `--force`, and a new
version that reads PDFs differently, do every file. Announcement attachments go in
`<course>/Announcements/`, and pictures and course files that pages link to go
in `<course>/_linked/`, with the pages pointed at the copies. A page's text
marks each link to a saved file as `[saved file: topic_id 7]` or
`[saved file: linked="_linked/..."]`, which `get_file` and `get_pdf_pages`
take as `linked`. Videos are left
out (`dtumcp download_video <course> <topic>` saves one), as are links and
broken topics. `download_term` does every course of a term, written like
`list_courses`'s headings (`"Fall 2026"`, `"Jan 25"`); one failing course does
not stop the rest. Claude Desktop gives up on a tool call after 140 seconds, so
over MCP a download that takes longer than 110 seconds goes on in the
background: the call says it is still running, and calling the same tool
again waits on it and returns its summary once done. One download runs at a
time. The command line waits as before.

Each course gets an `index.html` laid out like the course site, with Content
and Announcements tabs, and the data folder gets a landing page linking every
saved course. Its search box (`/` focuses it) looks through titles, unit text,
announcements and the text of PDFs, slides, Word documents and HTML pages;
every word must start a word in the result, so `rsa` finds RSA but not
adversary. Add a word from a course's name, such as `crypto rsa`, to search
one course.

The data folder is `~/.local/share/dtumcp/courses` on Linux (or under
`$XDG_DATA_HOME`), `~/Library/Application Support/dtumcp/courses` on macOS, and
`%USERPROFILE%\.local\share\dtumcp\courses` on Windows. Not `AppData`, because
Microsoft Store apps such as Store Python and Claude, and the programs they
start, write there to a private folder nothing else sees. Windows also limits
paths to 260 characters unless `LongPathsEnabled` is on, which a deeply nested
course can pass.

The downloads and `reprocess` end with counts:

```text
         files  pictures  announcements  links  videos  broken
  02249     45         0             11      9       0      75
  02231     54         1             12      0       2       0

  Open ~/.local/share/dtumcp/courses/index.html to see every course.
```

PDFs set with TeX are fixed as they are saved. Their fonts draw the right
symbols but tell text tools the wrong characters: pdfTeX's map from font codes
to Unicode leaves out the big operators, the calligraphic and blackboard
capitals and the `\big` brackets, so a sum reads as `X` or `P`, 𝒩𝒫 as `N P`,
ℕ as `N`, and brackets as invisible control characters. The download completes
those maps (for TeX's `CMEX`, `CMSY` and `MSBM` fonts, and Latin Modern's
`LMMathExtension` and `LMMathSymbols`) in an update added at
the end of the file, which leaves every original byte and every drawn page as
it was and is kept only when poppler reads the result with as many pages. So
`get_file`, search, a PDF viewer's copy and paste and the LearnHarness viewer
all get ∑, 𝒩𝒫, ℕ and the brackets. Encrypted and signed PDFs are left alone,
and a course saved before this is fixed when it is downloaded again.

In a terminal they show a live status line per course; set `NO_COLOR` for
plain text. MCP clients that ask for progress get the same line as progress
notifications.

### Search

`search_courses` uses one SQLite full-text index over every downloaded course,
`_search.sqlite` in the data folder, with a row per PDF page. It updates
itself before each search, and deleting it is safe: it rebuilds in about 0.8 s
a course.

`search_formulas` uses a table of its own in that index: every displayed formula
read from a PDF page (the `$$…$$` of its `.math.json`), as the words of its
symbols. `\sigma_{rr}`, `σ_rr` and `𝜎_{𝑟𝑟}` all become `sigma _ r r`, `\frac`
and `/` are one, and what only sets the look (`\left`, `\mathrm`, spacing) goes.
Formulas rank by those words and the pairs of them in a row, each weighed by how
rare it is among the formulas (tf-idf, cosine), and those under half the best
match's score are left out.

Each word matches the start of a word, so `reduc` finds "reductions", and each
part of a joined name, so `cycle` finds "HamiltonCycle" and `sat` finds
"3SAT"; `3SAT` and `3-SAT` find each other. Items with every word rank first,
then those with some, each saying which words it lacks. Ranking is BM25 by
best page, weighting titles 8× and unit names 3×, and favouring short pages, so
a slide on the subject beats a book that mentions it. Spreadsheets are found by
title only. A search takes 5–50 ms over 32 courses.

### Terms

`list_courses` groups courses under headings like `## Fall 2026`, read from the
course name in any of DTU's spellings (`Fall 23`, `Jan 24`, `January 2025`,
`Fall22-Spring23` under the term it starts). Otherwise it uses the offering
code, `DTU_e24_02158`, where `e`/`f`/`s`/`v` are efterår, forår, sommer and
vinter. The code holds the *academic* year, so `DTU_v25` is Winter 2026.
Courses with neither go under `## No term`.

## Command line

Every MCP tool also runs as a command that prints its result, to paste into
any chat. This is also the quickest check that your cookies still work.

```bash
dtumcp --help
dtumcp list_courses
dtumcp course_contents 02231
dtumcp get_file 12345 67890
dtumcp download_term "Fall 2026"
```

`get_pdf_pages` names each image instead of printing it; `--json` prints MCP
content blocks with images in base64. `-f` or `--force` is the downloads'
`force`. `dtumcp --help` lists the environment variables, including
`DTU_DOWNLOADS` for another data folder and `DTU_BASE` for another
Brightspace instance.

### Command-line only

These are not MCP tools, so an agent cannot run them.

| Command | What it does |
| --- | --- |
| `login` | Signs in through a browser and saves the session cookies ([Sign in](#4-sign-in)) |
| `update [branch] [-fr\|--force-reprocess] [-fd\|--force-download] [-fp\|--force-plugin]` | Gets the newest dtumcp on the current branch, or on `branch`, then reprocesses the courses an older version saved |
| `reprocess [course] [-f\|--force]` | Works saved courses out again with the installed version, without downloading them |
| `rotate <path> <degrees> [pages]` | Turns a saved PDF's pages clockwise, for one scanned or saved turned, and reads it again |
| `download_video <course> <topic>` | Saves a video topic into its course's offline copy, next to its unit's files |
| `install_learnharness [plugins] [-f\|--force]` | Installs the LearnHarness plugin, or updates it if it changed; `update` does that too for one in the default directory |
| `install_completions [shell]` | Sets up tab completion for `zsh`, `bash` or `powershell` ([Shell completion](#shell-completion)) |
| `completions <shell>` | Prints that completion script instead |
| `file_text <path>` | Prints a saved file's text, as `get_file` gives a topic's, for files a course links to |

`tools`, `search_serve`, `video_link`, `course_tab` and `<command> --args
'<JSON>'` are for the [LearnHarness plugin](src/dtumcp/plugins/learnharness/README.md).

```bash
dtumcp reprocess 02231
dtumcp update
dtumcp download_video 02231 1243820
```

#### Shell completion

```bash
dtumcp install_completions        # your shell, from $SHELL: zsh or bash
```

That completes the commands, each command's flags and, where a course goes,
the numbers of your saved courses. It saves the script as
`~/.config/dtumcp/completion.zsh` (or `.bash`) and adds one line sourcing it
to the end of `~/.zshrc` or `~/.bashrc`, once; shells opened after that have
it. With zsh the line must come after `compinit`, which at the end of the
file it does, oh-my-zsh included. `dtumcp update` writes saved scripts again,
so new commands complete too. To stop, delete the line and the script.

On Windows, `dtumcp install_completions` saves
`%USERPROFILE%\.config\dtumcp\completion.ps1` and prints the line to add to
your PowerShell `$PROFILE`, which PowerShell keeps in a place of its own.

`dtumcp completions <shell>` prints the script instead, to load it some other
way.

#### reprocess

`dtumcp reprocess [course]` works the saved copies out again with the
installed version: each PDF's font maps, figures and math, the search text
and the index pages, from the files already on disk and without asking DTU
Learn, so an improvement to how it reads PDFs reaches
courses downloaded before; files new or changed on DTU Learn still need a
download. Without a course it does every saved one. A course this version's
processing already made is left out; `-f` or `--force` reprocesses it anyway.
It starts each PDF from the bytes DTU Learn sent, which the saved file keeps
ahead of dtumcp's own additions, so nothing an older version added is kept;
for a course saved before dtumcp marked its additions, download it once more
to get there.

#### rotate

`dtumcp rotate <path> <degrees> [pages]` turns a saved PDF's pages
clockwise by a multiple of 90 degrees (`-90` turns back), every page or
those listed, as `1,3-5`: for a scan made sideways or upside down, which
reads as junk otherwise. The path is where `get_file` says the PDF is
saved. The file itself is turned, as an update after its last byte that
every viewer follows, and read again: its text, scanned pages and
formulas, while the rest of the course keeps what it had. The turns are
kept in `_rotations.json` beside the course folders and made again after
each download, which saves DTU Learn's copy anew; a page turned back to
where it was is no longer turned.

```sh
dtumcp rotate "~/.local/share/dtumcp/courses/41733 …/Hattel - Ch 2.pdf" 90 7
```

#### update

`dtumcp update` gets the newest version and then runs `reprocess`. A clone
is pulled (it refuses one with uncommitted changes) and installed again
only when `pyproject.toml` or `uv.lock` changed; a dtumcp installed from GitHub
is installed again from there. Without a branch it stays where it is: a clone
pulls the branch it has checked out, and a GitHub install keeps the branch it
was installed from (the default, `main`, if none). `dtumcp update <branch>`
switches to that branch first, and later updates stay on it until
`dtumcp update main`. `-fr` or `--force-reprocess` reprocesses every saved
course, as `reprocess --force`. `-fd` or `--force-download` instead downloads
every saved course again, as `download_course --force`, after it asks: for a
fix to what a download saves, such as a file's name, which reprocessing cannot
reach (a copy saved before 3 December 2026 still has files named
`Lecture01.pdf.pdf`). A course that fails keeps its old copy. A LearnHarness plugin in the default plugins
directory is installed again too, if the new version changed it; LearnHarness
then needs a restart. `-fp` or `--force-plugin` installs it again anyway, as
`install_learnharness --force`. Restart your other MCP clients afterwards.

> [!NOTE]
> Windows replaces no program that is running, so there the install goes on in
> a new window once `dtumcp update` exits. Close Claude, Cursor and other MCP
> clients first.

## Test

```bash
uv run pytest                          # every test, in tests/
uv run pytest tests/test_search.py     # one module's
```

## License

dtumcp is free software under the [GNU Affero General Public License,
version 3](LICENSE) or later: you may use, change and share it, and whoever
shares a changed copy, or runs one for others over a network, must offer its
source under the same terms. The formula detector it downloads is an
Ultralytics YOLO11 model, which Ultralytics licenses under the AGPL-3.0; the
recogniser (Pix2Text MFR 1.5) is MIT.
