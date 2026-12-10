import json
import os
import random
import struct
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("HJ_BIN", str(ROOT / "hashjoin")))
TMP_ROOT = Path(os.environ.get("TMPDIR", tempfile.gettempdir()))
MODES = ["INNER", "LEFT", "RIGHT", "FULL", "SEMI", "ANTI"]


def write_table(path: Path, num_keys: int, rows):
    buf = bytearray(b"HJTB01\x00\x00")
    buf += struct.pack("<II", len(rows), num_keys)
    for rid, k0, k1, mask, payload in rows:
        buf += struct.pack("<qqqIi", rid, k0, k1, mask, payload)
    path.write_bytes(buf)


def mix64(z: int) -> int:
    z &= (1 << 64) - 1
    z ^= z >> 30
    z = (z * 0xbf58476d1ce4e5b9) & ((1 << 64) - 1)
    z ^= z >> 27
    z = (z * 0x94d049bb133111eb) & ((1 << 64) - 1)
    z ^= z >> 31
    return z & ((1 << 64) - 1)


def row_hash(lid, rid, lp, rp) -> int:
    mask64 = (1 << 64) - 1
    a = mix64((lid & mask64) ^ 0x9e3779b97f4a7c15)
    b = mix64(((rid & mask64) * 0xbf58476d1ce4e5b9 + 0x517cc1b727220a95) & mask64)
    c = mix64(((lp & 0xffffffff) << 32) | (rp & 0xffffffff))
    return a ^ b ^ c


def key_of(row, nkeys):
    _, k0, k1, mask, _ = row
    return (k0, k1 if nkeys == 2 else 0)


def is_null(row, nkeys):
    mask = row[3]
    return bool(mask & 1) or (nkeys == 2 and bool(mask & 2))


def reference(left, right, nkeys, mode):
    lvalid = [(i, r, key_of(r, nkeys)) for i, r in enumerate(left) if not is_null(r, nkeys)]
    rvalid = [(i, r, key_of(r, nkeys)) for i, r in enumerate(right) if not is_null(r, nkeys)]
    r_by_key = {}
    for i, r, k in rvalid:
        r_by_key.setdefault(k, []).append((i, r))

    pairs = []
    l_matched = set()
    r_matched = set()
    semi_left = set()
    for li, lr, lk in lvalid:
        matches = r_by_key.get(lk, [])
        if matches:
            l_matched.add(li)
            semi_left.add(li)
        for ri, rr in matches:
            r_matched.add(ri)
            pairs.append((lr[0], rr[0], lr[4], rr[4]))

    out = []
    if mode == "INNER":
        out.extend(pairs)
    elif mode == "LEFT":
        out.extend(pairs)
        for i, r in enumerate(left):
            if i not in l_matched:
                out.append((r[0], -1, r[4], 0))
    elif mode == "RIGHT":
        out.extend(pairs)
        for i, r in enumerate(right):
            if i not in r_matched:
                out.append((-1, r[0], 0, r[4]))
    elif mode == "FULL":
        out.extend(pairs)
        for i, r in enumerate(left):
            if i not in l_matched:
                out.append((r[0], -1, r[4], 0))
        for i, r in enumerate(right):
            if i not in r_matched:
                out.append((-1, r[0], 0, r[4]))
    elif mode == "SEMI":
        for li in sorted(semi_left):
            r = left[li]
            out.append((r[0], -1, r[4], 0))
    elif mode == "ANTI":
        for i, r in enumerate(left):
            if i not in l_matched:
                out.append((r[0], -1, r[4], 0))
    expected_rows = sorted(out, key=lambda x: (x[0], x[1], x[2], x[3]))
    if mode == "INNER":
        counts = {"matched": len(pairs), "left_unmatched": 0, "right_unmatched": 0}
    elif mode == "LEFT":
        counts = {"matched": len(pairs),
                  "left_unmatched": len(left) - len(l_matched),
                  "right_unmatched": 0}
    elif mode == "RIGHT":
        counts = {"matched": len(pairs),
                  "left_unmatched": 0,
                  "right_unmatched": len(right) - len(r_matched)}
    elif mode == "FULL":
        counts = {"matched": len(pairs),
                  "left_unmatched": len(left) - len(l_matched),
                  "right_unmatched": len(right) - len(r_matched)}
    elif mode == "SEMI":
        counts = {"matched": len(semi_left), "left_unmatched": 0, "right_unmatched": 0}
    else:  # ANTI
        counts = {"matched": 0,
                  "left_unmatched": len(left) - len(l_matched),
                  "right_unmatched": 0}
    return expected_rows, counts


