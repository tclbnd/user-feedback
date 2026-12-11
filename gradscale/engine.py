from __future__ import annotations

import hashlib
import json
import math
import resource
import sys
import time
from pathlib import Path
from typing import Any


def _invalid() -> int:
    sys.stdout.write('{"ok":false,"error":"INVALID"}\n')
    return 1


def _validate_cfg(cfg: Any) -> dict[str, Any] | None:
    if not isinstance(cfg, dict):
        return None
    req_ints = ("world_size", "param_size", "steps", "accum_steps", "growth_interval")
    for k in req_ints:
        v = cfg.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or v < 1:
            return None
    req_floats = ("lr", "init_scale", "growth_factor", "backoff_factor", "min_scale", "max_scale")
    for k in req_floats:
        v = cfg.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(float(v)):
            return None
    lr = float(cfg["lr"])
    init_scale = float(cfg["init_scale"])
    gf = float(cfg["growth_factor"])
    bf = float(cfg["backoff_factor"])
    min_s = float(cfg["min_scale"])
    max_s = float(cfg["max_scale"])
    if lr <= 0.0 or init_scale <= 0.0 or gf <= 1.0 or not (0.0 < bf < 1.0) or min_s <= 0.0 or max_s < min_s:
        return None
    fp16_limit = float(cfg.get("fp16_limit", 65504.0))
    if not math.isfinite(fp16_limit) or fp16_limit <= 0.0:
        return None
    seed = cfg.get("seed", 42)
    if not isinstance(seed, int) or isinstance(seed, bool):
        return None

    inj_raw = cfg.get("overflow_inject", [])
    if not isinstance(inj_raw, list):
        return None
    inj_set: set[tuple[int, int, int]] = set()
    for item in inj_raw:
        if not isinstance(item, dict):
            return None
        s, m, r = item.get("step"), item.get("micro"), item.get("rank")
        if any(not isinstance(x, int) or isinstance(x, bool) for x in (s, m, r)):
            return None
        if not (0 <= s < cfg["steps"] and 0 <= m < cfg["accum_steps"] and 0 <= r < cfg["world_size"]):
            return None
        inj_set.add((s, m, r))

    custom = cfg.get("custom_micro_grads")
    if custom is not None:
        if not isinstance(custom, list) or len(custom) != cfg["steps"]:
            return None
        for step_m in custom:
            if not isinstance(step_m, list) or len(step_m) != cfg["accum_steps"]:
                return None
            for micro_r in step_m:
                if not isinstance(micro_r, list) or len(micro_r) != cfg["world_size"]:
                    return None
                for vec in micro_r:
                    if not isinstance(vec, list) or len(vec) != cfg["param_size"]:
                        return None

    return {
        "world_size": cfg["world_size"],
        "param_size": cfg["param_size"],
        "steps": cfg["steps"],
        "accum_steps": cfg["accum_steps"],
        "lr": lr,
        "init_scale": init_scale,
        "growth_factor": gf,
        "backoff_factor": bf,
        "growth_interval": cfg["growth_interval"],
        "min_scale": min_s,
        "max_scale": max_s,
        "fp16_limit": fp16_limit,
        "seed": seed,
        "inj_set": inj_set,
        "custom_micro_grads": custom,
    }


