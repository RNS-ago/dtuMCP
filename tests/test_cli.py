"""Tests for dtumcp.cli."""
import io
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from _package import mod


def test_command_names():
    # Messages name the command to type: the installed one, or uv run in a clone.
    assert mod._run_command("/home/u/.local/bin/dtumcp") == "dtumcp"
    assert mod._run_command("/home/u/dtuMCP/.venv/bin/dtumcp") == "uv run dtumcp"
    assert mod._run_command("-c") == "uv run dtumcp"


def test_search_serve():
    # search_serve answers a line it cannot read with an error and goes on.
    with tempfile.TemporaryDirectory() as tmp:
        done = subprocess.run(
            [sys.executable, "-c", "import sys; from dtumcp.cli import main; sys.argv = ['dtumcp', 'search_serve']; main()"],
            input='not json\n[1]\n{"id": 3, "query": "feed"}\n', capture_output=True, text=True, timeout=60,
            env={**os.environ, "DTU_DOWNLOADS": tmp})
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        assert [a["id"] for a in answers] == [None, None, 3] and "error" in answers[0] and "result" in answers[2], done


def test_args():
    # --args takes a command's arguments by name, as one JSON object; null is
    # the default, and ctx is not the caller's to give.
    with tempfile.TemporaryDirectory() as tmp:
        def cli(*argv):
            return subprocess.run(
                [sys.executable, "-c", "import sys; from dtumcp.cli import main; sys.argv[0] = 'dtumcp'; main()", *argv],
                capture_output=True, text=True, timeout=60, env={**os.environ, "DTU_DOWNLOADS": tmp})
        done = cli("search_courses", "--args", '{"limit": 3, "query": "feed", "org_unit_id": null, "ctx": 1}')
        assert done.returncode == 0 and "No course is downloaded yet" in done.stdout, done
        # As MCP takes them: a name the command lacks is dropped, and a number
        # sent as text is a number where the command takes an int.
        done = cli("search_courses", "--args", '{"query": "feed", "limit": "3", "nope": 1}')
        assert done.returncode == 0 and "No course is downloaded yet" in done.stdout, done
        done = cli("--json", "search_courses", "--args", '{"query": "feed"}')
        assert json.loads(done.stdout)[0]["type"] == "text", done
        for bad, says in [("[1]", "takes a JSON object"), ("{", "takes a JSON object"), ('{"nope": 1}', "missing a required argument: 'query'")]:
            done = cli("search_courses", "--args", bad)
            assert done.returncode and says in done.stderr, (bad, done)


