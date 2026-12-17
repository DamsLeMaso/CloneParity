import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from cloneparity.cli import main
from cloneparity.commit_delta import parse_delta, committed_delta, DeltaError


class CommitGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        (self.root / "probe.py").write_text("from pathlib import Path\nassert Path('app.txt').read_text() == 'ok'\n")
        (self.root / "app.txt").write_text("ok")
        self.commit("base")
        self.base = self.git("rev-parse", "HEAD")
        self.policy = self.root.parent / "policy.json"
        self.policy.write_text(json.dumps({"schema": 1, "base": self.base, "full": [sys.executable, "probe.py"],
                                           "components": {}, "protected": ["probe.py"]}))
        self.pin = hashlib.sha256(self.policy.read_bytes()).hexdigest()

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def commit(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)
        return self.git("rev-parse", "HEAD")

    def invoke(self, candidate, *args, pin=None):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["commit-gate", "--repo", str(self.root), "--candidate", candidate,
                         "--policy", str(self.policy), "--expect-policy", pin or self.pin, *args])
        return code, json.loads(out.getvalue()) if out.getvalue() else {}, err.getvalue()

    def test_pass_and_fail_committed_candidates(self):
        (self.root / "other.txt").write_text("new")
        good = self.commit("good")
        code, data, err = self.invoke(good, "--subject", "repo:fixture", "--run-id", "ci:42")
        self.assertEqual(code, 0, err)
        self.assertEqual(data["status"], "full_pass")
        self.assertEqual(data["repository"], "repo:fixture")
        self.assertEqual(data["run_id"], "ci:42")
        from cloneparity.attestation import pins, statement
        from cloneparity import __version__
        expected = pins("repo:fixture", self.base, good, self.pin, "ci:42", __version__)
        signed_payload = statement(json.dumps(data).encode(), expected, 100)
        self.assertEqual(signed_payload["predicate"]["candidate"], good)
        self.assertTrue(data["executed"] and data["cleanup_ok"] and data["source_unchanged"])
        (self.root / "app.txt").write_text("bad")
        bad = self.commit("bad")
        code, data, err = self.invoke(bad)
        self.assertEqual(code, 1, err)
        self.assertEqual(data["status"], "failed")

    def test_committed_harness_rename_refused(self):
        self.git("mv", "probe.py", "other.py")
        head = self.commit("rename protected test")
        with patch("cloneparity.commit_gate.prove") as run:
            code, data, err = self.invoke(head)
            self.assertEqual(code, 2, err)
            self.assertEqual(data["status"], "protected_changes_require_review")
            self.assertIn("probe.py", data["protected_paths"])
            run.assert_not_called()

    def test_dirty_stale_plan_and_policy_pin(self):
        with patch("cloneparity.commit_gate.prove") as run:
            self.assertEqual(self.invoke(self.base, "--plan")[1]["status"], "planned")
            self.assertEqual(self.invoke(self.base, "--plan")[0], 2)
            self.assertEqual(self.invoke("a"*40)[1]["status"], "stale_candidate")
            self.assertEqual(self.invoke(self.base, pin="0"*64)[1]["status"], "stale_policy")
            (self.root / "new.txt").write_text("uncommitted")
            self.assertEqual(self.invoke(self.base)[1]["status"], "dirty_checkout")
            run.assert_not_called()

    def test_divergence_and_replacement_ref(self):
        (self.root / "new.txt").write_text("committed")
        head = self.commit("candidate")
        self.git("checkout", "--detach", self.base)
        (self.root / "diverged.txt").write_text("different branch")
        diverged = self.commit("diverged")
        with self.assertRaises(DeltaError):
            committed_delta(self.root, os.environ, head, diverged)
        self.git("replace", self.base, head)
        with self.assertRaises(DeltaError):
            committed_delta(self.root, os.environ, self.base, head)

    def test_build_inputs_require_review_even_without_explicit_protection(self):
        (self.root / "App.csproj").write_text("<Project/>")
        head = self.commit("change build input")
        with patch("cloneparity.commit_gate.prove") as run:
            code, data, err = self.invoke(head)
            self.assertEqual(code, 2, err)
            self.assertEqual(data["status"], "protected_changes_require_review")
            self.assertIn("App.csproj", data["protected_paths"])
            run.assert_not_called()

    def test_policy_change_during_proof_refuses_acceptance(self):
        from cloneparity.proof import prove
        def mutate(*args, **kwargs):
            result = prove(*args, **kwargs)
            self.policy.write_bytes(self.policy.read_bytes() + b"\n")
            return result
        with patch("cloneparity.commit_gate.prove", side_effect=mutate):
            code, data, err = self.invoke(self.base)
        self.assertEqual(code, 2, err)
        self.assertEqual(data["status"], "stale_or_incomplete_evidence")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux executor")
    def test_executor_policy_never_executes_host_command_or_setup(self):
        data = json.loads(self.policy.read_text())
        data["executor"] = {"kind": "docker-linux", "image": "python@sha256:" + "a"*64,
                            "docker_path": sys.executable, "memory_mib": 512,
                            "work_mib": 128, "cpus": 1, "pids": 64}
        self.policy.write_text(json.dumps(data))
        pin = hashlib.sha256(self.policy.read_bytes()).hexdigest()
        with patch("cloneparity.commit_gate.prove") as run:
            from cloneparity.proof import _capture
            from cloneparity.experiments import LIMIT
            snap = _capture(self.root, LIMIT)
            run.return_value = ({"source_head": self.base, "snapshot_sha256": snap.fingerprint,
                                 "cleanup_ok": True, "source_unchanged": True, "candidate_runs": [
                                 {"status": "failed", "phase": "command", "exit_code": 125,
                                  "duration_seconds": .1}]}, 1)
            code, result, err = self.invoke(self.base, pin=pin)
            self.assertEqual(code, 2, err)
            self.assertEqual(result["status"], "executor_inconclusive")
            self.assertEqual(result["execution_boundary"], "docker-linux")
            options, argv, setup = run.call_args.args
            self.assertEqual(argv[1], "-I")
            self.assertTrue(argv[2].endswith("oci_executor.py"))
            self.assertEqual(argv[-2:], data["full"])
            self.assertIsNone(setup)
            self.assertGreater(options.timeout, 600)
        from cloneparity.policy import parse_policy, PolicyError
        with self.assertRaises(PolicyError):
            parse_policy(json.dumps(dict(data, setup="echo must not run")).encode())
        out, err = StringIO(), StringIO()
        with patch("cloneparity.assurance.prove") as run, redirect_stdout(out), redirect_stderr(err):
            code = main(["assure", "--repo", str(self.root), "--policy", str(self.policy), "--plan"])
            self.assertEqual(code, 4)
            run.assert_not_called()

    def test_raw_delta_modes_and_paths(self):
        row = b":100644 100755 " + b"a"*40 + b" " + b"b"*40 + b" M\0path with spaces\0"
        self.assertEqual(parse_delta(row), [("path with spaces", "changed")])
        for bad in (row[:-1], row.replace(b"100755", b"120000"),
                    row.replace(b"path with spaces", b"../outside"), row+row):
            with self.assertRaises(DeltaError):
                parse_delta(bad)
