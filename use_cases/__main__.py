"""CLI entrypoint to run all practical use cases for checkpoint-branch-explorer."""
from __future__ import annotations

import argparse
import json
from typing import Sequence

from . import USE_CASE_REGISTRY, run_all_use_cases


def _format_human_summary(payload: dict) -> str:
    lines: list[str] = ["Practical Use Cases (branchlab)", "=" * 48]
    for item in payload["use_cases"]:
        metrics = item["metrics"]
        lines.append(f"\n[{item['slug']}] {item['title']}")
        lines.append(f"  Summary : {item['summary']}")
        saved = metrics.get("node_executions_saved", 0)
        red = metrics.get("node_execution_reduction_pct", 0.0)
        sol = metrics.get("solution_node_executions", 0)
        base = metrics.get("baseline_node_executions", 0)
        lines.append(
            f"  Steps   : {sol} vs {base} baseline ({saved} saved, -{red:.2f}%)"
        )
        pauses_sol = metrics.get("solution_human_pauses", 0)
        pauses_base = metrics.get("baseline_human_pauses", 0)
        lines.append(
            f"  Pauses  : {pauses_sol} vs {pauses_base} baseline"
        )
        lines.append(
            f"  Parity  : {metrics.get('baseline_parity_verified', False)}"
        )
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m use_cases",
        description="Run practical operational use cases for branchlab.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output to stdout.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic integer seed for scenario identifiers (default: 42).",
    )
    parser.add_argument(
        "--use-case",
        choices=sorted(USE_CASE_REGISTRY),
        default=None,
        help="Run a single use case by slug instead of all use cases.",
    )
    args = parser.parse_args(argv)
    payload = run_all_use_cases(seed=args.seed, slug=args.use_case)
    if args.json:
        print(json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True))
    else:
        print(_format_human_summary(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