def test_force_flag():
    # -f and --force reach the download tools as force=True, anywhere after the command.
    script = ("import sys; from dtumcp import cli; "
              "cli.COMMANDS['download_course'] = lambda org_unit_id, force=False, ctx=None: f'{org_unit_id} {force}'; "
              "sys.argv[0] = 'dtumcp'; cli.main()")
    for argv, says in [(["1"], "1 False"), (["-f", "1"], "1 True"), (["1", "--force"], "1 True")]:
        done = subprocess.run([sys.executable, "-c", script, "download_course", *argv], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)
        assert done.stdout.strip() == says, (argv, done)
    assert "download_course <org_unit_id> [-f|--force]" in mod._usage()
    # A command's --help is its own usage and description, not a course number (reprocess took it for one)
    done = subprocess.run([sys.executable, "-c", script, "reprocess", "--help"], stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.startswith("Usage: ") and "reprocess <course> [-f|--force]" in done.stdout \
        and "Command line only." in done.stdout, done


def test_usage_sections():
    # --help keeps the MCP tools apart from what only the command line has, and
    # is in colour only when asked, as at a terminal.
    plain, coloured = mod._usage(), mod._usage(colour=True)
    mcp_part, rest = plain.split("Command line only:")
    cli_part, harness_part = rest.split("For the LearnHarness plugin:")
    assert "  list_courses" in mcp_part and "  login" not in mcp_part
    assert "  login" in cli_part and "  update" in cli_part and "  video_link" not in cli_part
    assert "  video_link" in harness_part and "  search_serve" in harness_part
    assert "\033[" not in plain and "\033[1;36mupdate\033[0m" in coloured


def test_confirm_force(monkeypatch):
    # At a terminal, --force goes on only on a yes; no answer is a no.
    for answer, goes_on in [("y\n", True), ("YES\n", True), ("n\n", False), ("\n", False), ("", False)]:
        monkeypatch.setattr(sys, "stdin", io.StringIO(answer))
        try:
            mod._confirm_force("download_term", ["Fall 2026"])
            went = True
        except SystemExit as e:
            went = False
            assert str(e) == "Nothing was deleted.", e
        assert went == goes_on, answer

    # A course id names the folder about to be replaced, given as the command line gives it: text.
    mod._copy = lambda ou: {"root": f"/courses/{ou}"} if ou == 326352 else None
    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    mod._confirm_force("download_course", ["326352"])
    assert "/courses/326352" in sys.stderr.getvalue(), sys.stderr.getvalue()


def test_reprocess_flags():
    # -f and --force reach reprocess as force=True, with no question at a
    # terminal: nothing is deleted.
    script = ("import sys; from dtumcp import cli; "
              "cli.COMMANDS['reprocess'] = lambda course=0, force=False: f'{course} {force}'; "
              "sys.argv[0] = 'dtumcp'; cli.main()")
    for argv, says in [([], "0 False"), (["-f"], "0 True"), (["02231", "--force"], "02231 True")]:
        done = subprocess.run([sys.executable, "-c", script, "reprocess", *argv], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)
        assert done.stdout.strip() == says, (argv, done)
    assert "reprocess <course> [-f|--force]" in mod._usage()
    assert "update <branch> [-fr|--force-reprocess] [-fd|--force-download] [-fp|--force-plugin]" in mod._usage()
    assert "install_learnharness <plugins> [-f|--force]" in mod._usage()
    # -fr is --force-reprocess, for update.
    script = script.replace("cli.COMMANDS['reprocess'] = lambda course=0, force=False: f'{course} {force}'",
                            "cli.COMMANDS['update'] = lambda branch='', force_reprocess=False, force_plugin=False: "
                            "f'{branch!r} {force_reprocess} {force_plugin}'")
    for argv, says in [([], "'' False False"), (["-fr"], "'' True False"), (["dev", "--force-reprocess"], "'dev' True False"),
                       (["-fp"], "'' False True"), (["-fr", "--force-plugin"], "'' True True")]:
        done = subprocess.run([sys.executable, "-c", script, "update", *argv], stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=60)
        assert done.stdout.strip() == says, (argv, done)


def test_reprocess_skips_processed(monkeypatch):
    # reprocess does only the courses an older processing made, unless force; a record
    # from before PROCESSING was kept counts as made by version 0.
    from pathlib import Path
    import dtumcp.cli as cli
    records = {100001: {"processing": cli.PROCESSING}, 100002: {}, 100003: {"processing": cli.PROCESSING - 1}}
    monkeypatch.setattr(cli, "_copies", lambda: [Path(f"c{ou}/_course-{ou}.json") for ou in records])
    monkeypatch.setattr(cli, "_copy", lambda ou: records[ou])
    done = []
    monkeypatch.setattr(cli, "_reprocess", lambda ou, prefix: done.append(ou))
    monkeypatch.setattr(cli, "_status", lambda **kw: None)
    monkeypatch.setattr(cli, "_summary", lambda rows: "table")
    cli.reprocess()
    assert done == [100002, 100003], done
    done.clear()
    cli.reprocess(force=True)
    assert done == [100001, 100002, 100003], done
    records[100002] = records[100003] = records[100001]
    done.clear()
    assert cli.reprocess().startswith("Already processed by this version") and not done
    assert cli.reprocess(100002).startswith("Already processed by this version") and not done
    assert cli.reprocess(100002).endswith(f"{cli.RUN} reprocess 100002 -f") and cli.reprocess().endswith("reprocess -f")


def test_update(monkeypatch, tmp_path):
    # A clone is pulled, and installed again only when its dependencies
    # changed; one with uncommitted changes is left alone. A dtumcp from
    # GitHub is installed again from there. reprocess runs after,
    # in a process of its own.
    import types
    import pytest
    import dtumcp.cli as cli
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)  # no signing, pull.rebase or the like from the user's
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    git = lambda where, *a: subprocess.run(["git", "-C", str(where), "-c", "user.name=t", "-c", "user.email=t@t",
                                            *a], check=True, capture_output=True)
    upstream, clone = tmp_path / "upstream", tmp_path / "clone"
    upstream.mkdir()
    git(upstream, "init", "-q")
    (upstream / "pyproject.toml").write_text("1")
    git(upstream, "add", ".")
    git(upstream, "commit", "-qm", "one")
    git(tmp_path, "clone", "-q", str(upstream), str(clone))

    def commit(name):
        (upstream / name).write_text(str(len(list(upstream.iterdir()))))
        git(upstream, "add", ".")
        git(upstream, "commit", "-qm", name)

    real, ran = subprocess.run, []
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **kw: real(cmd, *a, **kw) if cmd[0] == "git"
                        else ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    monkeypatch.setattr(cli, "RUN", "dtumcp")
    info = {"url": clone.as_uri(), "dir_info": {"editable": True}}
    monkeypatch.setattr(cli, "distribution", lambda name: types.SimpleNamespace(read_text=lambda f: json.dumps(info)))
    then = ["dtumcp", "reprocess"]
    plugin = tmp_path / "plugins" / "dtu-learn" / "dist"
    monkeypatch.setattr(cli, "_plugin_dest", lambda plugins="": plugin)
    monkeypatch.setattr(cli, "_completion_file", lambda shell: tmp_path / f"completion.{shell}")

    # Nothing new: no restart to ask for.
    assert cli.update() == "dtumcp was up to date already; nothing changed." and ran == [then], ran
    ran.clear()
    commit("code.py")
    assert "Restart" in cli.update() and ran == [then], ran
    assert (clone / "code.py").exists()
    # A LearnHarness plugin installed already is installed again, but only with a new version.
    plugin.mkdir(parents=True)
    ran.clear()
    cli.update()
    assert ran == [then], ran
    commit("plugin.js")
    ran.clear()
    cli.update()
    assert ran == [then, ["dtumcp", "install_learnharness"]], ran
    # -fp installs it again, --force, even with nothing new.
    ran.clear()
    cli.update(force_plugin=True)
    assert ran == [then, ["dtumcp", "install_learnharness", "--force"]], ran
    plugin.rmdir()
    # A completion script saved already is written again, but only with a new version.
    (tmp_path / "completion.zsh").write_text("old")
    ran.clear()
    cli.update()
    assert ran == [then], ran
    commit("completion.py")
    ran.clear()
    cli.update()
    assert ran == [then, ["dtumcp", "install_completions", "zsh"]], ran
    (tmp_path / "completion.zsh").unlink()
    ran.clear()
    commit("uv.lock")
    cli.update()
    assert ran == [["uv", "tool", "install", "--reinstall", "-e", str(clone)], then], ran

    # A branch is switched to, the remote's own fetched first; -fr reprocesses every course.
    ran.clear()
    git(upstream, "switch", "-qc", "dev")
    commit("dev.py")
    git(upstream, "switch", "-q", "-")
    cli.update("dev", force_reprocess=True)
    assert ran == [["dtumcp", "reprocess", "--force"]], ran
    # -fd downloads every saved course again in place of reprocessing, going on past one that fails.
    monkeypatch.setattr(cli, "_copies", lambda: [tmp_path / "02231 x" / "_course-326352.json", tmp_path / "41733 y" / "_course-326227.json"])
    ran.clear()
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **kw: real(cmd, *a, **kw) if cmd[0] == "git"
                        else ran.append(cmd) or subprocess.CompletedProcess(cmd, "326227" in cmd[-1]))
    with pytest.raises(RuntimeError, match="326227") as e:
        cli.update(force_download=True)
    assert "326352" not in str(e.value)
    assert ran == [["dtumcp", "download_course", "--args", f'{{"org_unit_id": {ou}, "force": true}}']
                   for ou in (326227, 326352)], ran
    monkeypatch.setattr(subprocess, "run", lambda cmd, *a, **kw: real(cmd, *a, **kw) if cmd[0] == "git"
                        else ran.append(cmd) or subprocess.CompletedProcess(cmd, 0))
    assert (clone / "dev.py").exists()
    with pytest.raises(RuntimeError, match="branch nope"):
        cli.update("nope")
    git(clone, "switch", "-q", "-")

    ran.clear()
    commit("more.py")
    (clone / "code.py").write_text("an edit")
    with pytest.raises(RuntimeError, match="uncommitted changes"):
        cli.update()
    assert not ran and not (clone / "more.py").exists()

    info = {"url": "https://github.com/RNS-ago/dtuMCP", "vcs_info": {"vcs": "git", "commit_id": "abc"}}
    cli.update()
    assert ran == [["uv", "tool", "install", "--reinstall", "git+https://github.com/RNS-ago/dtuMCP"], then], ran
    # A branch given replaces the one installed from; none keeps it.
    ran.clear()
    cli.update("dev")
    assert ran[0][-1] == "git+https://github.com/RNS-ago/dtuMCP@dev", ran
    ran.clear()
    info["vcs_info"]["requested_revision"] = "dev"
    cli.update()
    assert ran[0][-1] == "git+https://github.com/RNS-ago/dtuMCP@dev", ran


