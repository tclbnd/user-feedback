"""Autoregressive LLM beam-search decoding state machine.

Implements, using the standard library only:

* numerically stable ``log_softmax`` (no ``math.exp`` overflow on big logits);
* ``min_new_tokens`` EOS masking and ``no_repeat_ngram_size`` n-gram blocking;
* Wu et al. length-penalised beam scoring;
* a separate finished-hypothesis pool so completed sequences never occupy
  active beam slots, together with ``early_stopping`` control;
* grouped Diverse Beam Search with an inter-group Hamming diversity penalty.
"""

import math
from collections import Counter


# --------------------------------------------------------------------------- #
# numeric helpers
# --------------------------------------------------------------------------- #
def log_softmax(logits):
    """Numerically stable log-softmax.

    Subtracting the maximum logit before exponentiating keeps every argument
    of ``math.exp`` <= 0, so arbitrarily large logits cannot overflow.
    """
    m = max(logits)
    exps = [math.exp(x - m) for x in logits]
    z = math.log(sum(exps))
    return [(x - m) - z for x in logits]


def _length_penalty(length, alpha):
    """Wu et al. (2016) length penalty: ((5 + L) / 6) ** alpha."""
    return ((5.0 + length) / 6.0) ** alpha


def _banned_ngram_tokens(seq, n):
    """Tokens that would create a repeated n-gram if appended to ``seq``.

    Every (n-1)-gram prefix already seen in the sequence maps to the set of
    tokens that historically followed it; when the current suffix equals such
    a prefix, the corresponding token is banned for the next step.
    """
    if n <= 0 or len(seq) < n:
        return set()
    seen = {}
    for i in range(len(seq) - n + 1):
        prefix = tuple(seq[i:i + n - 1])
        seen.setdefault(prefix, set()).add(seq[i + n - 1])
    suffix = tuple(seq[-(n - 1):]) if n > 1 else ()
    return seen.get(suffix, set())


class _Candidate:
    """One expanded beam hypothesis."""

    __slots__ = ("tokens", "raw_lp", "length", "score", "is_eos")

    def __init__(self, tokens, raw_lp, length, score, is_eos):
        self.tokens = tokens
        self.raw_lp = raw_lp
        self.length = length
        self.score = score          # length-penalised, pre-diversity score
        self.is_eos = is_eos


