#!/usr/bin/env python3
"""Basic functional tests for N283 (cssflex)."""
import json
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "cssflex"


def run_layout(script: str, expect_rc: int = 0):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "case.txt"
        p.write_text(script, encoding="utf-8")
        r = subprocess.run([str(BIN), "layout", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == expect_rc, (r.returncode, r.stdout, r.stderr)
        return json.loads(r.stdout.strip())


def by_id(res):
    return {n["id"]: n for n in res["nodes"]}


def approx(a, b, tol=1e-3):
    assert abs(a - b) <= tol, f"got {a}, expected {b}"


def main():
    # 1. Basic row grow with cgap and pad
    res = run_layout("""
VIEWPORT 600 200
NODE root - dir=row pad=10,10,10,10 cgap=20 h=100
NODE a root grow=1 basis=0
NODE b root grow=2 basis=0
""")
    assert res["ok"] is True and res["node_count"] == 3
    m = by_id(res)
    # inner_w = 580, gap = 20 -> 560 split 1:2 -> 186.6667 and 373.3333
    approx(m["a"]["x"], 10.0)
    approx(m["a"]["w"], 560.0 / 3.0)
    approx(m["a"]["h"], 80.0)
    approx(m["b"]["x"], 10.0 + 560.0 / 3.0 + 20.0)
    approx(m["b"]["w"], 1120.0 / 3.0)

    # 2. Wrap multiline + order
    res2 = run_layout("""
VIEWPORT 200 300
NODE root - dir=row wrap=wrap rgap=10 cgap=10
NODE n1 root w=90 h=40 order=2
NODE n2 root w=90 h=40 order=1
NODE n3 root w=90 h=50 order=3
""")
    m2 = by_id(res2)
    approx(m2["n2"]["x"], 0.0)
    approx(m2["n2"]["y"], 0.0)
    approx(m2["n1"]["x"], 100.0)
    approx(m2["n1"]["y"], 0.0)
    approx(m2["n3"]["x"], 0.0)
    approx(m2["n3"]["y"], 50.0)
    approx(m2["root"]["h"], 100.0)

    # 3. Invalid script
    bad = run_layout("VIEWPORT -10 100\nNODE root -\n", expect_rc=1)
    assert bad["ok"] is False and bad["error"] == "INVALID"

    # 4. row-reverse mirrors the main axis inside the padding box
    m4 = by_id(run_layout("""
VIEWPORT 300 100
NODE root - dir=row-reverse h=100
NODE a root w=50 h=20
NODE b root w=60 h=30
NODE c root w=40 h=40
"""))
    approx(m4["a"]["x"], 250.0)
    approx(m4["b"]["x"], 190.0)
    approx(m4["c"]["x"], 150.0)

    # 5. column-reverse mirrors the main axis inside the padding box
    m5 = by_id(run_layout("""
VIEWPORT 200 200
NODE root - dir=column-reverse w=100 h=200
NODE a root w=10 h=30
NODE b root w=20 h=40
"""))
    approx(m5["a"]["y"], 170.0)
    approx(m5["b"]["y"], 130.0)

    # 6. wrap-reverse stacks lines bottom-up
    m6 = by_id(run_layout("""
VIEWPORT 300 200
NODE root - dir=row wrap=wrap-reverse h=100 rgap=10 ai=flex-start
NODE a root w=280 h=20
NODE b root w=280 h=30
"""))
    approx(m6["a"]["y"], 80.0)
    approx(m6["b"]["y"], 20.0)

    # 7. justify-content variants in a fixed row
    for jc, ax in (("center", 30.0), ("flex-end", 60.0)):
        m = by_id(run_layout(f"VIEWPORT 100 50\nNODE root - dir=row h=10 jc={jc}\n"
                             "NODE a root w=20 h=10\nNODE b root w=20 h=10\n"))
        approx(m["a"]["x"], ax)
        approx(m["b"]["x"], ax + 20.0)

    m = by_id(run_layout("VIEWPORT 100 50\nNODE root - dir=row h=10 jc=space-between\n"
                        "NODE a root w=20 h=10\nNODE b root w=20 h=10\n"))
    approx(m["a"]["x"], 0.0)
    approx(m["b"]["x"], 80.0)

    m = by_id(run_layout("VIEWPORT 90 50\nNODE root - dir=row h=10 jc=space-around\n"
                        "NODE a root w=30 h=10\nNODE b root w=30 h=10\n"))
    approx(m["a"]["x"], 7.5)
    approx(m["b"]["x"], 52.5)

    m = by_id(run_layout("VIEWPORT 90 50\nNODE root - dir=row h=10 jc=space-evenly\n"
                        "NODE a root w=30 h=10\nNODE b root w=30 h=10\n"))
    approx(m["a"]["x"], 10.0)
    approx(m["b"]["x"], 50.0)

    # 8. min/max conflict: min wins
    m8 = by_id(run_layout("""
VIEWPORT 200 100
NODE root - dir=row h=100
NODE a root basis=100 minw=120 maxw=80
"""))
    approx(m8["a"]["w"], 120.0)

    # 9. shrink weighted by shrink * base
    m9 = by_id(run_layout("""
VIEWPORT 100 100
NODE root - dir=row h=10
NODE a root w=100 shrink=1
NODE b root w=100 shrink=3
"""))
    # overflow 100; weights 100 and 300 -> a loses 25, b loses 75
    approx(m9["a"]["w"], 75.0)
    approx(m9["b"]["w"], 25.0)

    # 10. grow respects available space and gaps
    m10 = by_id(run_layout("""
VIEWPORT 100 100
NODE root - dir=row h=10 cgap=10
NODE a root basis=0 grow=1
NODE b root basis=0 grow=1
NODE c root basis=0 grow=1
"""))
    approx(m10["a"]["w"], 80.0 / 3.0)
    approx(m10["b"]["x"], 80.0 / 3.0 + 10.0)

    # 11. auto margins absorb free space on the main axis
    m11 = by_id(run_layout("""
VIEWPORT 100 50
NODE root - dir=row h=10 jc=center
NODE a root w=20 h=10 margin=auto,0,0,0
NODE b root w=20 h=10
"""))
    approx(m11["a"]["x"], 60.0)
    approx(m11["b"]["x"], 80.0)

    # 12. align-items / align-self cross-axis placement
    m12 = by_id(run_layout("""
VIEWPORT 100 100
NODE root - dir=row h=100 ai=center
NODE a root w=20 h=40
NODE b root w=20 h=40 as=flex-end
NODE c root w=20 h=40 as=flex-start
"""))
    approx(m12["a"]["y"], 30.0)
    approx(m12["b"]["y"], 60.0)
    approx(m12["c"]["y"], 0.0)

    # 13. stretch fills the line for auto cross sizes
    m13 = by_id(run_layout("""
VIEWPORT 100 100
NODE root - dir=row h=100
NODE a root w=20
NODE b root w=20 h=10
"""))
    approx(m13["a"]["h"], 100.0)
    approx(m13["b"]["h"], 10.0)

    # 14. baseline alignment shares the line baseline
    m14 = by_id(run_layout("""
VIEWPORT 100 100
NODE root - dir=row h=100 ai=baseline
NODE a root w=20 h=40 bl=30
NODE b root w=20 h=60 bl=10
"""))
    approx(m14["a"]["y"], 0.0)
    approx(m14["b"]["y"], 20.0)

    # 15. padding/border reduce the content box
    m15 = by_id(run_layout("""
VIEWPORT 100 100
NODE root - dir=row w=100 h=100 pad=5,5,5,5 border=2,2,2,2 cgap=4
NODE a root basis=0 grow=1
"""))
    approx(m15["a"]["x"], 7.0)
    approx(m15["a"]["y"], 7.0)
    approx(m15["a"]["w"], 86.0)
    approx(m15["a"]["h"], 86.0)

    # 16. nested auto height propagates to the parent
    m16 = by_id(run_layout("""
VIEWPORT 200 500
NODE root - dir=column
NODE outer root dir=row pad=10,10,10,10 rgap=0
NODE a outer w=50 h=30
NODE b outer w=60 h=70
"""))
    approx(m16["outer"]["h"], 90.0)
    approx(m16["b"]["x"], 60.0)

    # 17. nested stretch reflows a column child
    m17 = by_id(run_layout("""
VIEWPORT 300 200
NODE root - dir=row h=200
NODE panel root w=100 dir=column
NODE p1 panel basis=0 grow=1
NODE p2 panel basis=0 grow=1
"""))
    approx(m17["panel"]["h"], 200.0)
    approx(m17["p1"]["h"], 100.0)
    approx(m17["p2"]["h"], 100.0)

    # 18. wrap: line breaking with gaps and per-line justify-content
    m18 = by_id(run_layout("""
VIEWPORT 250 300
NODE root - dir=row wrap=wrap h=300 ai=flex-start jc=space-between cgap=10 rgap=10
NODE a root w=100 h=20
NODE b root w=100 h=30
NODE c root w=100 h=40
"""))
    approx(m18["a"]["x"], 0.0)
    approx(m18["b"]["x"], 150.0)
    approx(m18["c"]["x"], 0.0)
    approx(m18["c"]["y"], 150.0)

    # 19. align-content space-between distributes wrapped lines
    m19 = by_id(run_layout("""
VIEWPORT 250 300
NODE root - dir=row wrap=wrap h=300 ac=space-between rgap=10 ai=flex-start
NODE a root w=100 h=20
NODE b root w=100 h=30
NODE c root w=100 h=40
"""))
    approx(m19["a"]["y"], 0.0)
    approx(m19["c"]["y"], 260.0)

    # 20. column wrapping uses row-gap along the main axis and column-gap
    #     between lines
    m20 = by_id(run_layout("""
VIEWPORT 200 100
NODE root - dir=column wrap=wrap w=200 h=100 cgap=10 rgap=5 ai=flex-start
NODE a root w=30 h=60
NODE b root w=30 h=60
NODE c root w=30 h=60
NODE d root w=30 h=20
"""))
    approx(m20["a"]["y"], 0.0)
    approx(m20["b"]["y"], 0.0)
    approx(m20["b"]["x"], 70.0)
    approx(m20["d"]["y"], 65.0)
    approx(m20["d"]["x"], 140.0)

    # 21. deeply nested auto-height containers collapse from the leaves up
    m21 = by_id(run_layout("""
VIEWPORT 400 600
NODE root - dir=column
NODE mid root dir=row pad=5,5,5,5
NODE leaf mid w=40 h=25
NODE leaf2 mid w=60 h=45
"""))
    approx(m21["mid"]["h"], 55.0)
    approx(m21["root"]["h"], 55.0)

    # 22. iterative freeze with min-clamped items redistributes the rest
    m22 = by_id(run_layout("""
VIEWPORT 100 50
NODE root - dir=row h=10
NODE a root w=60 shrink=1
NODE b root w=60 shrink=1 minw=90
NODE c root w=60 shrink=1
"""))
    approx(m22["a"]["w"], 5.0)
    approx(m22["b"]["w"], 90.0)
    approx(m22["c"]["w"], 5.0)

    # 23. min beats max when limits are inverted
    m23 = by_id(run_layout("""
VIEWPORT 300 50
NODE root - dir=row h=10 cgap=10
NODE a root basis=0 grow=1 minw=160 maxw=100
NODE b root basis=0 grow=1
"""))
    approx(m23["a"]["w"], 160.0)
    approx(m23["b"]["w"], 130.0)
    approx(m23["b"]["x"], 170.0)

    # 24. invalid inputs are rejected
    for script in (
        "VIEWPORT 100\nNODE root -\n",
        "NODE root - bogus=1\n",
        "NODE root - w=-1\n",
        "NODE root - rgap=-2\n",
        "NODE root - grow=-1\n",
        "NODE root - maxw=-1\n",
        "NODE root - dir=diagonal\n",
        "NODE child missing\n",
        "NODE a -\nNODE b -\n",
        "NODE root - pad=1,2,3\n",
        "NODE root - margin=1,2,3,4,5\n",
        "NODE root -\nVIEWPORT 10 10\n",
        "NODE root - order=2147483648\n",
        "NODE root -\nNODE root -\n",
        "NODE root - w=1.5.5\n",
        "NODE root - basis=inf\n",
        "NODE root - cw=-1\n",
        "VIEWPORT 1 1\nVIEWPORT 2 2\nNODE root -\n",
    ):
        bad = run_layout(script, expect_rc=1)
        assert bad["ok"] is False and bad["error"] == "INVALID", script

    # 25. missing script file is also INVALID
    r = subprocess.run([str(BIN), "layout", "/nonexistent/n283/case.txt"],
                       capture_output=True, text=True, timeout=20)
    assert r.returncode == 1 and json.loads(r.stdout)["error"] == "INVALID"

    print("test_basic ok")


if __name__ == "__main__":
    main()
