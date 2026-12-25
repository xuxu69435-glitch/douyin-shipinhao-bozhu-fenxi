"""Copy selected completed acceptance cases into the desktop for human review."""

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from app.history_import import import_completed_history


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, action="append", required=True,
                        help="Data directory containing analyst.sqlite3 and case-tasks.json")
    parser.add_argument("--target", type=Path, required=True, help="Actual desktop data directory; close the application first")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    sources = [(directory, list(json.loads((directory / "case-tasks.json").read_text(encoding="utf8")).values()))
               for directory in args.source]
    result = import_completed_history(sources, args.target)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(json.dumps(result, ensure_ascii=False))