# --------------------------------------------------------------------------- #
# core decoder
# --------------------------------------------------------------------------- #
def beam_decode(config, prefix_logits, default_logits):
    bos = config["bos_token_id"]
    eos = config["eos_token_id"]
    vocab_size = config["vocab_size"]
    num_beams = config["num_beams"]
    max_new = config["max_new_tokens"]
    min_new = config.get("min_new_tokens", 0)
    alpha = config.get("length_penalty", 1.0)
    ngram_n = config.get("no_repeat_ngram_size", 0)
    early_stopping = config.get("early_stopping", True)
    num_ret = config["num_return_sequences"]
    num_groups = config.get("num_beam_groups", 1)
    diversity_penalty = config.get("diversity_penalty", 0.0)

    group_size = num_beams // num_groups

    # Per-group state: active beams are (token sequence, cumulative log prob);
    # finished pools hold _Candidate instances, fully separated from active
    # slots so completed hypotheses never block beam expansion.
    active = [[([bos], 0.0)] for _ in range(num_groups)]
    finished = [[] for _ in range(num_groups)]

    steps_executed = 0
    early_stopped = False

    for step in range(1, max_new + 1):
        steps_executed = step
        # Last-token counts of every hypothesis selected by groups 0..g-1
        # *during this step* (both finished and active selections count).
        diversity_counts = Counter()

        for g in range(num_groups):
            candidates = []

            for seq, raw_lp in active[g]:
                key = ",".join(str(t) for t in seq)
                logits = prefix_logits.get(key, default_logits)
                log_probs = log_softmax(logits)

                banned = set()
                if step < min_new:
                    # 1-based generated length of the candidate equals
                    # `step`; EOS is forbidden while that is below
                    # min_new_tokens (the min_new-th token may itself be EOS).
                    banned.add(eos)
                if ngram_n >= 2:
                    banned |= _banned_ngram_tokens(seq, ngram_n)

                for tok in range(vocab_size):
                    if tok in banned:
                        continue
                    new_tokens = seq + [tok]
                    new_lp = raw_lp + log_probs[tok]
                    new_length = len(new_tokens) - 1  # generated tokens only
                    score = new_lp / _length_penalty(new_length, alpha)
                    candidates.append(
                        _Candidate(new_tokens, new_lp, new_length,
                                   score, tok == eos)
                    )

            # Inter-group Hamming diversity penalty (Diverse Beam Search).
            # The adjustment only drives intra-step ranking; the stored Wu
            # length-penalised score stays untouched for finished pools and
            # the final report.
            if num_groups > 1 and diversity_penalty > 0.0:
                ranked_candidates = sorted(
                    candidates,
                    key=lambda c: (
                        -(c.score - diversity_penalty
                          * diversity_counts.get(c.tokens[-1], 0)),
                        c.tokens,
                    ),
                )
            else:
                # Descending penalised score, ties broken by full-token
                # lexicographic order ascending.
                ranked_candidates = sorted(
                    candidates, key=lambda c: (-c.score, c.tokens)
                )

            # Only EOS candidates ranking inside the top group_size may enter
            # this group's finished pool (kept at the best group_size entries).
            for cand in ranked_candidates[:group_size]:
                if cand.is_eos:
                    finished[g].append(cand)
            finished[g].sort(key=lambda c: (-c.score, c.tokens))
            del finished[g][group_size:]

            # Active beams for the next round: first group_size non-EOS
            # candidates, in ranked order.
            next_active = []
            for cand in ranked_candidates:
                if cand.is_eos:
                    continue
                next_active.append((cand.tokens, cand.raw_lp))
                if len(next_active) == group_size:
                    break
            active[g] = next_active

            # Selections of this group feed the diversity counts of later
            # groups within the same step.
            for cand in finished[g]:
                if cand.length == step:
                    diversity_counts[cand.tokens[-1]] += 1
            for seq, _ in next_active:
                diversity_counts[seq[-1]] += 1

        # early_stopping: every group's finished pool is full.
        if early_stopping and all(len(pool) >= group_size for pool in finished):
            early_stopped = True
            break

        # No active beam left in any group (all constrained away): the state
        # machine stalls; keep whatever hypotheses exist.
        if not any(active):
            break

    # Gather final hypotheses: finished ones always, plus active beams for
    # groups whose finished pool is not full (or whenever early stopping is
    # disabled), scored with the current Wu length penalty.
    pool = []
    for g in range(num_groups):
        pool.extend(finished[g])
        if not early_stopping or len(finished[g]) < group_size:
            for seq, raw_lp in active[g]:
                length = len(seq) - 1
                score = raw_lp / _length_penalty(length, alpha)
                pool.append(_Candidate(seq, raw_lp, length, score, False))

    # De-duplicate identical token sequences across groups.
    unique = {}
    for cand in pool:
        key = tuple(cand.tokens)
        if key not in unique:
            unique[key] = cand
    ranked = sorted(unique.values(), key=lambda c: (-c.score, c.tokens))

    sequences = [
        {
            "tokens": cand.tokens,
            "finished": cand.is_eos,
            "raw_log_prob": round(cand.raw_lp, 6),
            "score": round(cand.score, 6),
        }
        for cand in ranked[:num_ret]
    ]
    return {
        "op": "decode",
        "steps_executed": steps_executed,
        "early_stopped": early_stopped,
        "sequences": sequences,
    }


def run_operations(operations):
    return [
        beam_decode(item["config"], item["prefix_logits"], item["default_logits"])
        for item in operations
    ]
