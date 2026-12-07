import math


class CTCDecoder:
    def __init__(self, vocab, blank_id=0):
        self.vocab = list(vocab)
        self.blank_id = blank_id

    def greedy(self, logits):
        ids = []
        path_log_prob = 0.0
        for row in logits:
            best = max(range(len(row)), key=row.__getitem__)
            path_log_prob += row[best] - math.log(sum(math.exp(value) for value in row))
            if best != self.blank_id and (not ids or best != ids[-1]):
                ids.append(best)
        return {
            "op": "greedy",
            "ok": True,
            "error_code": None,
            "ids": ids,
            "tokens": [self.vocab[index] for index in ids],
            "path_log_prob": round(path_log_prob, 6),
        }

    def ctc_loss(self, logits, target):
        return {"op": "ctc_loss", "ok": False, "error_code": "NOT_IMPLEMENTED",
                "loss": None, "log_prob": None}

    def prefix_beam_search(self, logits, beam_width):
        return {"op": "prefix_beam_search", "ok": False, "error_code": "NOT_IMPLEMENTED",
                "beams": []}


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
