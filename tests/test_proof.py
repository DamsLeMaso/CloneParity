"""Real Git repositories exercise working-snapshot proof and fail-closed paths."""
from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.cli import main


class ProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.write(".gitignore", "local.cache\n")
        self.write("probe.py", "raise SystemExit(1)\n")
        self.write("old.txt", "remove me\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")

    def tearDown(self):
        self.temp.cleanup()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def write(self, name, data):
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(data, encoding="utf-8")

    def invoke(self, *args, command=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["prove", "--repo", str(self.root), "--json", *args, "--",
                         *(command or [sys.executable, "probe.py"])])
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}, err.getvalue()

    def good_candidate(self):
        self.write("probe.py", "from pathlib import Path\n"
                   "assert Path('new.txt').read_text() == 'new'\n"
                   "assert not Path('old.txt').exists()\n"
                   "assert not Path('local.cache').exists()\n")
        self.write("new.txt", "new")
        self.write("local.cache", "ignored")
        (self.root / "old.txt").unlink()
        self.git("add", "probe.py", "old.txt")
        # Capture final working bytes, not just staged bytes.
        self.write("probe.py", (self.root / "probe.py").read_text() + "raise SystemExit(0)\n")

    def test_cleanup_failure_cannot_return_pass(self):
        from unittest.mock import patch
        from cloneparity.gitutil import remove_tree
        self.good_candidate()
        def remove_and_report_failure(path):
            result = remove_tree(path)
            return False if path.name.startswith("cp-proof-") else result
        with patch("cloneparity.proof.remove_tree", side_effect=remove_and_report_failure):
            code, data, err = self.invoke()
        self.assertEqual(code, 2, err)
        self.assertFalse(data["cleanup_ok"])
        self.assertEqual(data["snapshot_status"], "inconclusive")

    def test_candidate_fix_and_source_unchanged(self):
        self.good_candidate()
        before = (self.git("rev-parse", "HEAD"), self.git("ls-files", "--stage"),
                  self.git("status", "--porcelain", "--ignored"))
        code, data, err = self.invoke("--against-head", "--repeat", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["comparison"], "observed_improvement")
        self.assertTrue(data["source_unchanged"])
        self.assertEqual(len(data["candidate_runs"]), 2)
        self.assertEqual(len(data["head_runs"]), 2)
        self.assertNotIn("local.cache", [x["path"] for x in data["captured_files"]])
        self.assertEqual({x["path"] for x in data["captured_files"]}, {"probe.py", "old.txt", "new.txt"})
        self.assertEqual(before, (self.git("rev-parse", "HEAD"), self.git("ls-files", "--stage"),
                                  self.git("status", "--porcelain", "--ignored")))
        self.assertEqual((self.root / "local.cache").read_text(), "ignored")

    def test_linked_worktree_source(self):
        other = self.root.parent / "other worktree"
        self.git("worktree", "add", "--detach", str(other), "HEAD")
        original = self.root
        try:
            self.root = other
            self.write("probe.py", "raise SystemExit(0)\n")
            code, data, err = self.invoke("--against-head")
            self.assertEqual(code, 0, err)
            self.assertEqual(data["comparison"], "observed_improvement")
            self.assertTrue(data["source_unchanged"])
        finally:
            self.root = original
            self.git("worktree", "remove", "--force", str(other))

    def test_regression_detected(self):
        self.write("probe.py", "raise SystemExit(0)\n")
        self.git("add", "probe.py")
        self.git("commit", "-qm", "working")
        self.write("probe.py", "raise SystemExit(1)\n")
        code, data, err = self.invoke("--against-head")
        self.assertEqual(code, 1, err)
        self.assertEqual(data["comparison"], "observed_regression")

    def test_failed_setup_is_inconclusive_not_code_improvement(self):
        self.write("setup_probe.py", "raise SystemExit(1)\n")
        self.git("add", "setup_probe.py")
        self.git("commit", "-qm", "broken setup")
        self.write("setup_probe.py", "raise SystemExit(0)\n")
        self.write("probe.py", "raise SystemExit(0)\n")
        argv = [sys.executable, "setup_probe.py"]
        setup = subprocess.list2cmdline(argv) if os.name == "nt" else shlex.join(argv)
        code, data, err = self.invoke("--against-head", "--setup", setup)
        self.assertEqual(code, 2, err)
        self.assertEqual(data["comparison"], "inconclusive")
        self.assertEqual(data["candidate_runs"][0]["status"], "passed")
        self.assertEqual(data["head_runs"][0]["status"], "inconclusive")
        self.assertEqual(data["head_runs"][0]["phase"], "setup")

    def test_failed_candidate_setup_is_inconclusive(self):
        code, data, err = self.invoke("--setup", "exit 1")
        self.assertEqual(code, 2, err)
        self.assertEqual(data["snapshot_status"], "inconclusive")
        self.assertEqual(data["candidate_runs"][0]["phase"], "setup")

    def test_timing_separates_checkout_and_execution(self):
        self.good_candidate()
        code, data, err = self.invoke("--against-head")
        self.assertEqual(code, 0, err)
        timings = data["timing_seconds"]
        self.assertEqual(set(timings), {"capture", "seed", "checkout", "overlay",
                                       "execution", "revalidation", "reuse_check", "cleanup", "total"})
        self.assertTrue(all(value >= 0 for value in timings.values()))
        self.assertGreater(timings["checkout"], 0)
        self.assertGreater(timings["execution"], 0)
        self.assertLessEqual(sum(value for key, value in timings.items() if key != "total"),
                             timings["total"] + 0.001)
        code, plan, err = self.invoke("--plan")
        self.assertEqual(code, 0, err)
        self.assertEqual(plan["timing_seconds"]["execution"], 0)
        self.assertEqual(plan["timing_seconds"]["checkout"], 0)

    def test_reuse_unchanged_checkout_separately_for_candidate_and_head(self):
        self.good_candidate()
        code, data, err = self.invoke("--against-head", "--repeat", "2", "--reuse-checkout")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["comparison"], "observed_improvement")
        self.assertEqual(data["checkout_reuse"],
                         {"enabled": True, "created": 2, "reused": 2, "rejected": 0})
        for group in ("candidate_runs", "head_runs"):
            self.assertEqual([x["checkout_reused"] for x in data[group]], [False, True])
        self.assertTrue(data["cleanup_ok"])
        self.assertTrue(data["source_unchanged"])

    def test_reuse_rejects_ignored_output_and_git_metadata_changes(self):
        for script in (
            "from pathlib import Path; p=Path('local.cache'); "
            "assert not p.exists(); p.write_text('contamination')",
            "from pathlib import Path; p=Path('.git/info/proof-marker'); "
            "assert not p.exists(); p.write_text('contamination')",
            "from pathlib import Path; import os; p=Path('old.txt'); "
            "s=p.stat(); assert p.read_text()=='remove me\\n'; "
            "p.write_text('changed!!'); os.utime(p, ns=(s.st_atime_ns,s.st_mtime_ns))",
        ):
            with self.subTest(script=script):
                code, data, err = self.invoke("--repeat", "2", "--reuse-checkout",
                                              command=[sys.executable, "-c", script])
                self.assertEqual(code, 0, err)
                self.assertEqual(data["checkout_reuse"],
                                 {"enabled": True, "created": 2, "reused": 0, "rejected": 1})
                self.assertTrue(data["cleanup_ok"])

    def test_default_does_not_reuse(self):
        self.good_candidate()
        code, data, err = self.invoke("--repeat", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["checkout_reuse"],
                         {"enabled": False, "created": 2, "reused": 0, "rejected": 0})
        self.assertEqual(data["checkout_creation"]["object_copy"], 2)
        self.assertTrue(data["cleanup_ok"])

    def test_explicit_transport_checkout(self):
        self.good_candidate()
        code, data, err = self.invoke("--transport-checkout", "--against-head", "--repeat", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["comparison"], "observed_improvement")
        self.assertEqual(data["checkout_creation"]["transport"], 4)
        self.assertEqual(data["checkout_reuse"]["reused"], 0)
        self.assertTrue(data["cleanup_ok"])

    def test_private_seed_does_not_fetch_identical_head_twice(self):
        from unittest.mock import patch
        from cloneparity.proof import _private_seed
        from cloneparity.gitutil import git
        work = self.root.parent / "seed-work"
        work.mkdir()
        head = self.git("rev-parse", "HEAD")
        with patch("cloneparity.proof.git", wraps=git) as calls:
            seed = _private_seed(self.root, work, head)
        self.assertFalse(any(c.args[0][0] == "fetch" for c in calls.call_args_list))
        self.assertEqual(git(["rev-parse", "refs/heads/cloneparity-proof"], seed).strip(), head)
        self.assertEqual(git(["remote"], seed).strip(), "")

    def test_reuse_fingerprint_refuses_link_and_byte_budget(self):
        from unittest.mock import patch
        from cloneparity.proof import _reuse_fingerprint
        tree = self.root.parent / "fingerprint"
        tree.mkdir()
        (tree / "a").write_bytes(b"abc")
        self.assertIsNotNone(_reuse_fingerprint(tree))
        with patch("cloneparity.proof.REUSE_MAX_BYTES", 2):
            self.assertIsNone(_reuse_fingerprint(tree))
        try:
            os.link(tree / "a", tree / "b")
        except OSError:
            self.skipTest("hardlinks unavailable")
        self.assertIsNone(_reuse_fingerprint(tree))

    def test_copy_objects_preserves_shallow_history_and_independent_objects(self):
        from cloneparity.proof import _copy_checkout_objects, _private_seed
        from cloneparity.gitutil import git
        from unittest.mock import patch
        self.write("old.txt", "second version")
        self.git("add", "old.txt")
        self.git("commit", "-qm", "second")
        self.git("tag", "-a", "v2", "-m", "version two")
        self.git("tag", "lightweight")
        head = self.git("rev-parse", "HEAD")
        # Simulate Windows text-mode newline conversion on all CI platforms.
        # Calling the copy primitive directly also exposes the underlying Git
        # exception instead of masking it behind the transport fallback.
        def windows_stdin(args, cwd, **kwargs):
            if kwargs.get("input") is not None:
                kwargs["input"] = kwargs["input"].replace("\n", "\r\n")
            return git(args, cwd, **kwargs)
        for shallow in (False, True):
            with self.subTest(shallow=shallow):
                work = self.root.parent / ("shallow" if shallow else "full")
                work.mkdir()
                source = self.root
                if shallow:
                    source = work / "source"
                    subprocess.check_call(["git", "clone", "--quiet", "--depth=1",
                                           "--no-local", str(self.root), str(source)])
                seed = _private_seed(source, work, head)
                a, b = work / "a", work / "b"
                for dest in (a, b):
                    with patch("cloneparity.proof.git", side_effect=windows_stdin):
                        _copy_checkout_objects(seed, dest, head)
                    def at(*args):
                        return subprocess.check_output(["git", *args], cwd=dest, text=True).strip()
                    self.assertEqual(at("status", "--porcelain"), "")
                    self.assertEqual(at("rev-parse", "HEAD"), head)
                    self.assertEqual(at("rev-parse", "--is-shallow-repository"), str(shallow).lower())
                    self.assertEqual(len(at("log", "--format=%H").splitlines()), 1 if shallow else 2)
                    self.assertEqual(at("remote"), "")
                    self.assertEqual(at("describe", "--exact-match"), "v2")
                    self.assertEqual(at("cat-file", "-t", "refs/tags/v2"), "tag")
                    self.assertEqual(at("rev-parse", "refs/tags/lightweight"), head)
                    self.assertFalse((dest / ".git/objects/info/alternates").exists())
                for obj in (a / ".git/objects").rglob("*"):
                    if obj.is_file():
                        relative = obj.relative_to(a / ".git/objects")
                        for peer in (seed / "objects" / relative, b / ".git/objects" / relative):
                            if peer.exists():
                                self.assertFalse(os.path.samefile(obj, peer))
                # Changing one experiment's Git store cannot corrupt the next.
                from cloneparity.gitutil import remove_tree
                self.assertTrue(remove_tree(a / ".git/objects"))
                self.assertEqual(subprocess.check_output(
                    ["git", "cat-file", "-t", head], cwd=b, text=True).strip(), "commit")
                self.assertEqual(subprocess.check_output(
                    ["git", "cat-file", "-t", head], cwd=seed, text=True).strip(), "commit")

    def test_copy_objects_proof_and_fallback(self):
        from unittest.mock import patch
        self.good_candidate()
        code, data, err = self.invoke("--copy-objects", "--against-head", "--repeat", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["comparison"], "observed_improvement")
        self.assertEqual(data["checkout_creation"]["object_copy"], 4)
        self.assertEqual(data["checkout_reuse"]["reused"], 0)
        self.assertTrue(data["cleanup_ok"])
        with patch("cloneparity.proof._copy_checkout_objects", side_effect=ValueError("fixture")):
            code, data, err = self.invoke("--copy-objects")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["checkout_creation"]["transport_fallback"], 1)
        self.assertTrue(data["cleanup_ok"])

    def test_reuse_time_budget_falls_back_to_fresh_checkouts(self):
        from unittest.mock import patch
        from cloneparity.proof import _reuse_fingerprint
        reasons = []
        self.assertIsNone(_reuse_fingerprint(self.root, reasons, 0))
        self.assertEqual(reasons, ["reuse time budget exceeded"])
        self.good_candidate()
        with patch("cloneparity.proof.REUSE_TOTAL_SECONDS", 0):
            code, data, err = self.invoke("--copy-objects", "--reuse-checkout",
                                          "--against-head", "--repeat", "2")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["comparison"], "observed_improvement")
        self.assertEqual(data["checkout_reuse"]["created"], 4)
        self.assertEqual(data["checkout_reuse"]["reused"], 0)
        self.assertIn("reuse time budget exceeded", data["reuse_rejections"])
        self.assertTrue(data["cleanup_ok"])

    def test_plan_never_runs_and_fingerprint_changes(self):
        self.write("new.txt", "first")
        code, a, err = self.invoke("--plan", command=[sys.executable, "-c", "raise SystemExit(99)"])
        self.assertEqual(code, 0, err)
        self.assertEqual(a["snapshot_status"], "planned")
        self.assertFalse(a["candidate_runs"])
        self.write("new.txt", "other")
        code, b, err = self.invoke("--plan")
        self.assertEqual(code, 0, err)
        self.assertNotEqual(a["snapshot_sha256"], b["snapshot_sha256"])

    def test_stale_evidence_refused_without_running(self):
        self.write("new.txt", "first")
        code, old, err = self.invoke("--plan")
        self.assertEqual(code, 0, err)
        code, same, err = self.invoke("--plan", "--expect-snapshot", old["snapshot_sha256"])
        self.assertEqual(code, 0, err)
        self.assertTrue(same["expected_snapshot_matches"])
        self.write("new.txt", "changed")
        code, stale, err = self.invoke("--expect-snapshot", old["snapshot_sha256"],
                                       command=[sys.executable, "-c", "raise SystemExit(99)"])
        self.assertEqual(code, 2, err)
        self.assertEqual(stale["snapshot_status"], "stale_evidence")
        self.assertFalse(stale["candidate_runs"])

    def test_ignored_state_not_copied(self):
        self.write("local.cache", "available only in source")
        self.write("probe.py", "from pathlib import Path\n"
                   "raise SystemExit(0 if Path('local.cache').exists() else 1)\n")
        code, data, err = self.invoke()
        self.assertEqual(code, 1, err)
        self.assertEqual(data["snapshot_status"], "failed")

    def test_secret_name_refused(self):
        self.write(".env", "fixture")
        self.git("add", "-f", ".env")
        code, _, err = self.invoke("--plan")
        self.assertEqual(code, 4)
        self.assertIn("possible secret", err)

    def test_symlink_refused(self):
        try:
            (self.root / "link.txt").symlink_to(self.root / "probe.py")
        except OSError:
            self.skipTest("symlinks unavailable")
        code, _, err = self.invoke("--plan")
        self.assertEqual(code, 4)
        self.assertIn("symlink or junction", err)

    def test_assume_unchanged_refused(self):
        self.git("update-index", "--assume-unchanged", "probe.py")
        code, _, err = self.invoke("--plan")
        self.assertEqual(code, 4)
        self.assertIn("assume-unchanged", err)

    def test_byte_budget_refused(self):
        (self.root / "large.bin").write_bytes(b"x" * (1024 * 1024 + 1))
        code, _, err = self.invoke("--plan", "--max-mib", "1")
        self.assertEqual(code, 4)
        self.assertIn("byte limit", err)

    def test_source_change_invalidates_proof(self):
        self.write("probe.py", "raise SystemExit(0)\n")
        source = self.root / "probe.py"
        command = [sys.executable, "-c",
                   "from pathlib import Path; Path(" + repr(str(source)) +
                   ").write_text('raise SystemExit(1)\\n')"]
        code, data, err = self.invoke(command=command)
        self.assertEqual(code, 2, err)
        self.assertEqual(data["snapshot_status"], "source_changed")
        self.assertFalse(data["source_unchanged"])

    def test_report_and_timeout(self):
        self.good_candidate()
        target = self.root.parent / "report.json"
        code, data, err = self.invoke("--report", str(target))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(target.read_text())["snapshot_sha256"], data["snapshot_sha256"])
        code, data, err = self.invoke("--timeout", "0.1",
                                     command=[sys.executable, "-c", "import time; time.sleep(2)"])
        self.assertEqual(code, 2, err)
        self.assertTrue(data["candidate_runs"][0]["timed_out"])


if __name__ == "__main__":
    unittest.main()
