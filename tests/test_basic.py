import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROGRAM = ROOT / os.environ.get("BVHRAY_TEST_PROGRAM", "bvhray")


class SceneTests(unittest.TestCase):
    def test_central_ray_and_short_shadow_segment(self):
        result = subprocess.run([PROGRAM, "run", ROOT / "examples/ordinary.scene"],
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.splitlines(), ["HIT 0 2 0.25 0.25", "ANY 0", "COUNT 1"])
        self.assertEqual(result.stderr, "")

    def test_usage(self):
        result = subprocess.run([PROGRAM], text=True, capture_output=True)
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage:", result.stderr)
