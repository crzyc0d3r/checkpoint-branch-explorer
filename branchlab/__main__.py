"""Compare two review forks against a completed source branch."""
import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .demo import run_demo


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, help="Save the demo to a new JSON history")
    args = parser.parse_args()
    if args.store is None:
        with TemporaryDirectory() as folder:
            result = run_demo(Path(folder) / "history.json")
    else:
        if args.store.exists():
            parser.error("Choose an unused path to preserve existing history")
        result = run_demo(args.store)
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
