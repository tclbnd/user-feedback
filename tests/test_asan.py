import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / "bvhray_asan"


class SanitizedSceneTests(unittest.TestCase):
    def check_scene(self, scene, output, code=0):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "input.scene"
            path.write_text(scene, encoding="ascii")
            result = subprocess.run([PROGRAM, "run", path], text=True, capture_output=True)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertEqual(result.stdout.splitlines(), output)
        if code == 0:
            self.assertEqual(result.stderr, "")
        else:
            self.assertIn("bvhray:", result.stderr)
            self.assertNotIn("Sanitizer", result.stderr)
            self.assertNotIn("runtime error:", result.stderr)

    def test_empty_mesh(self):
        self.check_scene("BVHRAY 1 VERTICES 0 TRIANGLES 0 REFIT 0 "
                         "CLOSEST_HIT 0 0 0 0 0 1 0 4 ANY_HIT 0 0 0 0 0 1 0 4 "
                         "COUNT_HITS 0 0 0 0 0 1 0 4", ["MISS", "ANY 0", "COUNT 0"])

    def test_repeated_vertex_update_within_original_extent(self):
        self.check_scene("BVHRAY 1 VERTICES 4 0 0 0 4 0 0 0 4 0 4 4 2 "
                         "TRIANGLES 2 0 1 2 2 1 3 REFIT 2 0 0 0 0.25 0 0 0 1 "
                         "CLOSEST_HIT 1 1 4 0 0 -1 0 8", ["HIT 0 3.5 0.25 0.25"])

    def test_invalid_vertex_index(self):
        self.check_scene("BVHRAY 1 VERTICES 1 0 0 0 TRIANGLES 1 0 0 1", [], code=2)
