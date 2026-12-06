import argparse
import json
import sys
from pathlib import Path

from app.scoring.verify import check_draw


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m tools.verify_draw",
        description="Check the random tie draw in a saved Quiz Arena result.",
    )
    parser.add_argument("result_file", type=Path, help="the check file saved from the result")
    parser.add_argument("--code", help="the fairness code you saw before the game")
    arguments = parser.parse_args()
    try:
        results = json.loads(arguments.result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"The file could not be read: {error}", file=sys.stderr)
        return 1
    problems = check_draw(results, arguments.code)
    if problems:
        print("The draw check FAILED:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print("The draw check passed.")
    if arguments.code is None:
        print("Add --code to compare with the fairness code you saw before the game.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
