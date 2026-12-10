import json
import os
import random
import subprocess
import sys
import tempfile
from collections import defaultdict

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if "--asan" in sys.argv:
    DEFAULT_BIN = os.path.join(ROOT, "domtree_asan")
else:
    DEFAULT_BIN = os.path.join(ROOT, "domtree")
BIN = os.environ.get("DOMTREE_BIN", DEFAULT_BIN)
TMP = os.path.join(ROOT, ".tmp")
os.makedirs(TMP, exist_ok=True)
tempfile.tempdir = TMP

OFFSET = 14695981039346656037
PRIME = 1099511628211
MASK = (1 << 64) - 1


def mix(h, val):
    x = (val + 2) & 0xFFFFFFFF
    h ^= x
    h = (h * PRIME) & MASK
    return h


def fnv_hex(h):
    return f"{h:016x}"


def analyze_oracle(n, entry, edges):
    adj = defaultdict(set)
    preds = defaultdict(set)
    for u, v in edges:
        adj[u].add(v)
        preds[v].add(u)

    seen = {entry}
    stack = [entry]
    while stack:
        u = stack.pop()
        for v in adj[u]:
            if v not in seen:
                seen.add(v)
                stack.append(v)
    reach = sorted(seen)

    dom = {u: set(range(n)) for u in reach}
    dom[entry] = {entry}
    changed = True
    while changed:
        changed = False
        for u in reach:
            if u == entry:
                continue
            ps = [p for p in preds[u] if p in seen]
            if not ps:
                continue
            cur = set(range(n))
            for p in ps:
                cur &= dom[p]
            cur.add(u)
            if cur != dom[u]:
                dom[u] = cur
                changed = True

    idom = [-1] * n
    idom[entry] = entry
    for u in reach:
        if u == entry:
            continue
        proper = [d for d in dom[u] if d != u]
        idom[u] = max(proper, key=lambda d: len(dom[d]))

    ih = OFFSET
    for u in range(n):
        ih = mix(ih, idom[u])

    df = {u: set() for u in range(n)}
    for x in reach:
        for y in adj[x]:
            if y not in seen:
                continue
            for u in dom[x]:
                if u != y and u in dom[y]:
                    continue
                df[u].add(y)
    df_lists = [sorted(df[u]) if u in seen else [] for u in range(n)]
    dh = OFFSET
    total = 0
    for u in range(n):
        if u not in seen:
            continue
        vals = df_lists[u]
        total += len(vals)
        dh = mix(dh, u)
        dh = mix(dh, len(vals))
        for w in vals:
            dh = mix(dh, w)

    headers = []
    for h in reach:
        if any(h in dom[p] for p in preds[h] if p in seen):
            headers.append(h)

    # Kosaraju SCC.
    order = []
    vis = set()
    for s in reach:
        if s in vis:
            continue
        vis.add(s)
        st = [(s, 0)]
        while st:
            u, i = st[-1]
            if i < len(adj[u]):
                v = sorted(adj[u])[i]
                st[-1] = (u, i + 1)
                if v in seen and v not in vis:
                    vis.add(v)
                    st.append((v, 0))
            else:
                order.append(u)
                st.pop()

    comp = [-1] * n
    sccs = []
    cid = 0
    for s in reversed(order):
        if comp[s] != -1:
            continue
        comp[s] = cid
        stack = [s]
        nodes = []
        while stack:
            u = stack.pop()
            nodes.append(u)
            for p in preds[u]:
                if p in seen and comp[p] == -1:
                    comp[p] = cid
                    stack.append(p)
        sccs.append(nodes)
        cid += 1

    irred = []
    for nodes in sccs:
        if len(nodes) < 2:
            continue
        c = comp[nodes[0]]
        entries = 0
        for x in nodes:
            if any(p in seen and comp[p] != c for p in preds[x]):
                entries += 1
        if entries >= 2:
            irred.append(sorted(nodes))
    irred.sort(key=lambda xs: xs[0])

    return {
        "reachable": len(reach),
        "idom_hash": fnv_hex(ih),
        "df_hash": fnv_hex(dh),
        "df_total": total,
        "natural_loops": len(headers),
        "irreducible_sccs": len(irred),
        "verified": True,
        "idom": idom,
        "df": df_lists,
        "natural_loop_headers": headers,
        "irreducible_scc_nodes": irred,
    }


