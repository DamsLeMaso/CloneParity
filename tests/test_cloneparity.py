from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity import engine  # noqa: E402
from cloneparity.cli import main  # noqa: E402
from cloneparity.engine import Analyzer, Options, analyze  # noqa: E402
from cloneparity.reduce import ddmin  # noqa: E402
from cloneparity.report import to_json, to_markdown  # noqa: E402
from cloneparity.secretscan import is_secret  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import TempRepo, requires  # noqa: E402

DEMO_LOCAL = {"local/a.txt": "a", "local/b.txt": "b", "local/noise.txt": "noise"}


class PureLogicTests(unittest.TestCase):
    def test_secret_detection(self):
        for path in [".env", "config/.env.local", "certs/server.pem", "id_ed25519", ".npmrc",
                     "deploy/secrets.yaml", "home/.aws"]:
            self.assertTrue(is_secret(path), path)
        for path in [".env.example", "config.json", "README.md", "keyboard.txt", "src/main.py"]:
            self.assertFalse(is_secret(path), path)

    def test_ddmin_finds_minimal_pair(self):
        calls = []

        def passes(subset):
            calls.append(list(subset))
            return {3, 6} <= set(subset)

        self.assertEqual(sorted(ddmin(list(range(8)), passes)), [3, 6])
        self.assertLess(len(calls), 40)

    def test_ddmin_single_and_all(self):
        self.assertEqual(ddmin(list("abcdef"), lambda s: "d" in s), ["d"])
        self.assertEqual(ddmin(list("abc"), lambda s: set(s) == set("abc")), list("abc"))


class RepoTests(unittest.TestCase):
    def setUp(self):
        self.repos = []

    def tearDown(self):
        for repo in self.repos:
            repo.cleanup()

    def make(self, *args, **kwargs) -> TempRepo:
        repo = TempRepo(*args, **kwargs)
        self.repos.append(repo)
        return repo

    def test_discover_separates_candidates_secrets_and_caches(self):
        repo = self.make("local/\n.env\n__pycache__/\n", local={
            **DEMO_LOCAL, ".env": "TOKEN=x", "__pycache__/m.pyc": "x"})
        cands, secrets, excluded = Analyzer(repo.path, Options(command="")).discover()
        self.assertEqual(cands, ["local"])
        self.assertEqual(secrets, [".env"])
        self.assertEqual(excluded, ["__pycache__"])

    def test_parity_when_clone_is_self_sufficient(self):
        repo = self.make("local/\n", tracked={"src/app.txt": "x"}, local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("src/app.txt")))
        self.assertEqual(result.status, engine.PARITY)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.causes, [])

    def test_finds_exactly_the_required_files(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("local/a.txt", "local/b.txt")))
        self.assertEqual(result.status, engine.BROKEN)
        self.assertEqual(result.causes, ["local/a.txt", "local/b.txt"])
        self.assertTrue(result.confirmed)
        self.assertEqual(result.exit_code, 1)

    def test_top_level_files_without_refinement(self):
        repo = self.make("*.local\n", local={"a.local": "1", "b.local": "2", "c.local": "3"})
        result = analyze(repo.path, Options(command=requires("b.local"), refine=False,
                                            skip_baseline=True))
        self.assertEqual(result.causes, ["b.local"])
        self.assertTrue(result.confirmed)

    def test_secrets_are_never_copied(self):
        repo = self.make(".env\n", local={".env": "TOKEN=x"})
        result = analyze(repo.path, Options(command=requires(".env")))
        self.assertEqual(result.status, engine.INCONCLUSIVE)
        self.assertEqual(result.skipped_secrets, [".env"])
        self.assertIn("--allow-secrets", result.message)
        allowed = analyze(repo.path, Options(command=requires(".env"), allow_secrets=True))
        self.assertEqual(allowed.causes, [".env"])

    def test_secrets_inside_ignored_directory_are_filtered(self):
        repo = self.make("local/\n", local={"local/a.txt": "a", "local/server.pem": "k"})
        result = analyze(repo.path, Options(command=requires("local/a.txt", "local/server.pem")))
        self.assertEqual(result.status, engine.INCONCLUSIVE)
        self.assertIn("local/server.pem", result.skipped_secrets)

    def test_baseline_failure_stops_early(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("does/not/exist")))
        self.assertEqual(result.status, engine.BASELINE_FAILED)
        self.assertEqual(len(result.experiments), 1)

    def test_cli_writes_json_and_markdown_reports(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        out = Path(tempfile.mkdtemp(dir=repo.tmp))
        argv = ["check", "--repo", str(repo.path), "--json", str(out / "r.json"),
                "--markdown", str(out / "r.md"), "--quiet", "--",
                *requires("local/a.txt", "local/b.txt")]
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = main(argv)
        self.assertEqual(code, 1)
        data = json.loads((out / "r.json").read_text(encoding="utf-8"))
        self.assertEqual(data["causes"], ["local/a.txt", "local/b.txt"])
        self.assertTrue(data["confirmed"])
        markdown = (out / "r.md").read_text(encoding="utf-8")
        self.assertIn("Fresh clone is broken", markdown)
        self.assertIn("`local/b.txt`", markdown)

    def test_budget_exhaustion_is_inconclusive(self):
        repo = self.make("local/\n", local=DEMO_LOCAL)
        result = analyze(repo.path, Options(command=requires("local/a.txt"), max_experiments=2))
        self.assertEqual(result.status, engine.INCONCLUSIVE)
        self.assertIn("budget", result.message)
        self.assertTrue(to_json(result))
        self.assertIn("Inconclusive", to_markdown(result))


if __name__ == "__main__":
    unittest.main()
