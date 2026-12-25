"""Folders kept between runs, running from a subfolder and concrete setup steps."""

from __future__ import annotations

import mmap
import os
import shutil
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloneparity.process import _decode  # noqa: E402
from cloneparity.recommend import fix_plan  # noqa: E402
from cloneparity.report import excerpt  # noqa: E402
from cloneparity.secretscan import SecretGuard  # noqa: E402
from cloneparity.workspace import Parking, Transfer, TransferLog, snapshot  # noqa: E402
from helpers import TempRepo, git, requires  # noqa: E402
from test_fix import run  # noqa: E402

PACKAGES = {f"node_modules/p{i:02d}/index.js": f"original {i}" for i in range(60)}


def contents(root: Path) -> dict:
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}


class ParkingTests(unittest.TestCase):
    def setUp(self):
        self.repo = TempRepo("node_modules/\n", local=PACKAGES)
        self.addCleanup(self.repo.cleanup)
        self.src = self.repo.path / "node_modules"
        self.root = Path(self.repo.tmp) / "checkout"
        self.root.mkdir()
        self.transfer = Transfer(self.repo.path, SecretGuard(), [])
        self.parking = Parking(Path(self.repo.tmp) / "kept", self.transfer)
        self.dest = self.root / "node_modules"

    def place(self):
        self.parking.copy("node_modules", self.root, TransferLog())
        self.assertEqual(contents(self.dest), contents(self.src))

    def test_everything_the_command_did_is_undone(self):
        self.place()
        stamp = (self.dest / "p03/index.js").stat()
        (self.dest / "p01/index.js").write_text("changed", encoding="utf-8")
        (self.dest / "p03/index.js").write_text("ORIGINAL 3", encoding="utf-8")  # same size, other date
        self.assertEqual((self.dest / "p03/index.js").stat().st_size, stamp.st_size)
        (self.dest / "p02/index.js").unlink()
        (self.dest / "p02").rmdir()
        (self.dest / "p04/index.js").unlink()
        (self.dest / "p04/index.js").mkdir()
        (self.dest / ".cache/deep").mkdir(parents=True)
        (self.dest / ".cache/deep/x").write_text("x", encoding="utf-8")
        (self.dest / "p05/index.js").chmod(0o444)
        self.parking.take_back(self.root)
        self.assertFalse(self.dest.exists())
        with mock.patch.object(self.transfer, "copy", side_effect=AssertionError("copied again")):
            self.place()
        self.assertTrue(os.access(self.dest / "p05/index.js", os.W_OK))
        self.assertEqual(contents(self.src), {k.removeprefix("node_modules/"): v for k, v in
                                              contents(self.repo.path).items() if k.startswith("node_modules/")})

    def test_writes_that_leave_no_trace_in_the_folder(self):
        def through_a_link():
            os.link(self.dest / "p07/index.js", self.root / "w.js")
            (self.root / "w.js").write_text("damaged 7!", encoding="utf-8")

        def through_memory():
            with open(self.dest / "p08/index.js", "r+b") as f, mmap.mmap(f.fileno(), 0) as m:
                m[:4] = b"EVIL"

        def with_the_same_dates():
            path = self.dest / "p09/index.js"
            before = path.stat()
            path.write_text("0riginal 9", encoding="utf-8")
            os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        for damage in (through_a_link, through_memory, with_the_same_dates):
            with self.subTest(damage.__name__):
                self.place()
                damage()
                self.parking.take_back(self.root)
                self.place()
                self.parking.take_back(self.root)

    def test_a_removed_or_replaced_folder_is_copied_again(self):
        for replace in (False, True):
            self.place()
            for path in sorted(self.dest.rglob("*"), reverse=True):
                path.rmdir() if path.is_dir() else path.unlink()
            self.dest.rmdir()
            if replace:
                self.dest.write_text("a file now", encoding="utf-8")
            self.parking.take_back(self.root)
            if replace:
                self.dest.unlink()
            self.place()
            self.parking.take_back(self.root)

    @unittest.skipIf(os.name == "nt", "creating links needs a privilege on Windows")
    def test_links_are_never_followed(self):
        outside = Path(self.repo.tmp) / "outside"
        outside.mkdir()
        (outside / "keep").write_text("keep", encoding="utf-8")
        (self.src / "bin").symlink_to("p01/index.js")
        self.place()
        os.symlink(outside, self.dest / "added")
        os.unlink(self.dest / "bin")
        os.symlink(outside, self.dest / "bin")
        self.parking.take_back(self.root)
        self.place()
        self.assertEqual(os.readlink(self.dest / "bin"), "p01/index.js")
        self.assertTrue((outside / "keep").exists())
        self.dest.rename(self.root / "moved")
        os.symlink(outside, self.dest)
        self.parking.take_back(self.root)
        self.assertTrue((outside / "keep").exists())

    def test_small_folders_are_copied_as_before(self):
        self.repo.write({"data/a": "x"})
        self.parking.copy("data", self.root, TransferLog())
        self.parking.take_back(self.root)
        self.assertTrue((self.root / "data/a").exists())

    def test_a_command_that_damages_its_dependencies_gives_the_same_result(self):
        code = ("import pathlib,sys; p=pathlib.Path('node_modules/p07/index.js'); a=pathlib.Path('a.dat');"
                "ok=p.exists() and p.read_text()=='original 7' and not pathlib.Path('node_modules/new').exists()"
                " and a.exists(); p.exists() and p.write_text('damaged!!!');"
                "pathlib.Path('node_modules').exists() and pathlib.Path('node_modules/new').write_text('x');"
                "sys.exit(not ok)")
        self.repo.write({"a.dat": "x", ".gitignore": "node_modules/\n*.dat\n"})
        git(self.repo.path, "commit", "-qam", "ignore")
        lines = []
        for extra in ([], ["--fresh-checkouts"]):
            status, out, _ = run("check", "--repo", str(self.repo.path), "--quiet", "--no-output", *extra, "--",
                                 sys.executable, "-c", code)
            self.assertEqual(status, 1, out)
            lines.append([line for line in out.splitlines() if "[fix" in line])
        self.assertEqual(lines[0], ["  ignored a.dat [fix: copy]", "  ignored node_modules [fix: install]"])
        self.assertEqual(lines[0], lines[1])
        self.assertEqual((self.src / "p07/index.js").read_text(encoding="utf-8"), "original 7")

    def test_snapshot_sees_types(self):
        self.assertEqual({v[0] for v in snapshot(self.src).values()}, {"file", "folder"})


