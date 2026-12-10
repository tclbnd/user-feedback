import json
import os
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / os.environ.get("BPTWAL_BIN", "bptwal")


class TestFuzz(unittest.TestCase):
    def test_random_mixed_ops_with_crashes(self):
        rng = random.Random(20261211)
        for trial in range(25):
            order = rng.choice([4, 5, 6, 8, 12])
            td = tempfile.mkdtemp()
            db = Path(td) / "db"
            model = {}
            active = {}
            next_tx = [1]
            lines = ["OPEN %s %d" % (db, order)]
            checks = []  # (line_index, kind, expected)

            def begin():
                t = next_tx[0]
                next_tx[0] += 1
                active[t] = []
                lines.append("TX_BEGIN %d" % t)
                return t

            def commit(t):
                for op, k, v in active.pop(t):
                    if op == "put":
                        model[k] = v
                    else:
                        model.pop(k, None)
                lines.append("TX_COMMIT %d" % t)

            def abort(t):
                active.pop(t)
                lines.append("TX_ABORT %d" % t)

            for step in range(300):
                r = rng.random()
                if r < 0.30 or not active:
                    t = begin()
                    n = rng.randint(1, 12)
                    for _ in range(n):
                        k = rng.randint(-500, 500)
                        v = rng.randint(-10**6, 10**6)
                        if rng.random() < 0.65:
                            active[t].append(("put", k, v))
                            lines.append("TX_PUT %d %d %d" % (t, k, v))
                        else:
                            active[t].append(("del", k, 0))
                            lines.append("TX_DEL %d %d" % (t, k))
                    if rng.random() < 0.8:
                        commit(t)
                    else:
                        abort(t)
                elif r < 0.45:
                    k = rng.randint(-500, 500)
                    lines.append("GET %d" % k)
                    checks.append((len(lines) - 1, "get", (k in model, model.get(k, 0))))
                elif r < 0.60:
                    lo = rng.randint(-520, 520)
                    hi = lo + rng.randint(0, 200)
                    lim = rng.randint(0, 40)
                    want = [[k, model[k]] for k in sorted(model) if lo <= k <= hi][:lim]
                    lines.append("RANGE %d %d %d" % (lo, hi, lim))
                    checks.append((len(lines) - 1, "range", want))
                elif r < 0.70:
                    lines.append("CHECK")
                    checks.append((len(lines) - 1, "check", len(model)))
                elif r < 0.80:
                    lines.append("CHECKPOINT")
                    checks.append((len(lines) - 1, "checkpoint", len(model)))
                else:
                    # Park an uncommitted tx at the WAL tail, then crash and
                    # truncate only within that disposable region.
                    t = begin()
                    for j in range(4):
                        lines.append("TX_PUT %d %d %d" % (t, -900000 - j, j))
                        active[t].append(("put", -900000 - j, j))
                    active.pop(t)
                    tb = rng.randint(0, 100)
                    lines.append("CRASH_REOPEN %d" % tb)
                    checks.append((len(lines) - 1, "crash", len(model)))
                    active.clear()
            lines.append("CHECK")
            checks.append((len(lines) - 1, "check", len(model)))
            lines.append("RANGE -1000000 1000000 100000")
            want = [[k, model[k]] for k in sorted(model)]
            checks.append((len(lines) - 1, "range", want))

            case = Path(td) / "fuzz_case.txt"
            case.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(case)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, msg="trial %d stderr=%s" % (trial, r.stderr))
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertEqual(len(outs), len(lines), "trial %d line count" % trial)
            for idx, kind, exp in checks:
                o = outs[idx]
                if kind == "get":
                    found, val = exp
                    self.assertEqual(o["found"], found, "trial %d line %d" % (trial, idx))
                    self.assertEqual(o["value"], val, "trial %d line %d" % (trial, idx))
                elif kind == "range":
                    self.assertEqual(o["items"], exp, "trial %d line %d" % (trial, idx))
                elif kind == "check":
                    self.assertTrue(o["valid"], "trial %d line %d" % (trial, idx))
                    self.assertEqual(o["keys"], exp, "trial %d line %d" % (trial, idx))
                elif kind == "checkpoint":
                    self.assertEqual(o["keys"], exp, "trial %d line %d" % (trial, idx))
                elif kind == "crash":
                    self.assertEqual(o["keys"], exp, "trial %d line %d" % (trial, idx))
            shutil.rmtree(td, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