def run_binary(lines):
    fd, path = tempfile.mkstemp(suffix=".txt", dir=TMP)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write("\n".join(lines) + "\n")
    try:
        r = subprocess.run([BIN, "run", path], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        with open(os.path.join(TMP, "hang_case.txt"), "w", encoding="ascii") as f:
            f.write("\n".join(lines) + "\n")
        raise
    os.unlink(path)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr, lines)
    rows = [json.loads(x) for x in r.stdout.strip().splitlines() if x.strip()]
    return rows


def case_for_seed(seed):
    rnd = random.Random(seed)
    n = rnd.randint(1, 70)
    entry = rnd.randrange(n) if seed % 3 == 0 else 0
    lines = [f"GRAPH {n} {entry}"]
    edge_counts = defaultdict(int)
    expected = []
    current = set()

    def add(u, v, copies=1):
        for _ in range(copies):
            key = (u, v)
            edge_counts[key] += 1
            current.add(key)
            lines.append(f"EDGE {u} {v}")

    def delete(u, v):
        key = (u, v)
        if edge_counts[key] > 0:
            edge_counts[key] -= 1
            if edge_counts[key] == 0:
                current.discard(key)
            lines.append(f"DEL {u} {v}")
        else:
            # Protocol allows deleting a missing edge; emit it too.
            lines.append(f"DEL {u} {v}")

    # Seed a dense-ish mixed graph, including self loops and duplicates.
    for _ in range(rnd.randint(0, n * 4)):
        kind = rnd.random()
        if kind < 0.12:
            u = rnd.randrange(n)
            add(u, u, rnd.choice([1, 1, 2, 3]))
        elif kind < 0.25:
            u = rnd.randrange(n)
            add(u, rnd.randrange(n), rnd.choice([1, 2, 2]))
        else:
            add(rnd.randrange(n), rnd.randrange(n))

    ops = rnd.randint(1, 80)
    for i in range(ops):
        if i > 0 and i % rnd.randint(2, 6) == 0:
            lines.append("QUERY")
            expected.append(analyze_oracle(n, entry, current))
        action = rnd.random()
        if action < 0.58:
            if rnd.random() < 0.2 and current:
                u, v = rnd.choice(sorted(current))
                add(u, v, rnd.choice([1, 2]))
            else:
                add(rnd.randrange(n), rnd.randrange(n))
        elif action < 0.82 and current:
            u, v = rnd.choice(sorted(current))
            delete(u, v)
        else:
            delete(rnd.randrange(n), rnd.randrange(n))

    lines.append("QUERY")
    expected.append(analyze_oracle(n, entry, current))
    rows = run_binary(lines)
    assert len(rows) == len(expected), (seed, len(rows), len(expected), lines)
    for qi, (got, want) in enumerate(zip(rows, expected)):
        for key in ["reachable", "idom_hash", "df_hash", "df_total",
                    "natural_loops", "irreducible_sccs", "verified", "idom",
                    "df", "natural_loop_headers", "irreducible_scc_nodes"]:
            assert got.get(key) == want[key], (
                "mismatch", seed, "query", qi, "key", key,
                "got", got.get(key), "want", want[key], "lines", lines)


def main():
    seed_count = int(os.environ.get("CORRECTNESS_SEEDS", "48"))
    for seed in range(seed_count):
        case_for_seed(seed)
    print(f"test_correctness OK ({seed_count} randomized mutation cases)")


if __name__ == "__main__":
    main()
