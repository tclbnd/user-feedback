import copy
import heapq
import json
import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
TOTAL = 1_000_000_000_000
BINARY = os.environ.get("CHANDYSNAP_BIN", "chandysnap")


class ReferenceCluster:
    """Independent Python re-implementation of the cut semantics."""

    def __init__(self, n, links):
        self.n = n
        self.delay = {(f, t): d for f, t, d in links}
        self.channels = sorted(self.delay)
        self.balance = [TOTAL // n + (i < TOTAL % n) for i in range(n)]
        self.claims = [dict() for _ in range(n)]      # node -> {(home, res): gen}
        self.locks = [dict() for _ in range(n)]       # home -> {res: deque[(node, gen)]}
        self.mail = []
        self.order = 0
        self.now = 0
        self.last_due = {c: 0 for c in self.channels}
        self.snaps = []
        self.open = {c: [] for c in self.channels}    # channel -> recording snap ids
        self.rejected = 0

    def _enqueue(self, src, dst, msg, delay=0):
        # A channel preserves enqueue order for every message, audit markers
        # included, even when nominal delivery times would overtake an earlier
        # send. last_due makes each channel's dues monotonic, which guarantees
        # its FIFO order; the heap then orders equal dues purely by the global
        # enqueue order, exactly as the simulator's delivery queue specifies.
        channel = (src, dst)
        nominal = self.now + (delay if delay else self.delay[channel])
        due = max(self.last_due[channel], nominal)
        self.last_due[channel] = due
        self.order += 1
        heapq.heappush(self.mail, (due, self.order, src, dst, msg))

    def _send(self, src, dst, msg):
        # Markers inherit the channel's last_due too: they must not jump the
        # FIFO queue ahead of traffic sent earlier on the same channel.
        self._enqueue(src, dst, msg)

    def advance(self, tick):
        while self.mail and self.mail[0][0] <= tick:
            due, _gseq, src, dst, msg = heapq.heappop(self.mail)
            self.now = due
            kind = msg[0]
            if kind == "MARK":
                marker_sid = msg[1]
                snap = self.snaps[marker_sid]
                if snap["nodes"][dst] is None:
                    self._freeze(snap, dst)
                    for f, t in self.channels:
                        if t == dst and (f, t) != (src, dst):
                            self.open[(f, t)].append(marker_sid)
                    for f, t in self.channels:
                        if f == dst:
                            self._send(f, t, ("MARK", marker_sid))
                    snap["remaining"] -= 1
                    if snap["remaining"] == 0:
                        snap["done"] = True
                else:
                    self.open[(src, dst)].remove(marker_sid)
                    snap["remaining"] -= 1
                    if snap["remaining"] == 0:
                        snap["done"] = True
                continue
            for open_sid in self.open[(src, dst)]:
                self.snaps[open_sid]["transit"].append(msg)
            if kind == "XFER":
                self.balance[dst] += msg[2]
            elif kind == "LOCK":
                _, gen, res = msg
                self.locks[dst].setdefault(res, []).append((src, gen))
            else:
                _, gen, res = msg
                queue = self.locks[dst][res]
                queue[:] = [c for c in queue if c != (src, gen)]
                if not queue:
                    del self.locks[dst][res]
        # Logical time advances to the requested tick even when nothing is
        # delivered, so messages sent at this tick measure delays from `tick`.
        self.now = tick

    def xfer(self, tick, src, dst, amount, delay):
        self.advance(tick)
        if self.balance[src] < amount:
            self.rejected += 1
            return
        self.balance[src] -= amount
        self._enqueue(src, dst, ("XFER", None, amount), delay)

    def claim(self, tick, kind, node, home, res, gen):
        self.advance(tick)
        key = (home, res)
        if kind == "LOCK":
            if key in self.claims[node]:
                return
            self.claims[node][key] = gen
            if node == home:
                self.locks[home].setdefault(res, []).append((node, gen))
            else:
                self._send(node, home, ("LOCK", gen, res))
        else:
            if key not in self.claims[node]:
                return
            gen = self.claims[node].pop(key)
            if node == home:
                queue = self.locks[home][res]
                queue[:] = [c for c in queue if c != (node, gen)]
                if not queue:
                    del self.locks[home][res]
            else:
                self._send(node, home, ("UNLOCK", gen, res))

    def init_snap(self, tick, sid, node):
        self.advance(tick)
        snap = {"id": sid, "nodes": [None] * self.n,
                "transit": [], "remaining": self.n, "done": False}
        self.snaps.append(snap)
        self._freeze(snap, node)
        for f, t in self.channels:
            if t == node:
                self.open[(f, t)].append(sid)
        for f, t in self.channels:
            if f == node:
                self._send(f, t, ("MARK", sid))
        snap["remaining"] -= 1
        if self.n == 1:
            snap["done"] = True

    def _freeze(self, snap, node):
        # The cut freezes the whole local state at that instant; later claims,
        # releases and deliveries must not alter what this round reports.
        snap["nodes"][node] = {
            "balance": self.balance[node],
            "claims": copy.deepcopy(self.claims[node]),
            "locks": copy.deepcopy(self.locks[node]),
        }

    def drain(self):
        while self.mail:
            tick = self.mail[0][0]
            self.advance(tick)

    def deadlock(self, sid):
        snap = self.snaps[sid]
        frozen = snap["nodes"]
        graph = [set() for _ in range(self.n)]

        def live(node, home, res, gen):
            return frozen[node]["claims"].get((home, res)) == gen

        for home in range(self.n):
            for res, queue in frozen[home]["locks"].items():
                owner, ogen = queue[0]
                if not live(owner, home, res, ogen):
                    continue
                for waiter, wgen in queue[1:]:
                    if live(waiter, home, res, wgen):
                        graph[waiter].add(owner)
        best = []
        path, pos = [], [-1] * self.n

        def dfs(node, start):
            for nxt in sorted(graph[node]):
                if nxt < start:
                    continue
                if nxt == start:
                    candidate = path + [start]
                    if not best or candidate < best:
                        best[:] = candidate
                    return True
                if pos[nxt] != -1:
                    continue
                pos[nxt] = len(path)
                path.append(nxt)
                closed = dfs(nxt, start)
                path.pop()
                pos[nxt] = -1
                if closed and len(best) == 2:
                    return True
            return False

        for start in range(self.n):
            if not graph[start]:
                continue
            path.append(start)
            pos[start] = 0
            dfs(start, start)
            path.pop()
            pos[start] = -1
            if len(best) == 2:
                break
        return best

    def transit_amount(self, sid):
        return sum(m[2] for m in self.snaps[sid]["transit"] if m[0] == "XFER")


def build_scenario(seed):
    rng = random.Random(seed)
    n = rng.randint(3, 6)
    lines = ["NODES " + str(n)]
    links = []
    for f in range(n):
        for t in range(n):
            if f != t:
                d = rng.randint(1, 12)
                links.append((f, t, d))
                lines.append("LINK %d %d %d" % (f, t, d))
    ref = ReferenceCluster(n, links)
    tick = 0
    gen = 0
    snap_count = 0
    for step in range(150):
        tick += rng.randint(0, 2)
        choice = rng.random()
        if choice < 0.62:
            src, dst = rng.sample(range(n), 2)
            amount = rng.randint(1, 5_000)
            delay = rng.randint(1, 20)
            lines.append("%d XFER %d %d %d %d" % (tick, src, dst, amount, delay))
            ref.xfer(tick, src, dst, amount, delay)
        elif choice < 0.9:
            kind = "LOCK" if rng.random() < 0.6 else "UNLOCK"
            node = rng.randrange(n)
            home = rng.randrange(n)
            res = rng.randrange(6)
            gen += 1
            lines.append("%d %s %d %d %d" % (tick, kind, node, home, res))
            ref.claim(tick, kind, node, home, res, gen)
        else:
            node = rng.randrange(n)
            sid = "s%d" % snap_count
            snap_count += 1
            lines.append("%d INIT_SNAP %s %d" % (tick, sid, node))
            ref.init_snap(tick, snap_count - 1, node)
    ref.drain()
    return "\n".join(lines) + "\n", ref


class DifferentialPropertyTest(unittest.TestCase):
    def test_random_streams_match_reference_model(self):
        for seed in range(60):
            with self.subTest(seed=seed):
                text, ref = build_scenario(seed)
                with tempfile.TemporaryDirectory() as work:
                    path = Path(work) / "stream.txt"
                    path.write_text(text)
                    result = subprocess.run(
                        [ROOT / BINARY, "run", path],
                        capture_output=True, text=True, timeout=20,
                    )
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stderr, "", result.stderr)
                report = json.loads(result.stdout)
                self.assertEqual(len(report["snapshots"]), len(ref.snaps))
                self.assertEqual(report["rejected_transfers"], ref.rejected)
                for sid, snap in enumerate(ref.snaps):
                    out = report["snapshots"][sid]
                    for node in range(ref.n):
                        self.assertEqual(out["nodes"][node]["balance"],
                                         snap["nodes"][node]["balance"])
                    in_flight = sum(m[2] for channel in out["in_transit"]
                                    for m in channel["messages"]
                                    if m[0] == "XFER")
                    self.assertEqual(in_flight, ref.transit_amount(sid))
                    self.assertEqual(out["total"], TOTAL)
                    self.assertEqual(out["deadlock"], ref.deadlock(sid))
                self.assertEqual(sum(report["final_balances"]), TOTAL)


if __name__ == "__main__":
    unittest.main()
