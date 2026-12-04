"""Baseline ASR WER calculator using naive split and macro-averaged utterance scores."""


def _edit_counts(ref, hyp):
    m, n = len(ref), len(hyp)
    dp = [[0] * (n + 1) for _ in range(m + 1)]
    for i in range(m + 1):
        dp[i][0] = i
    for j in range(n + 1):
        dp[0][j] = j
    for i in range(1, m + 1):
        for j in range(1, n + 1):
            cost = 0 if ref[i - 1] == hyp[j - 1] else 1
            dp[i][j] = min(dp[i - 1][j - 1] + cost, dp[i - 1][j] + 1, dp[i][j - 1] + 1)
    # Backtrack roughly
    i, j = m, n
    h = s = d = ins = 0
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + (0 if ref[i - 1] == hyp[j - 1] else 1):
            if ref[i - 1] == hyp[j - 1]:
                h += 1
            else:
                s += 1
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            d += 1
            i -= 1
        else:
            ins += 1
            j -= 1
    return h, s, d, ins


def evaluate_asr(unit, pairs, normalize=True, strip_diacritics=False, remove_fillers=None):
    per = []
    tot_h = tot_s = tot_d = tot_i = 0
    wers = []
    for item in pairs:
        rt = item["reference"].lower() if normalize else item["reference"]
        ht = item["hypothesis"].lower() if normalize else item["hypothesis"]
        r_toks = rt.split() if unit == "word" else list(rt.replace(" ", ""))
        h_toks = ht.split() if unit == "word" else list(ht.replace(" ", ""))
        h, s, d, ins = _edit_counts(r_toks, h_toks)
        tot_h += h
        tot_s += s
        tot_d += d
        tot_i += ins
        er = (s + d + ins) / len(r_toks) if r_toks else 0.0
        wers.append(er)
        per.append({"utt_id": item["utt_id"], "H": h, "S": s, "D": d, "I": ins, "error_rate": round(er, 6)})
    macro = sum(wers) / len(wers) if wers else 0.0
    return {
        "op": "evaluate",
        "unit": unit,
        "counts": {"H": tot_h, "S": tot_s, "D": tot_d, "I": tot_i},
        "error_rate": round(macro, 6),
        "mer": round(min(1.0, macro), 6),
        "wip": round(max(0.0, 1.0 - macro), 6),
        "wil": round(min(1.0, macro), 6),
        "substitutions": [],
        "deletions": [],
        "insertions": [],
        "per_utterance": per,
        "diagnostics": [],
    }


def run_scenario(operations):
    return [
        evaluate_asr(
            item["unit"],
            item["pairs"],
            normalize=item.get("normalize", True),
            strip_diacritics=item.get("strip_diacritics", False),
            remove_fillers=item.get("remove_fillers"),
        )
        for item in operations
    ]