def test_install_learnharness(monkeypatch, tmp_path):
    # The plugin dtumcp ships and its tool list go into <plugins>/dtu-learn/dist,
    # replacing what was there whole; the plugin's data/ beside it stays.
    import shutil
    import pytest
    import dtumcp.cli as cli
    monkeypatch.setattr(shutil, "which", lambda *a, **kw: "/bin/dtumcp")
    dest = tmp_path / "dtu-learn" / "dist"
    (tmp_path / "dtu-learn" / "data").mkdir(parents=True)
    (tmp_path / "dtu-learn" / "data" / "kept").write_text("mine")
    assert str(dest) in cli.install_learnharness(str(tmp_path))
    assert {"main.js", "backend.cjs", "manifest.json", "styles.css", "assets", "tools.json"} == {
        p.name for p in dest.iterdir()}
    assert "list_courses" in {t["name"] for t in json.loads((dest / "tools.json").read_text())}
    # The same plugin again is left alone; any difference installs it whole.
    assert "up to date already" in cli.install_learnharness(str(tmp_path))
    assert "Installed into" in cli.install_learnharness(str(tmp_path), force=True)
    (dest / "stale.js").write_text("old")
    assert "Installed into" in cli.install_learnharness(str(tmp_path))
    assert not (dest / "stale.js").exists() and (tmp_path / "dtu-learn" / "data" / "kept").read_text() == "mine"
    assert not (tmp_path / "dtu-learn" / "dist.new").exists() and not (tmp_path / "dtu-learn" / "dist.old").exists()
    # No dtumcp for the plugin to run: nothing is written.
    monkeypatch.setattr(shutil, "which", lambda *a, **kw: None)
    with pytest.raises(RuntimeError, match="uv tool install"):
        cli.install_learnharness(str(tmp_path / "other"))
    assert not (tmp_path / "other").exists()
    monkeypatch.setattr(shutil, "which", lambda *a, **kw: "/bin/dtumcp")
    (tmp_path / "linked" / "dtu-learn").mkdir(parents=True)
    (tmp_path / "linked" / "dtu-learn" / "dist").symlink_to(dest)
    with pytest.raises(RuntimeError, match="symlink"):
        cli.install_learnharness(str(tmp_path / "linked"))


