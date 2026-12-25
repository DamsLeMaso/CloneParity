"""The plain-language output shown in a terminal."""

from __future__ import annotations

import io
import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloneparity import screen  # noqa: E402
from cloneparity.engine import Result  # noqa: E402
from cloneparity.report import excerpt  # noqa: E402
from helpers import TempRepo, requires  # noqa: E402
from test_fix import run  # noqa: E402

ON = mock.patch.dict(os.environ, {"CLONEPARITY_SCREEN": "1", "NO_COLOR": "1"})


class ScreenTests(unittest.TestCase):
    def repo(self, **kw):
        repo = TempRepo("*.dat\n.env\n", tracked={"t.txt": "x"}, **kw)
        self.addCleanup(repo.cleanup)
        return repo.path

    def test_a_missing_file_is_explained(self):
        path = self.repo(local={"a.dat": "x", "b.dat": "x"})
        with ON:
            code, out, err = run("check", "--", *requires("a.dat"), cwd=path)
        self.assertEqual(code, 1)
        text = " ".join(out.split())
        self.assertIn("A fresh clone fails: 1 thing it needs exists only on this computer", text)
        self.assertIn("a.dat ignored by Git local file: copy it", text)
        self.assertIn("Proven: your command passes with this, and fails without it.", text)
        self.assertIn("cloneparity check --fix -- ", text)
        self.assertNotIn("b.dat", out)
        for jargon in ("baseline", "reduce", "1-minimal", "PASS", "BROKEN", "item(s)", "\x1b"):
            self.assertNotIn(jargon, out + err)
        self.assertEqual(err.count("\n"), 0)  # one line, updated in place, then erased
        self.assertTrue(err.endswith(" \r"))

    def test_pipes_keep_the_stable_text(self):
        path = self.repo(local={"a.dat": "x"})
        code, out, err = run("check", "--", *requires("a.dat"), cwd=path)
        self.assertIn("BROKEN (confirmed): A fresh checkout fails.", out)
        self.assertIn("ignored a.dat [fix: copy]", out)
        self.assertIn("] PASS", err)

    def test_the_other_results(self):
        path = self.repo(local={"a.dat": "x"})
        with ON:
            code, out, _ = run("verify", "--quiet", "--", *requires("t.txt"), cwd=path)
            self.assertEqual((code, "A fresh clone works" in out), (0, True))
            code, out, _ = run("verify", "--quiet", "--", *requires("a.dat"), cwd=path)
            self.assertEqual((code, "A fresh clone fails\n" in out), (1, True))
            code, out, _ = run("check", "--quiet", "--", *requires("no"), cwd=path)
            self.assertEqual((code, "fails even with your local files" in out), (3, True))
            code, out, _ = run("check", "--quiet", "--", sys.executable, "-c",
                               "import os,sys; sys.exit(os.path.exists('a.dat'))", cwd=path)
            self.assertEqual((code, "Your folder holds 1 thing that breaks your command" in out), (3, True))

    def test_nothing_controls_the_terminal(self):
        result = Result(status="broken", message="m", repo="r", commit="c", command="x", confirmed=True, causes=[
            {"kind": "ignored", "path": "a\x1b]0;title\x07\x1b[2Jb\rc", "fix": "copy"}],
            warnings=["w\x1b[31m\x9b2J"])
        with ON:
            text = screen.render(result, "-- x\x1b[2J", io.StringIO())
        self.assertFalse(re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", text), ascii(text))

    def test_consoles_without_the_symbols(self):
        result = Result(status="parity", message="m", repo="r", commit="c", command="x")
        stream = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
        with ON:
            screen.render(result, "-- x", stream).encode("cp1252")

    def test_node_errors_without_the_internals(self):
        at = "C:\\Temp\\cp-ab12_d34\\x001\\"
        text = f"""> node a.js
node:fs:622
  return binding.open(
                 ^

Error: ENOENT: no such file or directory, open '{at}data\\u.json'
    at Object.openSync (node:fs:622:18)
    at Object.<anonymous> ({at}a.js:1:15)
    at load ({at}lib.js:2:1)
    at node:internal/main/run_main_module:33:47 {{
  errno: -4058,
  code: 'ENOENT',
  path: 'C:\\\\Temp\\\\cp-ab12_d34\\\\x001\\\\data\\\\u.json'
}}

Node.js v24.19.0"""
        self.assertEqual(excerpt(text.splitlines(), 8), [
            "> node a.js", "Error: ENOENT: no such file or directory, open 'data\\u.json'",
            "    at Object.<anonymous> (a.js:1:15)"])
        # Details that the message does not repeat are kept.
        other = ["Error: x", "    at f (/r/a.js:1:2) {", "  code: 'ERR_ASSERTION',", "  actual: 1", "}"]
        self.assertEqual(excerpt(other, 8), ["Error: x", "    at f (/r/a.js:1:2)", *other[2:]])
        # Nothing but internals, and other languages: the plain end of the output.
        self.assertEqual(excerpt(["    at node:internal/x:1:2"], 8), ["    at node:internal/x:1:2"])
        python = ['  File "/tmp/cp-ab12_d34/x001/t.py", line 1', "code: 'ENOENT'", "KeyError: 1"]
        self.assertEqual(excerpt(python, 8), ['  File "t.py", line 1', *python[1:]])
        self.assertEqual(excerpt(python, 1), ["KeyError: 1"])

    def test_when_it_is_used(self):
        terminal = mock.Mock(isatty=lambda: True)
        with mock.patch.dict(os.environ, {"TERM": "xterm"}):
            os.environ.pop("CLONEPARITY_SCREEN", None)
            self.assertTrue(screen.wanted(terminal))
            self.assertFalse(screen.wanted(io.StringIO()))
            os.environ["CLONEPARITY_SCREEN"] = "0"
            self.assertFalse(screen.wanted(terminal))


if __name__ == "__main__":
    unittest.main()
