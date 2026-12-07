"""读取增益模型评测夹具，输出单行 JSON 评测报告。"""

import argparse
import json
from pathlib import Path

from qiniuplift import UpliftError, evaluate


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
        report = json.dumps(evaluate(doc), ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except UpliftError as error:
        print(json.dumps({"error": {"code": str(error)}}))
        return 1
    except (OverflowError, ValueError):
        print(json.dumps({"error": {"code": "NUMERIC_ERROR"}}))
        return 1
    print(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
