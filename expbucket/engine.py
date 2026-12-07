"""Replay a snapshot for a single domain with one experiment per layer."""
import hashlib


class CaseError(ValueError):
    """Raised when the input file cannot be used."""


def assign_user(user, domain, buckets):
    row = {"user": user, "domain": domain["id"], "arms": []}
    for layer in sorted(domain["layers"], key=lambda item: item["id"]):
        if not layer["experiments"]:
            continue
        exp = layer["experiments"][0]
        digest = hashlib.sha256(f"{layer['salt']}:{user}".encode("utf-8")).digest()
        slot = int.from_bytes(digest[:8], "big") % buckets
        for arm in exp["arms"]:
            lo, hi = arm["range"]
            if lo <= slot < hi:
                row["arms"].append({"layer": layer["id"], "experiment": exp["id"], "arm": arm["name"]})
                break
    return row


def experiment_rows(domains):
    rows = []
    for domain in domains:
        for layer in domain["layers"]:
            for exp in layer["experiments"]:
                rows.append({"id": exp["id"], "layer": layer["id"], "status": "NO_DATA",
                             "srm": None, "guardrails": []})
    return sorted(rows, key=lambda row: row["id"])


def evaluate_case(doc):
    if not isinstance(doc, dict):
        raise CaseError("case must be an object")
    name = doc.get("name")
    if not isinstance(name, str) or not name:
        raise CaseError("name required")
    domains = doc["domains"]
    if not isinstance(domains, list) or not domains:
        raise CaseError("domains must be a non-empty array")
    buckets = doc.get("buckets", 1000)
    if type(buckets) is not int or buckets <= 0:
        raise CaseError("buckets must be a positive integer")
    assignments = [assign_user(user, domains[0], buckets) for user in sorted(doc["users"])]
    return {"name": name, "valid": True, "error": None,
            "assignments": assignments, "experiments": experiment_rows(domains)}
