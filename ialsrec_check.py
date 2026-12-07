"""读取隐式反馈矩阵分解夹具，输出单行 JSON 审计报告。"""

import argparse
import json
from pathlib import Path

from ialsrec import ALSError, evaluate


def _reject(token):
    raise ValueError(token)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        doc = json.loads(args.fixture.read_text(encoding="utf-8"), parse_constant=_reject)
    except (OSError, ValueError):
        print(json.dumps({"error": {"code": "BAD_FIXTURE"}}))
        return 1
    try:
        report = evaluate(doc)
    except ALSError as error:
        print(json.dumps({"error": {"code": str(error)}}))
        return 1
    print(json.dumps(report, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
