import json
import math
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("RANS_BIN", str(ROOT / "ranscodec")))
TIMEOUT = 60


def run_codec(*args):
    return subprocess.run(
        [str(BIN), *args],
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
    )


def run_script_file(script: Path):
    return run_codec("run", str(script))


def write_script(path: Path, text: str):
    path.write_text(text, encoding="ascii")


def encode_decode(raw: bytes, mode: str = "AUTO", block_size: int = 4096):
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        raw_path = d / "in.bin"
        enc_path = d / "out.rns"
        dec_path = d / "dec.bin"
        script_path = d / "run.txt"
        raw_path.write_bytes(raw)
        write_script(
            script_path,
            f"ENCODE {raw_path} {enc_path} {mode} {block_size}\n"
            f"DECODE {enc_path} {dec_path}\n",
        )
        r = run_script_file(script_path)
        assert r.returncode == 0, f"rc={r.returncode} stdout={r.stdout} stderr={r.stderr}"
        rows = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
        assert len(rows) == 2, rows
        assert rows[0]["ok"] is True and rows[1]["ok"] is True, rows
        assert dec_path.read_bytes() == raw
        return rows[0], enc_path.read_bytes()


def skew_payload(n: int = 65536) -> bytes:
    data = bytearray(n)
    for i in range(96):
        pos = (i * 1009 + 17) % n
        data[pos] = 1 + (i % 255)
    for i in range(320):
        pos = (i * 104729 + 7) % n
        data[pos] = (i * 1103515245 + 12345) & 0xFF
    return bytes(data)


def correlated_payload(n: int = 65536) -> bytes:
    data = bytearray(n)
    for i in range(1, n):
        ctx = data[i - 1] & 0x0F
        data[i] = ((ctx << 4) | ((ctx + 1) & 0x0F)) & 0xFF
    return bytes(data)


def random_payload(n: int = 65536) -> bytes:
    state = 0x123456789ABCDEF0
    out = bytearray(n)
    for i in range(n):
        state ^= (state << 13) & 0xFFFFFFFFFFFFFFFF
        state ^= state >> 7
        state ^= (state << 17) & 0xFFFFFFFFFFFFFFFF
        state &= 0xFFFFFFFFFFFFFFFF
        out[i] = (state >> 32) & 0xFF
    return bytes(out)


def shannon_bytes(data: bytes) -> float:
    counts = [0] * 256
    for b in data:
        counts[b] += 1
    n = len(data)
    bits = 0.0
    for c in counts:
        if c:
            p = c / n
            bits -= c * math.log2(p)
    return bits / 8.0


def test_selftest():
    r = run_codec("selftest")
    assert r.returncode == 0, f"rc={r.returncode} stderr={r.stderr}"
    assert "AddressSanitizer" not in r.stderr
    assert "UndefinedBehaviorSanitizer" not in r.stderr
    result = json.loads(r.stdout.strip())
    assert result["selftest"] == "ok"
    assert result["roundtrip_cases"] >= 72
    assert result["mutation_checks"] >= 170
    print("test_selftest OK", result)


