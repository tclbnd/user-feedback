import math

NEG_INF = -math.inf


def _log_softmax(row):
    peak = max(row)
    shift = peak + math.log(sum(math.exp(value - peak) for value in row))
    return [value - shift for value in row]


def _log_sum_exp(values):
    peak = max(values)
    if peak == NEG_INF:
        return NEG_INF
    return peak + math.log(sum(math.exp(value - peak) for value in values))


def _rounded(value):
    result = round(value, 6)
    return 0.0 if result == 0 else result


class CTCDecoder:
    def __init__(self, vocab, blank_id=0):
        self.vocab = list(vocab)
        self.blank_id = blank_id

    def greedy(self, logits):
        ids = []
        path_log_prob = 0.0
        previous = None
        for row in logits:
            log_probs = _log_softmax(row)
            best = max(range(len(row)), key=log_probs.__getitem__)
            path_log_prob += log_probs[best]
            if best != self.blank_id and best != previous:
                ids.append(best)
            previous = best
        return {
            "op": "greedy",
            "ok": True,
            "error_code": None,
            "ids": ids,
            "tokens": [self.vocab[index] for index in ids],
            "path_log_prob": _rounded(path_log_prob),
        }

    def ctc_loss(self, logits, target):
        if not isinstance(target, list) or any(
            not isinstance(token, int)
            or isinstance(token, bool)
            or token < 0
            or token >= len(self.vocab)
            or token == self.blank_id
            for token in target
        ):
            return {"op": "ctc_loss", "ok": False, "error_code": "INVALID_TARGET",
                    "loss": None, "log_prob": None}
        blanks_needed = sum(
            1 for previous, current in zip(target, target[1:]) if previous == current
        )
        if len(target) + blanks_needed > len(logits):
            return {"op": "ctc_loss", "ok": False, "error_code": "IMPOSSIBLE_ALIGNMENT",
                    "loss": None, "log_prob": None}
        sequence = [self.blank_id]
        for token in target:
            sequence.append(token)
            sequence.append(self.blank_id)
        frames = [_log_softmax(row) for row in logits]
        alpha = [NEG_INF] * len(sequence)
        alpha[0] = frames[0][sequence[0]]
        if len(sequence) > 1:
            alpha[1] = frames[0][sequence[1]]
        for t in range(1, len(frames)):
            previous, alpha = alpha, [NEG_INF] * len(sequence)
            for s in range(len(sequence)):
                sources = [previous[s]]
                if s >= 1:
                    sources.append(previous[s - 1])
                if (
                    s >= 2
                    and sequence[s] != self.blank_id
                    and sequence[s] != sequence[s - 2]
                ):
                    sources.append(previous[s - 2])
                alpha[s] = _log_sum_exp(sources) + frames[t][sequence[s]]
        if len(sequence) > 1:
            log_prob = _log_sum_exp([alpha[-1], alpha[-2]])
        else:
            log_prob = alpha[-1]
        return {"op": "ctc_loss", "ok": True, "error_code": None,
                "loss": _rounded(-log_prob), "log_prob": _rounded(log_prob)}

    def prefix_beam_search(self, logits, beam_width):
        if not isinstance(beam_width, int) or isinstance(beam_width, bool) or beam_width < 1:
            raise ValueError("beam_width must be a positive integer")
        beams = {(): (0.0, NEG_INF)}  # prefix -> (log p_blank, log p_non_blank)
        for row in logits:
            log_probs = _log_softmax(row)
            candidates = {}
            for prefix, (p_blank, p_non_blank) in beams.items():
                p_total = _log_sum_exp([p_blank, p_non_blank])
                for token, token_log_prob in enumerate(log_probs):
                    if token == self.blank_id:
                        self._accumulate(candidates, prefix,
                                         p_total + token_log_prob, NEG_INF)
                    elif prefix and token == prefix[-1]:
                        self._accumulate(candidates, prefix,
                                         NEG_INF, p_non_blank + token_log_prob)
                        self._accumulate(candidates, prefix + (token,),
                                         NEG_INF, p_blank + token_log_prob)
                    else:
                        self._accumulate(candidates, prefix + (token,),
                                         NEG_INF, p_total + token_log_prob)
            ordered = sorted(
                candidates, key=lambda p: (-_log_sum_exp(candidates[p]), p)
            )
            beams = {prefix: candidates[prefix] for prefix in ordered[:beam_width]}
        result = [
            {
                "ids": list(prefix),
                "tokens": [self.vocab[index] for index in prefix],
                "log_prob": _rounded(_log_sum_exp(probs)),
            }
            for prefix, probs in beams.items()
        ]
        result.sort(key=lambda beam: (-beam["log_prob"], beam["ids"]))
        return {"op": "prefix_beam_search", "ok": True, "error_code": None,
                "beams": result}

    @staticmethod
    def _accumulate(candidates, prefix, p_blank, p_non_blank):
        blank, non_blank = candidates.get(prefix, (NEG_INF, NEG_INF))
        candidates[prefix] = (
            _log_sum_exp([blank, p_blank]),
            _log_sum_exp([non_blank, p_non_blank]),
        )


def run_scenario(vocab, blank_id, operations):
    decoder = CTCDecoder(vocab, blank_id)
    handlers = {"greedy": decoder.greedy, "ctc_loss": decoder.ctc_loss,
                "prefix_beam_search": decoder.prefix_beam_search}
    results = []
    for item in operations:
        arguments = dict(item)
        handler = handlers[arguments.pop("op")]
        results.append(handler(**arguments))
    return results
