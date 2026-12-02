"""CLI for auditing binary ONNX models."""
import json
import sys
from onnxgraph import audit_model


def main(argv):
    if not argv:
        print("Usage: python3 -B onnx_audit.py <model.onnx> [model2.onnx ...]", file=sys.stderr)
        return 2
    reports = []
    has_err = False
    for path_str in argv:
        try:
            rep = {"file": path_str, **audit_model(path_str)}
        except Exception as exc:
            rep = {
                "file": path_str,
                "valid": False,
                "error": str(exc),
                "ir_version": 0,
                "producer_name": "",
                "opset_imports": [],
                "graph_name": "",
                "inputs": [],
                "outputs": [],
                "node_count": 0,
                "initializers": [],
                "external_weights": [],
                "issues": [],
            }
        if not rep.get("valid"):
            has_err = True
        reports.append(rep)
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 1 if has_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
