import json
import math
import unittest

from test_basic import config, invoke


class NativeDiagnostics(unittest.TestCase):
    def compare(self, args, code):
        pair = [invoke(*args, exe=binary) for binary in ("./vortex2d", "./vortex2d_asan")]
        for proc in pair:
            self.assertIn(proc.returncode, code, proc.stdout + proc.stderr)
            self.assertEqual(proc.stderr, "")
        self.assertEqual(pair[0].returncode, pair[1].returncode)
        a, b = (json.loads(p.stdout) for p in pair)
        self.assertEqual(a.keys(), b.keys())
        for key, value in a.items():
            if key == "seconds":
                self.assertTrue(math.isfinite(b[key]) and b[key] >= 0)
            elif isinstance(value, float):
                self.assertTrue(math.isclose(value, b[key], abs_tol=2e-12, rel_tol=2e-11), key)
            else:
                self.assertEqual(value, b[key], key)

    def test_all_cases(self):
        for name in ("taylor_green", "double_shear", "dipole"):
            with self.subTest(name=name):
                self.compare(config(name, 64, 0.002, 0.01, 18), (0,))

    def test_grid_boundary(self):
        self.compare(config("dipole", 128, 0, 0.01, 4), (0, 2))
        self.compare(("bench", "--n", "8", "--steps", "4"), (0,))

    def test_invalid_parameters(self):
        for args in ((), config("unknown", 16, 0, .01, 1),
                     config("double_shear", 8, 0, "nan", 1),
                     config("dipole", 2147483648, 0, .01, 1)):
            with self.subTest(args=args):
                self.compare(args, (2,))


if __name__ == "__main__":
    unittest.main()
