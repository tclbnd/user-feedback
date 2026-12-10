import json
import math
import subprocess
import unittest


def invoke(*args, exe="./vortex2d"):
    return subprocess.run([exe, *args], capture_output=True, text=True, timeout=25)


def config(name, n, viscosity, dt, steps):
    return list(map(str, ("run", "--case", name, "--n", n, "--nu", viscosity,
                          "--dt", dt, "--steps", steps)))


class CommandTests(unittest.TestCase):
    def checked(self, *args):
        proc = invoke(*args)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stderr, "")
        return json.loads(proc.stdout)

    def test_initial_taylor_green(self):
        out = self.checked(*config("taylor_green", 16, 0.1, 0.01, 0))
        self.assertAlmostEqual(out["enstrophy_start"], 2*math.pi**2)
        self.assertEqual(out["enstrophy_end"], out["enstrophy_start"])
        self.assertLess(out["l2_err"], 1e-14)

    def test_viscous_decay(self):
        out = self.checked(*config("taylor_green", 16, 0.1, 0.01, 12))
        self.assertGreater(out["enstrophy_start"], out["enstrophy_end"])
        self.assertGreaterEqual(out["linf_err"], 0)
        self.assertLess(out["l2_err"], 0.1)

    def test_benchmark_mode(self):
        out = self.checked("bench", "--steps", "8", "--n", "16")
        self.assertEqual((out["case"], out["n"], out["steps"]), ("double_shear", 16, 8))
        self.assertIsNone(out["l2_err"])
        self.assertGreater(out["rms_change"], 0)
        self.assertGreater(out["seconds"], 0)

    def test_invalid_grid(self):
        proc = invoke(*config("dipole", 9, 0, 0.01, 1))
        self.assertEqual(proc.returncode, 2)
        self.assertEqual(json.loads(proc.stdout), {"error": "ERR_ARGS"})


if __name__ == "__main__":
    unittest.main()