def _gen_micro_grad(seed: int, step: int, micro: int, rank: int, param_size: int) -> list[float]:
    # Deterministic pure-integer splitmix64 PRNG so resume from any step matches continuous exactly!
    state = (
        (seed & 0xFFFFFFFFFFFFFFFF)
        ^ ((step + 1) * 0x9E3779B97F4A7C15)
        ^ ((micro + 1) * 0xBF58476D1CE4E5B9)
        ^ ((rank + 1) * 0x94D049BB133111EB)
    ) & 0xFFFFFFFFFFFFFFFF
    out: list[float] = [0.0] * param_size
    for i in range(param_size):
        state = (state + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
        z = state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
        z = z ^ (z >> 31)
        # Centered gradient in [-0.5, 0.5]
        u = ((z & 0xFFFFFF) / float(0x1000000)) - 0.5
        out[i] = round(u, 6)
    return out


def _partition_slices(param_size: int, world_size: int) -> list[tuple[int, int]]:
    # Evenly distribute the remainder so that every element of [0, param_size)
    # is covered exactly once.  The first ``rem`` ranks receive one extra
    # element; this works for any world size (odd / non power of two) and for
    # param_size < world_size (some ranks get an empty slice).
    base = param_size // world_size
    rem = param_size % world_size
    slices: list[tuple[int, int]] = []
    start = 0
    for r in range(world_size):
        size = base + (1 if r < rem else 0)
        slices.append((start, start + size))
        start += size
    return slices


def ring_allreduce_mean(rank_grads: list[list[float]]) -> list[list[float]]:
    world = len(rank_grads)
    n = len(rank_grads[0])
    if world == 1:
        return [list(rank_grads[0])]

    slices = _partition_slices(n, world)
    bufs = [list(g) for g in rank_grads]

    # Phase 1: Reduce-Scatter over ring.  After world-1 steps rank r owns the
    # fully reduced chunk (r + 1) % world.
    for step in range(world - 1):
        to_send: list[tuple[int, list[float]]] = []
        for r in range(world):
            chunk_idx = (r - step) % world
            lo, hi = slices[chunk_idx]
            to_send.append((chunk_idx, bufs[r][lo:hi]))
        for r in range(world):
            nxt = (r + 1) % world
            chunk_idx, payload = to_send[r]
            lo, hi = slices[chunk_idx]
            dst = bufs[nxt]
            for k in range(hi - lo):
                dst[lo + k] += payload[k]

    # Phase 2: All-Gather over ring.
    for step in range(world - 1):
        to_send_g: list[tuple[int, list[float]]] = []
        for r in range(world):
            chunk_idx = (r + 1 - step) % world
            lo, hi = slices[chunk_idx]
            to_send_g.append((chunk_idx, bufs[r][lo:hi]))
        for r in range(world):
            nxt = (r + 1) % world
            chunk_idx, payload = to_send_g[r]
            lo, hi = slices[chunk_idx]
            bufs[nxt][lo:hi] = payload

    # Exactness pass: re-average from the original per-rank gradients using a
    # compensated (fsum) reduction.  This yields the correctly rounded global
    # arithmetic mean on every rank bit-for-bit, independent of ring order, so
    # no tail element is lost or double counted.  When any rank carries a
    # non-finite value the ring result already propagates inf/nan consistently;
    # skip fsum there since ``inf + -inf`` raises ValueError.
    if n:
        all_finite = all(math.isfinite(v) for g in rank_grads for v in g)
        if all_finite:
            inv_w = 1.0 / float(world)
            exact = [math.fsum(rank_grads[r][i] for r in range(world)) * inv_w for i in range(n)]
            for r in range(world):
                bufs[r] = list(exact)
        else:
            for r in range(world):
                bufs[r] = list(bufs[r])
    return bufs


class DistributedGradRuntime:
    def __init__(self, cfg: dict[str, Any]) -> None:
        self.cfg = cfg
        self.world = cfg["world_size"]
        self.n = cfg["param_size"]
        self.weights: list[list[float]] = [[1.0 + 0.01 * i for i in range(self.n)] for _ in range(self.world)]
        self.accum_bufs: list[list[float]] = [[0.0] * self.n for _ in range(self.world)]
        self.loss_scale: float = cfg["init_scale"]
        self.growth_tracker: int = 0
        self.completed_steps: int = 0
        self.applied_steps: int = 0
        self.skipped_steps: int = 0

    def to_checkpoint(self) -> str:
        return json.dumps({
            "weights": self.weights,
            "loss_scale": self.loss_scale,
            "growth_tracker": self.growth_tracker,
            "completed_steps": self.completed_steps,
            "applied_steps": self.applied_steps,
            "skipped_steps": self.skipped_steps,
        })

    def load_checkpoint(self, raw_json: str) -> None:
        state = json.loads(raw_json)
        self.weights = [[float(x) for x in w] for w in state["weights"]]
        self.accum_bufs = [[0.0] * self.n for _ in range(self.world)]
        # Restore the *live* scaler state, not the initial config values, so a
        # resumed run is bit-for-bit identical to the continuous run.
        self.loss_scale = float(state["loss_scale"])
        self.growth_tracker = int(state["growth_tracker"])
        self.completed_steps = int(state["completed_steps"])
        self.applied_steps = int(state["applied_steps"])
        self.skipped_steps = int(state["skipped_steps"])

    def _get_grad(self, step: int, micro: int, rank: int) -> list[float]:
        custom = self.cfg["custom_micro_grads"]
        if custom is not None:
            return [float(x) for x in custom[step][micro][rank]]
        return _gen_micro_grad(self.cfg["seed"], step, micro, rank, self.n)

    def _clear_accum(self) -> None:
        for r in range(self.world):
            self.accum_bufs[r] = [0.0] * self.n

    def run_steps(self, start_step: int, end_step: int) -> None:
        cfg = self.cfg
        accum = cfg["accum_steps"]
        fp16_limit = cfg["fp16_limit"]
        inj = cfg["inj_set"]
        lr = cfg["lr"]

        for step in range(start_step, end_step):
            # A step is skipped when *any* rank overflows in *any* micro-batch
            # or produces a non-finite value after reduction / de-scaling.
            step_overflow = False

            for micro in range(accum):
                scaled_grads: list[list[float]] = []
                micro_overflow = False
                for r in range(self.world):
                    g = self._get_grad(step, micro, r)
                    if (step, micro, r) in inj:
                        # Guarantee a half-precision overflow regardless of the
                        # current scale: choose the local grad so that its
                        # scaled value is exactly 2 * fp16_limit.
                        g[0] = (fp16_limit * 2.0) / self.loss_scale
                    sg: list[float] = [0.0] * self.n
                    for i in range(self.n):
                        val = g[i] * self.loss_scale
                        if not math.isfinite(val) or abs(val) > fp16_limit:
                            micro_overflow = True
                            sg[i] = float("inf")
                        else:
                            sg[i] = val
                    scaled_grads.append(sg)

                if micro_overflow:
                    step_overflow = True

                reduced = ring_allreduce_mean(scaled_grads)
                for r in range(self.world):
                    ab = self.accum_bufs[r]
                    rr = reduced[r]
                    for i in range(self.n):
                        v = ab[i] + rr[i]
                        if not math.isfinite(v):
                            step_overflow = True
                        ab[i] = v

            if not step_overflow:
                inv_denom = 1.0 / (self.loss_scale * float(accum))
                # De-scale and verify finiteness across *all* ranks before
                # deciding to apply; any non-finite value forces a global skip.
                unscaled: list[list[float]] = []
                for r in range(self.world):
                    ug = [x * inv_denom for x in self.accum_bufs[r]]
                    if any(not math.isfinite(x) for x in ug):
                        step_overflow = True
                    unscaled.append(ug)

            if step_overflow:
                # Global consensus: every rank skips, all accum buffers are
                # cleared, scale backs off (with a positive lower bound) and the
                # stable-step counter resets.
                self._clear_accum()
                self.loss_scale = max(self.loss_scale * cfg["backoff_factor"], cfg["min_scale"])
                self.growth_tracker = 0
                self.skipped_steps += 1
            else:
                for r in range(self.world):
                    w = self.weights[r]
                    ug = unscaled[r]
                    for i in range(self.n):
                        w[i] -= lr * ug[i]
                self._clear_accum()
                self.applied_steps += 1
                self.growth_tracker += 1
                if self.growth_tracker >= cfg["growth_interval"]:
                    self.loss_scale = min(self.loss_scale * cfg["growth_factor"], cfg["max_scale"])
                    self.growth_tracker = 0

            self.completed_steps = step + 1

    def max_rank_diff(self) -> float:
        if self.world <= 1:
            return 0.0
        ref_w = self.weights[0]
        mx = 0.0
        for r in range(1, self.world):
            wr = self.weights[r]
            for i in range(self.n):
                d = abs(wr[i] - ref_w[i])
                if not math.isfinite(d):
                    return float("inf")
                if d > mx:
                    mx = d
        return mx

    def checksum(self) -> str:
        payload = json.dumps({
            "w": [[round(x, 12) for x in row] for row in self.weights],
            "scale": round(self.loss_scale, 12),
            "gt": self.growth_tracker,
            "ap": self.applied_steps,
            "sk": self.skipped_steps,
        }, separators=(",", ":"))
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def run_simulate(cfg_raw: Any) -> dict[str, Any] | None:
    cfg = _validate_cfg(cfg_raw)
    if cfg is None:
        return None
    rt = DistributedGradRuntime(cfg)
    rt.run_steps(0, cfg["steps"])
    diff = rt.max_rank_diff()
    synced = math.isfinite(diff) and diff <= 1e-12
    return {
        "op": "simulate",
        "ok": True,
        "world_size": cfg["world_size"],
        "steps": cfg["steps"],
        "applied_steps": rt.applied_steps,
        "skipped_steps": rt.skipped_steps,
        "final_scale": rt.loss_scale,
        "growth_tracker": rt.growth_tracker,
        "all_ranks_synced": synced,
        "max_rank_diff": 0.0 if diff <= 1e-15 else diff,
        "weights_head": [round(x, 8) for x in rt.weights[0][: min(8, cfg["param_size"])]],
        "checksum": rt.checksum(),
    }


def run_resume(cfg_raw: Any, split_step: int) -> dict[str, Any] | None:
    cfg = _validate_cfg(cfg_raw)
    if cfg is None or not (1 <= split_step < cfg["steps"]):
        return None
    cont = DistributedGradRuntime(cfg)
    cont.run_steps(0, cfg["steps"])
    cont_chk = cont.checksum()

    part1 = DistributedGradRuntime(cfg)
    part1.run_steps(0, split_step)
    ckpt = part1.to_checkpoint()

    part2 = DistributedGradRuntime(cfg)
    part2.load_checkpoint(ckpt)
    part2.run_steps(part2.completed_steps, cfg["steps"])

    res_chk = part2.checksum()
    diff = part2.max_rank_diff()
    synced = math.isfinite(diff) and diff <= 1e-12
    exact = (
        res_chk == cont_chk
        and part2.loss_scale == cont.loss_scale
        and part2.growth_tracker == cont.growth_tracker
        and part2.applied_steps == cont.applied_steps
        and part2.skipped_steps == cont.skipped_steps
    )
    return {
        "op": "resume",
        "ok": True,
        "split_step": split_step,
        "exact_match": exact,
        "all_ranks_synced": synced,
        "final_scale": part2.loss_scale,
        "checksum": res_chk,
        "continuous_checksum": cont_chk,
    }


def _peak_rss_bytes() -> int:
    ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return int(ru) if sys.platform == "darwin" else int(ru) * 1024


def run_bench() -> tuple[int, dict[str, Any]]:
    t0 = time.perf_counter()
    inj = [{"step": 3 + i * 4, "micro": i % 2, "rank": i % 5} for i in range(12)]
    cfg = {
        "world_size": 5,
        "param_size": 137,
        "steps": 60,
        "accum_steps": 2,
        "lr": 0.02,
        "init_scale": 128.0,
        "growth_factor": 2.0,
        "backoff_factor": 0.5,
        "growth_interval": 4,
        "min_scale": 1.0,
        "max_scale": 1024.0,
        "seed": 20261212,
        "overflow_inject": inj,
    }
    sim = run_simulate(cfg)
    res = run_resume(cfg, 27)
    dt = time.perf_counter() - t0
    ok = bool(
        sim
        and res
        and sim["all_ranks_synced"]
        and sim["applied_steps"] == 48
        and sim["skipped_steps"] == 12
        and res["exact_match"]
        and res["all_ranks_synced"]
        and dt <= 0.45
    )
    out = {
        "op": "bench",
        "ok": ok,
        "world_size": 5,
        "param_size": 137,
        "steps": 60,
        "applied_steps": sim["applied_steps"] if sim else 0,
        "skipped_steps": sim["skipped_steps"] if sim else 0,
        "all_ranks_synced": bool(sim and sim["all_ranks_synced"]),
        "resume_exact_match": bool(res and res["exact_match"]),
        "checksum": sim["checksum"] if sim else "0000000000000000",
        "seconds": round(dt, 6),
        "peak_rss_bytes": _peak_rss_bytes(),
    }
    return (0 if ok else 1), out


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 1 and args[0] == "bench":
        rc, out = run_bench()
        sys.stdout.write(json.dumps(out) + "\n")
        return rc
    if len(args) == 2 and args[0] == "simulate":
        try:
            raw = json.loads(Path(args[1]).read_text(encoding="utf-8"))
        except Exception:
            return _invalid()
        res = run_simulate(raw)
        if res is None:
            return _invalid()
        sys.stdout.write(json.dumps(res) + "\n")
        return 0
    if len(args) == 3 and args[0] == "resume":
        try:
            raw = json.loads(Path(args[1]).read_text(encoding="utf-8"))
            split = int(args[2])
            if str(split) != args[2]:
                return _invalid()
        except Exception:
            return _invalid()
        res = run_resume(raw, split)
        if res is None:
            return _invalid()
        sys.stdout.write(json.dumps(res) + "\n")
        return 0
    return _invalid()
