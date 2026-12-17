import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from cloneparity.graph_cache import cached_graph, FILENAME
from cloneparity.inference import python_graph


class CacheTests(unittest.TestCase):
    def test_exact_bytes_and_roots_invalidate_and_no_reexecution_on_hit(self):
        files = {"a.py": b"import b", "b.py": b"pass"}
        with tempfile.TemporaryDirectory() as directory:
            build = Mock(side_effect=lambda: python_graph(files, ["."]))
            a, status = cached_graph(directory, files, "python", ["."], build)
            self.assertTrue(status["stored"])
            b, status = cached_graph(directory, files, "python", ["."], build)
            self.assertEqual(status["status"], "hit")
            self.assertEqual(a.edges, b.edges)
            self.assertEqual(build.call_count, 1)
            files["a.py"] = b"import c"  # same byte length, different contents
            _, status = cached_graph(directory, files, "python", ["."], build)
            self.assertEqual(status["status"], "miss")
            _, status = cached_graph(directory, files, "python", ["src"], build)
            self.assertEqual(status["status"], "miss")
            self.assertEqual(build.call_count, 3)
            self.assertEqual(list(Path(directory).iterdir()), [Path(directory) / FILENAME])

    def test_bad_checksum_rebuilds_but_foreign_file_is_preserved(self):
        files = {"a.py": b"pass"}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / FILENAME
            build = Mock(side_effect=lambda: python_graph(files, ["."]))
            cached_graph(directory, files, "python", ["."], build)
            data = json.loads(path.read_text())
            data["checksum"] = "invalid"
            path.write_text(json.dumps(data))
            _, status = cached_graph(directory, files, "python", ["."], build)
            self.assertEqual(status["status"], "miss")
            self.assertTrue(status["stored"])
            path.write_text("user data")
            _, status = cached_graph(directory, files, "python", ["."], build)
            self.assertFalse(status["stored"])
            self.assertEqual(path.read_text(), "user data")
            self.assertEqual(build.call_count, 3)


if __name__ == "__main__":
    unittest.main()
