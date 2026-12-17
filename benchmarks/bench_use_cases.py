"""Offline performance and efficiency benchmark harness for branchlab use cases.

Compares checkpoint branching (fork/replay) against a symmetric full-rerun
baseline executing the exact same Node graphs, Review runtime, and atomic
History persistence. Fixture construction is excluded from timed loops,
solution/baseline iterations are order-interleaved to avoid drift bias, and
tracemalloc peak memory is measured in an isolated pass outside wall-clock
timing.
"""
from __future__ import annotations

import argparse
import gc
import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tracemalloc
from typing import Any, Callable, Sequence

from use_cases import (
    USE_CASE_REGISTRY,
    dual_reviewer_approval_replay as uc2,
    postmortem_counterfactual_audit as uc3,
    release_advisory_localization as uc1,
)
from use_cases._validation import fresh_copy, require_strict_int


def _percentile(sorted_values: list[float], fraction: float) -> float:
    if not sorted_values:
        raise ValueError("Cannot compute percentile of empty sample")
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (len(sorted_values) - 1) * fraction
    low = math.floor(rank)
    high = math.ceil(rank)
    if low == high:
        return sorted_values[low]
    weight = rank - low
    return sorted_values[low] * (1.0 - weight) + sorted_values[high] * weight


def _summarize_samples(samples_ms: list[float]) -> dict[str, float]:
    ordered = sorted(samples_ms)
    mean_ms = sum(ordered) / len(ordered)
    p50_ms = _percentile(ordered, 0.50)
    p95_ms = max(p50_ms, _percentile(ordered, 0.95))
    ops_per_sec = 1000.0 / mean_ms if mean_ms > 0 else 0.0
    return {
        "mean_ms": round(mean_ms, 3),
        "p50_ms": round(p50_ms, 3),
        "p95_ms": round(p95_ms, 3),
        "ops_per_sec": round(ops_per_sec, 2),
    }


def _measure_peak_memory_kb(fn: Callable[[Path], Any], work_dir: Path, tag: str) -> float:
    gc.collect()
    was_tracing = tracemalloc.is_tracing()
    if was_tracing:
        tracemalloc.stop()
    tracemalloc.start()
    try:
        fn(work_dir / f"mem_{tag}.json")
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    return round(max(peak_bytes, 1) / 1024.0, 2)


def _build_benchmark_specs(seed: int) -> list[dict[str, Any]]:
    s1 = uc1.build_default_advisory_scenario(seed=seed)
    s2 = uc2.build_default_signoff_scenario(seed=seed)
    s3 = uc3.build_default_postmortem_scenario(seed=seed)

    def sol1(path: Path) -> dict[str, Any]:
        return uc1.run_release_advisory_localization(
            thread=s1["thread"],
            title=s1["title"],
            primary_audience=s1["primary_audience"],
            primary_approval=s1["primary_approval"],
            variants=s1["variants"],
            store_path=path,
            include_baseline=False,
        )

    def base1(path: Path) -> dict[str, Any]:
        return uc1.run_advisory_baseline(
            thread=s1["thread"],
            title=s1["title"],
            primary_audience=s1["primary_audience"],
            primary_approval=s1["primary_approval"],
            variants=s1["variants"],
            store_path=path,
        )

    def sol2(path: Path) -> dict[str, Any]:
        return uc2.run_dual_reviewer_approval_replay(
            thread=s2["thread"],
            title=s2["title"],
            audience=s2["audience"],
            reviewers=s2["reviewers"],
            min_approvals=s2["min_approvals"],
            store_path=path,
            include_baseline=False,
        )

    def base2(path: Path) -> dict[str, Any]:
        return uc2.run_signoff_baseline(
            thread=s2["thread"],
            title=s2["title"],
            audience=s2["audience"],
            reviewers=s2["reviewers"],
            min_approvals=s2["min_approvals"],
            store_path=path,
        )

    def sol3(path: Path) -> dict[str, Any]:
        return uc3.run_postmortem_counterfactual_audit(
            thread=s3["thread"],
            title=s3["title"],
            baseline_audience=s3["baseline_audience"],
            baseline_approval=s3["baseline_approval"],
            merged_note=s3["merged_note"],
            counterfactuals=s3["counterfactuals"],
            strict_cap=s3["strict_cap"],
            normal_cap=s3["normal_cap"],
            store_path=path,
            include_baseline=False,
        )

    def base3(path: Path) -> dict[str, Any]:
        return uc3.run_postmortem_baseline(
            thread=s3["thread"],
            title=s3["title"],
            baseline_audience=s3["baseline_audience"],
            baseline_approval=s3["baseline_approval"],
            merged_note=s3["merged_note"],
            counterfactuals=s3["counterfactuals"],
            strict_cap=s3["strict_cap"],
            normal_cap=s3["normal_cap"],
            store_path=path,
        )

    return [
        {
            "slug": uc1.USE_CASE_META["slug"],
            "solution_fn": sol1,
            "baseline_fn": base1,
            "verify_fn": lambda: uc1.run_default(seed=seed),
        },
        {
            "slug": uc2.USE_CASE_META["slug"],
            "solution_fn": sol2,
            "baseline_fn": base2,
            "verify_fn": lambda: uc2.run_default(seed=seed),
        },
        {
            "slug": uc3.USE_CASE_META["slug"],
            "solution_fn": sol3,
            "baseline_fn": base3,
            "verify_fn": lambda: uc3.run_default(seed=seed),
        },
    ]