def summary(rows):
    total = len(rows)
    sh = 0
    xh = 0
    for lid, rid, lp, rp in rows:
        h = row_hash(lid, rid, lp, rp)
        sh = (sh + h) & ((1 << 64) - 1)
        xh ^= h
    return total, sh, xh


def run_suite(cases, td: Path):
    lines = []
    paths = {}
    for idx, (name, nkeys, left, right, budget, mode) in enumerate(cases):
        lp = td / f"l{idx}.bin"
        rp = td / f"r{idx}.bin"
        write_table(lp, nkeys, left)
        write_table(rp, nkeys, right)
        paths[idx] = (lp, rp)
        lines.append(f"JOIN {mode} {lp} {rp} {budget} 1")
    script = td / "suite.txt"
    script.write_text("\n".join(lines) + "\n")
    env = os.environ.copy()
    env["TMPDIR"] = str(TMP_ROOT)
    proc = subprocess.run([str(BIN), "run", str(script)], capture_output=True,
                          text=True, timeout=60, env=env)
    partial = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    assert proc.returncode == 0, (
        proc.returncode, f"completed={len(partial)}/{len(cases)}",
        proc.stdout[-5000:], proc.stderr[-5000:], script)
    assert "AddressSanitizer" not in proc.stderr
    assert "UndefinedBehaviorSanitizer" not in proc.stderr
    outputs = partial
    assert len(outputs) == len(cases), (len(outputs), len(cases), proc.stdout, proc.stderr)
    return outputs


def check_case(case, out):
    name, nkeys, left, right, budget, mode = case
    expected_rows, expected_counts = reference(left, right, nkeys, mode)
    total, sh, xh = summary(expected_rows)
    assert out["ok"] is True, (name, out)
    assert out["join_type"] == mode, (name, out)
    assert out["total_rows"] == total, (name, mode, out["total_rows"], total)
    assert out["matched_rows"] == expected_counts["matched"], (
        name, mode, out["matched_rows"], expected_counts["matched"])
    assert out["left_unmatched"] == expected_counts["left_unmatched"], (
        name, mode, out["left_unmatched"], expected_counts["left_unmatched"])
    assert out["right_unmatched"] == expected_counts["right_unmatched"], (
        name, mode, out["right_unmatched"], expected_counts["right_unmatched"])
    assert int(out["sum_hash"], 16) == sh, (name, mode, out["sum_hash"], f"{sh:016x}")
    assert int(out["xor_hash"], 16) == xh, (name, mode, out["xor_hash"], f"{xh:016x}")
    if total <= 64:
        assert "rows" in out, (name, mode, out)
        expected_json_rows = [list(row) for row in expected_rows]
        assert out["rows"] == expected_json_rows, (name, mode, out["rows"], expected_json_rows)
    else:
        assert "rows" not in out, (name, mode, "large result must omit rows")
    return expected_rows


