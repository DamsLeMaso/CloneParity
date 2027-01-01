from __future__ import annotations

import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cloneparity.gitutil import remove_tree  # noqa: E402
from cloneparity.process import run_command  # noqa: E402
from cloneparity.recommend import classify, fix_plan, recommend  # noqa: E402
from cloneparity.reduce import ddmin, minimize  # noqa: E402
from cloneparity.secretscan import is_secret_name, redact, scan_bytes  # noqa: E402
from cloneparity.secretscan import SecretGuard  # noqa: E402
from cloneparity.workspace import Transfer, TransferLog, safe_rel  # noqa: E402

FAKE_GH = "ghp_" + "A1b2C3d4" * 5
FAKE_AWS = "AKIA" + "ABCDEFGHIJKLMNOP"


def synthetic_pem_boundary(label: str, *, end: bool = False) -> str:
    """Construct an in-memory marker for a synthetic, non-key PEM fixture."""
    boundary = "END" if end else "BEGIN"
    return f"-----{boundary} {label}-----"


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True).stdout.decode(errors="replace")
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
        # Synthetic PEM marker with an invalid body: no private key is present.
        incomplete = synthetic_pem_boundary("OPENSSH PRIVATE KEY") + "\nabc"
        self.assertEqual(scan_bytes(incomplete.encode()), "private-key")
        self.assertEqual(scan_bytes(f"aws={FAKE_AWS}".encode()), "aws-access-key")
        self.assertEqual(scan_bytes(b"db:\n  password: Sup3rS3cretValue\n"), "assignment")
        for line in (b"DB_PASSWORD=hunter2hunter2xx", b"AWS_SECRET_ACCESS_KEY=abcd1234abcd1234abcd",
                     b'STRIPE_SECRET_KEY: "abcd1234abcd1234"'):
            self.assertEqual(scan_bytes(line), "assignment", line)
        self.assertIsNone(scan_bytes(b"password_reset_url = some_long_route_name"))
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
        pem = "\n".join((synthetic_pem_boundary("PRIVATE KEY"),
                         "MIIEvQIBADANBgkqhkiG",
                         synthetic_pem_boundary("PRIVATE KEY", end=True), "after"))
        self.assertEqual(redact(pem), "[REDACTED]\nafter")
        incomplete = synthetic_pem_boundary("RSA PRIVATE KEY") + "\nMIIEvQIBADANBgkqhkiG\nAAAA"
        self.assertNotIn("MIIEvQ", redact(incomplete))
        self.assertNotIn("hunter2hunter2xx", redact("DB_PASSWORD=hunter2hunter2xx"))
        # A header quoted in prose is not followed by key lines: the words after it stay.
        prose = synthetic_pem_boundary("PRIVATE KEY") + " parsing ok"
        self.assertEqual(redact(prose), "[REDACTED] parsing ok")

    def test_secret_env_names(self):
        from cloneparity.secretscan import secret_env_values
        env = {"OPENAI_KEY": "abcdefgh", "SENTRY_DSN": "https://k@x.invalid/1", "KEYBOARD": "azerty12",
               "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring", "SSH_KEY_PATH": "id_ed25519"}
        self.assertEqual(secret_env_values(env), ["abcdefgh", "https://k@x.invalid/1", "id_ed25519"])


class PathTests(unittest.TestCase):
    def test_safe_rel(self):
        self.assertEqual(safe_rel("a/b.txt"), "a/b.txt")
        for bad in ["../x", "a/../../x", "/etc/passwd", "C:/x", "a\\b", "", ".", "./"]:
            with self.assertRaises(ValueError, msg=bad):
                safe_rel(bad)


    @unittest.skipUnless(os.name == "nt", "Windows device names")
    def test_windows_device_name_is_reported_not_written(self):
        # A stray `NUL` file, as left by `cmd > NUL` run from a POSIX shell.
        with tempfile.TemporaryDirectory() as tmp:
            log = TransferLog()
            self.assertIsNone(Transfer(Path(tmp), SecretGuard(), [])._dest(Path(tmp), "NUL", log))
            self.assertIn("NUL", log.unreadable)
            self.assertFalse(log.unsafe)