def _extract_quality_metrics(verified_payload: dict[str, Any]) -> dict[str, Any]:
    metrics = verified_payload["metrics"]
    if not metrics.get("baseline_parity_verified", False):
        raise RuntimeError(
            f"Baseline parity check failed for {verified_payload['slug']}"
        )
    keep_keys = (
        "solution_node_executions",
        "baseline_node_executions",
        "node_executions_saved",
        "node_execution_reduction_pct",
        "solution_human_pauses",
        "baseline_human_pauses",
        "human_pauses_saved",
        "solution_commits",
        "baseline_commits",
        "commits_saved",
        "solution_checkpoints",
        "baseline_checkpoints",
        "checkpoints_saved",
        "baseline_parity_verified",
        "source_byte_identical",
        "first_leaf_byte_identical",
        "baseline_byte_identical",
        "pause_attacks_blocked",
        "stale_writer_detected",
        "terminal_replay_noop",
        "ambiguous_fork_rejected",
        "step_cap_rollback_verified",
        "rerouted_counterfactuals",
    )
    return {k: metrics[k] for k in keep_keys if k in metrics}


def _benchmark_one(spec: dict[str, Any], *, runs: int) -> dict[str, Any]:
    slug = spec["slug"]
    solution_fn = spec["solution_fn"]
    baseline_fn = spec["baseline_fn"]

    # Deterministic correctness & parity verification outside timed loop.
    verified = spec["verify_fn"]()
    quality_metrics = _extract_quality_metrics(verified)

    sol_samples_ms: list[float] = []
    base_samples_ms: list[float] = []

    with TemporaryDirectory() as bench_dir_str:
        bench_dir = Path(bench_dir_str)

        # Untimed warmup pass for both solution and baseline.
        solution_fn(bench_dir / "warmup_sol.json")
        baseline_fn(bench_dir / "warmup_base.json")

        # Interleaved timed passes to eliminate execution-order drift.
        for idx in range(runs):
            sol_path = bench_dir / f"sol_{idx}.json"
            base_path = bench_dir / f"base_{idx}.json"
            if idx % 2 == 0:
                t0 = time.perf_counter()
                sol_out = solution_fn(sol_path)
                sol_dt = (time.perf_counter() - t0) * 1000.0
                if sol_out["slug"] != slug:
                    raise RuntimeError(f"Unexpected solution output for {slug}")
                sol_samples_ms.append(sol_dt)

                t1 = time.perf_counter()
                base_out = baseline_fn(base_path)
                base_dt = (time.perf_counter() - t1) * 1000.0
                if base_out["total_node_executions"] <= 0:
                    raise RuntimeError(f"Invalid baseline output for {slug}")
                base_samples_ms.append(base_dt)
            else:
                t1 = time.perf_counter()
                base_out = baseline_fn(base_path)
                base_dt = (time.perf_counter() - t1) * 1000.0
                if base_out["total_node_executions"] <= 0:
                    raise RuntimeError(f"Invalid baseline output for {slug}")
                base_samples_ms.append(base_dt)

                t0 = time.perf_counter()
                sol_out = solution_fn(sol_path)
                sol_dt = (time.perf_counter() - t0) * 1000.0
                if sol_out["slug"] != slug:
                    raise RuntimeError(f"Unexpected solution output for {slug}")
                sol_samples_ms.append(sol_dt)

        peak_memory_kb = _measure_peak_memory_kb(solution_fn, bench_dir, "sol")
        baseline_peak_memory_kb = _measure_peak_memory_kb(baseline_fn, bench_dir, "base")

    sol_stats = _summarize_samples(sol_samples_ms)
    base_stats = _summarize_samples(base_samples_ms)
    speedup = round(base_stats["mean_ms"] / sol_stats["mean_ms"], 3)

    return {
        "slug": slug,
        "runs": runs,
        "mean_ms": sol_stats["mean_ms"],
        "p50_ms": sol_stats["p50_ms"],
        "p95_ms": sol_stats["p95_ms"],
        "ops_per_sec": sol_stats["ops_per_sec"],
        "peak_memory_kb": peak_memory_kb,
        "baseline_mean_ms": base_stats["mean_ms"],
        "baseline_p50_ms": base_stats["p50_ms"],
        "baseline_p95_ms": base_stats["p95_ms"],
        "baseline_ops_per_sec": base_stats["ops_per_sec"],
        "baseline_peak_memory_kb": baseline_peak_memory_kb,
        "speedup_vs_baseline": speedup,
        "quality_metrics": quality_metrics,
    }


