"""Minimal baseline greedy/beam decoder."""

import math


def _log_softmax(logits):
    exps = [math.exp(x) for x in logits]
    s = sum(exps)
    return [math.log(e / s) for e in exps]


def beam_decode(config, prefix_logits, default_logits):
    bos = config["bos_token_id"]
    eos = config["eos_token_id"]
    num_beams = config["num_beams"]
    max_new = config["max_new_tokens"]
    num_ret = config["num_return_sequences"]

    beams = [([bos], 0.0, False)]
    steps = 0
    for step in range(1, max_new + 1):
        steps = step
        cands = []
        for seq, lp, fin in beams:
            if fin:
                cands.append((seq, lp, True))
                continue
            key = ",".join(str(x) for x in seq)
            logits = prefix_logits.get(key, default_logits)
            lps = _log_softmax(logits)
            for tok, tlp in enumerate(lps):
                cands.append((seq + [tok], lp + tlp, tok == eos))
        cands.sort(key=lambda x: (-x[1], x[0]))
        beams = cands[:num_beams]
        if all(b[2] for b in beams):
            break

    seqs = [
        {"tokens": s, "finished": f, "raw_log_prob": round(lp, 6), "score": round(lp, 6)}
        for s, lp, f in beams[:num_ret]
    ]
    return {
        "op": "decode",
        "steps_executed": steps,
        "early_stopped": all(b[2] for b in beams),
        "sequences": seqs,
    }


def run_operations(operations):
    return [beam_decode(item["config"], item["prefix_logits"], item["default_logits"]) for item in operations]
