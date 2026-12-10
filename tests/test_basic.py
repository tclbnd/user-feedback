import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "fftconv"


class TestBasic(unittest.TestCase):
    def test_pow2_fft_and_ifft(self):
        lines = [
            "FFT 4 1 0 2 0 3 0 4 0",
            "IFFT 4 10 0 -2 2 -2 0 -2 -2",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["ok"] and outs[0]["parseval_err"] < 1e-12)
            self.assertAlmostEqual(outs[0]["out"][0][0], 10.0, places=10)
            self.assertAlmostEqual(outs[1]["out"][3][0], 4.0, places=10)


if __name__ == "__main__":
    unittest.main()