class FolderTests(unittest.TestCase):
    def setUp(self):
        self.repo = TempRepo("*.dat\n", tracked={"packages/web/t.txt": "x"}, local={"packages/web/a.dat": "x"})
        self.addCleanup(self.repo.cleanup)
        self.web = self.repo.path / "packages" / "web"

    def test_command_runs_in_the_folder_of_the_user(self):
        code, out, _ = run("--", *requires("a.dat", "t.txt"), cwd=self.web)
        self.assertEqual(code, 1, out)
        self.assertIn("ignored packages/web/a.dat", out)
        self.assertEqual(run("verify", "--quiet", "--", *requires("t.txt"), cwd=self.web)[0], 0)

    def test_folder_can_be_chosen(self):
        command = requires("packages/web/t.txt")
        self.assertEqual(run("verify", "--quiet", "--cwd", ".", "--", *command, cwd=self.web)[0], 0)
        self.assertEqual(run("verify", "--quiet", "--repo", str(self.web), "--", *command)[0], 0)  # root, as before
        self.assertEqual(run("verify", "--quiet", "--repo", str(self.repo.path), "--cwd", "packages/web", "--",
                             *requires("t.txt"))[0], 0)
        for bad in ("../x", str(self.web), "missing", "/", *(["a/D:/x"] if os.name == "nt" else [])):
            code, _, err = run("verify", "--quiet", "--cwd", bad, "--", *command, cwd=self.web)
            self.assertEqual(code, 4, bad)
            self.assertIn("--cwd", err)

    def test_a_link_never_leads_back_to_the_original(self):
        outside = Path(self.repo.tmp) / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, self.repo.path / "abs", target_is_directory=True)
        except OSError:
            self.skipTest("creating links needs a privilege")
        git(self.repo.path, "config", "core.symlinks", "true")
        git(self.repo.path, "add", "abs")
        git(self.repo.path, "commit", "-qm", "link")
        with mock.patch.dict(os.environ, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.symlinks",
                                          "GIT_CONFIG_VALUE_0": "true"}):  # the default on Linux and macOS
            code, _, err = run("verify", "--quiet", "--repo", str(self.repo.path), "--cwd", "abs", "--",
                               sys.executable, "-c", "open('written','w')")
        self.assertEqual((code, list(outside.iterdir())), (4, []))
        self.assertIn("leads outside", err)

    def test_a_withheld_file_of_the_folder_is_named(self):
        self.repo.write({"packages/web/credentials.json": "x", ".gitignore": "*.dat\ncredentials.json\n"})
        git(self.repo.path, "commit", "-qam", "ignore")
        code, out, _ = run("check", "--quiet", "--", sys.executable, "-c", "open('credentials.json')", cwd=self.web)
        self.assertIn("suspected (withheld, not tested):\n  packages/web/credentials.json", out)

    def test_untracked_folder_is_the_cause(self):
        self.repo.write({"new/t.txt": "x"})
        code, out, _ = run("check", "--quiet", "--", *requires("t.txt"), cwd=self.repo.path / "new")
        self.assertEqual(code, 1, out)
        self.assertIn("untracked new", out)

    def test_parity_mentions_variables(self):
        note = "check --isolate-env"
        self.assertIn(note, run("check", "--quiet", "--", *requires("t.txt"), cwd=self.web)[1])
        self.assertNotIn(note, run("check", "--quiet", "--isolate-env", "--", *requires("t.txt"), cwd=self.web)[1])


