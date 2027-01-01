from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity import engine, gitutil  # noqa: E402
from cloneparity.engine import Analyzer, Options, UsageError, analyze  # noqa: E402
from cloneparity.report import to_html, to_json, to_markdown, to_text  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import TempRepo, git, requires  # noqa: E402

DEMO_LOCAL = {"local/a.txt": "a", "local/b.txt": "b", "local/noise.txt": "noise"}
FAKE_GH = "ghp_" + "A1b2C3d4" * 5


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def paths(result) -> list[str]:
    return [c["path"] for c in result.causes]


def snapshot(root: Path) -> str:
    """Hash of every file under ``root`` (content, size), .git included except
    files git may legitimately rewrite on read-only commands."""
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            p = Path(dirpath, name)
            rel = p.relative_to(root).as_posix()
            if rel in (".git/index", ".git/FETCH_HEAD"):
                continue
            h.update(rel.encode() + b"\0" + p.read_bytes() + b"\0")
    return h.hexdigest()


def can_symlink(tmp: str) -> bool:
    try:
        os.symlink("x", os.path.join(tmp, "probe-link"))
        os.unlink(os.path.join(tmp, "probe-link"))
        return True
    except (OSError, NotImplementedError):
        return False


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.repos = []

    def tearDown(self):
        for repo in self.repos:
            repo.cleanup()

    def make(self, *args, **kwargs) -> TempRepo:
        repo = TempRepo(*args, **kwargs)
        self.repos.append(repo)
        return repo

    # ----------------------------------------------------------- discovery
    def test_discover_kinds(self):
        repo = self.make("local/\n.env\n__pycache__/\n", tracked={"mod.txt": "old", "gone.txt": "x"},
                         local={**DEMO_LOCAL, ".env": "A=1", "__pycache__/m.pyc": "x", "new.txt": "n",
                                "mod.txt": "new", "notes.txt": f"token {FAKE_GH}"})
        (repo.path / "gone.txt").unlink()
        found = Analyzer(repo.path, Options(command="")).discover()
        kinds = {(c.kind, c.path) for c in found.candidates}
        self.assertEqual(kinds, {("ignored", "local"), ("untracked", "new.txt"),
                                 ("modified", "mod.txt"), ("deleted", "gone.txt")})
        self.assertEqual(set(found.withheld), {".env", "notes.txt"})
        self.assertIn("content", found.withheld["notes.txt"])
        self.assertEqual(found.excluded, ["__pycache__"])

    # ------------------------------------------------------------ results
    def test_parity(self):
        repo = self.make("local/\n", tracked={"src/app.txt": "x"}, local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("src/app.txt")))
        self.assertEqual(result.status, engine.PARITY)
        self.assertEqual(result.exit_code, 0)

    def test_finds_required_files_and_never_touches_the_original(self):
        repo = self.make("local/\nout.txt\n", local=DEMO_LOCAL)
        before = snapshot(repo.path)
        cmd = py("import pathlib, sys; pathlib.Path('out.txt').write_text('x'); "
                 "sys.exit(0 if all(pathlib.Path(p).exists() for p in ['local/a.txt','local/b.txt']) else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(paths(result), ["local/a.txt", "local/b.txt"])
        self.assertTrue(result.confirmed)
        self.assertFalse(result.alternative)
        self.assertFalse((repo.path / "out.txt").exists())
        self.assertEqual(snapshot(repo.path), before)

    def test_slow_copy_is_reported_once(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        cmd = py("import pathlib, sys; sys.exit(0 if pathlib.Path('local/a.txt').exists() else 1)")
        with mock.patch.object(engine, "SLOW_COPY_SECONDS", 0.0):
            result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        slow = [w for w in result.warnings if w.startswith("Copying local state")]
        self.assertEqual(len(slow), 1, result.warnings)
        self.assertIn("--exclude", slow[0])
        quick = analyze(repo.path, Options(command=cmd))  # default threshold: a small copy is not reported
        self.assertFalse(any(w.startswith("Copying local state") for w in quick.warnings))

    def test_untracked_modified_and_deleted(self):
        repo = self.make("", tracked={"conf.txt": "old", "bad.txt": "x", "keep.txt": "k"},
                         local={"conf.txt": "new", "extra.txt": "e"})
        (repo.path / "bad.txt").unlink()
        cmd = py("import pathlib, sys; ok = pathlib.Path('conf.txt').read_text() == 'new' "
                 "and pathlib.Path('extra.txt').exists() and not pathlib.Path('bad.txt').exists(); "
                 "sys.exit(0 if ok else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(sorted((c["kind"], c["path"]) for c in result.causes),
                         [("deleted", "bad.txt"), ("modified", "conf.txt"), ("untracked", "extra.txt")])
        self.assertTrue(result.confirmed)

    def test_or_dependency_is_reported(self):
        repo = self.make("*.local\n", local={"a.local": "1", "b.local": "2", "c.local": "3"})
        cmd = py("import pathlib, sys; sys.exit(0 if pathlib.Path('a.local').exists() "
                 "or pathlib.Path('c.local').exists() else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(len(result.causes), 1)
        self.assertIn(paths(result)[0], ("a.local", "c.local"))
        self.assertTrue(result.alternative)
        self.assertIn("more than one way", result.message)

    def test_or_dependency_inside_a_refined_folder(self):
        # Either data/a.json or data/b.json is enough. Refinement narrows the
        # folder data/ to one file; the other file of that folder is the alternative.
        repo = self.make("data/\n", local={"data/a.json": "a", "data/b.json": "b"})
        cmd = py("import pathlib, sys; sys.exit(0 if pathlib.Path('data/a.json').exists() "
                 "or pathlib.Path('data/b.json').exists() else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(len(result.causes), 1)
        self.assertIn(paths(result)[0], ("data/a.json", "data/b.json"))
        self.assertTrue(result.alternative)
        self.assertTrue(result.causes[0].get("replaceable"), result.causes[0])

    def test_nested_directory_refinement(self):
        local = {f"data/{d}/f{i}.txt": "x" for d in ("x", "y", "z") for i in range(4)}
        local["data/y/deep/need.bin"] = "n"
        repo = self.make("data/\n", local=local)
        result = analyze(repo.path, Options(command=requires("data/y/deep/need.bin", "data/x/f2.txt")))
        self.assertEqual(paths(result), ["data/x/f2.txt", "data/y/deep/need.bin"])
        self.assertTrue(result.confirmed)

    def test_env_dependency_names_only_and_values_redacted(self):
        os.environ["CP_TEST_TOKEN"] = "envsecretvalue123"
        self.addCleanup(os.environ.pop, "CP_TEST_TOKEN", None)
        repo = self.make("")
        cmd = py("import os, sys; v = os.environ.get('CP_TEST_TOKEN'); print('value', v); sys.exit(0 if v else 1)")
        result = analyze(repo.path, Options(command=cmd, env_names=["CP_TEST_TOKEN"]))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(result.causes[0]["kind"], "env")
        self.assertEqual(result.causes[0]["path"], "CP_TEST_TOKEN")
        self.assertNotIn("envsecretvalue123", to_json(result))

    @unittest.skipUnless(os.name == "nt", "environment names are case-insensitive on Windows only")
    def test_env_name_in_another_case(self):
        # Windows upper-cases the keys of os.environ: `--env Cp_Mixed_Case`
        # must still remove CP_MIXED_CASE from the experiments that leave it out.
        os.environ["CP_MIXED_CASE"] = "1"
        self.addCleanup(os.environ.pop, "CP_MIXED_CASE", None)
        repo = self.make("")
        cmd = py("import os, sys; sys.exit('CP_MIXED_CASE' not in os.environ)")
        result = analyze(repo.path, Options(command=cmd, env_names=["Cp_Mixed_Case"]))
        self.assertEqual(result.status, engine.BROKEN, result.message)
        self.assertEqual([(c["kind"], c["path"]) for c in result.causes], [("env", "CP_MIXED_CASE")])

    def test_isolate_env(self):
        os.environ["CP_TEST_MODE"] = "on"
        self.addCleanup(os.environ.pop, "CP_TEST_MODE", None)
        repo = self.make("")
        cmd = py("import os, sys; sys.exit(0 if os.environ.get('CP_TEST_MODE') == 'on' else 1)")
        result = analyze(repo.path, Options(command=cmd, isolate_env=True))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(paths(result), ["CP_TEST_MODE"])

    # ----------------------------------------------------------- secrets
    def test_secrets_are_never_copied(self):
        repo = self.make(".env\nlocal/\n", local={".env": "A=1", "local/notes.txt": f"t={FAKE_GH}"})
        result = analyze(repo.path, Options(command=requires(".env")))
        self.assertEqual(result.status, engine.BASELINE_FAILED)
        self.assertIn(".env", result.withheld)
        self.assertIn("withheld", result.message)
        allowed = analyze(repo.path, Options(command=requires(".env"), allow_secret_globs=[".env"]))
        self.assertEqual(paths(allowed), [".env"])
        inner = analyze(repo.path, Options(command=requires("local/notes.txt")))
        self.assertEqual(inner.status, engine.BASELINE_FAILED)
        self.assertIn("local/notes.txt", inner.withheld)

    def test_withheld_file_named_by_the_failure_is_a_suspect(self):
        repo = self.make(".env\nconfig/\n", local={".env": "API=private-value-1", "config/prod.env": "B=2", "n.txt": "n"})
        reads = lambda path: py(f"open({path!r}).read()")
        for diagnose in (True, False):  # check, verify
            result = analyze(repo.path, Options(command=reads(".env"), diagnose=diagnose))
            self.assertEqual((result.status, result.exit_code), (engine.BASELINE_FAILED, 3))
            self.assertEqual([(s["path"], s["state"]) for s in result.suspects], [(".env", "ignored")])
            self.assertEqual((result.causes, result.fixes), ([], {}))  # a lead, not a proven cause
            self.assertIn("not tested", result.message)
            self.assertNotIn("another reason", result.message)
        for text in (to_text(result), to_markdown(result), to_json(result), to_html(result)):
            self.assertIn(".worktreeinclude", text)
            self.assertNotIn("private-value-1", text)
        nested = analyze(repo.path, Options(command=py(
            "import os; open(os.path.join(os.getcwd(), 'config', 'prod.env'))")))
        self.assertEqual([s["path"] for s in nested.suspects], ["config/prod.env"])

    def test_withheld_file_not_named_is_only_listed(self):
        repo = self.make(".env\n", local={".env": "API=1"})
        for shown in ("KeyError: API", "missing .env.example", "missing other/.env", "missing my.env"):
            result = analyze(repo.path, Options(command=py(f"import sys; sys.exit({shown!r})")))
            self.assertEqual(result.suspects, [], shown)
            self.assertIn("withheld: `.env`", result.message)

    def test_suspect_named_far_above_the_end_of_the_output(self):
        repo = self.make(".env\n", local={".env": "API=1"})
        noisy = py("import sys; print('cannot open .env'); print('noise\\n' * 200); sys.exit(1)")
        for lines in (20, 0):
            result = analyze(repo.path, Options(command=noisy, output_lines=lines))
            self.assertEqual([s["path"] for s in result.suspects], [".env"], lines)
            self.assertNotIn("cannot open", result.experiments[0].output_tail)  # searched, but not added to the report

    def test_env_file_suspected_from_the_variables_of_its_template(self):
        repo = self.make(".env\n", tracked={".env.example": "# help\nexport CP_TEST_KEY=\nCP_TEST_PORT=80\n"},
                         local={".env": "CP_TEST_KEY=private-value\n"})
        result = analyze(repo.path, Options(command=py("import os; os.environ['CP_TEST_KEY']")))
        self.assertEqual((result.status, result.exit_code), (engine.BASELINE_FAILED, 3))
        self.assertEqual([(s["path"], s["variables"]) for s in result.suspects], [(".env", ["CP_TEST_KEY"])])
        self.assertIn("`.env` (sets `CP_TEST_KEY` according to its committed template)", result.message)
        self.assertIn("CP_TEST_KEY", to_text(result))
        self.assertNotIn("private-value", to_json(result) + to_text(result) + to_html(result))
        quiet = analyze(repo.path, Options(command=py("import sys; sys.exit('CP_TEST_PORT is 80')")))
        self.assertEqual(quiet.suspects, [])  # named, but not as missing

    def test_output_naming_a_path(self):
        root = Path("/tmp/cp-abc")
        named = [(".env", "open '/tmp/cp-abc/x001/.env'"), (".env", "open 'C:\\\\John Doe\\\\cp-abc\\\\x001\\\\.env'"),
                 (".env", "Please create ./.env."), (".env", "\x1b[31m.env\x1b[0m missing"),
                 ("config/.env", "open config\\.env failed"), ("credentials.json", "no file credentials.json"),
                 ("credentials", "open /tmp/cp-abc/x001/credentials: not there"),
                 ("credentials", "No such file or directory: 'credentials'")]
        other = [(".env", ".env.local missing"), (".env", "process.env is undefined"), (".env", "/home/x/.env"),
                 ("credentials", "invalid credentials"), ("credentials", "KeyError: 'credentials'"),
                 ("credentials", "user not found: bad credentials"), ("id_rsa", "id_rsa.pub")]
        for expected, cases in ((True, named), (False, other)):
            for rel, text in cases:
                with self.subTest(rel=rel, text=text):
                    self.assertEqual(engine._names_path(engine._plain_output(text, root), rel), expected)

    def test_items_named_by_the_error_are_tried_first(self):
        files = {f"f{i:02d}.dat": "x" for i in range(24)}
        repo = self.make("*.dat\n", local=files)
        # Stops at the first missing file, as programs do: three errors in a row.
        opens = "; ".join(f"open('{n}.dat').close()" for n in ("f03", "f11", "f19"))
        result = analyze(repo.path, Options(command=py(opens)))
        self.assertEqual([c["path"] for c in result.causes], ["f03.dat", "f11.dat", "f19.dat"])
        self.assertTrue(result.confirmed)
        self.assertLess(len(result.experiments), 22)  # a blind search takes over 50

    def test_misleading_or_silent_errors_still_find_the_cause(self):
        repo = self.make("*.dat\n", local={f"f{i:02d}.dat": "x" for i in range(8)})
        for said in ("see f02.dat", "boom"):
            cmd = py(f"import os, sys; sys.exit(0 if os.path.exists('f05.dat') else '{said}')")
            result = analyze(repo.path, Options(command=cmd))
            self.assertEqual([c["path"] for c in result.causes], ["f05.dat"], said)
            self.assertTrue(result.confirmed)

    def test_named_items_that_are_not_needed_are_removed(self):
        repo = self.make("*.dat\n", local={f"f{i:02d}.dat": "x" for i in range(8)})
        cmd = py("import os, sys; sys.exit(0 if os.path.exists('f05.dat') else 'f02.dat or f05.dat')")
        self.assertEqual([c["path"] for c in analyze(repo.path, Options(command=cmd)).causes], ["f05.dat"])

    def test_output_mentioning_a_candidate(self):
        C = engine.Candidate
        for expected, c, text in (
                (True, C("ignored", "fixtures"), "open 'fixtures/data.json'"),
                (True, C("ignored", "gen_api.py"), "No module named 'gen_api'"),
                (True, C("ignored", "pkg/gen.py"), "No module named 'pkg.gen'"),
                (True, C("ignored", "src/gen.ts"), "Cannot find module './src/gen'"),
                (True, C("env", "API_URL"), "KeyError: 'API_URL'"),
                (False, C("env", "API"), "KeyError: 'API_URL'"),
                (False, C("ignored", "fixtures"), "other/fixtures/data.json"),
                (False, C("ignored", "gen_api.py"), "the gen_api step failed")):
            with self.subTest(c=c, text=text):
                self.assertEqual(engine._mentions(engine._plain_output(text, None), c), expected)

    def test_no_suspect_when_the_original_tree_or_a_checkout_decides(self):
        repo = self.make(".env\n", local={".env": "API=1", "bad.txt": "x"})
        in_place = analyze(repo.path, Options(command=py("import sys; sys.exit('bad .env')"), baseline_in_place=True))
        self.assertEqual(in_place.suspects, [])
        breaks = analyze(repo.path, Options(max_experiments=2, command=py(
            "import os, sys; sys.exit('.env' if os.path.exists('bad.txt') else 0)")))
        self.assertEqual((breaks.status, breaks.suspects), (engine.BASELINE_FAILED, []))

    def test_suspect_advice_depends_on_git_state(self):
        repo = self.make("", tracked={"tracked.env": "A=1"}, local={"tracked.env": "A=2", "new.env": "B=1"})
        result = analyze(repo.path, Options(command=py("import sys; sys.exit('need tracked.env, new.env')")))
        advice = {s["path"]: (s["state"], s["recommendation"]) for s in result.suspects}
        self.assertEqual({p: a[0] for p, a in advice.items()}, {"tracked.env": "tracked", "new.env": "untracked"})
        self.assertNotIn(".worktreeinclude", advice["tracked.env"][1])
        self.assertIn(".gitignore", advice["new.env"][1])

    # ------------------------------------------------------- reliability
    def test_flaky_result_is_not_confirmed(self):
        repo = self.make("*.local\n", local={"a.local": "1"})
        counter = Path(repo.tmp) / "counter.txt"
        cmd = py("import pathlib, sys; c = pathlib.Path(sys.argv[1]); "
                 "n = int(c.read_text()) + 1 if c.exists() else 1; c.write_text(str(n)); "
                 "sys.exit(0 if pathlib.Path('a.local').exists() and n < 4 else 1)") + [str(counter)]
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertFalse(result.confirmed)
        self.assertIn("NOT confirmed", result.message)

    def test_setup_step_and_setup_failure(self):
        repo = self.make("gen/\n")
        setup = py("import pathlib; pathlib.Path('gen').mkdir(exist_ok=True); pathlib.Path('gen/out.txt').write_text('x')")
        ok = analyze(repo.path, Options(command=requires("gen/out.txt"), setup=setup))
        self.assertEqual(ok.status, engine.PARITY)
        bad = analyze(repo.path, Options(command=requires("gen/out.txt"), setup=py("import sys; sys.exit(3)")))
        self.assertEqual(bad.status, engine.BASELINE_FAILED)
        self.assertEqual(bad.experiments[0].phase, "setup")

    def test_baseline_failure_stops_early(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("does/not/exist")))
        self.assertEqual(result.status, engine.BASELINE_FAILED)
        # baseline + one fresh checkout (which fails too: no breaking item to look for)
        self.assertEqual((len(result.experiments), result.causes), (2, []))
        self.assertIn("a fresh checkout fails too", result.message)

    def test_budget_and_interrupt(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("local/a.txt"), max_experiments=2))
        self.assertEqual(result.status, engine.INCONCLUSIVE)
        self.assertIn("budget", result.message)

        workdir = Path(tempfile.mkdtemp(prefix="cp-int-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(workdir, ignore_errors=True))

        def interrupt(message):
            if message.startswith("[  2]"):
                raise KeyboardInterrupt

        result = analyze(repo.path, Options(command=requires("local/a.txt"), log=interrupt, workdir=str(workdir)))
        self.assertEqual(result.status, engine.INTERRUPTED)
        self.assertEqual(result.exit_code, 130)
        self.assertEqual(list(workdir.iterdir()), [])

    def test_workdir_inside_repository_is_refused(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        with self.assertRaises(UsageError):
            analyze(repo.path, Options(command=requires("x"), workdir=str(repo.path / "tmp")))
        # Refused before anything is created or removed, even where names collide.
        repo.write({"logs/user.txt": "u", "x001/user.txt": "u"})
        with self.assertRaises(UsageError):
            analyze(repo.path, Options(command=requires("x"), workdir=str(repo.path)))
        self.assertTrue((repo.path / "logs" / "user.txt").exists())
        self.assertTrue((repo.path / "x001" / "user.txt").exists())

    def test_existing_workdir_content_is_never_removed(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        workdir = Path(repo.tmp) / "work"
        for name in ("logs", "x001", "seed.git"):
            (workdir / name).mkdir(parents=True)
            (workdir / name / "user.txt").write_text("u")
        result = analyze(repo.path, Options(command=requires("local/a.txt"), workdir=str(workdir)))
        self.assertEqual(paths(result), ["local/a.txt"])
        self.assertEqual(sorted(p.name for p in workdir.iterdir()), ["logs", "seed.git", "x001"])
        self.assertTrue(all((workdir / n / "user.txt").exists() for n in ("logs", "x001", "seed.git")))

    def test_persistent_cache(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        cache = Path(repo.tmp) / "cache"
        opts = dict(command=requires("local/a.txt"), cache_dir=str(cache))
        first = analyze(repo.path, Options(**opts))
        second = analyze(repo.path, Options(**opts))
        self.assertEqual(paths(first), paths(second))
        self.assertFalse(any(e.cached for e in first.experiments))
        self.assertTrue(all(e.cached for e in second.experiments if not e.label.startswith(("verify", "alternatives"))))
        (repo.path / "local" / "a.txt").write_text("changed")  # fingerprint changes
        third = analyze(repo.path, Options(**opts))
        self.assertFalse(third.experiments[0].cached)
        # Options that change what is copied or how it runs must not reuse cached results.
        fourth = analyze(repo.path, Options(**opts, allow_secret_globs=["local/*"]))
        self.assertFalse(fourth.experiments[0].cached)
        self.assertFalse(analyze(repo.path, Options(**opts, timeout=77)).experiments[0].cached)
        self.assertTrue(analyze(repo.path, Options(**opts)).experiments[0].cached)
        os.chmod(repo.path / "local" / "a.txt", 0o444)  # same size and mtime, other mode
        self.assertFalse(analyze(repo.path, Options(**opts)).experiments[0].cached)
        os.chmod(repo.path / "local" / "a.txt", 0o644)
        self.assertTrue(analyze(repo.path, Options(**opts)).experiments[0].cached)
        # Same size and modification time, other content: the digest must notice it.
        target = repo.path / "local" / "a.txt"
        st = os.stat(target)
        old = target.read_bytes()
        target.write_bytes(bytes(b ^ 1 for b in old))
        os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertFalse(analyze(repo.path, Options(**opts)).experiments[0].cached)
        # The program that runs is part of the key (here: another PATH value).
        with mock.patch.dict(os.environ, {"PATH": os.environ.get("PATH", "") + os.pathsep + repo.tmp}):
            self.assertFalse(analyze(repo.path, Options(**opts)).experiments[0].cached)

    # ------------------------------------------------- layouts and links
    def test_worktree_layout_and_linked_worktree_source(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("local/b.txt"), layout="worktree"))
        self.assertEqual(paths(result), ["local/b.txt"])
        linked = Path(repo.tmp) / "linked"
        git(repo.path, "worktree", "add", "-q", "--detach", str(linked))
        (linked / "local").mkdir()
        (linked / "local" / "c.txt").write_text("c")
        result = analyze(linked, Options(command=requires("local/c.txt")))
        self.assertEqual(paths(result), ["local/c.txt"])
        self.assertEqual(result.environment.get("source"), "linked worktree")

    def test_symlinks(self):
        repo = self.make("links/\n", local={"links/target.txt": "t"})
        if not can_symlink(repo.tmp):
            self.skipTest("symlinks not permitted")
        outside = Path(repo.tmp) / "outside.txt"
        outside.write_text("o")
        os.symlink("target.txt", repo.path / "links" / "inner.txt")
        os.symlink(str(outside), repo.path / "links" / "outer.txt")
        result = analyze(repo.path, Options(command=requires("links/inner.txt")))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertIn("links/outer.txt", result.external_links)
        self.assertTrue(set(paths(result)) <= {"links/inner.txt", "links/target.txt"})
        failed = analyze(repo.path, Options(command=requires("links/outer.txt")))
        self.assertEqual(failed.status, engine.BASELINE_FAILED)
        self.assertIn("outside the repository", failed.message)

    def test_reused_checkout_does_not_leak_state_between_experiments(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        # Fails if an earlier run left its marker in git config or in an ignored file;
        # then leaves both markers behind.
        cmd = py("import os, subprocess, sys, pathlib; "
                 "seen = subprocess.run(['git', 'config', '--get', 'cp.mark'], capture_output=True).returncode == 0 "
                 "or pathlib.Path('local/leftover').exists(); "
                 "subprocess.run(['git', 'config', 'cp.mark', '1']); "
                 "pathlib.Path('local').mkdir(exist_ok=True); pathlib.Path('local/leftover').write_text('x'); "
                 "sys.exit(0 if not seen and pathlib.Path('local/a.txt').exists() else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(paths(result), ["local/a.txt"])
        self.assertTrue(result.confirmed)
        self.assertTrue(result.environment["checkout_reuse"])

    def test_state_changed_by_the_command_never_leaks(self):
        """Each command leaves one kind of state behind (a tag, HEAD attached to
        a branch, a read-only tracked file, a push) and fails if it finds it:
        every experiment must still start from the original state, and the
        push must not reach the original repository."""
        repo = self.make("local/\n", tracked={"t.txt": "t"}, local=DEMO_LOCAL)
        head = "def ok(*a): return subprocess.run(['git', *a], capture_output=True).returncode == 0\n"
        cases = {
            "tag": ("not ok('rev-parse', '-q', '--verify', 'refs/tags/cp-mark')", "ok('tag', 'cp-mark')"),
            "branch": ("not ok('symbolic-ref', '-q', 'HEAD')",
                       "ok('checkout', '-q', subprocess.run(['git', 'for-each-ref', '--format=%(refname:short)', "
                       "'refs/heads'], capture_output=True, text=True).stdout.split()[0])"),
            "read-only": ("os.access('t.txt', os.W_OK)", "os.chmod('t.txt', stat.S_IREAD)"),
            "push": ("not ok('rev-parse', '-q', '--verify', 'refs/remotes/origin/pushed')",
                     "ok('push', '-q', 'origin', 'HEAD:refs/heads/pushed')"),
        }
        runs = [(name, "clone") for name in cases] + [("tag", "worktree"), ("push", "worktree")]
        for name, layout in runs:
            clean, leave = cases[name]
            cmd = py("import os, stat, subprocess, sys, pathlib\n" + head + f"clean = {clean}\n{leave}\n"
                     "sys.exit(0 if clean and pathlib.Path('local/a.txt').exists() else 1)\n")
            with self.subTest(state=name, layout=layout):
                result = analyze(repo.path, Options(command=cmd, layout=layout, check_alternatives=False))
                self.assertEqual(paths(result), ["local/a.txt"])
                self.assertTrue(result.confirmed)
                refs = subprocess.run(["git", "for-each-ref", "--format=%(refname)"], cwd=repo.path,
                                      capture_output=True, text=True, check=True).stdout
                self.assertNotIn("pushed", refs)
                self.assertNotIn("cp-mark", refs)

    def test_git_state_sees_every_kind_of_change_with_few_processes(self):
        repo = self.make("local/\n", tracked={"t.txt": "t"})
        git(repo.path, "branch", "other")
        git(repo.path, "checkout", "-q", "--detach")
        head = (repo.path / ".git/HEAD").read_text().strip()
        changes = {  # what a command may do, and how to undo it
            "attached": (["checkout", "-q", "other"], ["checkout", "-q", "--detach"]),
            "unborn": (["symbolic-ref", "HEAD", "refs/heads/none"], ["update-ref", "--no-deref", "HEAD", head]),
            "tag": (["tag", "mark"], ["tag", "-d", "mark"]),
            "config": (["config", "cp.mark", "1"], ["config", "--remove-section", "cp"]),
            "hidden": (["update-index", "--skip-worktree", "t.txt"], ["update-index", "--no-skip-worktree", "t.txt"]),
            "commit": (["commit", "-q", "--allow-empty", "-m", "x"], ["checkout", "-q", head]),
        }
        clean = gitutil.git_state(repo.path)
        for name, (change, undo) in changes.items():
            with self.subTest(change=name):
                git(repo.path, *change)
                self.assertNotEqual(gitutil.git_state(repo.path), clean)
                git(repo.path, *undo)
                self.assertEqual(gitutil.git_state(repo.path), clean)
        for name in ("shallow", "hooks/pre-commit", "info/attributes"):
            with self.subTest(file=name):
                extra = repo.path / ".git" / name
                extra.parent.mkdir(exist_ok=True)
                extra.write_text(head + "\n")
                self.assertNotEqual(gitutil.git_state(repo.path), clean)
                extra.unlink()
                self.assertEqual(gitutil.git_state(repo.path), clean)
        with mock.patch.object(gitutil.subprocess, "run", wraps=subprocess.run) as run:
            gitutil.git_state(repo.path)
        self.assertLessEqual(run.call_count, 4)
        # Two branches without a commit differ only by the name in HEAD.
        git(repo.path, "symbolic-ref", "HEAD", "refs/heads/none")
        unborn = gitutil.git_state(repo.path)
        git(repo.path, "symbolic-ref", "HEAD", "refs/heads/none2")
        self.assertNotEqual(gitutil.git_state(repo.path), unborn)

    def test_reused_checkout_with_outside_link_is_discarded(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        outside = Path(repo.tmp) / "victim"
        outside.mkdir()
        (outside / "keep.txt").write_text("k")
        if os.name == "nt":
            make = f"subprocess.run(['cmd', '/c', 'mklink', '/J', 'local\\\\j', {str(outside)!r}], capture_output=True)"
        elif can_symlink(repo.tmp):
            make = f"os.symlink({str(outside)!r}, 'local/j')"
        else:
            self.skipTest("no links")
        cmd = py("import os, subprocess, sys, pathlib; pathlib.Path('local').mkdir(exist_ok=True); "
                 f"{make}; sys.exit(0 if pathlib.Path('local/b.txt').exists() else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(paths(result), ["local/b.txt"])
        self.assertEqual(sorted(p.name for p in outside.iterdir()), ["keep.txt"])

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_junction_is_not_followed(self):
        repo = self.make("cache/\nlocal/\n", local={"local/a.txt": "a"})
        outside = Path(repo.tmp) / "outside-dir"
        outside.mkdir()
        (outside / "big.txt").write_text("b")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(repo.path / "cache"), str(outside)],
                       check=True, stdout=subprocess.DEVNULL)
        result = analyze(repo.path, Options(command=requires("local/a.txt")))
        self.assertEqual(paths(result), ["local/a.txt"])
        self.assertIn("cache", result.external_links)
        self.assertTrue((outside / "big.txt").exists())


class DiagnosisTests(unittest.TestCase):
    """Verify mode, fix plans and the extended diagnostics."""

    def setUp(self):
        self.repos = []

    def tearDown(self):
        for repo in self.repos:
            repo.cleanup()

    def make(self, *args, **kwargs) -> TempRepo:
        repo = TempRepo(*args, **kwargs)
        self.repos.append(repo)
        return repo

    def test_verify_mode(self):
        repo = self.make("local/\n", tracked={"src/app.txt": "x"}, local=DEMO_LOCAL)
        ok = analyze(repo.path, Options(command=requires("src/app.txt"), diagnose=False))
        self.assertEqual((ok.status, len(ok.experiments)), (engine.PARITY, 1))
        broken = analyze(repo.path, Options(command=requires("local/a.txt"), diagnose=False))
        self.assertEqual((broken.status, len(broken.experiments), broken.causes), (engine.BROKEN, 2, []))
        bad = analyze(repo.path, Options(command=requires("missing.txt"), diagnose=False))
        self.assertEqual(bad.status, engine.BASELINE_FAILED)

    def test_local_state_that_breaks_the_command(self):
        # A fresh clone passes; a stale file in an ignored build folder makes it fail.
        repo = self.make("build/\n*.log\n", tracked={"src/app.txt": "x"},
                         local={"build/stale.out": "old", "build/ok.txt": "ok", "debug.log": "noise"})
        cmd = py("import pathlib, sys; sys.exit(1 if pathlib.Path('build/stale.out').exists() else 0)")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual((r.status, r.exit_code, r.confirmed), (engine.BASELINE_FAILED, 3, True), r.message)
        self.assertEqual(paths(r), ["build/stale.out"])
        self.assertEqual((r.causes[0]["effect"], r.causes[0]["fix"]), ("breaks", "clean"))
        self.assertIn("breaks the command", r.message)
        self.assertEqual(r.fixes, {"cleanup": ["git clean -fdX -- build/stale.out   # -n to preview"]})
        self.assertIn("breaking:", to_text(r))
        self.assertIn("git clean -fdX -- build/stale.out", to_markdown(r))

    def test_build_folder_whose_files_each_break_the_command(self):
        # Seen in a real project: a check walks the tree and fails on every
        # file of an ignored build folder. One file alone breaks it, but
        # removing that file would not fix it: the folder is the cause.
        repo = self.make("dist/\n*.log\n", tracked={"src/app.txt": "x"},
                         local={"dist/a.png": "a", "dist/assets/b.png": "b", "debug.log": "noise"})
        cmd = py("import pathlib, sys; sys.exit(1 if any(pathlib.Path('dist').rglob('*.png')) else 0)")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual((r.status, r.confirmed), (engine.BASELINE_FAILED, True), r.message)
        self.assertEqual(paths(r), ["dist"])
        self.assertEqual(r.fixes, {"cleanup": ["git clean -fdX -- dist   # -n to preview"]})

    def test_local_edit_that_breaks_the_command(self):
        repo = self.make("", tracked={"conf.txt": "good", "other.txt": "o"})
        repo.write({"conf.txt": "bad", "other.txt": "changed", "new.txt": "n"})
        cmd = py("import pathlib, sys; sys.exit(pathlib.Path('conf.txt').read_text() != 'good')")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual(paths(r), ["conf.txt"], r.message)
        self.assertEqual((r.causes[0]["kind"], r.causes[0]["fix"]), ("modified", "restore"))
        self.assertEqual(r.fixes, {"cleanup": ["git restore -- conf.txt"]})

    def test_nested_agent_worktree_breaks_a_tree_walk(self):
        # google/elephant-goldfish-model#683, tekmora/praetor#1234: a tool that walks the checkout
        # picks up a Claude Code worktree under the ignored .claude/ folder.
        repo = self.make(".claude/\n", tracked={"agents/x.md": "x"}, local={"notes.txt": "n"})
        git(repo.path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "worktree", "add", "-q",
            ".claude/worktrees/feature", "-b", "feature")
        cmd = py("import os, sys; sys.exit(any('.claude' in r for r, d, f in os.walk('.') if f and '.git' not in r))")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual((r.status, r.confirmed), (engine.BASELINE_FAILED, True), r.message)
        self.assertEqual(paths(r), [".claude/worktrees/feature"])  # the worktree as a unit, not a file in it
        self.assertEqual(r.causes[0]["fix"], "worktree")
        self.assertTrue(r.fixes["cleanup"][0].startswith("git worktree remove -- .claude/worktrees/feature"))
        # Its `.git` file points into the original repository: never copied into a checkout.
        self.assertIn(".claude/worktrees/feature/.git", r.external_links)

    def test_needed_and_breaking_items_together(self):
        # The command needs an untracked config and fails on a stale build file:
        # both the full local state and a fresh checkout fail.
        repo = self.make("build/\n", local={"app.cfg": "c", "build/stale.out": "s", "notes.txt": "n",
                                            "build/keep.txt": "k", "draft.md": "d"})
        cmd = py("import os, sys; sys.exit(0 if os.path.exists('app.cfg') "
                 "and not os.path.exists('build/stale.out') else 1)")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual((r.status, r.confirmed), (engine.BASELINE_FAILED, True), r.message)
        effects = {c["path"]: c.get("effect", "needs") for c in r.causes}
        self.assertEqual(effects, {"app.cfg": "needs", "build/stale.out": "breaks"})
        self.assertIn("git clean -fdX -- build/stale.out   # -n to preview", r.fixes["cleanup"])
        text = to_text(r)
        self.assertLess(text.index("required:"), text.index("breaking:"))

    def test_other_breaking_items_are_reported(self):
        # Each stale file alone makes the command fail: removing the one found
        # first is not enough, and the result must not present it as the whole fix.
        repo = self.make("*.stale\n", tracked={"src/app.txt": "x"}, local={"a.stale": "a", "b.stale": "b"})
        cmd = py("import pathlib, sys; sys.exit(any(pathlib.Path(p).exists() for p in ('a.stale', 'b.stale')))")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual(r.status, engine.BASELINE_FAILED, r.message)
        self.assertEqual(len(r.causes), 1)
        self.assertIn("not enough", r.message)
        self.assertTrue(any("also break" in w for w in r.warnings), r.warnings)
        # Mixed search: a needed config, and two stale files that each break it.
        repo = self.make("*.stale\n", local={"app.cfg": "c", "a.stale": "a", "b.stale": "b", "notes.txt": "n"})
        cmd = py("import os, sys; sys.exit(0 if os.path.exists('app.cfg') and not "
                 "any(os.path.exists(p) for p in ('a.stale', 'b.stale')) else 1)")
        r = analyze(repo.path, Options(command=cmd))
        self.assertEqual(r.status, engine.BASELINE_FAILED, r.message)
        self.assertIn("not enough", r.message)
        self.assertTrue(any("also break" in w for w in r.warnings), r.warnings)

    def test_sibling_repository(self):
        # The command reads ../lib, another repository next to this one.
        repo = self.make("local/\n", tracked={"app.txt": "x"}, local=DEMO_LOCAL)
        lib = Path(repo.tmp) / "lib"
        lib.mkdir()
        (lib / "data.txt").write_text("v1", encoding="utf-8")
        git(lib, "init", "-q")
        git(lib, "add", "-A")
        git(lib, "commit", "-q", "-m", "lib")
        (lib / "local.txt").write_text("not committed", encoding="utf-8")
        # Fails if a previous run's write to ../lib leaked, or if uncommitted files of lib are visible.
        cmd = py("import pathlib, sys; lib = pathlib.Path('../lib'); "
                 "ok = (lib / 'data.txt').exists() and not (lib / 'junk.txt').exists() "
                 "and not (lib / 'local.txt').exists(); "
                 "lib.is_dir() and (lib / 'junk.txt').write_text('x'); sys.exit(0 if ok else 1)")
        missing = analyze(repo.path, Options(command=cmd))
        self.assertEqual(missing.status, engine.BASELINE_FAILED)
        self.assertEqual(missing.environment["sibling_references"], ["lib"])
        self.assertTrue(any("--sibling lib" in w for w in missing.warnings))

        result = analyze(repo.path, Options(command=cmd, siblings=["lib"]))
        self.assertEqual(result.status, engine.PARITY, result.message)
        self.assertGreaterEqual(len(result.experiments), 2)
        self.assertEqual(result.environment["siblings"]["lib"]["local_items"], 1)
        self.assertTrue(any("Sibling lib" in w for w in result.warnings))
        self.assertFalse((lib / "junk.txt").exists())
        same = analyze(repo.path, Options(command=cmd, siblings=[f"lib={lib}"], diagnose=False))
        self.assertEqual(same.status, engine.PARITY)
        for bad in (["x001"], ["../lib"], ["nope"], ["lib", "LIB"], ["other=repo"], ["nul"], ["lib."],
                    ["com1.txt=lib"]):
            with self.assertRaises(UsageError, msg=bad):
                analyze(repo.path, Options(command=cmd, siblings=bad))

    def test_sibling_state_hidden_from_git_status_is_reset(self):
        # An empty directory and a config entry in ../lib do not show in `git status`:
        # the next experiment must not see them.
        repo = self.make("local/\n", tracked={"app.txt": "x"}, local=DEMO_LOCAL)
        lib = Path(repo.tmp) / "lib"
        lib.mkdir()
        (lib / "data.txt").write_text("v1", encoding="utf-8")
        git(lib, "init", "-q")
        git(lib, "add", "-A")
        git(lib, "commit", "-q", "-m", "lib")
        cmd = py("import os, subprocess, sys; os.mkdir('../lib/out'); "
                 "seen = subprocess.run(['git', '-C', '../lib', 'config', 'cp.mark'], capture_output=True).stdout; "
                 "subprocess.run(['git', '-C', '../lib', 'config', 'cp.mark', '1'], check=True); "
                 "sys.exit(1 if seen.strip() else 0)")
        result = analyze(repo.path, Options(command=cmd, siblings=["lib"]))
        self.assertEqual(result.status, engine.PARITY, result.message)
        self.assertGreaterEqual(len(result.experiments), 2)
        self.assertTrue(all(e.passed for e in result.experiments))
        self.assertFalse((lib / "out").exists())

    def test_budget_spent_on_alternatives_keeps_the_verdict(self):
        repo = self.make("*.local\n", local={f"{c}.local": c for c in "abcd"})
        cmd = requires("b.local")
        full = analyze(repo.path, Options(command=cmd))
        self.assertTrue(full.experiments[-1].label.startswith("alternatives"), full.experiments[-1].label)
        short = analyze(repo.path, Options(command=cmd, max_experiments=len(full.experiments) - 1))
        self.assertEqual((short.status, short.confirmed), (engine.BROKEN, True), short.message)
        self.assertEqual([c["path"] for c in short.causes], [c["path"] for c in full.causes])
        self.assertIsNone(short.alternative)
        self.assertTrue(any("budget" in w for w in short.warnings))

    def test_fix_plan_and_partial_alternatives(self):
        # needs b.local AND (a.local OR c.local): only the OR item is replaceable
        repo = self.make("*.local\n", local={"a.local": "1", "b.local": "2", "c.local": "3"})
        cmd = py("import pathlib as p, sys; sys.exit(0 if p.Path('b.local').exists() and "
                 "(p.Path('a.local').exists() or p.Path('c.local').exists()) else 1)")
        result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.BROKEN)
        by_path = {c["path"]: c for c in result.causes}
        self.assertIn("b.local", by_path)
        self.assertFalse(by_path["b.local"].get("replaceable"))
        other = next(p for p in by_path if p != "b.local")
        self.assertTrue(by_path[other]["replaceable"])
        self.assertEqual(sorted(result.fixes["worktreeinclude"]), sorted(by_path))
        self.assertTrue(all(c["fix"] == "copy" for c in result.causes))

    def test_git_variables_do_not_leak_into_experiments(self):
        repo = self.make("local/\n", tracked={"src/app.txt": "x"}, local=DEMO_LOCAL)
        bogus = str(Path(repo.tmp) / "nowhere.git")
        cmd = py("import os, subprocess, sys; sys.exit(0 if 'GIT_DIR' not in os.environ and "
                 "subprocess.run(['git', 'rev-parse', 'HEAD'], capture_output=True).returncode == 0 else 1)")
        # Keep the test independent of Git configuration variables inherited
        # from the caller (e.g. credential helpers in CI/dev shells).
        with mock.patch.dict(os.environ, {"GIT_DIR": bogus, "GIT_CONFIG_COUNT": "0",
                                          "GIT_CONFIG_KEY_0": "x"}):
            result = analyze(repo.path, Options(command=cmd))
        self.assertEqual(result.status, engine.PARITY, result.message)
        self.assertTrue(any("GIT_DIR" in w for w in result.warnings))

    def test_absolute_path_and_env_pointing_into_repo(self):
        repo = self.make("local/\n")
        repo.write({"local/settings.cfg": f"root = {repo.path}\n"})
        with mock.patch.dict(os.environ, {"CP_TEST_HOME": str(repo.path / "local"), "OLDPWD": str(repo.path)}):
            result = analyze(repo.path, Options(command=requires("local/settings.cfg")))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(result.absolute_paths, ["local/settings.cfg"])
        self.assertIn("CP_TEST_HOME", result.environment["env_pointing_into_repo"])
        self.assertNotIn("OLDPWD", result.environment["env_pointing_into_repo"])  # the shell's, not a setting
        self.assertTrue(any("absolute path" in w for w in result.warnings))

    def test_absolute_path_through_a_link_to_the_repo(self):
        # Seen in CI: the temporary folder is reached through a link
        # (/var -> /private/var on macOS, an 8.3 short name on Windows), and a
        # file holds the path in that form rather than the resolved one.
        repo = self.make("local/\n")
        link = Path(repo.tmp) / "via-link"
        if os.name == "nt":
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(repo.path)], capture_output=True)
            if made.returncode:
                self.skipTest("junctions not available")
        elif can_symlink(repo.tmp):
            os.symlink(str(repo.path), str(link))
        else:
            self.skipTest("symlinks not permitted")
        repo.write({"local/settings.cfg": f"root = {link}\n"})
        result = analyze(link, Options(command=requires("local/settings.cfg")))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(result.absolute_paths, ["local/settings.cfg"])

    def test_empty_ignored_directory(self):
        # Seen in a real project: a script writes into an ignored `.tmp/`
        # folder that only exists, empty, on the developer's machine.
        repo = self.make(".tmp/\n", tracked={"keep.txt": "x"})
        (repo.path / ".tmp").mkdir()
        (repo.path / "other-empty").mkdir()
        result = analyze(repo.path, Options(command=py("import pathlib; pathlib.Path('.tmp/out.txt').write_text('x')")))
        self.assertEqual(result.status, "broken")
        self.assertEqual([(c["kind"], c["path"], c["fix"]) for c in result.causes], [("ignored", ".tmp", "mkdir")])
        self.assertEqual(result.fixes, {"setup": ["mkdir -p .tmp"]})

    def test_output_folder_with_stale_files(self):
        # The script writes into .out/ and reads its own output back: the stale
        # local copies are not needed, only the folder.
        repo = self.make(".out/\n", tracked={"keep.txt": "x"},
                         local={".out/result.txt": "old", ".out/sub/more.txt": "old"})
        code = ("import pathlib; p = pathlib.Path('.out/result.txt'); p.write_text('new'); "
                "assert p.read_text() == 'new'")
        result = analyze(repo.path, Options(command=py(code)))
        self.assertEqual((result.status, result.confirmed), ("broken", True))
        self.assertEqual([(c["kind"], c["path"], c["fix"]) for c in result.causes], [("ignored", ".out", "mkdir")])
        self.assertEqual(result.fixes, {"setup": ["mkdir -p .out"]})

    def test_ignored_only_by_case_insensitive_matching(self):
        # Seen in a real project: `api/data/` (meant for runtime data) also hid
        # the source folder `api/Data/` on Windows, where core.ignorecase=true.
        repo = self.make("api/data/\n", tracked={"keep.txt": "x"}, local={"api/Data/Context.cs": "class C {}"})
        git(repo.path, "config", "core.ignorecase", "true")
        result = analyze(repo.path, Options(command=requires("api/Data/Context.cs")))
        self.assertEqual(result.status, "broken")
        cause = result.causes[0]
        self.assertTrue(cause.get("case_insensitive_ignore"), cause)
        self.assertEqual(cause["fix"], "commit")

    def test_test_folder_ignored_as_a_whole(self):
        # Seen in a real project: `tests` in worker/.gitignore hid the whole
        # test suite, so CI ran no tests. A `!` exception cannot re-include a
        # file under an ignored folder: the fix is the rule, then the folder.
        repo = self.make("", tracked={"worker/.gitignore": "tests\n"},
                         local={"worker/tests/conftest.py": "x", "worker/tests/test_a.py": "x"})
        result = analyze(repo.path, Options(command=requires("worker/tests/conftest.py")))
        self.assertEqual(result.status, engine.BROKEN)
        cause = result.causes[0]
        self.assertEqual((cause["path"], cause["fix"], cause["ignored_folder"]),
                         ("worker/tests/conftest.py", "commit", "worker/tests"))
        self.assertTrue(cause["ignore_rule"].startswith("worker/.gitignore:1:tests"), cause)
        self.assertEqual(result.fixes["commit"][-1], "git add -- worker/tests")

    def test_ignored_file_inside_untracked_directory(self):
        repo = self.make("*.log\n")
        repo.write({"tools/run.py": "x", "tools/debug.log": "l"})
        result = analyze(repo.path, Options(command=requires("tools/debug.log")))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual([(c["kind"], c["path"]) for c in result.causes], [("ignored", "tools/debug.log")])
        self.assertTrue(result.confirmed)

    def test_budget_keeps_partial_causes(self):
        local = {f"local/f{i}.txt": "x" for i in range(16)}
        repo = self.make("local/\n", local=local)
        result = analyze(repo.path, Options(command=requires("local/f3.txt", "local/f11.txt"), max_experiments=6))
        self.assertEqual(result.status, engine.INCONCLUSIVE)
        self.assertIn("budget", result.message)
        self.assertTrue(result.causes)  # the best passing set found so far


if __name__ == "__main__":
    unittest.main()