def test_completions(tmp_path):
    # Each script names every command and flag; bash and zsh, run with what
    # a Tab gives them, offer the commands, a command's flags, the saved
    # courses' numbers and a command's own words.
    import shutil
    import pytest
    import dtumcp.cli as cli
    for shell in ("zsh", "bash", "powershell"):
        text = cli.completions(shell)
        for name in [*cli.COMMANDS, "file_text", "--force-plugin", "-fr", "--force"]:
            assert name in text, (shell, name)
    with pytest.raises(RuntimeError, match="zsh, bash or powershell"):
        cli.completions("fish")

    downloads = tmp_path / "courses"
    (downloads / "02231 Cryptography fundamentals, Fall 2026").mkdir(parents=True)
    (downloads / "notes").mkdir()
    (downloads / "12345 a file").write_text("")
    (downloads / "02231 Cryptography fundamentals, Fall 2026" / "Week 1").mkdir()
    (downloads / "02231 Cryptography fundamentals, Fall 2026" / "Week 1" / "slides 1.pdf").write_text("")
    (downloads / "02231 Cryptography fundamentals, Fall 2026" / "Week 1" / "notes.txt").write_text("")
    cases = [  # (words typed, the one being completed, what is offered)
        (["dtumcp", "download_c"], {"download_course"}),
        (["dtumcp", "reprocess", "-"], {"-f", "--force", "--args"}),
        (["dtumcp", "update", "-f"], {"-fr", "-fd", "-fp"}),
        (["dtumcp", "course_contents", ""], {"02231"}),
        (["dtumcp", "--json", "list_c"], {"list_courses"}),
        (["dtumcp", "completions", "z"], {"zsh"}),
        # rotate's path, from the courses folder: folders and PDFs only.
        (["dtumcp", "rotate", "0223"], {"02231 Cryptography fundamentals, Fall 2026/"}),
        (["dtumcp", "rotate", "02231 Cryptography fundamentals, Fall 2026/Week 1/"],
         {"02231 Cryptography fundamentals, Fall 2026/Week 1/slides 1.pdf"}),
    ]
    real = cli.DOWNLOADS
    try:
        cli.DOWNLOADS = downloads
        bash, zsh = cli.completions("bash"), cli.completions("zsh")
    finally:
        cli.DOWNLOADS = real
    (tmp_path / "bash.sh").write_text(bash)
    (tmp_path / "zsh.zsh").write_text(zsh)
    for typed, offered in cases:
        words = " ".join(f"'{w}'" for w in typed)
        done = subprocess.run(["bash", "-c", f"source {tmp_path}/bash.sh; COMP_WORDS=({words}); "
                               f"COMP_CWORD={len(typed) - 1}; _dtumcp; printf '%s\\n' \"${{COMPREPLY[@]}}\""],
                              capture_output=True, text=True, timeout=30)
        assert set(done.stdout.splitlines()) == offered, ("bash", typed, done)
    if not shutil.which("zsh"):
        return
    # zsh's completion builtins stood in for, printing what they are given;
    # the stand-ins do not filter by what was typed, as zsh does afterwards.
    stubs = ("compdef() { :; }; compadd() { [[ $1 == -- ]] && shift; print -l -- \"$@\"; }; "
             "_describe() { local -a a; a=(\"${(@P)2}\"); print -l -- \"${a[@]%%:*}\"; }; _files() { print FILES$1; }; ")
    for typed, offered in [(["dtumcp", "reprocess", "-"], {"-f", "--force", "--args"}),
                           (["dtumcp", "course_contents", ""], {"02231"}),
                           (["dtumcp", "completions", ""], {"zsh", "bash", "powershell"}),
                           (["dtumcp", "file_text", "x"], {"FILES"}),
                           (["dtumcp", "rotate", "x"], {"FILES-W"}),
                           (["dtumcp", "rotate", "./x"], {"FILES"})]:
        words = " ".join(f"'{w}'" for w in typed)
        done = subprocess.run(["zsh", "-fc", f"{stubs} source {tmp_path}/zsh.zsh; words=({words}); "
                               f"CURRENT={len(typed)}; PREFIX='{typed[-1]}'; _dtumcp"],
                              capture_output=True, text=True, timeout=30)
        assert set(done.stdout.split()) == offered, ("zsh", typed, done)
    done = subprocess.run(["zsh", "-fc", f"{stubs} source {tmp_path}/zsh.zsh; words=(dtumcp ''); CURRENT=2; PREFIX=''; _dtumcp"],
                          capture_output=True, text=True, timeout=30)
    assert {"list_courses", "update", "--json", "--help"} <= set(done.stdout.split()), done


