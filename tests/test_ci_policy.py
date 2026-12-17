import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

from cloneparity.ci_policy import bind, main
from cloneparity.policy import parse_policy


class CIPolicyTests(unittest.TestCase):
    def template(self):
        return {"schema": 1, "full": ["/opt/evaluator/check"], "components": {},
                "protected": ["qa/"], "executor": {
                    "kind": "docker-linux", "image": "ci/evaluator@sha256:" + "a" * 64,
                    "docker_path": "/usr/bin/docker", "memory_mib": 512,
                    "work_mib": 128, "cpus": 1, "pids": 64}}

    def raw(self, data=None):
        return json.dumps(self.template() if data is None else data).encode()

    def pin(self, raw):
        return hashlib.sha256(raw).hexdigest()

    def test_exact_template_binds_different_bases_deterministically(self):
        raw = self.raw()
        first = bind(raw, self.pin(raw), "a" * 40)
        self.assertEqual(first, bind(raw, self.pin(raw), "a" * 40))
        second = bind(raw, self.pin(raw), "b" * 40)
        self.assertNotEqual(first, second)
        self.assertEqual(parse_policy(first)["base"], "a" * 40)
        self.assertEqual(parse_policy(second)["full"], ["/opt/evaluator/check"])

    def test_changed_bytes_and_invalid_base_refused(self):
        raw = self.raw()
        for data, pin, base in ((raw + b" ", self.pin(raw), "a" * 40),
                                (raw, self.pin(raw), "main")):
            with self.assertRaises(ValueError):
                bind(data, pin, base)

    def test_template_cannot_supply_base_or_host_setup(self):
        for mutate in (lambda p: p.update(base="b" * 40),
                       lambda p: p.pop("executor"),
                       lambda p: p.update(setup="echo setup"),
                       lambda p: p["executor"].update(image="ci/evaluator:latest")):
            data = self.template()
            mutate(data)
            raw = self.raw(data)
            with self.assertRaises(ValueError):
                bind(raw, self.pin(raw), "a" * 40)

    def test_duplicate_fields_and_invalid_json_refused(self):
        for raw in (b'{"schema":1,"schema":1}', b'{"schema":NaN}', b'[]', b'\xff'):
            with self.assertRaises(ValueError):
                bind(raw, self.pin(raw), "a" * 40)

    def test_cli_writes_new_external_policy_and_reports_digest(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / "candidate"
            root.mkdir()
            template = Path(d) / "template.json"
            template.write_bytes(self.raw())
            output = Path(d) / "policy.json"
            def invoke(t=template, o=output):
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    code = main(["--repo", str(root), "--template", str(t),
                                 "--expect-template", self.pin(template.read_bytes()),
                                 "--base", "a" * 40, "--output", str(o)])
                return code, stdout.getvalue()
            code, result = invoke()
            self.assertEqual(code, 0)
            original = output.read_bytes()
            self.assertEqual(json.loads(result)["policy_sha256"], self.pin(original))
            self.assertEqual(invoke()[0], 2)
            self.assertEqual(output.read_bytes(), original)
            self.assertEqual(invoke(o=root / "policy.json")[0], 2)
            candidate_template = root / "template.json"
            candidate_template.write_bytes(template.read_bytes())
            self.assertEqual(invoke(t=candidate_template, o=Path(d)/"new.json")[0], 2)
            self.assertFalse((Path(d)/"new.json").exists())


if __name__ == "__main__":
    unittest.main()