class SetupStepTests(unittest.TestCase):
    def test_steps_come_from_the_project_files(self):
        repo = TempRepo("", tracked={"pnpm-lock.yaml": "", "web/package.json": '{"scripts": {"build": "x"}}',
                                     "py/uv.lock": "", "bad/package.json": "[]"})
        self.addCleanup(repo.cleanup)

        def steps(*causes, root=repo.path, cwd=""):
            return fix_plan([{"kind": "ignored", "path": p, "fix": f} for p, f in causes], lambda _: False,
                            root, cwd).get("setup")
        self.assertEqual(steps(("web/node_modules", "install")), ["pnpm install --frozen-lockfile"])
        self.assertEqual(steps(("py/.venv", "install")), ["uv sync   # in py"])
        self.assertEqual(steps(("web/dist/a.js", "build"), ("web/dist/b.js", "build")), ["npm run build   # in web"])
        self.assertEqual(steps(("web/dist/a.js", "build"), ("web/node_modules", "install"), cwd="web"),
                         ["pnpm install --frozen-lockfile   # in the repository root", "npm run build"])
        self.assertEqual(steps(("bad/dist/a.js", "build"), ("bad/dist/b.js", "build")),
                         ["<build step that produces bad/dist>"])
        self.assertIn("npm ci (or", steps(("node_modules", "install"), root=None)[0])

    def test_a_lock_file_left_out_of_the_repository_is_not_used(self):
        for lock, package, step in (("package-lock.json", "{}", "npm install"), ("yarn.lock", "{}", "yarn install"),
                                    ("", "{}", "npm install"), ("", '{"packageManager": "pnpm@9.1.0"}', "pnpm install")):
            with self.subTest(lock=lock, package=package):
                repo = TempRepo("*.lock\npackage-lock.json\n", tracked={"package.json": package},
                                local={lock: ""} if lock else {})
                self.addCleanup(repo.cleanup)
                plan = fix_plan([{"kind": "ignored", "path": "node_modules"}], lambda _: True, repo.path)
                self.assertEqual(plan["setup"], [step])