def test_install_completions(monkeypatch, tmp_path):
    # The script is saved in ~/.config/dtumcp and loaded by one line at the end
    # of the shell's rc file, added once; PowerShell's $PROFILE is left to the user.
    import pytest
    import dtumcp.cli as cli
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("ZDOTDIR", raising=False)
    monkeypatch.setenv("SHELL", "/usr/bin/zsh")
    (tmp_path / ".zshrc").write_text("source $ZSH/oh-my-zsh.sh")  # no newline at the end
    said = cli.install_completions()
    saved = tmp_path / ".config" / "dtumcp" / "completion.zsh"
    assert saved.read_text() == cli.completions("zsh") and "Added a line" in said, said
    assert (tmp_path / ".zshrc").read_text() == f"source $ZSH/oh-my-zsh.sh\nsource {saved}  # dtumcp completion\n"
    said = cli.install_completions("zsh")
    assert "up to date already" in said and "Added" not in said, said
    assert (tmp_path / ".zshrc").read_text().count("dtumcp completion") == 1
    saved.write_text("an older script")
    assert "Saved the zsh completion" in cli.install_completions("zsh")
    # bash, with no .bashrc yet.
    assert "Added a line" in cli.install_completions("bash")
    assert (tmp_path / ".bashrc").read_text() == f"source {tmp_path}/.config/dtumcp/completion.bash  # dtumcp completion\n"
    said = cli.install_completions("powershell")
    assert (tmp_path / ".config" / "dtumcp" / "completion.ps1").exists() and "$PROFILE" in said, said
    monkeypatch.setenv("SHELL", "/usr/bin/fish")
    with pytest.raises(RuntimeError, match="Name the shell"):
        cli.install_completions()


