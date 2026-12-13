from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity.process import run_command  # noqa: E402
from cloneparity.recommend import recommend  # noqa: E402
from cloneparity.reduce import ddmin  # noqa: E402
from cloneparity.secretscan import is_secret_name, redact, scan_bytes  # noqa: E402
from cloneparity.workspace import safe_rel  # noqa: E402

FAKE_GH = "ghp_" + "A1b2C3d4" * 5
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
        return str(pid) in out
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class SecretTests(unittest.TestCase):
    def test_names(self):
        for path in [".env", "config/.env.local", "certs/server.pem", "id_ed25519", ".npmrc",
                     "deploy/secrets.yaml", "home/.aws", "prod.tfvars", "client_secret_123.json"]:
            self.assertTrue(is_secret_name(path), path)
        for path in [".env.example", "config.json", "README.md", "keyboard.txt", "src/main.py",
                     "secrets.yaml.example"]:
            self.assertFalse(is_secret_name(path), path)

    def test_content(self):
        self.assertEqual(scan_bytes(f"token = {FAKE_GH}\n".encode()), "github-token")
        self.assertEqual(scan_bytes(b"-----BEGIN OPENSSH PRIVATE KEY-----\nabc"), "private-key")
        self.assertEqual(scan_bytes(f"aws={FAKE_AWS}".encode()), "aws-access-key")
        self.assertEqual(scan_bytes(b"db:\n  password: Sup3rS3cretValue\n"), "assignment")
        self.assertEqual(scan_bytes(b"postgres://app:hunter2hunter2@db/app"), "url-credentials")
        self.assertIsNone(scan_bytes(b"password: <set me>\nkeyboard layout\n"))
        self.assertIsNone(scan_bytes(b"\0\1\2 binary " + FAKE_GH.encode()))

    def test_redact(self):
        text = f"using {FAKE_GH} and password=Sup3rS3cretValue and value LOCALSECRET99"
        out = redact(text, ["LOCALSECRET99"])
        self.assertNotIn(FAKE_GH, out)
        self.assertNotIn("Sup3rS3cretValue", out)
        self.assertNotIn("LOCALSECRET99", out)
        self.assertIn("password=[REDACTED]", out)


class PathTests(unittest.TestCase):
    def test_safe_rel(self):
        self.assertEqual(safe_rel("a/b.txt"), "a/b.txt")
        for bad in ["../x", "a/../../x", "/etc/passwd", "C:/x", "a\\b", ""]:
            with self.assertRaises(ValueError, msg=bad):
                safe_rel(bad)


class DdminTests(unittest.TestCase):
    def test_minimal_pair(self):
        calls = []

        def passes(subset):
            calls.append(list(subset))
            return {3, 6} <= set(subset)

        self.assertEqual(sorted(ddmin(list(range(8)), passes)), [3, 6])
        self.assertLess(len(calls), 40)

    def test_single_all_and_or(self):
        self.assertEqual(ddmin(list("abcdef"), lambda s: "d" in s), ["d"])
        self.assertEqual(ddmin(list("abc"), lambda s: set(s) == set("abc")), list("abc"))
        result = ddmin(list("abcdef"), lambda s: "b" in s or "e" in s)
        self.assertEqual(len(result), 1)
        self.assertIn(result[0], "be")

    def test_nested_and_or(self):
        # needs x AND (y OR z)
        result = ddmin(list("wxyzv"), lambda s: "x" in s and ("y" in s or "z" in s))
        self.assertEqual(len(result), 2)
        self.assertIn("x", result)


class RecommendTests(unittest.TestCase):
    def test_kinds(self):
        self.assertIn("npm ci", recommend("ignored", "node_modules"))
        self.assertIn("!tests/fixtures/a.json", recommend("ignored", "tests/fixtures/a.json"))
        self.assertIn("git add", recommend("untracked", "src/new.py"))
        self.assertIn("git rm", recommend("deleted", "old.txt"))
        self.assertIn("API_URL", recommend("env", "API_URL"))
        self.assertIn(".example", recommend("ignored", "config.local.json"))


class ProcessTests(unittest.TestCase):
    def test_timeout_kills_grandchildren(self):
        tmp = Path(tempfile.mkdtemp(prefix="cp-proc-"))
        pid_file = tmp / "child.pid"
        code = (
            "import subprocess, sys, time, pathlib; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid)); "
            "print('started', flush=True); time.sleep(120)"
        )
        start = time.monotonic()
        out = run_command([sys.executable, "-c", code], tmp, dict(os.environ), 3, tmp / "log.txt")
        self.assertTrue(out.timed_out)
        self.assertFalse(out.passed)
        self.assertLess(time.monotonic() - start, 30)
        self.assertIn("started", out.output_tail)
        child = int(pid_file.read_text())
        deadline = time.monotonic() + 10
        while pid_alive(child) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(pid_alive(child), "grandchild process survived the timeout")

    def test_missing_program(self):
        tmp = Path(tempfile.mkdtemp(prefix="cp-proc-"))
        out = run_command(["cloneparity-no-such-program-xyz"], tmp, dict(os.environ), 10, tmp / "log.txt")
        self.assertFalse(out.passed)
        self.assertTrue(out.error)


if __name__ == "__main__":
    unittest.main()