class ReportTests(unittest.TestCase):
    def test_home_directory_is_hidden_in_every_form(self):
        from cloneparity.report import _home_variants, _sanitize
        home = str(Path.home())
        text = f"{home}/a {home.replace(chr(92), '/')}/b {home.replace(chr(92), chr(92) * 2)}/c"
        self.assertEqual(_sanitize(text, set(), _home_variants(), True), "~/a ~/b ~/c")

    def test_home_replacement_stops_at_a_name_boundary(self):
        from cloneparity.report import _sanitize
        self.assertEqual(_sanitize("/home/a/x /home/ab/x", set(), ["/home/a"], True), "~/x /home/ab/x")
        # The end of a sentence is not a longer name.
        self.assertEqual(_sanitize("in /home/a. Not /home/a.b", set(), ["/home/a"], True), "in ~. Not /home/a.b")
        if os.name == "nt":
            self.assertEqual(_sanitize("c:\\users\\bob\\x", set(), ["C:\\Users\\Bob"], True), "~\\x")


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

    def test_minimize_needs_few_tests(self):
        # One extra run checks the empty subset for 1-minimality.
        for wanted, limit in (({27}, 8), ({5, 19, 33}, 24), (set(range(40)), 90)):
            seen = set()

            def passes(subset):
                seen.add(tuple(subset))
                return wanted <= set(subset)

            self.assertEqual(minimize(range(40), passes), sorted(wanted))
            self.assertLess(len(seen), limit)

    def test_minimize_is_minimal_for_any_outcome(self):
        rng = random.Random(7)
        for _ in range(1500):
            n, table = rng.randint(1, 7), {}

            def passes(subset):
                if len(subset) in (0, n):
                    return bool(subset)
                return table.setdefault(frozenset(subset), rng.random() < 0.4)

            result = minimize(range(n), passes)
            self.assertTrue(passes(result))
            for x in result:
                self.assertFalse(passes([y for y in result if y != x]))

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

    def test_classify_and_fix_plan(self):
        self.assertEqual(classify("ignored", "web/node_modules"), "install")
        self.assertEqual(classify("ignored", "dist/app.js"), "build")
        self.assertEqual(classify("ignored", "tests/fixtures/a.json"), "commit")
        self.assertEqual(classify("ignored", "config/local.toml"), "copy")
        self.assertEqual(classify("ignored", "packages/a/x.txt"), "copy")  # monorepo source, not dependencies
        self.assertEqual(classify("untracked", "src/new.py"), "commit")
        self.assertEqual(classify("env", "API_URL"), "env")
        self.assertEqual(classify("ignored", "worker/tests/conftest.py"), "commit")  # test code
        self.assertEqual(classify("ignored", "tests/.env.local"), "copy")  # a local dotfile, not test code
        # local config, sessions and reports under a test folder stay local
        self.assertEqual(classify("ignored", "tests/config.local.json"), "copy")
        self.assertEqual(classify("ignored", "tests/e2e/.auth/state.json"), "copy")
        self.assertEqual(classify("ignored", "tests/reports/last.json"), "copy")
        self.assertIn(".worktreeinclude", recommend("ignored", "tests/config.local.json"))
        folder = [{"kind": "ignored", "path": f"w/tests/{n}", "fix": "commit", "ignored_folder": "w/tests",
                   "ignore_rule": "w/.gitignore:1:tests"} for n in ("a.py", "b.py")]
        self.assertEqual(fix_plan(folder, lambda p: False)["commit"],
                         ["# remove or narrow the rule w/.gitignore:1:tests, then:", "git add -- w/tests"])
        causes = [{"kind": "ignored", "path": "config/local.toml"}, {"kind": "ignored", "path": "data"},
                  {"kind": "ignored", "path": "a/node_modules"}, {"kind": "ignored", "path": "b/node_modules"},
                  {"kind": "ignored", "path": "odd[1]#.txt"}, {"kind": "untracked", "path": "my file.py"},
                  {"kind": "env", "path": "API_URL"}]
        plan = fix_plan(causes, lambda p: p == "data")
        self.assertEqual(plan["worktreeinclude"], ["config/local.toml", "data/", "odd\\[1\\]\\#.txt"])
        self.assertEqual(len(plan["setup"]), 1)  # deduplicated
        self.assertEqual(plan["commit"], ['git add -- "my file.py"'])
        # An apostrophe alone keeps double quotes, which bash, PowerShell and cmd all read the same way.
        self.assertEqual(fix_plan([{"kind": "untracked", "path": "Bob's notes.md"}], lambda p: False)["commit"],
                         ['git add -- "Bob\'s notes.md"'])
        odd = fix_plan([{"kind": "untracked", "path": "$(id).txt", "fix": "clean"},
                        {"kind": "untracked", "path": "it's `x`.py"},
                        {"kind": "ignored", "path": "a\n.env.json"}], lambda p: False)
        self.assertEqual(odd["cleanup"], ["git clean -fd -- '$(id).txt'   # -n to preview"])
        self.assertEqual(odd["commit"], ["git add -- 'it'\\''s `x`.py'"])
        self.assertNotIn("worktreeinclude", odd)  # a name with a line break is not a pattern
        # A leading dash is never read as an option, and PowerShell neither splits `-a.txt` nor splats `@a`.
        lead = fix_plan([{"kind": "untracked", "path": "-n"}, {"kind": "untracked", "path": "@at.txt"},
                         {"kind": "untracked", "path": "-v", "fix": "mkdir"}], lambda p: False)
        self.assertEqual(lead["commit"], ['git add -- "-n"', 'git add -- "@at.txt"'])
        self.assertEqual(lead["setup"], ['mkdir -p -- "-v"'])
        self.assertIn('`git add -- "-n"`', recommend("untracked", "-n"))
        self.assertIn('`git check-ignore -v -- "-v.py"`', recommend("ignored", "-v.py"))
        self.assertEqual(plan["env"], ["API_URL"])
        self.assertEqual(fix_plan([], lambda p: False), {})