def test_rotate(tmp_path):
    # rotate keeps its turns beside the course folders, adds to them, and reads that file again
    from test_pdfmath import _two_pages

    root = tmp_path / "41733 Casting"
    (root / "Week 1").mkdir(parents=True)
    (root / "_course-326227.json").write_text("{}")
    pdf = root / "Week 1" / "scan.pdf"
    pdf.write_bytes(_two_pages())
    assert mod._page_numbers("", 3) == [1, 2, 3] and mod._page_numbers("3, 1-2,2", 5) == [3, 1, 2]
    for bad in ("0", "2-9", "x"):
        try:
            mod._page_numbers(bad, 5)
            raise AssertionError(bad)
        except RuntimeError:
            pass
    downloads, reprocess, summary, asked = mod.DOWNLOADS, mod._reprocess, mod._summary, []
    try:
        mod.DOWNLOADS = tmp_path
        mod._reprocess = lambda ou, fresh=None: asked.append((ou, fresh)) or ("41733", (), [])
        mod._summary = lambda rows: "summary"
        assert "Turned page 2 of scan.pdf 90° clockwise, and read it again.\n" in mod.rotate(str(pdf), 90, "2")
        assert mod._turned_note("a.pdf", [5, 1, 3, 4], "5,1,3-4", -90, {"1": 90}) \
            == "Turned pages 1, 3-5 of a.pdf 90° counterclockwise, and read it again."
        assert mod._turned_note("a.pdf", [2], "2-2", 360, {}) \
            == "Left page 2 of a.pdf as turned before, and read it again. It is now as DTU Learn sent it."
        mod.rotate("41733 Casting/Week 1/scan.pdf", 90, "")  # from the courses folder, as Tab completes it
        assert mod._rotations() == {"326227": {"Week 1/scan.pdf": {"1": 90, "2": 180}}}
        assert asked == [(326227, {pdf.resolve()})] * 2
        assert b"/Rotate 180 " in pdf.read_bytes() and b"/Rotate 0" in pdf.read_bytes()  # 90 + 90; 180 + 180
        mod.rotate(str(pdf), -90)  # page 1 back where it was: only page 2's turn stays
        assert mod._rotations() == {"326227": {"Week 1/scan.pdf": {"2": 90}}}
        assert mod.rotate(str(pdf), -90, "2").startswith(  # and all undone: the file as it was
            "Turned page 2 of scan.pdf 90° counterclockwise, and read it again. It is now as DTU Learn sent it.")
        assert mod._rotations() == {} and pdf.read_bytes() == _two_pages()
        mod.rotate(str(pdf), 90, "2")
        # a download saves the file anew: _turn_saved turns it again, and again changes nothing
        mod._turn_saved(root, 326227, [pdf])
        once = pdf.read_bytes()
        mod._turn_saved(root, 326227, [pdf])
        assert pdf.read_bytes() == once and mod._original(once) == _two_pages() and b"/Rotate 270" in once
        for bad in ((str(tmp_path / "nothere.pdf"), 90), (str(pdf), 45)):
            try:
                mod.rotate(*bad)
                raise AssertionError(bad)
            except RuntimeError:
                pass
        # Windows refuses to replace a PDF open in a viewer: rotate says so, and leaves no .turning behind
        replace = Path.replace
        Path.replace = lambda self, target: (_ for _ in ()).throw(PermissionError(13, "in use")) \
            if self.suffix == ".turning" else replace(self, target)
        try:
            mod.rotate(str(pdf), 90, "1")
            raise AssertionError("replaced")
        except RuntimeError as e:
            assert "close any program" in str(e) and not pdf.with_name("scan.pdf.turning").exists(), e
        finally:
            Path.replace = replace
        assert pdf.read_bytes() == once
    finally:
        mod.DOWNLOADS, mod._reprocess, mod._summary = downloads, reprocess, summary
