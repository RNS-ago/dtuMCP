// Gives LearnHarness's tutors the dtuMCP tools and answers the DTU Learn view.
// Every call runs the installed dtumcp command line once. tools.json (its tool
// list) sits beside this file; dtumcp install_learnharness writes it there.
const { execFile, spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const home = os.homedir();
// Started from a desktop entry, LearnHarness does not get the shell's PATH,
// and that is where uv tool install puts dtumcp.
const env = { ...process.env, PATH: [process.env.PATH, `${home}/.local/bin`, `${home}/.cargo/bin`].join(path.delimiter) };
// Where dtumcp keeps the saved courses, as its DOWNLOADS: the platform's
// place for an app's data, ~/.local/share on Windows too.
const downloads = process.env.DTU_DOWNLOADS ? process.env.DTU_DOWNLOADS.replace(/^~(?=$|[\\/])/, home)
	: path.join(
		process.platform === "darwin" ? path.join(home, "Library", "Application Support")
			: process.env.XDG_DATA_HOME || path.join(home, ".local", "share"),
		"dtumcp", "courses");
const agents = ["teacher", "practice", "prober"];
// DTU Learn's host, as dtumcp's DTU_BASE has it, and the session
// dtumcp's login saved, as it reads them.
const dtuBase = process.env.DTU_BASE || "https://learn.inside.dtu.dk";
const dtuHost = new URL(dtuBase).host;
const cookieFile = (process.env.DTU_COOKIE_FILE || "~/.config/dtumcp/cookie").replace(/^~(?=$|[\\/])/, home);
const session = () => process.env.DTU_COOKIE?.trim() || (fs.existsSync(cookieFile) ? fs.readFileSync(cookieFile, "utf8").trim() : "");

// What a DTU Learn link points at, when it is something a saved course
// holds: {ou, topic} or {ou, unit}. A short link (quickLink.d2l) names its
// target by an opaque code, so DTU Learn is asked, with the session, where
// it redirects; that is the only request, and only to DTU Learn.
async function dtuTarget(url, signal) {
	let { pathname } = new URL(url);
	if (pathname.endsWith("/quickLink/quickLink.d2l")) {
		const cookie = session();
		if (!cookie) return undefined;
		const response = await fetch(url, { redirect: "manual", headers: { cookie }, signal });
		await response.body?.cancel();
		const location = response.headers.get("location");
		if (!location || new URL(location, url).host !== dtuHost) return undefined;
		pathname = new URL(location, url).pathname;
	}
	// /le/lessons/<ou>/topics/<id>, and a short link's /le/content/<ou>/quicklink/<id>/...
	const topic = /\/d2l\/le\/(?:lessons|content)\/(\d+)\/(?:topics|quicklink|viewContent)\/(\d+)/.exec(pathname);
	if (topic) return { ou: Number(topic[1]), topic: Number(topic[2]) };
	const unit = /\/d2l\/le\/lessons\/(\d+)\/(?:units|lessons)\/(\d+)/.exec(pathname);
	if (unit) return { ou: Number(unit[1]), unit: Number(unit[2]) };
	return undefined;
}

// A file a saved course links to, by the link: a /content/ address, or a
// short link to a course file, which download_course followed and saved.
// The course is the one the address names: /content/enforced/<ou>-..., or ou=.
function linkedFile(url) {
	const { pathname, searchParams, href } = new URL(url);
	const ou = Number(/^\/content\/enforced\/(\d+)-/.exec(pathname)?.[1] ?? searchParams.get("ou"));
	const linked = ou && record(ou)?.linked;
	// A /content/ address is also found by where download_course keeps the
	// file, _linked/ and the same path, whichever link the page used for it.
	const kept = pathname.startsWith("/content/") ? `_linked${decodeURIComponent(pathname.slice("/content".length))}` : undefined;
	for (const [link, saved] of Object.entries(linked ?? {})) {
		if (new URL(link).href === href || saved === kept) return { ou, linked: saved };
	}
	return undefined;
}

// The title of a target's topic or unit in a course's saved tree, if there.
function titleIn(modules, target) {
	for (const module of modules ?? []) {
		if (target.unit === module.ModuleId) return module.Title;
		const topic = (module.Topics ?? []).find(t => t.TopicId === target.topic);
		if (target.topic !== undefined && topic) return topic.Title;
		const found = titleIn(module.Modules, target);
		if (found) return found;
	}
	return undefined;
}

// A web page's readable text: no scripts or styles, a line per block, the
// common entities decoded. ponytail: regex, not a parser; the frame shows the
// real page where the site allows it, so this only has to be readable.
const ENTITIES = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " " };
const pageText = html => html
	.replace(/<!--[\s\S]*?-->/g, " ")
	.replace(/<(script|style|noscript|svg|template|head)\b[\s\S]*?<\/\1>/gi, " ")
	.replace(/<\/?(br|p|div|li|tr|h[1-6]|section|article|header|footer|nav|ul|ol|table|pre|blockquote)\b[^>]*>/gi, "\n")
	.replace(/<[^>]+>/g, " ")
	.replace(/&(#x[\da-f]+|#\d+|\w+);/gi, (entity, name) => name[0] === "#"
		? String.fromCodePoint(Number(name[1].toLowerCase() === "x" ? `0${name.slice(1)}` : name.slice(1)))
		: ENTITIES[name.toLowerCase()] ?? entity)
	.replace(/[ \t ]+/g, " ")
	.replace(/ *\n[ \n]*/g, "\n")
	.trim();

const instructions = `The learner's DTU Learn courses (DTU's Brightspace) are available through the dtu_* tools. Their descriptions name each other without the dtu_ prefix.
- For questions about the learner's DTU courses, material, schedule or deadlines, answer from what these tools return, not from memory. Never invent an org unit, unit or topic id: get them from dtu_list_courses and dtu_course_contents.
- org_unit_id takes the bracketed id or the DTU course number (02231). A course number taken in several terms is ambiguous; the tool lists the offerings, so ask which one unless the context settles it.
- Course material is read from an offline copy. The first read of a course without one downloads it, which takes a minute or two, so say so before that call. dtu_course_contents and dtu_list_announcements give the date the copy was saved; call dtu_download_course when the learner asks for it to be brought up to date or about something newer. dtu_calendar and dtu_list_assignments are always live.
- To find where an equation you know is stated or derived, use dtu_search_formulas with it in LaTeX, Unicode or plain words for its symbols: it searches the displayed formulas read from the PDFs' pages and gives each one's page. Both searches take topic_id or linked, with org_unit_id, to keep to one file.
- To find where something is covered, search with dtu_search_courses first: it looks inside every downloaded file and names the page (a PDF's page, a workbook's sheet), so dtu_get_pdf_pages can show just that page. Pass kind to keep to kinds of item, as each match shows in brackets: a file's extension ("pdf", "xlsx pptx") or unit, announcement, attachment, linked, link, video or figure (a PDF's figure by its caption, with its page and the path of its picture); left out, every kind. A file the course's pages link to has no topic id: the search gives its linked path, which dtu_get_file and dtu_get_pdf_pages take in place of topic_id. The text of a page or unit marks each link to a saved file as [saved file: linked="_linked/..."] or [saved file: topic_id 7]; follow those when a page points to a reading.
- When you point the learner to course material, add a fenced block with the language dtu-learn to your answer, one line per item: "topic <org_unit_id> <topic_id> pages <first>-<last> | <what to look at>" for a file (pages optional), "unit <org_unit_id> <unit_id> | <what to look at>" for a unit. The learner sees each as a card that opens it in their DTU Learn view, at that page. Use ids the dtu_ tools gave you; never invent them. For example:
\`\`\`dtu-learn
topic 326350 1289393 pages 4-10 | the 3-Sat ≤p DHC construction
unit 326350 1222219 | Week 7's plan
\`\`\`
- Read a unit with dtu_unit_info before its files when asked what a week covers or what to do. Fetch only the topics you need with dtu_get_file; courses have hundreds.
- dtu_get_file returns a file's text, with a PDF's pages headed [Page n]. A long PDF's text stops after about 25k tokens, at the end of a page, with a note naming the page to go on from: call dtu_get_file again with that first_page. When you need only part of a long PDF, find its pages with dtu_search_courses and ask for just those, with first_page and last_page. Figures, diagrams and mathematical notation do not survive extraction: when they matter, look at just those pages with dtu_get_pdf_pages. A figure, chart or table that is a picture is marked where it stands, as [Figure: file], [Chart: file] or [Table: file], before its caption; the file, in the folder dtu_get_file names, is that figure alone, cut out of the page: open it when you can read files, which costs less than the whole page from dtu_get_pdf_pages. Each page image costs about 2k tokens, so never ask for a whole document. On pages with math, formulas are written out from their layout: x_{i} is a subscript, x^{2} a superscript, (a)/(b) a fraction and ∑_{i=1}^{n} a sum with its limits; matrices, cases and aligned equations come out only roughly, so look at those pages when their layout matters. A line $$…$$ is a displayed formula read from the page image by a model, in LaTeX: usually right, but it can drop a term or misread a symbol, so look at the page before relying on a formula's exact form. In a PDF from PowerPoint, Word or the like (dtu_get_file says so), a diagram with labels, or a logo, can come out as a $$ formula too. Handwriting (a scanned or written solution) is often misread: never quote a $$ line from a handwritten page without looking at it. A page's heading says what its text lost, as [Page n, has images, drawing, math]; in a mathematical text most pages have math, so look at those only when the exact notation matters. A figure made only of level and upright lines (a grid, a table, a number line) is not marked: find it by what the text keeps, a caption or label (Figure 3.2, Theorem 4) and the lines that refer to it, or a page with only a title and a few words. A page headed has unreadable symbols uses a font whose characters the text cannot name, so its symbols come out as stray letters, digits or punctuation (L^8_{6!7$0} for L^Σ_{CPA−0}): look at that page before quoting or explaining any formula on it. A page headed has no text layer, read by OCR is a scan: its words and its displayed formulas (as $$…$$ lines) were read from its image by models, which can misread a word or a symbol; its figures are marked in place, as on any other page. Look at the page before quoting it. Sums, products, calligraphic and blackboard letters (∑, ∏, 𝒩𝒫, ℕ) come through in PDFs set with TeX, except encrypted or signed ones and copies saved before the fix, where a sum still reads as a capital X or P and 𝒩𝒫 as N P; where a formula needs a sum, check the page before reading such a capital as a variable. An Excel workbook (.xlsx) reads with its sheets as pages: a list of the sheets with their size, then a row a line, each cell with anything in it by column letter (12: A "Diesel" · C 0.5 · D 0.52 = B12*C12), dates as YYYY-MM-DD, and a formula's cell giving its result, then = and the formula ("= as in D5" is D5's formula copied along); use the formulas to explain how a number is worked out. A data sheet of thousands of rows is named rather than shown, and a long sheet goes on with first_row; to look something up in one, pass find with the words (dtu_get_file with first_page=5, last_page=5, find="adipic acid"), which returns only the rows with every word after the sheet's first rows for its column labels. A search hit in a workbook names its cells (A196), so first_row can go straight to that row. But dtu_search_courses reads only the first few hundred rows of each sheet (100k characters): a row further down a data sheet is never among its hits, and rows near the top that merely share the words may show instead, so look such a row up with find on that workbook rather than trusting the search's silence. A link returns its URL. A video has no transcript: tell the learner to watch it. dtu_course_contents leaves out topics copied from an earlier year without their files and counts them on their unit's line; if what the learner asks for is not listed and its unit has broken ones, say the material is missing from the course.
- dtu_list_assignments does not say whether the learner submitted. Never claim a submission status.
- If a tool says the session was rejected or has expired, ask the learner to run \`dtumcp login\`. You cannot do it for them. Downloaded courses can still be read meanwhile.

When what the learner studies comes from one of their DTU courses, that course is the reference:
- Use its definitions, notation and names for things (≤p, DHC, 3-Sat and so on), as its slides and notes write them. Where your usual ones differ, say once how they map, then keep to the course's, so what you build matches what its exercises and exam expect.
- Check against it. When the course states a definition, a theorem or a construction, read it there (dtu_search_courses, then the page) before teaching or posing it; the course's own wording is the first thing to verify against. If the course and your knowledge disagree, say so and show both.
- Graded work is the learner's to do. Hand-ins and quizzes listed by dtu_list_assignments or on the calendar count toward the grade: teach the ideas behind an open one, with hints and comparable problems of your own, but never produce answers the learner could hand in, and never pose its questions as practice. Courses set their own rules on generative AI; when the learner asks for help with graded work, look for them first (dtu_search_courses "generative AI" with the course's org_unit_id) and keep to them.
- If you can research the web, the course's official description, learning objectives and exam form are at https://kurser.dtu.dk/course/<course number>.`;

// What each agent does with the course on top of that.
const roleInstructions = {
	prober: `When the learner's goal is tied to a DTU course (a week's topic, a hand-in, the exam), find where the course is before reasoning out the strands: dtu_calendar for that course shows the lectures and deadlines around now, and the unit for the current week (dtu_unit_info) says what it covers. The course's plan and the material already handed out bound what the lesson can lean on; probe against what the course expects, in its terms, and name the course and the material in the goal you record.`,
	teacher: `When the topic comes from a DTU course, scope it from the course before your own knowledge: read its pages on the topic (dtu_search_courses, then dtu_get_file or dtu_get_pdf_pages). Its real definitions are candidate unconditional truths; its lecture order is evidence of what rests on what; its notation is what the map and every question use. Where it skips a motivation, the method still applies: supply it, then tie it back to how the course puts it. In the approach you present, cite the pages with a dtu-learn block. If dtu_calendar shows a lecture, hand-in or quiz on the topic coming up, mention it so the learner can choose the scope; it does not change the pace. When a step is done, point to the course's own exercises on it (exercise sheets, problem sheets, old exams) with a dtu-learn block.`,
	practice: `When the session's material is a DTU course topic, pose problems in the course's style and notation. Draw on its exercise sheets, problem sheets and old exams (dtu_search_courses "exercise", "exam" and the topic): adapt rather than copy a problem whose solution the course publishes, and check your model solution against the course's suggested solutions where they exist. Never pose a question from an open graded hand-in or quiz. In your closing words after concluding a problem drawn from the course, cite its source with a dtu-learn block.`,
};

// The only kinds of file Windows is told to open, all ones it shows in an
// app rather than runs. Windows runs many kinds on a click (.exe, .js, .pif,
// .chm, .application, ...), and no list of those is ever complete, so
// anything not listed here is shown in Explorer instead. Left out on purpose:
// scripts that run when opened (.py, .js, .vbs, .ps1, .bat) and Office files
// and files made to carry code that runs on opening: Office macro files
// (.docm, .xlsm, .pptm, .xlsb, templates), OneNote, Publisher and Project
// files, and Simulink models (.slx, whose load callbacks run MATLAB code).
const WINDOWS_OPENS = new Set([
	// Documents and text
	".pdf", ".txt", ".md", ".rtf", ".csv", ".tsv", ".json", ".xml", ".yaml", ".yml", ".log",
	".tex", ".bib", ".html", ".htm", ".epub", ".xps", ".oxps",
	// Office and its kin
	// (.doc, .xls and .ppt can hold macros too, but courses hand them out
	// and Office asks before it runs any in a file from outside.)
	".doc", ".docx", ".dotx", ".xls", ".xlsx", ".xltx",
	".ppt", ".pptx", ".pps", ".ppsx", ".potx", ".odt", ".ods", ".odp", ".odg", ".vsdx",
	// Pictures
	".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".svg", ".heic", ".ico", ".eps",
	// Sound and video
	".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma",
	".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".wmv", ".mpg", ".mpeg",
	// Archives, which open as folders or in an archive app
	".zip", ".7z", ".rar", ".tar", ".gz", ".tgz", ".bz2", ".xz",
	// Course code and data, which open in an editor or the subject's app
	".ipynb", ".m", ".mat", ".mlx", ".r", ".rmd", ".qmd", ".rdata", ".rds",
	".c", ".h", ".cpp", ".hpp", ".cs", ".java", ".kt", ".scala", ".hs", ".ml", ".rs", ".go",
	".sql", ".sas", ".sav", ".dta", ".gms", ".mod", ".dat", ".lp", ".mps", ".pm", ".nm", ".pctl", ".prism",
	".dwg", ".dxf", ".stl", ".step", ".stp", ".iges", ".igs", ".sldprt", ".sldasm", ".ipt", ".iam",
	".kml", ".kmz", ".shp", ".gpx", ".geojson", ".nc", ".h5", ".hdf5", ".parquet",
]);

// The id arguments the view sends, checked before they reach a command line.
const id = value => {
	if (!Number.isSafeInteger(value)) throw new Error(`Expected an id, got ${JSON.stringify(value)}`);
	return value;
};

// Each course's newest record, _course-<id>.json, which dtumcp writes when
// it downloads the course: org unit id -> { file, mtime }.
function copies() {
	const found = new Map();
	if (!fs.existsSync(downloads)) return found;
	for (const dir of fs.readdirSync(downloads, { withFileTypes: true })) {
		if (!dir.isDirectory()) continue;
		for (const name of fs.readdirSync(path.join(downloads, dir.name))) {
			const ou = Number(/^_course-(\d+)\.json$/.exec(name)?.[1]);
			if (!ou) continue;
			const file = path.join(downloads, dir.name, name);
			const { mtimeMs } = fs.statSync(file);
			if (!(found.get(ou)?.mtime > mtimeMs)) found.set(ou, { file, mtime: mtimeMs });
		}
	}
	return found;
}

// An attachment's key, "<news id>/<file id>", as its two ids.
const attachment = key => {
	const ids = /^(\d+)\/(\d+)$/.exec(String(key));
	if (!ids) throw new Error(`Expected "<news id>/<file id>", got ${JSON.stringify(key)}`);
	return [Number(ids[1]), Number(ids[2])];
};

const record = ou => {
	const found = copies().get(ou);
	return found && { ...JSON.parse(fs.readFileSync(found.file, "utf8")), root: path.dirname(found.file) };
};

// A saved course's name, read from its record once per download of it.
const names = new Map(); // record file -> { mtime, name }
function courseName({ file, mtime }) {
	const cached = names.get(file);
	if (cached?.mtime === mtime) return cached.name;
	const name = JSON.parse(fs.readFileSync(file, "utf8")).name;
	names.set(file, { mtime, name });
	return name;
}

// A course number (at most five digits, DTU's) to the saved course whose name
// starts with it; anything else is taken as an org unit id.
function savedCourse(value) {
	if (value === undefined || value === null || value === "") return undefined;
	const number = Number(value);
	if (!Number.isSafeInteger(number)) throw new Error(`Expected an org unit id or a course number, got ${JSON.stringify(value)}.`);
	if (number > 99999) return number;
	const code = String(number).padStart(5, "0");
	const matches = [...copies().keys()].filter(ou => courseName(copies().get(ou))?.startsWith(`${code} `));
	if (matches.length === 1) return matches[0];
	throw new Error(matches.length ? `Course ${code} is downloaded for several terms: ${matches.join(", ")}. Pass the org unit id.` : `Course ${code} is not downloaded. Run dtu_list_courses and dtu_download_course.`);
}

// Words that say nothing about where a statement is covered.
const STOPWORDS = new Set("a an and are as at be by can does each for from has have how if in into is it its of on or that the their then there these this to was what when which with without".split(" "));

// What the learner has studied (LearnHarness's map, its propositions)
// against one course: each proposition found in the course by its name or
// an alias, through the course's search, where every word matters but one
// in four of a long name may be missing. A book that spans the course (over
// 40 pages) says little about which week covers it, so a match in shorter
// material is taken first. The units are the course's top level, in order,
// to show what has nothing studied yet.
// Each search goes to dtumcp's index (ask, from activate).
// ponytail: a search per name per proposition, cached per course copy; a
// map of thousands would want them sent as one request.
const coverageCache = new Map(); // "<ou>:<mtime>:<id>:<name>" -> match or null
async function coverage(learning, ou, ask) {
	const saved = copies().get(ou);
	if (!saved) throw new Error("This course has no saved copy. Download it first.");
	const copy = record(ou);
	let graph;
	try { graph = learning?.graph(); } catch {} // no map yet
	const nodes = graph?.propositions ?? graph?.nodes ?? [];
	// Each topic's and unit's top-level unit.
	const top = new Map();
	const walk = (modules, root) => {
		for (const module of modules ?? []) {
			const head = root ?? module.ModuleId;
			top.set(`u${module.ModuleId}`, head);
			for (const topic of module.Topics ?? []) top.set(`t${topic.TopicId}`, head);
			walk(module.Modules, head);
		}
	};
	walk(copy.modules);
	// The name and every alias each find their matches; shorter material
	// from any of them comes first, then the book.
	const find = async node => {
		const good = [];
		for (const name of [node.name, ...(node.aliases ?? [])]) {
			const words = String(name ?? "").split(/[\s/,;:()]+/).filter(word => word && !STOPWORDS.has(word.toLowerCase()) && (word.length > 2 || /[\p{Lu}\p{N}]/u.test(word)));
			if (!words.length) continue;
			good.push(...(await ask({ query: words.join(" "), only: ou, limit: 8, partial: true, hideBroken: true })).hits
				.filter(hit => (hit.missing?.length ?? 0) <= Math.floor(words.length / 4)));
		}
		return good.find(hit => hit.pageCount <= 40) ?? good[0] ?? null;
	};
	const matched = [];
	for (const node of nodes) {
		const key = `${ou}:${saved.mtime}:${node.id}:${node.name}`;
		if (!coverageCache.has(key)) coverageCache.set(key, await find(node));
		const hit = coverageCache.get(key);
		if (!hit) continue;
		const unit = hit.target.topic !== undefined ? top.get(`t${hit.target.topic}`) : hit.target.unit !== undefined ? top.get(`u${hit.target.unit}`) : undefined;
		matched.push({ id: node.id, name: node.name, statement: node.statement, unit: unit ?? null, target: hit.target, title: hit.title, page: hit.page });
	}
	return {
		total: nodes.length,
		matched,
		units: (copy.modules ?? []).map(module => ({ id: module.ModuleId, title: module.Title })),
	};
}

exports.activate = ctx => {
	const tools = JSON.parse(fs.readFileSync(path.join(ctx.directory, "tools.json"), "utf8"));
	// The installed dtumcp (uv tool install), the one every other client runs.
	const why = error => error.code === "ENOENT" ? new Error(
		"dtumcp is not installed. Run `uv tool install git+https://github.com/RNS-ago/dtuMCP` "
		+ "(or `uv tool install -e .` in a clone), then restart LearnHarness.") : error;

	// One dtumcp command line; its output, or its error message as the error.
	const run = (args, signal) => new Promise((resolve, reject) => {
		execFile("dtumcp", args.map(String), {
			env, maxBuffer: 64 << 20, signal: signal ? AbortSignal.any([signal, ctx.signal]) : ctx.signal,
		}, (error, stdout, stderr) => error ? reject(new Error(stderr.trim() || why(error).message)) : resolve(stdout.trimEnd()));
	});

	// Like run, for a long command that reports progress: each "progress
	// <done> <total>" line it writes to stderr goes to the view as a
	// notification (topic, with data and the two numbers) while it runs.
	const runReporting = (args, topic, data) => new Promise((resolve, reject) => {
		const child = spawn("dtumcp", args.map(String), {
			env: { ...env, DTU_PROGRESS: "1" }, signal: ctx.signal,
		});
		let out = "", errors = "", partial = "";
		child.stdout.on("data", chunk => { out += chunk; });
		child.stderr.on("data", chunk => {
			const lines = (partial + chunk).split("\n");
			partial = lines.pop();
			for (const line of lines) {
				const progress = /^progress (\d+) (\d+)$/.exec(line);
				if (progress) ctx.events.emit(topic, { ...data, done: Number(progress[1]), total: Number(progress[2]) });
				else errors += `${line}\n`;
			}
		});
		child.on("error", error => reject(why(error)));
		child.on("close", code => code === 0 ? resolve(out.trimEnd()) : reject(new Error((errors + partial).trim() || `dtumcp exited with ${code}`)));
	});

	// The searches: dtumcp's index, asked through one search_serve process
	// that answers a JSON line per request, started on the first search and
	// again after it ends, so typing in the search box costs no process each.
	let searcher, asked = 0;
	const waiting = new Map(); // request id -> { resolve, reject }
	const ask = request => new Promise((resolve, reject) => {
		if (!searcher) {
			const child = spawn("dtumcp", ["search_serve"], { env, signal: ctx.signal });
			let partial = "", errors = "";
			child.stdout.setEncoding("utf8"); // a character split over two chunks stays whole
			child.stdout.on("data", chunk => {
				const lines = (partial + chunk).split("\n");
				partial = lines.pop();
				for (const line of lines) {
					// A line that is no answer (a warning a library prints) is skipped:
					// thrown here, it would end the host's process.
					let answer;
					try { answer = JSON.parse(line); } catch { continue; }
					const wait = waiting.get(answer?.id);
					if (!wait) continue;
					waiting.delete(answer.id);
					if (answer.error !== undefined) wait.reject(new Error(answer.error));
					else wait.resolve(answer.result);
				}
			});
			child.stderr.setEncoding("utf8");
			child.stderr.on("data", chunk => { errors = (errors + chunk).slice(-4000); });
			child.stdin.on("error", () => {}); // a write to an ended process; close says why
			const ended = error => {
				if (searcher === child) searcher = undefined;
				for (const wait of waiting.values()) wait.reject(error);
				waiting.clear();
			};
			child.on("error", error => ended(why(error)));
			child.on("close", code => ended(new Error(errors.trim() || `The search process ended (${code}).`)));
			searcher = child;
		}
		const id = ++asked;
		waiting.set(id, { resolve, reject });
		searcher.stdin.write(`${JSON.stringify({ id, ...request })}\n`);
	});

	ctx.registerInstructions({ agents, text: instructions });
	for (const [agent, text] of Object.entries(roleInstructions)) ctx.registerInstructions({ agents: [agent], text });
	ctx.registerTools({
		agents,
		create: () => tools.map(tool => ({
			name: `dtu_${tool.name}`,
			label: `DTU Learn: ${tool.name.replaceAll("_", " ")}`,
			description: tool.description,
			parameters: tool.parameters,
			async execute(_toolCallId, input, signal) {
				// A search goes to the search process, and its hits, the
				// titles, pages and where each opens, to the tool's card.
				if (tool.name === "search_courses") {
					const { text, found } = await ask({ tool: true, query: input?.query, org_unit_id: input?.org_unit_id, limit: input?.limit, kind: input?.kind, topic_id: input?.topic_id, linked: input?.linked });
					const hits = found.hits.map(({ ou, title, kind, page, course, where, target, missing }) => ({ ou, title, kind, page, course, where, target, missing }));
					return { content: [{ type: "text", text }], details: { total: found.total, hits } };
				}
				// By name, as one JSON object (--args), so a tools.json older
				// than the installed dtumcp can only lack an argument, never
				// put a value in another's place. --json returns MCP content
				// blocks, which have the shape of native ones: text, and page
				// images from get_pdf_pages.
				const named = JSON.stringify(input && typeof input === "object" ? input : {});
				// No details: the plugin's card, or else the host's, reads the content.
				return { content: JSON.parse(await run(["--json", tool.name, "--args", named], signal)), details: undefined };
			},
		})),
	});

	// The view's calls.
	ctx.handle("courses", async () => {
		// list_courses prints "## <term>" headings over "[<id>] <name>" lines,
		// after a note when DTU Learn could not be reached.
		const saved = copies();
		const terms = [];
		let note = "";
		for (const line of (await run(["list_courses"])).split("\n")) {
			const course = /^\[(\d+)\] (.*)$/.exec(line);
			if (line.startsWith("## ")) terms.push({ name: line.slice(3), courses: [] });
			else if (course && terms.length) terms.at(-1).courses.push({ id: +course[1], name: course[2], saved: saved.get(+course[1])?.mtime });
			else if (!terms.length) note += `${line}\n`;
		}
		return { note: note.trim(), terms };
	});
	ctx.handle("course", input => {
		const copy = record(id(input?.ou));
		// base: what the course's own relative links (/content/..., /d2l/...) are relative to.
		return copy ? { saved: copy.saved, modules: copy.modules, files: copy.files, news: copy.news, videos: copy.videos ?? {}, base: dtuBase } : null;
	});
	ctx.handle("search", input => ask({ query: input?.query, hideBroken: !!input?.hideBroken, kind: typeof input?.kind === "string" ? input.kind : "" }));
	// What a reference in a tutor's answer names: its title and its course's
	// name, from the saved copy, or nothing when the copy lacks it.
	// A tool card's course alone ({ou}) too, and a course number for ou, as
	// the agents may pass one.
	ctx.handle("where", input => {
		let ou;
		try { ou = savedCourse(input?.ou); } catch { return {}; }
		const copy = ou && record(ou);
		if (!copy) return {};
		const target = input?.topic !== undefined ? { topic: id(input.topic) } : input?.unit !== undefined ? { unit: id(input.unit) } : undefined;
		return { ou, course: copy.name, title: target && titleIn(copy.modules, target) };
	});
	// A course page's live tabs, read from DTU Learn as they are opened:
	// {items} for assignments, quizzes, groups or calendar, and the base
	// their relative links resolve against.
	// Coverage is the learner's map against the saved course, read here.
	const TABS = new Set(["assignments", "quizzes", "groups", "calendar"]);
	ctx.handle("course-tab", async input => {
		if (input?.tab === "coverage") return coverage(ctx.learning, id(input.ou), ask);
		if (!TABS.has(input?.tab)) throw new Error(`No tab ${JSON.stringify(input?.tab)}.`);
		return { ...JSON.parse(await run(["course_tab", id(input.ou), input.tab])), base: dtuBase };
	});
	// A unit's text ({ou, unit}), a topic's ({ou, topic}) or an announcement
	// attachment's ({ou, attachment: "<news id>/<file id>"}).
	ctx.handle("text", async input => {
		if (input?.unit !== undefined) return { text: await run(["unit_info", id(input.ou), id(input.unit)]) };
		if (input?.linked !== undefined) {
			return { text: await run(["file_text", savedFile(input)]), file: true };
		}
		if (input?.attachment !== undefined) {
			const [news, file] = attachment(input.attachment);
			return { text: await run(["get_announcement_attachment", id(input.ou), news, file]), file: !!record(input.ou)?.files[input.attachment] };
		}
		return { text: await run(["get_file", id(input?.ou), id(input?.topic)]), file: !!record(input.ou)?.files[input.topic] };
	});
	ctx.handle("download", async input => {
		const summary = await run(["download_course", id(input?.ou)]);
		return { summary, saved: copies().get(input.ou)?.mtime };
	});
	// Where a topic's file is saved in its course's offline copy.
	// A topic's ({ou, topic}), an attachment's ({ou, attachment}) or a file
	// the course links to ({ou, linked: its path in the copy}); a linked path
	// must be one the course's record lists, so nothing else can be named.
	const savedFile = input => {
		const copy = record(id(input?.ou));
		const saved = input.linked !== undefined
			? Object.values(copy?.linked ?? {}).find(path => path === input.linked)
			: input.attachment !== undefined
				? copy?.files[attachment(input.attachment).join("/")]
				: copy?.files[id(input.topic)] ?? copy?.videos?.[input.topic]; // a video downloaded on demand
		if (!saved) throw new Error("That has no saved file. Download the course first.");
		return path.join(copy.root, saved);
	};
	// A video topic: a short-lived link to play it from Brightspace's media
	// service, and whether a copy is saved. When no link can be had, offline
	// say, the error goes back with it, so a saved copy can still be opened.
	ctx.handle("video", async input => {
		const saved = !!record(id(input?.ou))?.videos?.[id(input.topic)];
		try {
			const url = await run(["video_link", input.ou, input.topic]);
			// Its size, for the Download button to say; a HEAD request moves no video.
			let size;
			try {
				const head = await fetch(url, { method: "HEAD", signal: AbortSignal.timeout(10000) });
				size = Number(head.headers.get("content-length")) || undefined;
			} catch {}
			return { url, saved, size };
		} catch (error) {
			return { error: error.message, saved };
		}
	});
	// Downloads a video topic into its course's copy, only when asked: videos
	// are large, so download_course leaves them out.
	// Its progress goes to the view as "video-progress" notifications.
	ctx.handle("download-video", async input => ({
		summary: await runReporting(["download_video", id(input?.ou), id(input.topic)], "video-progress", { ou: input.ou, topic: input.topic }),
	}));
	// The bytes for the view to draw; JSON carries them as base64.
	ctx.handle("pdf", input => {
		const file = savedFile(input);
		if (!file.toLowerCase().endsWith(".pdf")) throw new Error("That topic is not a PDF.");
		return { data: fs.readFileSync(file).toString("base64") };
	});
	// A web address from a page or a PDF the view shows. Only web and mail
	// links: a file: or custom-scheme link from course material would have
	// the system open whatever it names.
	const webAddress = url => {
		const { protocol, href } = new URL(url);
		if (!["http:", "https:", "mailto:"].includes(protocol)) throw new Error(`Not a web address: ${url}`);
		return href;
	};
	// A web page for the view's preview: whether the site lets another app
	// frame it, and its text for when it does not. A DTU Learn page needs
	// the sign-in only the learner's browser has, so it is shown from the
	// saved course when it is a topic or unit of one ({target, title}), and
	// otherwise left to the browser ({browser: why}).
	ctx.handle("preview", async input => {
		const url = webAddress(input?.url);
		const { protocol, host } = new URL(url);
		if (protocol === "mailto:") throw new Error("An e-mail address has no preview.");
		if (host === dtuHost) {
			const file = linkedFile(url);
			if (file) return { url, target: file, title: path.basename(file.linked) };
			const target = await dtuTarget(url, AbortSignal.any([ctx.signal, AbortSignal.timeout(20000)]));
			const title = target && titleIn(record(target.ou)?.modules, target);
			if (title) return { url, target, title };
			return {
				url, browser: target
					? "This leads to a course you have not downloaded, or to something its saved copy does not have. Download or refresh the course to read it here, or open the link in your browser."
					: "This DTU Learn page needs your browser, signed in: it is a quiz, discussion, checklist or another part of DTU Learn itself, not course material.",
			};
		}
		const response = await fetch(url, {
			redirect: "follow",
			headers: { "user-agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36" },
			signal: AbortSignal.any([ctx.signal, AbortSignal.timeout(20000)]),
		});
		const type = response.headers.get("content-type") ?? "";
		// X-Frame-Options DENY or SAMEORIGIN, or a frame-ancestors other
		// than *, keep a page out of any frame but its own site's.
		const ancestors = /frame-ancestors\s+([^;]*)/i.exec(response.headers.get("content-security-policy") ?? "")?.[1].trim();
		const frame = !/deny|sameorigin/i.test(response.headers.get("x-frame-options") ?? "") && (!ancestors || ancestors === "*");
		if (!type.includes("html")) {
			await response.body?.cancel();
			return { url: response.url, frame: false, title: response.url, text: `This link leads to ${type || "a file"}, not a web page. Open it in your browser.` };
		}
		const html = (await response.text()).slice(0, 5 << 20);
		const title = /<title[^>]*>([\s\S]*?)<\/title>/i.exec(html)?.[1];
		return {
			url: response.url, frame, status: response.status,
			title: title ? pageText(title) : response.url,
			text: pageText(html) || "The page has no text; it may need JavaScript. Open it in your browser.",
		};
	});
	// Opens a saved file ({ou, topic}) or a link ({url}) in its usual app.
	ctx.handle("open", async input => {
		const link = typeof input?.url === "string";
		const target = link ? webAddress(input.url) : savedFile(input);
		// A file of a kind not known to be safe to open is shown in Explorer,
		// selected, for the learner to decide about.
		const reveal = process.platform === "win32" && !link && !WINDOWS_OPENS.has(path.extname(target).toLowerCase());
		// PowerShell reads the target from the environment, so no character in
		// a file name or a link needs quoting for a command line. A Windows
		// path cannot hold a double quote, so the one around it is safe.
		const [command, args] = process.platform === "win32"
			? ["powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", reveal
				? `Start-Process explorer.exe -ArgumentList ('/select,"' + $env:DTU_OPEN + '"')`
				: "[Diagnostics.Process]::Start($env:DTU_OPEN)"]]
			: [process.platform === "darwin" ? "open" : "xdg-open", [target]];
		const child = spawn(command, args, { detached: true, stdio: "ignore", windowsHide: true, env: { ...env, DTU_OPEN: target } });
		child.unref();
		await new Promise((resolve, reject) => child.once("spawn", resolve).once("error", reject));
	});
};
