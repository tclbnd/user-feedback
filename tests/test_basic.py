import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "mincostflow"


class TestBasic(unittest.TestCase):
    def test_small_positive_flow(self):
        lines = [
            "GRAPH 4 5",
            "0 1 4 2",
            "0 2 2 1",
            "1 2 2 1",
            "1 3 3 3",
            "2 3 5 2",
            "SOLVE 0 3 4",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            out = json.loads(r.stdout.strip())
            self.assertTrue(out["ok"] and out["conserved"])
            self.assertEqual(out["flow"], 4)
            self.assertEqual(out["cost"], 16)

    def test_negative_subsidy_and_negative_cycle(self):
        lines = [
            "GRAPH 4 4",
            "0 1 5 -10",
            "1 3 5 3",
            "0 2 5 2",
            "2 3 5 1",
            "SOLVE 0 3 -1",
            "GRAPH 3 3",
            "0 1 5 -2",
            "1 2 5 -2",
            "2 0 5 -2",
            "SOLVE 0 2 -1",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "neg.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True, timeout=10)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertTrue(outs[0]["ok"] and outs[0]["conserved"])
            self.assertEqual(outs[0]["flow"], 10)
            self.assertEqual(outs[0]["cost"], -20)
            self.assertFalse(outs[1]["ok"])
            self.assertEqual(outs[1]["error"], "NEGATIVE_CYCLE")

    def test_parallel_edges_and_flow_limit(self):
        lines = [
            "GRAPH 2 3",
            "0 1 2 7",
            "0 1 3 5",
            "0 1 4 9",
            "SOLVE 0 1 6",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "par.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            out = json.loads(r.stdout.strip())
            self.assertTrue(out["ok"] and out["conserved"])
            self.assertEqual(out["flow"], 6)
            self.assertEqual(out["cost"], 38)

    def test_128bit_cost_no_overflow(self):
        lines = [
            "GRAPH 2 1",
            "0 1 2000000000 9000000000000000000",
            "SOLVE 0 1 2000000000",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "big.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            out = json.loads(r.stdout.strip())
            self.assertTrue(out["ok"] and out["conserved"])
            self.assertEqual(out["flow"], 2000000000)
            self.assertEqual(out["cost"], 18000000000000000000000000000)

    def test_update_edge_uses_original_snapshot(self):
        lines = [
            "GRAPH 4 5",
            "0 1 4 2",
            "0 2 2 1",
            "1 2 2 1",
            "1 3 3 3",
            "2 3 5 2",
            "SOLVE 0 3 4",
            "UPDATE_EDGE 0 0 2",
            "SOLVE 0 3 -1",
            "UPDATE_EDGE 0 4 2",
            "SOLVE 0 3 4",
        ]
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "upd.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True)
            outs = [json.loads(x) for x in r.stdout.strip().splitlines()]
            self.assertEqual(outs[0]["flow"], 4)
            self.assertEqual(outs[0]["cost"], 16)
            self.assertEqual(outs[1], {"op": "update_edge", "ok": True, "idx": 0})
            self.assertEqual(outs[2]["flow"], 2)
            self.assertEqual(outs[2]["cost"], 6)
            self.assertEqual(outs[4]["flow"], 4)
            self.assertEqual(outs[4]["cost"], 16)

    def test_long_negative_acyclic_chain_no_false_cycle(self):
        # 2000 hops with negative but acyclic costs: must not be mistaken for
        # a negative cycle. The optimal flow also exploits residual back-edges
        # to route later units onto the cheaper -5 arcs, so the reference cost
        # is computed by an independent Bellman-Ford SSP pass below.
        n = 2000
        edges = []
        lines = [f"GRAPH {n} {2 * (n - 1)}"]
        for i in range(n - 1):
            edges.append((i, i + 1, 3, -5))
            lines.append(f"{i} {i + 1} 3 {-5}")
        for i in range(n - 1):
            edges.append((i, i + 1, 3, -4))
            lines.append(f"{i} {i + 1} 3 {-4}")
        lines.append(f"SOLVE 0 {n - 1} -1")
        exp_flow, exp_cost = self._brute(n, edges, 0, n - 1, -1)
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "long.txt"
            p.write_text("\n".join(lines) + "\n", encoding="ascii")
            r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True, check=True, timeout=10)
            out = json.loads(r.stdout.strip())
            self.assertTrue(out["ok"] and out["conserved"])
            self.assertEqual(out["flow"], exp_flow)
            self.assertEqual(out["cost"], exp_cost)

    @staticmethod
    def _brute(n, edges, s, t, lim):
        cap = [e[2] for e in edges]
        used = [0] * len(edges)
        flow = cost = 0
        target = 10 ** 18 if lim < 0 else lim
        inf = 10 ** 21
        while flow < target:
            dist = [inf] * n
            prev = [None] * n
            dist[s] = 0
            for _ in range(n):
                changed = False
                for i, (a, b, c, w) in enumerate(edges):
                    if cap[i] - used[i] > 0 and dist[a] < inf and dist[a] + w < dist[b]:
                        dist[b] = dist[a] + w
                        prev[b] = (a, i, 1)
                        changed = True
                    if used[i] > 0 and dist[b] < inf and dist[b] - w < dist[a]:
                        dist[a] = dist[b] - w
                        prev[a] = (b, i, -1)
                        changed = True
                if not changed:
                    break
            if prev[t] is None:
                break
            add = target - flow
            v = t
            while v != s:
                a, i, direction = prev[v]
                add = min(add, (cap[i] - used[i]) if direction == 1 else used[i])
                v = a
            v = t
            while v != s:
                a, i, direction = prev[v]
                used[i] += add if direction == 1 else -add
                v = a
            flow += add
            cost += add * dist[t]
        return flow, cost

    def test_invalid_inputs(self):
        bad = [
            "GRAPH 0 1\n0 0 1 1\n",
            "GRAPH 2 1\n0 5 1 1\n",
            "GRAPH 2 1\n0 1 -1 1\n",
            "FROBNICATE 1 2\n",
            "GRAPH 2 2\n0 1 1 1\n",
        ]
        with tempfile.TemporaryDirectory() as td:
            for i, text in enumerate(bad):
                p = Path(td) / f"bad{i}.txt"
                p.write_text(text, encoding="ascii")
                r = subprocess.run([str(BIN), "run", str(p)], capture_output=True, text=True)
                self.assertEqual(r.returncode, 1, text)
                self.assertEqual(json.loads(r.stdout.strip()), {"error": "INVALID"}, text)


if __name__ == "__main__":
    unittest.main()

