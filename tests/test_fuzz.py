import json
import os
import random
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = Path(os.environ.get("GC_BIN", str(ROOT / "compactgc")))
HEAP = 262144
STEPS = 260
SEEDS = 24


def align_size(req):
    return max(16, req + 7) & ~7


def run_script(lines):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "ops.txt"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, timeout=20)
        assert r.returncode == 0, f"rc={r.returncode}\nstderr={r.stderr}\nstdout={r.stdout}"
        return [json.loads(x) for x in r.stdout.splitlines() if x.strip()]


def generate(seed):
    rnd = random.Random(seed)
    lines = [f"INIT {HEAP}"]
    objs = []
    roots = {}
    active = set()
    weaks = {}
    aliases = 0
    weak_id = 0

    for _ in range(STEPS):
        choice = rnd.random()
        if choice < 0.30 or not objs:
            oid = len(objs)
            req = rnd.choice([16, 24, 32, 48, 64, 96, 128, 256, 512, 1024, 2048])
            tag = rnd.randint(1, 2_000_000_000)
            nf = rnd.randint(0, 7)
            name = f"r{oid}"
            lines.append(f"ALLOC {name} {req} {nf} {tag}")
            objs.append({"tag": tag, "req": req, "fields": [None] * nf})
            roots[name] = oid
            active.add(name)
        elif choice < 0.42 and active:
            dst = f"alias{aliases}"
            aliases += 1
            src = rnd.choice(sorted(active))
            lines.append(f"ROOT_SET {dst} {src}")
            roots[dst] = roots[src]
            active.add(dst)
        elif choice < 0.50 and active:
            name = rnd.choice(sorted(active))
            lines.append(f"ROOT_DEL {name}")
            active.remove(name)
            roots.pop(name, None)
        elif choice < 0.72:
            parents = [n for n in sorted(active) if objs[roots[n]]["fields"]]
            if parents:
                parent_name = rnd.choice(parents)
                parent = objs[roots[parent_name]]
                slot = rnd.randrange(len(parent["fields"]))
                if rnd.random() < 0.22:
                    child_token = "null"
                    child_oid = None
                else:
                    child_name = rnd.choice(sorted(active))
                    child_token = child_name
                    child_oid = roots[child_name]
                lines.append(f"SET_FIELD {parent_name} {slot} {child_token}")
                parent["fields"][slot] = child_oid
            else:
                lines.append("GC_STEP 1")
        elif choice < 0.80 and active:
            name = rnd.choice(sorted(active))
            lines.append(f"PIN {name}")
            objs[roots[name]]["pinned"] = True
        elif choice < 0.84 and active:
            name = rnd.choice(sorted(active))
            lines.append(f"UNPIN {name}")
            objs[roots[name]]["pinned"] = False
        elif choice < 0.92 and active:
            wname = f"w{weak_id}"
            weak_id += 1
            root_name = rnd.choice(sorted(active))
            lines.append(f"WEAK_NEW {wname} {root_name}")
            weaks[wname] = roots[root_name]
        elif choice < 0.97:
            lines.append("GC_START")
            if rnd.random() < 0.75:
                lines.append(f"GC_STEP {rnd.randint(1, 16)}")
        else:
            lines.append("GC_FULL")

    lines.append("GC_FULL")
    lines.append("STATS")
    for name in sorted(active):
        lines.append(f"CHECK {name}")
    for name in sorted(weaks):
        lines.append(f"WEAK_GET {name}")
    return lines, objs, roots, active, weaks


def reachable(objs, roots):
    seen = set()
    stack = list(roots.values())
    while stack:
        oid = stack.pop()
        if oid in seen or oid >= len(objs):
            continue
        seen.add(oid)
        for child in objs[oid]["fields"]:
            if child is not None:
                stack.append(child)
    return seen


def test_random_graphs():
    for seed in range(SEEDS):
        lines, objs, roots, active, weaks = generate(seed)
        out = run_script(lines)
        stats = [x for x in out if x.get("op") == "stats"]
        assert stats, f"seed {seed}: missing stats"
        st = stats[-1]
        assert st["dangling_refs"] == 0, (seed, st)
        assert st["corrupted_payloads"] == 0, (seed, st)
        assert st["pinned_moves"] == 0, (seed, st)
        assert st["oom_rejections"] == 0, (seed, st)

        seen = reachable(objs, roots)
        assert st["live_objects"] == len(seen), (seed, st["live_objects"], len(seen))
        expected_used = sum(align_size(o["req"]) for i, o in enumerate(objs) if i in seen)
        assert st["used_bytes"] == expected_used, (seed, st["used_bytes"], expected_used)

        checks = {x["root"]: x for x in out if x.get("op") == "check"}
        for name in active:
            oid = roots[name]
            chk = checks.get(name)
            assert chk is not None and chk["alive"], (seed, name, chk)
            assert chk["tag"] == objs[oid]["tag"], (seed, name, chk, objs[oid])
            expected_tags = [objs[c]["tag"] if c is not None else -1 for c in objs[oid]["fields"]]
            assert chk["child_tags"] == expected_tags, (seed, name, chk["child_tags"], expected_tags)

        weak_outs = {x["name"]: x for x in out if x.get("op") == "weak_get"}
        for wname, oid in weaks.items():
            wo = weak_outs.get(wname)
            assert wo is not None, (seed, wname)
            expected_alive = oid in seen
            assert wo["alive"] is expected_alive, (seed, wname, wo, expected_alive)
            if expected_alive:
                assert wo["tag"] == objs[oid]["tag"], (seed, wname, wo)
            else:
                assert wo["addr"] == -1, (seed, wname, wo)


if __name__ == "__main__":
    test_random_graphs()
    print(f"test_fuzz OK ({SEEDS} seeds)")
