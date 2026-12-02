"""Baseline Agent state updater supporting top-level replace and shallow dict merge."""
import copy
import hashlib
import json


class PatchError(ValueError):
    def __init__(self, message, step=None):
        super().__init__(message)
        self.step = step


def state_fingerprint(state):
    raw = json.dumps(state, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def apply_json_patch(doc, patch):
    if not isinstance(patch, list):
        raise PatchError("Patch must be a list", step=None)
    if not isinstance(doc, dict):
        raise PatchError("Only dict state is supported", step=0)
    for step, item in enumerate(patch):
        if not isinstance(item, dict):
            raise PatchError("Operation must be a dict", step=step)
        op = item.get("op")
        path = item.get("path", "")
        if op != "replace" or not isinstance(path, str) or not path.startswith("/"):
            raise PatchError("Unsupported operation in baseline", step=step)
        key = path[1:]
        if key not in doc:
            raise PatchError("Key not found: %s" % key, step=step)
        doc[key] = item.get("value")
    return doc


def apply_merge_patch(target, patch):
    if isinstance(target, dict) and isinstance(patch, dict):
        merged = dict(target)
        merged.update(patch)
        return merged
    return copy.deepcopy(patch)


def evaluate_case(case):
    if not isinstance(case, dict) or "initial_state" not in case:
        raise ValueError("Case must be a JSON object with 'initial_state'")
    txs = case.get("transactions")
    if not isinstance(txs, list):
        raise ValueError("Case 'transactions' must be a list")

    state = copy.deepcopy(case["initial_state"])
    results = []
    committed_count = 0
    rolled_back_count = 0

    for idx, tx in enumerate(txs):
        if not isinstance(tx, dict) or "patch" not in tx:
            raise ValueError("Invalid transaction #%d" % idx)
        tx_id = tx.get("id") or ("tx-%d" % idx)
        mode = tx.get("mode")
        if mode == "json_patch":
            try:
                state = apply_json_patch(state, tx["patch"])
                committed_count += 1
                results.append({
                    "id": tx_id, "mode": mode, "committed": True,
                    "failed_step": None, "error": None,
                    "state_sha256_prefix": state_fingerprint(state),
                })
            except PatchError as exc:
                rolled_back_count += 1
                results.append({
                    "id": tx_id, "mode": mode, "committed": False,
                    "failed_step": exc.step, "error": str(exc),
                    "state_sha256_prefix": state_fingerprint(state),
                })
        elif mode == "merge_patch":
            state = apply_merge_patch(state, tx["patch"])
            committed_count += 1
            results.append({
                "id": tx_id, "mode": mode, "committed": True,
                "failed_step": None, "error": None,
                "state_sha256_prefix": state_fingerprint(state),
            })
        else:
            raise ValueError("Unsupported transaction mode: %r" % (mode,))

    return {
        "name": case.get("name") or "unnamed",
        "valid": True,
        "error": None,
        "committed_count": committed_count,
        "rolled_back_count": rolled_back_count,
        "results": results,
        "final_state": state,
        "final_sha256_prefix": state_fingerprint(state),
    }
