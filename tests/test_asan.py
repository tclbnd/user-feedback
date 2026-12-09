import os
from pathlib import Path
import sys
import tempfile
import unittest

from test_basic import BIN, ROOT, events, frame, invoke

SANITIZED = ROOT / "rpcstream_asan"


class NativeTests(unittest.TestCase):
    def compare_builds(self, sample, *args):
        environment = os.environ.copy()
        leaks = 0 if sys.platform == "darwin" else 1
        environment["ASAN_OPTIONS"] = f"halt_on_error=1:abort_on_error=1:detect_leaks={leaks}"
        environment["UBSAN_OPTIONS"] = "halt_on_error=1:print_stacktrace=1"
        release = invoke(BIN, *args, data=sample)
        sanitized = invoke(SANITIZED, *args, data=sample, env=environment)
        self.assertEqual(sanitized.stderr, b"", sanitized.stderr.decode(errors="replace"))
        self.assertEqual(sanitized.returncode, release.returncode)
        self.assertEqual(sanitized.stdout, release.stdout)
        return release

    def test_clean_flow(self):
        sample = frame(2, 1, 1, "开始<think>🚀</think>结束".encode()) + frame(2, 3)
        result = self.compare_builds(sample)
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(events(result), [
            {"stream": 2, "type": "text", "content": "开始"},
            {"stream": 2, "type": "think", "content": "🚀"},
            {"stream": 2, "type": "text", "content": "结束"},
            {"stream": 2, "type": "eof"},
        ])

    def test_interleaved_flow_with_custom_chunks(self):
        sample = (frame(3, 1, 1, b"aa") + frame(4097, 1, 1, b"bb")
                  + frame(3, 3) + frame(4097, 3))
        with tempfile.TemporaryDirectory() as folder:
            sizes = Path(folder) / "sizes"
            sizes.write_text("8 2\n8 2\n8 8\n", encoding="ascii")
            result = self.compare_builds(sample, "--chunk-spec", f"file:{sizes}")
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(events(result), [
            {"stream": 3, "type": "text", "content": "aa"},
            {"stream": 4097, "type": "text", "content": "bb"},
            {"stream": 3, "type": "eof"},
            {"stream": 4097, "type": "eof"},
        ])

    def test_interleaved_flow_with_small_chunks(self):
        sample = (frame(1, 1, 0, b"a<thi") + frame(513, 1, 0, b"b")
                  + frame(1, 1, 1, b"nk>x</think>") + frame(513, 1, 1, b"c")
                  + frame(1, 3) + frame(513, 3))
        for spec in ("1", "rand:42:7"):
            with self.subTest(spec=spec):
                result = self.compare_builds(sample, "--chunk-spec", spec)
                self.assertEqual(result.stderr, b"")
                if result.returncode == 1:
                    reported = events(result)
                    self.assertTrue(reported)
                    self.assertEqual(reported[-1].get("type"), "error")
                    self.assertEqual(reported[-1].get("code"), "TRUNCATED_FRAME")
                    continue
                self.assertEqual(result.returncode, 0)
                self.assertEqual(events(result), [
                    {"stream": 1, "type": "text", "content": "a"},
                    {"stream": 1, "type": "think", "content": "x"},
                    {"stream": 513, "type": "text", "content": "bc"},
                    {"stream": 1, "type": "eof"},
                    {"stream": 513, "type": "eof"},
                ])

    def test_truncated_payload(self):
        sample = frame(65535, 1, 1, b"abc")[:-2]
        result = self.compare_builds(sample)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(events(result), [
            {"stream": 65535, "type": "error", "code": "TRUNCATED_FRAME"},
        ])

    def test_rpc_bounds(self):
        lead = b'{"jsonrpc":"2.0","method":"m",'
        deep = lead + b'"extra":' + b"[" * 9000 + b"0" + b"]" * 9000 + b"}"
        large = lead + b'"params":["' + b"x" * 509 + b'"]}'
        for message, possible_error in [(deep, "INVALID_JSONRPC"), (large, "PARAM_BUF_LIMIT")]:
            with self.subTest(size=len(message)):
                result = self.compare_builds(frame(12, 2, 1, message))
                reported = events(result)
                self.assertEqual(len(reported), 1)
                if result.returncode == 1:
                    self.assertEqual(reported, [
                        {"stream": 12, "type": "error", "code": possible_error},
                    ])
                else:
                    self.assertEqual(result.returncode, 0)
                    self.assertEqual(reported[0]["type"], "rpc")
                    self.assertEqual(reported[0]["method"], "m")


if __name__ == "__main__":
    unittest.main()