class RealProjectTests(unittest.TestCase):
    """What small samples do not show; each case comes from a well-known project."""

    def test_a_python_without_the_test_tool_is_reported_at_once(self):
        repo = TempRepo("*.dat\n.venv/\n", local={"a.dat": "x", "b.dat": "x", ".venv/pyvenv.cfg": "x"})
        self.addCleanup(repo.cleanup)
        command = [sys.executable, "-m", "no_such_tool_here", "-q"]
        code, out, err = run("check", "--repo", str(repo.path), "--", *command)
        self.assertEqual(code, 3, out)
        self.assertIn("has no module `no_such_tool_here`. Activate `.venv` first", out)
        self.assertIn("[  2]", err)
        self.assertNotIn("[  3]", err)
        code, out, _ = run("verify", "--repo", str(repo.path), "--quiet", "--", *command)
        self.assertIn("has no module `no_such_tool_here`", out)
        repo.write({"uv.lock": ""})
        self.assertIn("`uv run ", run("verify", "--repo", str(repo.path), "--quiet", "--", *command)[1])

    def test_a_missing_local_module_is_still_searched(self):
        repo = TempRepo("tool.py\n", local={"tool.py": ""})
        self.addCleanup(repo.cleanup)
        code, out, _ = run("check", "--repo", str(repo.path), "--quiet", "--", sys.executable, "-m", "tool")
        self.assertEqual(code, 1, out)
        self.assertIn("ignored tool.py", out)

    def test_names_used_by_installed_packages_are_not_secrets(self):
        key = "-----BEGIN PRIVATE KEY-----\nAAAA\n-----END PRIVATE KEY-----\n"
        base = ".venv/Lib/site-packages/"
        files = {base + "certifi/cacert.pem": "-----BEGIN CERTIFICATE-----\nAAAA\n", base + "secrets.pyi": "x: int",
                 base + "credentials/a.py": "x", base + "own.pem": key, base + ".npmrc": "x", "secrets.py": "x"}
        repo = TempRepo(".venv/\n", local=files)
        self.addCleanup(repo.cleanup)
        for content in (True, False):
            guard = SecretGuard(scan_content=content)
            withheld = {f for f in files if guard.reason(f, repo.path / f)}
            self.assertEqual(withheld, {base + "own.pem", base + ".npmrc", "secrets.py"})
            self.assertIsNone(guard.reason(base + "credentials"))
            self.assertIsNotNone(guard.reason("credentials"))

    def test_installed_packages_are_not_searched_for_paths_or_tried_empty(self):
        repo = TempRepo("node_modules/\n", local={"node_modules/a/index.js": "x"})
        self.addCleanup(repo.cleanup)
        repo.write({"node_modules/.cache/x": str(repo.path)})
        _, out, err = run("check", "--repo", str(repo.path), "--", *requires("node_modules/a/index.js"))
        self.assertIn("ignored node_modules [fix: install]", out)
        self.assertNotIn("absolute path", out + err)
        self.assertNotIn("only the folder", err)

    def test_output_that_is_not_utf8(self):
        text = "ex\u00e9cutable \u00e0 l'\u00e9cole"
        for encoding in ("cp850", "cp1252", "utf-8"):
            data = f"plain\n{text}\n".encode(encoding)
            self.assertEqual(_decode(data, "cp1252", "cp850"), f"plain\n{text}\n")

    def test_noise_is_left_out_of_the_error(self):
        lines = ["npm warn Unknown project config", "Error: x", "\u2139 pass 0", "\u2139 duration_ms 12.5"]
        self.assertEqual(excerpt(lines, 5), ["Error: x"])
        self.assertEqual(excerpt(lines[2:], 5), lines[2:])

    def test_a_failed_copy_among_many_is_reported(self):
        repo = TempRepo("node_modules/\n", local=PACKAGES)
        self.addCleanup(repo.cleanup)
        copy2 = shutil.copy2

        def copy(src, dest, **options):
            if str(src).endswith(os.path.join("p07", "index.js")):
                raise PermissionError(13, "denied")
            return copy2(src, dest, **options)
        log, root = TransferLog(), Path(repo.tmp) / "checkout"
        root.mkdir()
        with mock.patch("cloneparity.workspace.shutil.copy2", copy):
            Transfer(repo.path, SecretGuard(), []).copy("node_modules", root, log)
        self.assertEqual(log.unreadable, {"node_modules/p07/index.js": "denied"})
        self.assertEqual(len(contents(root)), len(contents(repo.path / "node_modules")))


if __name__ == "__main__":
    unittest.main()