class McpTests(unittest.TestCase):
    def test_deeply_nested_json_does_not_stop_the_server(self):
        import io
        import json
        from cloneparity.mcp import serve
        out = io.StringIO()
        serve(["[" * 100000 + "\n", json.dumps({"jsonrpc": "2.0", "id": 7, "method": "ping"}) + "\n"], out)
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[-1], {"jsonrpc": "2.0", "id": 7, "result": {}})

    def test_timeout_must_be_positive_and_finite(self):
        import io
        from contextlib import redirect_stderr
        from cloneparity.cli import main
        from cloneparity.mcp import InvalidParams, call_tool
        missing = str(Path(tempfile.gettempdir()) / "cp-no-such-repo")
        for bad in (float("nan"), float("inf"), 0, -1):
            with self.assertRaises(InvalidParams):
                call_tool("cloneparity_verify", {"repo": missing, "command": "x", "timeout": bad})
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(main(["verify", "--repo", missing, "--timeout", "nan", "--", "x"]), 4)
        self.assertIn("--timeout", err.getvalue())

    def test_errors_hide_the_home_directory(self):
        import io
        import json
        import threading
        from cloneparity.mcp import Server
        out = io.StringIO()
        missing = str(Path.home() / "cp-no-such-repo")
        Server(out)._call(1, "cloneparity_list", {"arguments": {"repo": missing}}, threading.Event())
        text = json.loads(out.getvalue())["result"]["content"][0]["text"]
        self.assertIn("cp-no-such-repo", text)
        self.assertNotIn(str(Path.home()), text)

    def test_internal_errors_hide_the_home_directory(self):
        import io
        import json
        import threading
        from unittest import mock
        from cloneparity.mcp import Server
        out = io.StringIO()
        failure = RuntimeError(f"cannot read {Path.home() / 'x'}")
        with mock.patch("cloneparity.mcp.call_tool", side_effect=failure), \
                mock.patch("traceback.print_exc"):
            Server(out)._call(1, "cloneparity_list", {"arguments": {}}, threading.Event())
        message = json.loads(out.getvalue())["error"]["message"]
        self.assertIn("cannot read", message)
        self.assertNotIn(str(Path.home()), message)

    def test_mcp_mode_installs_the_stop_signals(self):
        import signal
        from unittest import mock
        from cloneparity import cli
        seen = []
        with mock.patch("cloneparity.mcp.serve", lambda: seen.append(signal.getsignal(signal.SIGTERM)) or 0):
            self.assertEqual(cli.main(["mcp"]), 0)
        self.assertEqual(seen, [cli._interrupt])
        self.assertIsNot(signal.getsignal(signal.SIGTERM), cli._interrupt)  # restored


