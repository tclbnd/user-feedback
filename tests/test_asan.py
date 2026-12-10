import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "fftconv_asan"


class TestAsan(unittest.TestCase):
    def test_prime_fft_and_stream_conv_asan(self):
        lines = [
            "ROUNDTRIP_SEED 127 7 0",
            "CONV_INIT 2 3",
            "1 0 2 0 3 0",
            "0 1 1 -1 2 0",
            "CONV_PUSH 2",
            "1 0 1 0",
            "2 0 0 1",
            "CONV_PUSH 3",
            "0 0 1 0 2 0",
            "1 0 -1 0 0 0",
            "CONV_FLUSH",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "asan.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            self.assertNotIn("AddressSanitizer", r.stderr)
            self.assertNotIn("UndefinedBehaviorSanitizer", r.stderr)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["rel_err"] <= 1e-12)
            self.assertEqual(outs[-1]["total_out"], 7)


if __name__ == "__main__":
    unittest.main()