def test_all_payload_classes_and_modes():
    cases = [
        ("empty", b"", "AUTO", 256),
        ("one-zero", b"\x00", "AUTO", 256),
        ("one-byte", b"\x7f", "O0", 256),
        ("constant", b"A" * 100000, "AUTO", 65536),
        ("skew", skew_payload(), "AUTO", 4096),
        ("random", random_payload(), "AUTO", 65536),
        ("correlated", correlated_payload(), "AUTO", 4096),
        ("patterned", bytes((i * 17 + i // 3) & 0xFF for i in range(4096)), "AUTO", 1024),
        ("all-values", bytes(range(256)) * 256, "AUTO", 4096),
        ("repeat", b"AAABBBCCCDDD" * 40, "AUTO", 4096),
    ]
    for name, payload, mode, bs in cases:
        row, _ = encode_decode(payload, mode, bs)
        print(f"roundtrip {name}: bytes={len(payload)} encoded={row['encoded_bytes']} ratio={row['ratio']:.6f}")

    for mode in ("O0", "O1", "RAW"):
        encode_decode(skew_payload(4096), mode, 1024)
        encode_decode(correlated_payload(4096), mode, 1024)
        encode_decode(random_payload(4096), mode, 1024)
    print("test_all_payload_classes_and_modes OK")


def monitor_skew_payload(n: int = 65536) -> bytes:
    data = bytearray(n)
    rare_positions = [
        17, 257, 1023, 4097, 8191, 12345, 20000, 30000,
        40000, 50000, 60000, 65000, 65535, 999, 7777, 55555,
    ]
    rare_values = [1, 2, 3, 4, 5, 6, 7, 8, 0x7F, 0x80, 0xFE, 0xFF,
                    0x2A, 0x55, 0xAA, 0x0F]
    for pos, value in zip(rare_positions, rare_values):
        data[pos % n] = value
    return bytes(data)


def test_compression_quality():
    skew = skew_payload()
    skew_row, skew_enc = encode_decode(skew, "O0", 65536)
    entropy_bytes = shannon_bytes(skew)
    assert skew_row["encoded_bytes"] < len(skew) * 0.1
    print(
        f"sparse-skew quality: encoded={skew_row['encoded_bytes']} "
        f"shannon={entropy_bytes:.1f}"
    )

    monitor = monitor_skew_payload()
    monitor_row, monitor_enc = encode_decode(monitor, "O0", 65536)
    monitor_entropy = shannon_bytes(monitor)
    print(
        f"monitor-skew quality: encoded={monitor_row['encoded_bytes']} "
        f"shannon={monitor_entropy:.1f} ratio={monitor_row['encoded_bytes'] / monitor_entropy:.3f}"
    )
    assert monitor_row["encoded_bytes"] < 256

    corr = correlated_payload()
    o0_row, o0_enc = encode_decode(corr, "O0", 65536)
    o1_row, o1_enc = encode_decode(corr, "O1", 65536)
    assert len(o1_enc) < len(o0_enc) // 4, (len(o1_enc), len(o0_enc))
    print(f"correlation quality: O0={len(o0_enc)} O1={len(o1_enc)}")

    const = b"Z" * 200000
    const_row, _ = encode_decode(const, "AUTO", 65536)
    assert const_row["encoded_bytes"] < 100, const_row
    print(f"constant quality: encoded={const_row['encoded_bytes']}")

    random_data = random_payload()
    random_row, _ = encode_decode(random_data, "AUTO", 65536)
    assert random_row["ratio"] <= 1.005, random_row
    print(f"random expansion ratio={random_row['ratio']:.6f}")
    print("test_compression_quality OK")


def test_corrupt_streams_are_rejected():
    payload = bytes((i * 17 + (i // 3)) & 0xFF for i in range(8192))
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        raw = d / "in.bin"
        good = d / "good.rns"
        script = d / "encode.txt"
        raw.write_bytes(payload)
        write_script(script, f"ENCODE {raw} {good} AUTO 1024\n")
        r = run_script_file(script)
        assert r.returncode == 0, r.stderr
        data = good.read_bytes()
        assert len(data) > 100

        mutations = {
            "truncated-20": data[:20],
            "truncated-half": data[: len(data) // 2],
            "bad-magic": b"XXXXXXXX" + data[8:],
            "bad-block-count": bytearray(data)
            and _mutate_u32(data, 8, 0xFFFFFFFF),
            "huge-raw-len": _mutate_u32(data, 13, 0xFFFFFFFF),
            "flipped-middle": _flip_byte(data, len(data) // 2, 0xA5),
            "zero-table-freq": _flip_byte(data, 28, 0x00),
        }
        for name, bad in mutations.items():
            bad_path = d / f"{name}.rns"
            out_path = d / f"{name}.out"
            bad_path.write_bytes(bytes(bad))
            bad_script = d / f"{name}.txt"
            write_script(bad_script, f"DECODE {bad_path} {out_path}\n")
            r = run_script_file(bad_script)
            assert r.returncode == 0, f"{name}: rc={r.returncode} stderr={r.stderr}"
            rows = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
            assert len(rows) == 1, (name, r.stdout)
            assert rows[0] == {"op": "decode", "ok": False, "error": "CORRUPT"}, (name, rows)
            assert not out_path.exists(), f"{name} wrote output after rejection"
        print("test_corrupt_streams_are_rejected OK", len(mutations), "mutations")


def _mutate_u32(data: bytes, offset: int, value: int) -> bytearray:
    out = bytearray(data)
    out[offset:offset + 4] = value.to_bytes(4, "little")
    return out


def _flip_byte(data: bytes, offset: int, value: int) -> bytearray:
    out = bytearray(data)
    out[offset] = value & 0xFF
    return out


def test_invalid_scripts_and_cli():
    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        cases = [
            "ENCODE /no/such/input /tmp/out AUTO BAD\n",
            "ENCODE /no/such/input /tmp/out AUTO 100\n",
            "ENCODE /no/such/input /tmp/out AUTO 2000000\n",
            "ENCODE /no/such/input /tmp/out AUTO 1024 extra\n",
            "BOGUS command\n",
        ]
        for i, text in enumerate(cases):
            script = d / f"invalid-{i}.txt"
            write_script(script, text)
            r = run_script_file(script)
            assert r.returncode == 1, (i, r.returncode, r.stdout)
            assert json.loads(r.stdout.strip()) == {"error": "INVALID"}, (i, r.stdout)

    r = run_codec()
    assert r.returncode == 2
    r = run_codec("unknown-command")
    assert r.returncode == 2
    r = run_codec("run")
    assert r.returncode == 2
    print("test_invalid_scripts_and_cli OK")


def test_bench_metrics():
    asan_build = "asan" in str(BIN).lower()
    r = run_codec("bench")
    assert r.returncode == 0, f"rc={r.returncode} stdout={r.stdout} stderr={r.stderr}"
    assert "AddressSanitizer" not in r.stderr
    assert "UndefinedBehaviorSanitizer" not in r.stderr
    result = json.loads(r.stdout.strip())
    assert result["ok"] is True
    assert result["roundtrip_exact"] is True
    assert result["corrupt_rejected"] is True
    assert result["raw_bytes"] == 16 * 1024 * 1024
    if not asan_build:
        assert result["seconds"] <= 0.65, result
        assert result["peak_rss_mib"] <= 64.0, result
    else:
        assert result["seconds"] <= 2.0, result
    print("test_bench_metrics OK", result)


if __name__ == "__main__":
    test_selftest()
    test_all_payload_classes_and_modes()
    test_compression_quality()
    test_corrupt_streams_are_rejected()
    test_invalid_scripts_and_cli()
    test_bench_metrics()
    print("test_engine ALL OK")