class ToolEnvPathTests(unittest.TestCase):
    """Under uvx the tool's own environment is first on PATH; the checked
    command must not run the tool's python instead of the user's."""

    def test_drop_tool_env_from_path(self):
        import sysconfig
        from unittest import mock
        from cloneparity.engine import drop_tool_env_from_path
        tool = os.path.join(tempfile.gettempdir(), "uv-tool-env")
        scripts = os.path.join(tool, "Scripts" if os.name == "nt" else "bin")
        user = os.path.join(tempfile.gettempdir(), "user-bin")
        with mock.patch.object(sys, "prefix", tool), mock.patch.object(sys, "base_prefix", "/base"), \
                mock.patch.object(sysconfig, "get_path", lambda name: scripts):
            env = {"PATH": os.pathsep.join([scripts, user]), "UV": "uv"}
            self.assertEqual(drop_tool_env_from_path(env), scripts)
            self.assertEqual(env["PATH"], user)
            activated = {"PATH": os.pathsep.join([scripts, user]), "VIRTUAL_ENV": tool}
            self.assertEqual(drop_tool_env_from_path(activated), "")
            self.assertEqual(activated["PATH"], os.pathsep.join([scripts, user]))
            # A venv put on PATH by hand (Docker `ENV PATH=/opt/venv/bin:$PATH`), not by uv: kept.
            docker = {"PATH": os.pathsep.join([scripts, user])}
            self.assertEqual(drop_tool_env_from_path(docker), "")
            self.assertEqual(docker["PATH"], os.pathsep.join([scripts, user]))
            # Launched by uv, but the user put the directory later on PATH too: only the first entry goes.
            twice = {"PATH": os.pathsep.join([user, scripts]), "UV": "uv"}
            self.assertEqual(drop_tool_env_from_path(twice), "")
        with mock.patch.object(sys, "prefix", "/base"), mock.patch.object(sys, "base_prefix", "/base"):
            env = {"PATH": os.pathsep.join([scripts, user])}
            self.assertEqual(drop_tool_env_from_path(env), "")


class GitEnvTests(unittest.TestCase):
    def test_own_git_calls_keep_environment_config(self):
        from cloneparity.gitutil import without_git_locals
        env = {"GIT_DIR": "/x", "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "safe.directory",
               "GIT_CONFIG_VALUE_0": "*", "PATH": "p"}
        self.assertEqual(without_git_locals(env), {"PATH": "p"})  # the user's command
        self.assertEqual(without_git_locals(env, keep_config=True),
                         {k: v for k, v in env.items() if k != "GIT_DIR"})  # CloneParity's own git


    def test_read_only_git_objects_do_not_block_reuse(self):
        # Seen in a real run: from a shallow repository, git ignores --shared and
        # copies a read-only pack into each checkout, which then was never reused.
        import stat
        from cloneparity.gitutil import reusable_tree
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = {name: root.joinpath(*name.split("/")) for name in
                     (".git/objects/pack/p.pack", "sub/.git/objects/o", "src/a.txt")}
            for p in files.values():
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x")
            try:
                for name, expected in ((".git/objects/pack/p.pack", True), ("sub/.git/objects/o", False),
                                       ("src/a.txt", False)):
                    with self.subTest(read_only=name):
                        os.chmod(files[name], stat.S_IREAD)
                        self.assertEqual(reusable_tree(root), expected)
                        os.chmod(files[name], stat.S_IREAD | stat.S_IWRITE)
            finally:
                for p in files.values():
                    os.chmod(p, stat.S_IREAD | stat.S_IWRITE)

