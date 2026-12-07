"""Replay a recorded reasoning tree with PUCT selection."""
import json
import math


def check_input(data):
    if not isinstance(data, dict):
        return False
    if not {"name", "root", "nodes", "config"} <= data.keys():
        return False
    if not isinstance(data["name"], str) or not isinstance(data["root"], str):
        return False
    nodes, conf = data["nodes"], data["config"]
    if not isinstance(nodes, dict) or not isinstance(conf, dict):
        return False
    if data["root"] not in nodes:
        return False
    if not {"simulations", "batch_size", "c_puct"} <= conf.keys():
        return False
    for node in nodes.values():
        if not isinstance(node, dict) or not {"children", "value", "terminal"} <= node.keys():
            return False
        if not isinstance(node["children"], list) or not isinstance(node["terminal"], bool):
            return False
        if any(not isinstance(child, str) or child not in nodes for child in node["children"]):
            return False
        if node["children"] and not ("priors" in node or "logits" in node):
            return False
    return True


def load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if check_input(data) else None


def priors(node):
    if "priors" in node:
        return node["priors"]
    weights = [math.exp(x) for x in node["logits"]]
    total = sum(weights)
    return [w / total for w in weights]


def select(nodes, visits, total, conf, nid):
    kids = nodes[nid]["children"]
    explore = math.sqrt(max(1, sum(visits[k] for k in kids)))
    scores = []
    for kid, p in zip(kids, priors(nodes[nid])):
        q = total[kid] / visits[kid] if visits[kid] else 0.0
        scores.append(q + conf["c_puct"] * p * explore / (1 + visits[kid]))
    return kids[scores.index(max(scores))]


def run_file(path):
    data = load(path)
    if data is None:
        return {"error": "INVALID_FIXTURE"}
    nodes, conf, root = data["nodes"], data["config"], data["root"]
    visits = dict.fromkeys(nodes, 0)
    total = dict.fromkeys(nodes, 0.0)
    paths = []
    for _ in range(conf["simulations"]):
        path = [root]
        while not nodes[path[-1]]["terminal"] and visits[path[-1]] > 0:
            child = select(nodes, visits, total, conf, path[-1])
            if child in path:
                return {"error": "INVALID_FIXTURE"}
            path.append(child)
        value = nodes[path[-1]]["value"]
        for nid in path:
            visits[nid] += 1
            total[nid] += value
        paths.append({"path": path, "kind": "terminal" if nodes[path[-1]]["terminal"] else "expand"})
    size = conf["batch_size"]
    waves = [paths[i:i + size] for i in range(0, len(paths), size)]
    stats = [{"id": n, "visits": visits[n], "mean_value": round(total[n] / visits[n], 6)}
             for n in sorted(nodes) if visits[n]]
    best = [root]
    while any(visits[k] for k in nodes[best[-1]]["children"]):
        best.append(max(nodes[best[-1]]["children"], key=lambda k: visits[k]))
    return {"name": data["name"], "error": None, "waves": waves, "virtual_loss_collisions": 0,
            "nodes": stats, "best_action": best[1] if len(best) > 1 else None, "best_path": best}
