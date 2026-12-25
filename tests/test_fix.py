"""`check --fix`, the short command form and the first-contact messages."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloneparity.cli import MAIN_COMMANDS, main  # noqa: E402
from cloneparity.engine import UsageError  # noqa: E402
from cloneparity.fix import apply_fixes, describe  # noqa: E402
from cloneparity.process import run_command  # noqa: E402
from helpers import TempRepo, git, requires  # noqa: E402


def run(*argv, cwd=None):
    out, err, before = io.StringIO(), io.StringIO(), os.getcwd()
    os.chdir(cwd or before)
    try:
        with redirect_stdout(out), redirect_stderr(err):
            code = main(list(argv))
    finally:
        os.chdir(before)
    return code, out.getvalue(), err.getvalue()


def staged(repo) -> list[str]:
    out = subprocess.run(["git", "diff", "--cached", "--name-status", "--no-renames"], cwd=repo.path, capture_output=True,
                         text=True, check=True).stdout
    return sorted(line.replace("\t", " ") for line in out.splitlines())


class FixTests(unittest.TestCase):
    def make(self, *args, **kwargs) -> TempRepo:
        repo = TempRepo(*args, **kwargs)
        self.addCleanup(repo.cleanup)
        return repo

    def test_fix_makes_a_fresh_clone_pass_once_committed(self):
        repo = self.make("fixtures/\n", local={"fixtures/a.json": "{}", "fixtures/unused.json": "{}", "new.py": ""})
        command = requires("fixtures/a.json", "new.py")
        code, out, _ = run("check", "--repo", str(repo.path), "--quiet", "--fix", "--", *command)
        self.assertEqual(code, 1)  # still broken until committed
        self.assertEqual(staged(repo), ["A fixtures/a.json", "A new.py"])
        self.assertIn("--literal-pathspecs restore --staged -- fixtures/a.json new.py", out)
        git(repo.path, "commit", "-q", "-m", "fix")
        self.assertEqual(run("verify", "--repo", str(repo.path), "--quiet", "--", *command)[0], 0)

    def test_fix_lists_local_configuration_instead_of_committing_it(self):
        repo = self.make("*.local.json\n", local={"app.local.json": "{}"})
        _, out, _ = run("check", "--repo", str(repo.path), "--quiet", "--fix", "--", *requires("app.local.json"))
        self.assertEqual(staged(repo), [])
        self.assertIn("app.local.json", (repo.path / ".worktreeinclude").read_text(encoding="utf-8"))
        self.assertIn("still lack app.local.json", out)

    def test_fix_changes_nothing_without_a_confirmed_result(self):
        repo = self.make("*.dat\n", local={"a.dat": "x"})
        code, _, err = run("check", "--repo", str(repo.path), "--quiet", "--fix", "--",
                           sys.executable, "-c", "raise SystemExit(1)")
        self.assertEqual((code, staged(repo)), (3, []))
        self.assertIn("--fix changed nothing", err)

    def test_what_is_not_staged(self):
        repo = self.make("secrets/\n", tracked={"both.txt": "1", "gone.txt": "x", "edit.txt": "1"},
                         local={"secrets/.env": "A=1", "folder/x.txt": "x", "both.txt": "2", "edit.txt": "2"})
        git(repo.path, "add", "both.txt")
        repo.write({"both.txt": "3"})
        (repo.path / "gone.txt").unlink()
        done = apply_fixes(repo.path, [
            {"kind": "ignored", "path": "secrets/.env", "fix": "commit"},
            {"kind": "untracked", "path": "folder", "fix": "commit"},
            {"kind": "modified", "path": "both.txt", "fix": "commit"},
            {"kind": "modified", "path": "edit.txt", "fix": "commit"},
            {"kind": "deleted", "path": "gone.txt", "fix": "commit"},
            {"kind": "untracked", "path": "stale.txt", "fix": "clean", "effect": "breaks"},
            {"kind": "ignored", "path": "node_modules", "fix": "install"},
            {"kind": "env", "path": "API_URL", "fix": "env"}])
        self.assertEqual(done["staged"], ["edit.txt", "gone.txt"])
        self.assertEqual(set(done["skipped"]), {"secrets/.env", "folder", "both.txt"})
        self.assertIn("secret", done["skipped"]["secrets/.env"])
        self.assertEqual(staged(repo), ["D gone.txt", "M both.txt", "M edit.txt"])
        shown = subprocess.run(["git", "show", ":both.txt"], cwd=repo.path, capture_output=True, text=True).stdout
        self.assertEqual(shown, "2")  # the version staged by the user is kept
        text = describe(done, "cloneparity verify -- npm test")
        for expected in ("npm ci", "API_URL", "git clean", "not changed: folder", "verify --setup"):
            self.assertIn(expected, text)
        self.assertFalse((repo.path / ".worktreeinclude").exists())

    def test_secrets_are_never_staged(self):
        fake = 'pass' + 'word = "abcdefghijklmnop1234"\n'
        repo = self.make("", local={"vendor/conf.py": fake, ".aws/config": "x", "big.txt": "a\n" * 400_000 + fake})
        (repo.path / "wide.txt").write_bytes(fake.encode("utf-16"))
        paths = ["vendor/conf.py", ".aws/config", "big.txt", "wide.txt"]
        done = apply_fixes(repo.path, [{"kind": "untracked", "path": p, "fix": "commit"} for p in paths])
        self.assertEqual((sorted(done["skipped"]), done["staged"], staged(repo)), (sorted(paths), [], []))

    def test_undo_keeps_what_the_user_staged(self):
        repo = self.make("*.local.json\n", tracked={"gone.txt": "x"},
                         local={"mine.txt": "x", "e[1].txt": "x", "e1.txt": "x", "a.local.json": "{}"})
        git(repo.path, "add", "mine.txt", "e1.txt")
        git(repo.path, "rm", "-q", "gone.txt")
        (repo.path / ".worktreeinclude").write_bytes(b"# \xe9\n")  # not UTF-8
        done = apply_fixes(repo.path, [
            {"kind": "untracked", "path": "mine.txt", "fix": "commit"},
            {"kind": "untracked", "path": "e[1].txt", "fix": "commit"},
            {"kind": "deleted", "path": "gone.txt", "fix": "commit"},
            {"kind": "ignored", "path": "a.local.json", "fix": "copy"}])
        self.assertEqual(done["staged"], ["e[1].txt"])
        self.assertIn("a.local.json", done["skipped"][".worktreeinclude"])
        text = describe(done, "cloneparity verify -- x", str(repo.path))
        undo = next(line for line in text.splitlines() if "undo: " in line).split("undo: ")[1]
        subprocess.run(undo, shell=True, check=True, cwd=repo.tmp)
        self.assertEqual(staged(repo), ["A e1.txt", "A mine.txt", "D gone.txt"])

    def test_untracked_dependencies_are_still_narrowed(self):
        repo = self.make("", local={f"node_modules/p{i}/i.js": "x" for i in range(4)})
        _, out, _ = run("check", "--repo", str(repo.path), "--quiet", "--", *requires("node_modules/p2/i.js"))
        self.assertIn("untracked node_modules/p2/i.js", out)

    def test_installed_dependencies_are_one_item(self):
        local = {f"node_modules/p{i:02d}/index.js": "x" for i in range(12)}
        repo = self.make("node_modules/\n", local=local)
        needed = requires("node_modules/p03/index.js", "node_modules/p09/index.js")
        code, out, _ = run("check", "--repo", str(repo.path), "--quiet", "--", *needed)
        self.assertEqual(code, 1)
        self.assertIn("ignored node_modules [fix: install]", out)


class LaunchTests(unittest.TestCase):
    def test_a_command_that_never_ran_is_reported_as_such(self):
        repo = TempRepo("*.dat\n", local={"a.dat": "x", "b.dat": "x"})
        self.addCleanup(repo.cleanup)
        for action in ("check", "verify"):
            code, out, _ = run(action, "--repo", str(repo.path), "--quiet", "--", "no-such-program-here", "x")
            self.assertEqual(code, 3)
            self.assertIn("The command never ran", out)

    @unittest.skipUnless(os.name == "nt", "Windows program lookup")
    def test_batch_program_on_path_gets_its_arguments(self):
        with tempfile.TemporaryDirectory(prefix="clone parity ") as tmp:
            Path(tmp, "show.py").write_text("import sys; print(sys.argv[1:]); sys.exit(7)", encoding="utf-8")
            Path(tmp, "fakenpm.cmd").write_text(f'@"{sys.executable}" "%~dp0show.py" %*\n', encoding="utf-8")
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"])
            args = ["test", "--", "a b", "x&y|z", "^(k)>out", "!v!"]
            got = run_command(["fakenpm", *args], Path(tmp), env, 60, Path(tmp, "log"))
            self.assertEqual((got.returncode, got.output_tail), (7, repr(args)))
            refused = run_command(["fakenpm", "%PATH%"], Path(tmp), env, 60, Path(tmp, "log"))
            self.assertIn("one quoted string", refused.error)
            for args in (["C:\\d d\\", "z"], ["", "50%"]):
                got = run_command([str(Path(tmp, "fakenpm.cmd")), *args], Path(tmp), env, 60, Path(tmp, "log"))
                self.assertEqual((got.returncode, got.output_tail), (7, repr(args)))
            Path(tmp, "build.bat").write_text('@if "%1"=="test" exit /b 5\n', encoding="utf-8")
            self.assertEqual(run_command([".\\build.bat", "test"], Path(tmp), env, 60, Path(tmp, "log")).returncode, 5)

    def test_deleted_program_is_found_as_the_cause(self):
        repo = TempRepo("", tracked={"run.bat" if os.name == "nt" else "run.sh": "#!/bin/sh\nexit 0\n"})
        self.addCleanup(repo.cleanup)
        name = "run.bat" if os.name == "nt" else "run.sh"
        if os.name == "nt":
            repo.write({name: "@exit /b 0\n"})
        git(repo.path, "add", name)
        git(repo.path, "update-index", "--chmod=+x", name)
        git(repo.path, "commit", "-q", "-m", "run")
        (repo.path / name).unlink()
        code, out, _ = run("check", "--repo", str(repo.path), "--quiet", "--", os.path.join(".", name), "x")
        self.assertEqual(code, 3)
        self.assertIn(f"deleted {name} [fix: restore]", out)

    def test_program_missing_from_the_clone_is_not_taken_from_the_original(self):
        repo = TempRepo("tools/\n")
        self.addCleanup(repo.cleanup)
        (repo.path / "tools").mkdir()
        if os.name == "nt":
            shutil.copy(Path(os.environ["SYSTEMROOT"], "System32", "whoami.exe"), repo.path / "tools" / "mytool.exe")
        else:
            (repo.path / "tools" / "mytool").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (repo.path / "tools" / "mytool").chmod(0o755)
        program = os.path.join("tools", "mytool")
        code, out, _ = run("check", "--quiet", "--", program, "/user", cwd=repo.path)
        self.assertEqual(code, 1, out)
        self.assertIn("ignored tools", out)


class EntryTests(unittest.TestCase):
    def test_command_after_dashes_is_a_check(self):
        with mock.patch("cloneparity.cli._run", side_effect=lambda args: seen.append(args) or 0):
            seen: list = []
            self.assertEqual(run("--", "pytest", "-q")[0], 0)
        self.assertEqual((seen[0].action, seen[0].command), ("check", ["--", "pytest", "-q"]))

    def test_no_argument_suggests_the_project_command_and_runs_nothing(self):
        repo = TempRepo("", tracked={"package.json": '{"scripts": {"test": "exit 9"}}', "package-lock.json": "{}"})
        self.addCleanup(repo.cleanup)
        with mock.patch("cloneparity.cli._run", side_effect=AssertionError):
            code, _, err = run(cwd=repo.path)
        self.assertEqual(code, 4)
        self.assertIn("`npm test` was guessed from package.json", err)
        self.assertIn('--setup "npm ci"', err)

    def test_check_without_a_command_runs_the_only_usual_one(self):
        repo = TempRepo("*.dat\n", tracked={"pytest.ini": "", "web/package.json": '{"scripts": {"test": "x"}}', "docs/a": ""},
                        local={"a.dat": "x"})
        self.addCleanup(repo.cleanup)
        plan = [{"id": "x", "command": requires("a.dat"), "setup": "install it", "evidence": ["some.file"]}]
        with mock.patch("cloneparity.workflow.detect_projects", return_value=plan):
            code, out, err = run("check", cwd=repo.path)
            self.assertEqual(code, 1)
            self.assertIn("ignored a.dat", out)
            self.assertIn("guessed from some.file; to install dependencies in each clone, add --setup \"install it\"", err)
            self.assertEqual(run("verify", "--quiet", "--repo", str(repo.path))[0], 1)
            # An empty variable in a script is still an error.
            code, _, err = run("check", "--", cwd=repo.path)
        self.assertEqual((code, "missing command" in err), (4, True))
        with mock.patch("cloneparity.cli.Analyzer", side_effect=AssertionError):  # nothing may run
            code, _, err = run("check", cwd=repo.path / "docs")
            self.assertEqual((code, "no test command found here" in err), (4, True))
            with mock.patch("cloneparity.workflow.detect_projects", return_value=plan * 2):
                code, _, err = run("verify", cwd=repo.path)
            self.assertEqual((code, "choose one:\n  cloneparity verify -- " in err), (4, True))
        with mock.patch("cloneparity.cli.Analyzer", side_effect=UsageError("stop")):
            self.assertIn("Running `npm test` (guessed from package.json)", run("check", cwd=repo.path / "web")[2])
            self.assertIn("Running `npm test`", run("check", "--cwd", "web", cwd=repo.path)[2])

    def test_check_without_a_command_prefers_the_saved_one(self):
        repo = TempRepo("", tracked={"pytest.ini": "", "t.txt": ""})
        self.addCleanup(repo.cleanup)
        self.assertEqual(run("init", "--", *requires("t.txt"), cwd=repo.path)[0], 0)
        code, _, err = run("verify", cwd=repo.path)
        self.assertEqual((code, "saved in cloneparity.json" in err), (0, True))

    def test_unknown_command_explains_what_to_type(self):
        code, _, err = run("pytest", "-q")
        self.assertEqual(code, 4)
        self.assertIn("cloneparity -- pytest -q", err)
        self.assertIn("Did you mean `check`?", run("chekc")[2])

    def test_help_puts_the_main_commands_first(self):
        code, short, _ = run("--help")
        self.assertEqual(code, 0)
        self.assertNotIn("commit-gate", short)
        self.assertIn("cloneparity --help-all", short)
        code, out, _ = run("--help-all")
        self.assertEqual(code, 0)
        main_part, others = out.split("advanced and experimental commands:")
        for name in MAIN_COMMANDS:
            self.assertRegex(main_part, rf"(?m)^  {name}\b")
        self.assertRegex(others, r"(?m)^  commit-gate\b")
        self.assertIn("exit codes", others)


if __name__ == "__main__":
    unittest.main()