class ChangeTimeTests(unittest.TestCase):
    def test_change_time_is_on_the_unix_epoch(self):
        from cloneparity.workspace import change_time_ns
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp, "f")
            p.write_text("x")
            st = os.stat(p)
            changed = change_time_ns(p, st)
        if changed is not None:  # compared with st_mtime_ns and time.time_ns()
            self.assertLess(abs(changed - time.time_ns()), 3600 * 10**9)


class ToolTests(unittest.TestCase):
    def test_programs(self):
        from cloneparity.engine import _programs
        self.assertEqual(_programs("A=1 javac Main.java && java -cp . Main | tee log; make"),
                         ["javac", "java", "tee", "make"])
        self.assertEqual(_programs(["node", "x.js"]), ["node"])
        self.assertEqual(_programs(None), [])

    def test_shadowed_and_mixed_installations(self):
        from unittest import mock
        from cloneparity.engine import mixed_installations, shadowed_programs
        with tempfile.TemporaryDirectory() as tmp:
            new, old = Path(tmp, "jdk21"), Path(tmp, "java8")
            for d, names in ((new, ("cptool1", "cptool2")), (old, ("cptool2",))):
                d.mkdir()
                for n in names:
                    f = d / (n + (".bat" if os.name == "nt" else ""))
                    f.write_text("@echo off\n" if os.name == "nt" else "#!/bin/sh\n")
                    f.chmod(0o755)
            env = {"PATH": os.pathsep.join([str(old), str(new)]), "PATHEXT": ".BAT;.EXE"}
            with mock.patch.dict(os.environ, env):
                shadowed = shadowed_programs(["cptool1 && cptool2"])
                mixed = mixed_installations(["cptool1 && cptool2"])
        self.assertEqual(list(shadowed), ["cptool2"])
        self.assertEqual(len(shadowed["cptool2"]), 2)
        self.assertEqual(len(mixed), 1)
        self.assertIn("`cptool1` comes from", mixed[0])


class ProcessTests(unittest.TestCase):
    def _tmp(self) -> Path:
        tmp = Path(tempfile.mkdtemp(prefix="cp-proc-"))
        self.addCleanup(remove_tree, tmp)
        return tmp

    def test_timeout_kills_grandchildren(self):
        tmp = self._tmp()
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

    def test_leftover_after_normal_exit_is_killed(self):
        # The command starts a detached child (new process group / console) and exits 0.
        tmp = self._tmp()
        pid_file = tmp / "child.pid"
        flags = "creationflags=0x8" if os.name == "nt" else "start_new_session=False"
        code = (
            "import subprocess, sys, pathlib; "
            f"p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], {flags}); "
            f"pathlib.Path({str(pid_file)!r}).write_text(str(p.pid))"
        )
        out = run_command([sys.executable, "-c", code], tmp, dict(os.environ), 60, tmp / "log.txt")
        self.assertTrue(out.passed, out.output_tail)
        child = int(pid_file.read_text())
        deadline = time.monotonic() + 10
        while pid_alive(child) and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertFalse(pid_alive(child), "process left behind by the command survived")

    def test_missing_program(self):
        tmp = self._tmp()
        out = run_command(["cloneparity-no-such-program-xyz"], tmp, dict(os.environ), 10, tmp / "log.txt")
        self.assertFalse(out.passed)
        self.assertTrue(out.error)


if __name__ == "__main__":
    unittest.main()
