"""Mutation check: break one spot in a file, run a command, and restore the file.

    uv run python scripts/mutate.py src/stock_agent/calibration.py \
        --old "except ValueError" --new "except TypeError" \
        -- uv run pytest -q tests/test_calibration.py

KILLED (exit 0) means the command failed on the mutated code, so the tests guard that spot;
SURVIVED (exit 1) means they did not notice. OLD must occur exactly once (exit 2 otherwise).
For text spanning lines, pass it with --old-file / --new-file.
"""

import argparse
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Break one spot in a file, run a command, and restore the file."
    )
    parser.add_argument("file", type=Path)
    old = parser.add_mutually_exclusive_group(required=True)
    old.add_argument("--old")
    old.add_argument("--old-file", type=Path)
    new = parser.add_mutually_exclusive_group(required=True)
    new.add_argument("--new")
    new.add_argument("--new-file", type=Path)
    # Split by hand: the command's own options must not reach this parser.
    argv = sys.argv[1:]
    if "--" not in argv or argv.index("--") == len(argv) - 1:
        parser.error("give the command to run after --")
    split = argv.index("--")
    args = parser.parse_args(argv[:split])
    command = argv[split + 1 :]
    old_text = args.old if args.old is not None else args.old_file.read_text()
    new_text = args.new if args.new is not None else args.new_file.read_text()

    original = args.file.read_text()
    if (count := original.count(old_text)) != 1:
        print(f"mutate: the text to replace is found {count} times in {args.file}", file=sys.stderr)
        return 2

    args.file.write_text(original.replace(old_text, new_text))
    try:
        code = subprocess.run(command).returncode
    finally:
        args.file.write_text(original)

    if code != 0:
        print(f"KILLED: the command failed (exit {code}) on the mutated {args.file}")
        return 0
    print(f"SURVIVED: the command passed on the mutated {args.file}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