def run_benchmarks(
    *,
    runs: int = 15,
    seed: int = 42,
    slug: str | None = None,
) -> dict[str, Any]:
    """Run offline benchmarks for all (or one selected) practical use cases."""
    clean_runs = require_strict_int(runs, "runs", min_value=1)
    clean_seed = require_strict_int(seed, "seed")
    specs = _build_benchmark_specs(seed=clean_seed)
    if slug is not None:
        if not isinstance(slug, str) or slug not in USE_CASE_REGISTRY:
            valid = ", ".join(sorted(USE_CASE_REGISTRY))
            raise ValueError(f"Unknown use case {slug!r}; expected one of: {valid}")
        specs = [s for s in specs if s["slug"] == slug]

    entries = [_benchmark_one(spec, runs=clean_runs) for spec in specs]
    return fresh_copy({"seed": clean_seed, "runs": clean_runs, "benchmarks": entries})


def _format_table(payload: dict[str, Any]) -> str:
    header = (
        f"Offline Benchmarks (runs={payload['runs']}, seed={payload['seed']})\n"
        + "=" * 104
        + "\n"
        + f"{'Use Case':<33} {'Mean ms':>8} {'p50 ms':>8} {'p95 ms':>8} "
        + f"{'Base ms':>8} {'Speedup':>8} {'Peak KB':>8} {'Steps Saved':>15}\n"
        + "-" * 104
    )
    rows: list[str] = [header]
    for b in payload["benchmarks"]:
        qm = b["quality_metrics"]
        saved_str = f"{qm['node_executions_saved']} (-{qm['node_execution_reduction_pct']:.2f}%)"
        rows.append(
            f"{b['slug']:<33} {b['mean_ms']:>8.3f} {b['p50_ms']:>8.3f} {b['p95_ms']:>8.3f} "
            f"{b['baseline_mean_ms']:>8.3f} {b['speedup_vs_baseline']:>7.2f}x "
            f"{b['peak_memory_kb']:>8.2f} {saved_str:>15}"
        )
    return "\n".join(rows)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m benchmarks.bench_use_cases",
        description="Run offline benchmarks comparing checkpoint branching vs full reruns.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Emit structured JSON output to stdout.",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=15,
        help="Number of timed iterations per benchmark (default: 15, must be >= 1).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic integer seed (default: 42).",
    )
    parser.add_argument(
        "--use-case",
        choices=sorted(USE_CASE_REGISTRY),
        default=None,
        help="Benchmark a single use case by slug instead of all use cases.",
    )
    args = parser.parse_args(argv)
    if args.runs < 1:
        parser.error("--runs must be >= 1")

    payload = run_benchmarks(runs=args.runs, seed=args.seed, slug=args.use_case)
    if args.json:
        print(json.dumps(payload, sort_keys=True, indent=2, ensure_ascii=True))
    else:
        print(_format_table(payload))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
