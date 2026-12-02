import json
import sys
from pathlib import Path
from cmarkrag import ChunkError, chunk_markdown


def main(argv):
    max_bytes = 256
    files = []
    i = 0
    while i < len(argv):
        if argv[i] == "--max-bytes":
            if i + 1 >= len(argv) or not argv[i + 1].isdigit() or int(argv[i + 1]) <= 0:
                print("Invalid --max-bytes value", file=sys.stderr)
                return 2
            max_bytes = int(argv[i + 1])
            i += 2
        elif argv[i].startswith("--"):
            print(f"Unknown option: {argv[i]}", file=sys.stderr)
            return 2
        else:
            files.append(argv[i])
            i += 1
    if not files:
        print("Usage: python3 -B rag_chunk.py [--max-bytes N] <doc.md> [doc2.md ...]", file=sys.stderr)
        return 2

    reports = []
    has_err = False
    for f in files:
        try:
            raw = Path(f).read_bytes()
            rep = chunk_markdown(raw, max_bytes=max_bytes)
            reports.append({"file": f, **rep})
        except (OSError, ChunkError) as exc:
            has_err = True
            reports.append({"file": f, "valid": False, "error": str(exc)})
    print(json.dumps(reports, ensure_ascii=False, indent=2))
    return 1 if has_err else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
