from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity import engine  # noqa: E402
from cloneparity.engine import Analyzer, Options, UsageError, analyze  # noqa: E402
from cloneparity.report import to_json  # noqa: E402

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
        self.assertEqual(len(result.experiments), 1)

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


if __name__ == "__main__":
    unittest.main()