def targeted_cases():
    cases = []
    l1 = [
        (1, 10, 0, 0, 100),
        (2, 10, 0, 1, 200),
        (3, 0, 0, 1, 300),
        (4, 20, 0, 0, 400),
    ]
    r1 = [
        (101, 10, 0, 0, 1000),
        (102, 10, 0, 1, 2000),
        (103, 20, 0, 0, 3000),
    ]
    for mode in MODES:
        cases.append((f"null1-{mode}", 1, l1, r1, 1048576, mode))
        cases.append((f"null1-spill-{mode}", 1, l1, r1, 1, mode))

    l2 = [
        (1, 1, 2, 0, 11),
        (2, 1, 0, 2, 22),
        (3, 0, 2, 1, 33),
        (4, 5, 6, 0, 44),
    ]
    r2 = [
        (101, 1, 2, 0, 111),
        (102, 1, 0, 0, 222),
        (103, 1, 2, 2, 333),
        (104, 5, 6, 0, 444),
    ]
    for mode in MODES:
        cases.append((f"null2-{mode}", 2, l2, r2, 1048576, mode))
        cases.append((f"null2-tiny-{mode}", 2, l2, r2, 16, mode))

    cases.append(("empty", 1, [], [], 1048576, "FULL"))
    cases.append(("empty-left", 1, [], [(1, 1, 0, 0, 1)], 1048576, "FULL"))
    cases.append(("empty-right", 1, [(1, 1, 0, 0, 1)], [], 1048576, "FULL"))
    return cases


def random_case(seed, nkeys, nl, nr, budget, mode, skew=False):
    rng = random.Random(seed)
    left = []
    right = []
    hot_key = (7, 9) if nkeys == 2 else (7, 0)
    for i in range(nl):
        if skew and rng.random() < 0.68:
            k0, k1 = hot_key
        else:
            k0 = rng.randint(1, 30)
            k1 = rng.randint(0, 5) if nkeys == 2 else 0
        mask = 0
        if rng.random() < 0.08:
            mask |= 1
            k0 = rng.randint(1, 30)
        if nkeys == 2 and rng.random() < 0.08:
            mask |= 2
            k1 = rng.randint(0, 5)
        left.append((i + 1, k0, k1, mask, rng.randint(-1000, 1000)))
    for i in range(nr):
        if skew and rng.random() < 0.62:
            k0, k1 = hot_key
        else:
            k0 = rng.randint(1, 30)
            k1 = rng.randint(0, 5) if nkeys == 2 else 0
        mask = 0
        if rng.random() < 0.08:
            mask |= 1
        if nkeys == 2 and rng.random() < 0.08:
            mask |= 2
        right.append((10000 + i, k0, k1, mask, rng.randint(-1000, 1000)))
    return (f"random-{seed}-{mode}-{budget}-{skew}", nkeys, left, right, budget, mode)


def main():
    TMP_ROOT.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(TMP_ROOT)) as td_name:
        td = Path(td_name)
        cases = targeted_cases()
        for seed in range(12):
            for nkeys in (1, 2):
                for mode in MODES:
                    cases.append(random_case(1000 + seed, nkeys, 80, 70, 1048576, mode))
                    cases.append(random_case(2000 + seed, nkeys, 120, 110, 2048, mode))
        cases.append(random_case(9001, 2, 900, 500, 1, "INNER", skew=True))
        cases.append(random_case(9002, 2, 900, 500, 1, "LEFT", skew=True))
        cases.append(random_case(9003, 2, 900, 500, 1, "FULL", skew=True))
        cases.append(random_case(9004, 1, 1200, 20, 1, "INNER", skew=True))

        outputs = run_suite(cases, td)
        fallback_seen = 0
        for case, out in zip(cases, outputs):
            check_case(case, out)
            fallback_seen += int(out.get("skew_fallbacks", 0))

        # Shuffle an independently generated logical case and require identical summaries.
        base = random_case(777, 2, 220, 180, 1048576, "FULL")
        shuffled = (base[0] + "-shuffled", base[1], list(base[2]), list(base[3]),
                    base[4], base[5])
        rng = random.Random(424242)
        rng.shuffle(shuffled[2])
        rng.shuffle(shuffled[3])
        outs = run_suite([base, shuffled], td)
        check_case(base, outs[0])
        check_case(shuffled, outs[1])
        assert outs[0]["sum_hash"] == outs[1]["sum_hash"]
        assert outs[0]["xor_hash"] == outs[1]["xor_hash"]
        assert fallback_seen > 0, "tiny-budget skew suite must use chunked fallback"

    print(f"test_semantics OK ({len(cases) + 2} cases, fallback events={fallback_seen})")


if __name__ == "__main__":
    main()
