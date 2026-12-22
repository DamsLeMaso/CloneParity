"""Policy, proof, reduction and performance acceptance on disposable Git repos."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cloneparity.cli import main
from cloneparity.policy import parse_policy, plan, PolicyError
from cloneparity.experiments import compare_pairs, resource_comparison
from cloneparity.mcp import call_tool


def sample_policy(base="a" * 40):
    return {"schema": 1, "base": base, "full": ["python", "full.py"],
            "protected": ["qa/"], "global_inputs": ["shared/"],
            "components": {
                "core": {"paths": ["src/core/"], "command": ["python", "core.py"]},
                "api": {"paths": ["src/api/"], "depends_on": ["core"], "command": ["python", "api.py"]},
                "ui": {"paths": ["src/ui/"], "depends_on": ["api"], "command": ["python", "ui.py"]},
                "other": {"paths": ["src/other/"], "command": ["python", "other.py"]}}}


def parsed(data=None):
    return parse_policy(json.dumps(data if data is not None else sample_policy()).encode())


class PolicyTests(unittest.TestCase):
    def test_reverse_transitive_selection_and_cycles(self):
        data = sample_policy()
        data["components"]["core"]["depends_on"] = ["ui"]
        policy = parsed(data)
        impact = plan(policy, [("src/core/a.py", "changed")])
        self.assertEqual(impact["scope"], "affected")
        self.assertEqual(impact["affected"], ["api", "core", "ui"])
        self.assertEqual(len(impact["commands"]), 3)

    def test_unknown_deleted_global_or_empty_falls_back_to_full(self):
        policy = parsed()
        for changes, reason in [
                ([("unknown.py", "changed")], "unknown_paths"),
                ([("src/core/old.py", "deleted")], "deleted_paths"),
                ([("shared/config", "changed")], "global_inputs"),
                ([("src/core/X.csproj", "changed")], "global_inputs"),
                ([], "no_affected_components")]:
            with self.subTest(changes=changes):
                impact = plan(policy, changes)
                self.assertEqual(impact["scope"], "full")
                self.assertIn(reason, impact["fallback_reasons"])
                self.assertEqual(impact["commands"], [policy["full"]])

    def test_protected_paths_casefold_and_exact_prefix(self):
        policy = parsed()
        for name in ("QA/x", "src/core/test_file.py", "src/core/FOO.test.ts",
                     "src/core/tests/check", ".github/workflows/test.yml", "package.json"):
            self.assertEqual(plan(policy, [(name, "changed")])["protected"], [name])
        self.assertEqual(plan(policy, [("qabit/file", "changed")])["protected"], [])
        self.assertEqual(plan(policy, [("src/core2/file", "changed")])["unknown"], ["src/core2/file"])

    def test_policy_rejects_duplicate_keys_unsafe_paths_unknown_dependency(self):
        with self.assertRaises(PolicyError):
            parse_policy(b'{"schema":1,"schema":1}')
        for bad in ("../outside", "/absolute", "foo/*", "foo/.git/x", "foo//"):
            data = sample_policy()
            data["protected"] = [bad]
            with self.assertRaises(PolicyError):
                parsed(data)
        data = sample_policy()
        data["components"]["core"]["depends_on"] = ["absent"]
        with self.assertRaises(PolicyError):
            parsed(data)
        data = sample_policy("bad")
        with self.assertRaises(PolicyError):
            parsed(data)

    def test_resource_scope_must_match_and_memory_units_are_bytes(self):
        base = {"cpu_seconds": 1, "peak_memory_bytes": 1000, "scope": "fixture",
                "memory_kind": "rss"}
        candidate = dict(base, peak_memory_bytes=2000)
        data = resource_comparison([(base, candidate)] * 3, 10)
        self.assertEqual(data["status"], "observed_slowdown")
        self.assertEqual(data["memory"]["candidate_median_bytes"], 2000)
        self.assertEqual(resource_comparison([(base, dict(candidate, memory_kind="commit"))], 10)["status"],
                         "inconclusive")
        self.assertEqual(resource_comparison([(base, None)], 10)["status"], "inconclusive")

    def test_performance_classification_is_conservative(self):
        self.assertEqual(compare_pairs([(1, 1.3)] * 5, 10, .1)["status"], "observed_slowdown")
        self.assertEqual(compare_pairs([(1, .7)] * 5, 10, .1)["status"], "observed_speedup")
        self.assertEqual(compare_pairs([(1, 1.01)] * 5, 10, .1)["status"], "within_threshold")
        self.assertEqual(compare_pairs([(1, 1.3), (1, .7)], 10, .1)["status"], "inconclusive")
        self.assertEqual(compare_pairs([(.01, .02)], 10, .1)["status"], "inconclusive")


class AssuranceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "repo"
        self.root.mkdir()
        self.git("init", "-q")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.write("src/core/a.txt", "0")
        self.write("src/api/b.txt", "0")
        self.write("src/other/c.txt", "0")
        self.write("probe.py", "from pathlib import Path\n"
                   "a = Path('src/core/a.txt').read_text()\n"
                   "b = Path('src/api/b.txt').read_text()\n"
                   "if a == b == '1':\n print('fixture regression')\n raise SystemExit(17)\n")
        self.git("add", ".")
        self.git("commit", "-qm", "base")
        self.head = self.git("rev-parse", "HEAD")
        self.policy_path = self.root.parent / "reviewed.json"
        self.policy = sample_policy(self.head)
        self.policy["full"] = [sys.executable, "probe.py"]
        self.policy["protected"].append("probe.py")
        for c in self.policy["components"].values():
            c["command"] = [sys.executable, "probe.py"]
        self.save_policy()

    def save_policy(self):
        self.policy_path.write_text(json.dumps(self.policy), encoding="utf-8")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True).strip()

    def write(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    def invoke(self, action, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main([action, "--repo", str(self.root), *args])
        return code, json.loads(out.getvalue()) if out.getvalue().strip() else {}, err.getvalue()

    def assure_args(self):
        return ("--policy", str(self.policy_path))

    def test_partial_never_full_and_matching_prior_executes_again(self):
        self.write("src/core/a.txt", "1")
        args = self.assure_args()
        code, preview, err = self.invoke("assure", *args, "--plan")
        self.assertEqual(code, 0, err)
        self.assertFalse(preview["executed"])
        pin = ("--expect-policy", preview["policy_sha256"], "--expect-snapshot", preview["snapshot_sha256"])
        code, partial, err = self.invoke("assure", *args, *pin, "--affected")
        self.assertEqual(code, 2, err)
        self.assertEqual(partial["acceptance"], "partial_pass")
        self.assertEqual(len(partial["proofs"]), 1)  # deduplicated tasks
        receipt = self.root.parent / "proof.json"
        code, full, err = self.invoke("assure", *args, *pin, "--report", str(receipt))
        self.assertEqual(code, 0, err)
        self.assertEqual(full["acceptance"], "full_pass")
        code, again, err = self.invoke("assure", *args, *pin, "--prior-report", str(receipt))
        self.assertEqual(code, 0, err)
        self.assertEqual(again["prior_evidence"], "matching_prior_claim_not_revalidated")
        self.assertTrue(again["executed"])
        self.assertTrue(again["source_unchanged"])

    def test_shared_seed_batch_fresh_runs_and_partial_status(self):
        from cloneparity.batch_validation import _private_seed
        self.write("src/core/a.txt", "1")
        # Each run leaves a sentinel: reusing a checkout would fail.
        command = [sys.executable, "-c",
                   "from pathlib import Path; p=Path('sentinel'); assert not p.exists(); "
                   "assert Path('src/core/a.txt').read_text()=='1'; p.write_text('seen')"]
        for name in ("core", "api", "ui"):
            self.policy["components"][name]["command"] = command + [name]
        self.save_policy()
        args = self.assure_args()
        code, preview, err = self.invoke("assure", *args, "--affected", "--jobs", "2", "--plan")
        self.assertEqual(code, 0, err)
        pin = ("--expect-policy", preview["policy_sha256"], "--expect-snapshot", preview["snapshot_sha256"])
        with patch("cloneparity.batch_validation._private_seed", wraps=_private_seed) as seed:
            code, data, err = self.invoke("assure", *args, *pin, "--affected", "--jobs", "2", "--repeat", "2")
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "partial_pass")
            self.assertEqual(data["batch"]["completed_runs"], 6)
            self.assertEqual(data["batch"]["seed_count"], 1)
            self.assertTrue(data["batch"]["cleanup_ok"])
            self.assertTrue(data["source_unchanged"])
            seed.assert_called_once()
        self.assertFalse((self.root / "sentinel").exists())
        self.policy["components"]["api"]["command"] = [sys.executable, "-c", "raise SystemExit(17)"]
        self.save_policy()
        code, preview, err = self.invoke("assure", *args, "--affected", "--jobs", "2", "--plan")
        self.assertEqual(code, 0, err)
        pin = ("--expect-policy", preview["policy_sha256"], "--expect-snapshot", preview["snapshot_sha256"])
        code, data, err = self.invoke("assure", *args, *pin, "--affected", "--jobs", "2")
        self.assertEqual(code, 1, err)
        self.assertEqual(data["acceptance"], "failed")
        self.assertTrue(data["batch"]["cleanup_ok"])

    def test_auto_batch_resources_limit_workers_and_refuse_insufficient_budget(self):
        self.write("src/core/a.txt", "1")
        for name in ("core", "api", "ui"):
            self.policy["components"][name]["command"] = [sys.executable, "probe.py", name]
        self.save_policy()
        args = (*self.assure_args(), "--affected", "--jobs", "auto",
                "--worker-memory-mib", "512", "--memory-budget-mib", "2048",
                "--worker-disk-mib", "512", "--disk-budget-mib", "2048")
        capacity = dict(cpus=8, memory_mib=1024, disk_mib=8192, observed=[])
        with patch("cloneparity.batch_budget.host_capacity", return_value=capacity):
            code, preview, err = self.invoke("assure", *args, "--plan")
            self.assertEqual(code, 0, err)
            self.assertEqual(preview["batch_plan"]["resource_plan"]["jobs"], 2)
            pin = ("--expect-policy", preview["policy_sha256"], "--expect-snapshot", preview["snapshot_sha256"])
            code, data, err = self.invoke("assure", *args, *pin)
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "partial_pass")
            self.assertEqual(data["batch"]["jobs"], 2)
            self.assertEqual(data["batch"]["completed_runs"], 3)
            self.assertTrue(data["batch"]["cleanup_ok"])
        with patch("cloneparity.batch_budget.host_capacity", return_value=dict(capacity, disk_mib=0)), \
                patch("cloneparity.batch_validation.validate_batch") as batch:
            code, data, err = self.invoke("assure", *args, *pin)
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "insufficient_batch_resources")
            self.assertFalse(data["executed"])
            batch.assert_not_called()

    def test_batch_full_fallback_and_stale_policy_never_partial_pass(self):
        from cloneparity.batch_validation import _execute
        self.write("src/core/a.txt", "1")
        self.write("unknown.txt", "unknown")
        args = self.assure_args()
        code, preview, err = self.invoke("assure", *args, "--affected", "--jobs", "2", "--plan")
        self.assertEqual(code, 0, err)
        self.assertFalse(preview["batch_plan"]["enabled"])
        pin = ("--expect-policy", preview["policy_sha256"], "--expect-snapshot", preview["snapshot_sha256"])
        with patch("cloneparity.batch_validation.validate_batch") as batch:
            code, data, err = self.invoke("assure", *args, *pin, "--affected", "--jobs", "2")
            self.assertEqual(code, 0, err)
            self.assertEqual(data["acceptance"], "full_pass")
            batch.assert_not_called()
        (self.root / "unknown.txt").unlink()
        for name in ("core", "api", "ui"):
            self.policy["components"][name]["command"] = [sys.executable, "probe.py", name]
        self.save_policy()
        code, preview, err = self.invoke("assure", *args, "--affected", "--jobs", "1", "--plan")
        self.assertEqual(code, 0, err)
        pin = ("--expect-policy", preview["policy_sha256"], "--expect-snapshot", preview["snapshot_sha256"])
        def mutate(*args, **kwargs):
            result = _execute(*args, **kwargs)
            self.policy_path.write_bytes(self.policy_path.read_bytes() + b"\n")
            return result
        with patch("cloneparity.batch_validation._execute", side_effect=mutate):
            code, data, err = self.invoke("assure", *args, *pin, "--affected", "--jobs", "1")
        self.assertEqual(code, 2, err)
        self.assertEqual(data["acceptance"], "inconclusive")
        self.assertEqual(data["batch"]["completed_runs"], 1)
        self.assertTrue(data["batch"]["cleanup_ok"])

    def test_protected_stale_and_committed_tamper_no_execution(self):
        args = self.assure_args()
        code, before, err = self.invoke("assure", *args, "--plan")
        self.assertEqual(code, 0, err)
        self.write("probe.py", "raise SystemExit(0)\n")
        with patch("cloneparity.assurance.prove") as run:
            code, data, err = self.invoke("assure", *args, "--plan")
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "protected_changes_require_review")
            self.git("add", "probe.py")
            self.git("commit", "-qm", "unapproved harness change")
            code, data, err = self.invoke("assure", *args, "--plan")
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "stale_base")
            run.assert_not_called()

    def test_authenticated_cache_hit_and_input_invalidation(self):
        cache = self.root.parent / "cache"
        cache.mkdir(mode=0o700)
        key = self.root.parent / "key"
        key.write_bytes(bytes(range(32)))
        key.chmod(0o600)
        manifest = self.root.parent / "environment.json"
        manifest.write_text("fixture environment", encoding="utf-8")
        args = self.assure_args()
        self.write("src/core/a.txt", "1")
        code, plan, err = self.invoke("assure", *args, "--plan")
        self.assertEqual(code, 0, err)
        pin = ("--expect-policy", plan["policy_sha256"], "--expect-snapshot", plan["snapshot_sha256"])
        opts = ("--proof-cache", str(cache), "--cache-key-file", str(key),
                "--environment-manifest", str(manifest))
        code, fresh, err = self.invoke("assure", *args, *pin, *opts)
        self.assertEqual(code, 0, err)
        self.assertEqual(fresh["acceptance"], "full_pass")
        self.assertTrue(fresh["proof_cache"]["stored"])
        with patch("cloneparity.assurance.prove") as run:
            code, reused, err = self.invoke("assure", *args, *pin, *opts, "--reuse-proof")
            self.assertEqual(code, 0, err)
            self.assertEqual(reused["acceptance"], "cached_full_pass")
            self.assertFalse(reused["executed"])
            run.assert_not_called()
        with patch("cloneparity.assurance.prove", return_value=({
                "snapshot_sha256": plan["snapshot_sha256"], "snapshot_status": "failed",
                "cleanup_ok": True, "source_unchanged": True, "candidate_runs": [{
                    "status": "failed", "exit_code": 1, "duration_seconds": 0.1}]}, 1)):
            code, failed, err = self.invoke("assure", *args, *pin, *opts)
            self.assertEqual(code, 1, err)
            self.assertEqual(failed["acceptance"], "failed")
        code, retried, err = self.invoke("assure", *args, *pin, *opts, "--reuse-proof")
        self.assertEqual(code, 0, err)
        self.assertTrue(retried["executed"])
        self.assertEqual(retried["proof_cache"]["status"], "miss")
        manifest.write_text("different environment", encoding="utf-8")
        code, fresh, err = self.invoke("assure", *args, *pin, *opts, "--reuse-proof")
        self.assertEqual(code, 0, err)
        self.assertTrue(fresh["executed"])
        self.assertEqual(fresh["proof_cache"]["status"], "different_inputs")
        self.write("probe.py", "raise SystemExit(0)\n")
        code, blocked, err = self.invoke("assure", *args, *opts, "--plan")
        self.assertEqual(code, 2, err)
        self.assertEqual(blocked["acceptance"], "protected_changes_require_review")

    def test_protected_python_audit_explains_but_never_overrides_block(self):
        self.write("probe.py", "def test_fixture():\n assert True\n")
        args = self.assure_args()
        with patch("cloneparity.assurance.prove") as run:
            code, data, err = self.invoke("assure", *args, "--plan")
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "protected_changes_require_review")
            audit = data["harness_audit"]
            self.assertTrue(audit["advisory_only"])
            self.assertEqual(audit["files"][0]["added_constant_truthy_assertions"], 1)
            reply = call_tool("cloneparity_assurance_plan", {"repo": str(self.root),
                                                            "policy": str(self.policy_path)})
            self.assertEqual(reply["structuredContent"]["harness_audit"], audit)
            run.assert_not_called()

    def test_stale_policy_snapshot_and_mcp_preview(self):
        args = self.assure_args()
        code, before, err = self.invoke("assure", *args, "--plan")
        self.assertEqual(code, 0, err)
        with patch("cloneparity.assurance.prove") as run:
            mcp = call_tool("cloneparity_assurance_plan", {"repo": str(self.root), "policy": str(self.policy_path)})
            self.assertFalse(mcp["structuredContent"]["executed"])
            self.write("src/core/a.txt", "1")
            pin = ("--expect-policy", before["policy_sha256"], "--expect-snapshot", before["snapshot_sha256"])
            code, data, err = self.invoke("assure", *args, *pin)
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "stale_snapshot")
            self.policy["global_inputs"].append("another/")
            self.save_policy()
            code, data, err = self.invoke("assure", *args, *pin)
            self.assertEqual(code, 2, err)
            self.assertEqual(data["acceptance"], "stale_policy")
            run.assert_not_called()

    def test_hunt_pair_interaction_and_budget(self):
        self.write("src/core/a.txt", "1")
        self.write("src/api/b.txt", "1")
        self.write("src/other/c.txt", "noise")
        code, preview, err = self.invoke("hunt", "--plan")
        self.assertEqual(code, 0, err)
        before = self.git("status", "--porcelain")
        pin = ("--expect-snapshot", preview["snapshot_sha256"], "--repeat", "1")
        cmd = ("--", sys.executable, "probe.py")
        code, data, err = self.invoke("hunt", *pin, "--max-experiments", "4", *cmd)
        self.assertEqual(code, 2, err)
        self.assertIsNone(data["minimal_paths"])
        self.assertLessEqual(len(data["runs"]), 4)
        code, data, err = self.invoke("hunt", *pin, "--max-experiments", "20",
                                      "--failure-contains", "fixture regression", *cmd)
        self.assertEqual(code, 0, err)
        self.assertEqual(data["status"], "confirmed_1_minimal")
        self.assertEqual(data["minimal_paths"], ["src/api/b.txt", "src/core/a.txt"])
        self.assertTrue(data["cleanup_ok"])
        self.assertTrue(data["source_unchanged"])
        self.assertEqual(self.git("status", "--porcelain"), before)

    def test_perf_actual_command_samples_and_setup_excluded(self):
        self.write("src/core/a.txt", "1")
        code, preview, err = self.invoke("perf", "--plan")
        self.assertEqual(code, 0, err)
        code, data, err = self.invoke("perf", "--expect-snapshot", preview["snapshot_sha256"],
                                      "--pairs", "3", "--warmup", "1", "--min-seconds", ".001",
                                      "--", sys.executable, "-c", "import time; time.sleep(.02)")
        self.assertIn(code, (0, 1, 2), err)
        self.assertEqual(len(data["pairs_seconds"]), 3)
        self.assertEqual(len(data["runs"]), 8)
        self.assertTrue(data["cleanup_ok"])
        self.assertTrue(data["source_unchanged"])
        self.assertEqual([x["label"] for x in data["runs"][:4]],
                         ["warmup_head", "warmup_candidate", "candidate", "head"])


if __name__ == "__main__":
    unittest.main()
