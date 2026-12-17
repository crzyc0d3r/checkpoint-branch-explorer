"""Use Case 1: Multi-audience release advisory localization via checkpoint forking.

Demonstrates how forking immutable workflow checkpoints at different pipeline
depths (post-audience vs post-QA) eliminates redundant upstream execution while
preserving the original published branch byte-for-byte.
"""
from __future__ import annotations

from pathlib import Path
import random
from tempfile import TemporaryDirectory
from typing import Any

from branchlab.runtime import Node, Review
from branchlab.state import encode

from ._validation import (
    fresh_copy,
    require_concrete_sequence,
    require_decision,
    require_mapping,
    require_nonempty_str,
    require_notes,
    require_optional_path,
    require_strict_int,
)

USE_CASE_META: dict[str, str] = {
    "slug": "release_advisory_localization",
    "title": "Multi-Audience Release Advisory Localization",
    "summary": (
        "Fans out a release advisory across target audiences and post-QA approval "
        "holds by forking immutable checkpoints to skip redundant prefix stages."
    ),
    "module": "use_cases/release_advisory_localization.py",
}

_DISCLOSURE_MARKERS = ("cve", "security", "breaking", "rotation", "migration", "token")


def _classify_policy(state: dict[str, Any]) -> dict[str, Any]:
    audience_lower = state["audience"].lower()
    if any(tok in audience_lower for tok in ("enterprise", "compliance", "security", "audit")):
        tier, channel = "regulated", "account-portal"
    elif any(tok in audience_lower for tok in ("sdk", "operator", "ops", "developer", "sre")):
        tier, channel = "technical", "release-feed"
    else:
        tier, channel = "general", "public-blog"
    return {"notes": [f"policy:{tier}|channel:{channel}"]}


def _draft_heading(state: dict[str, Any]) -> dict[str, Any]:
    audience = state["audience"]
    audience_lower = audience.lower()
    if any(tok in audience_lower for tok in ("enterprise", "compliance", "security")):
        prefix = "ENTERPRISE ACTION"
    elif any(tok in audience_lower for tok in ("sdk", "operator", "ops", "developer")):
        prefix = "OPERATOR NOTICE"
    else:
        prefix = "RELEASE UPDATE"
    heading = f"[{prefix}] {state['title']} ({audience})"
    return {"heading": heading, "notes": [f"drafted:{audience}"]}


def _compliance_scan(state: dict[str, Any]) -> dict[str, Any]:
    combined = f"{state['title']} {state['heading']}".lower()
    hits = sum(1 for marker in _DISCLOSURE_MARKERS if marker in combined)
    status = "disclosure-review" if hits >= 2 else "standard-notice"
    return {"notes": [f"compliance:{status}:markers={hits}"]}


def _readability_check(state: dict[str, Any]) -> dict[str, Any]:
    words = len(state["heading"].split())
    grade = "compact" if words <= 12 else "detailed"
    return {"notes": [f"readability:{grade}:words={words}"]}


def _render_preview(state: dict[str, Any]) -> dict[str, Any]:
    preview = f"# {state['heading']}\nAudience: {state['audience']}"
    return {"preview": preview, "notes": ["disposition:published"]}


def _archive_draft(state: dict[str, Any]) -> dict[str, Any]:
    archive = f"HOLD: {state['heading']}"
    return {"archive": archive, "notes": ["disposition:archived"]}


def build_advisory_graph() -> dict[str, Node]:
    """Build an 8-node release advisory graph with two human approval gates."""
    return {
        "audience": Node(("audience", "notes"), ("classify",), question="audience"),
        "classify": Node(("notes",), ("draft",), compute=_classify_policy),
        "draft": Node(("heading", "notes"), ("compliance_scan",), compute=_draft_heading),
        "compliance_scan": Node(("notes",), ("readability_check",), compute=_compliance_scan),
        "readability_check": Node(("notes",), ("approval",), compute=_readability_check),
        "approval": Node(
            ("approval", "notes"),
            ("render", "archive"),
            question="approval",
            choose=lambda s: "render" if s["approval"] == "yes" else "archive",
        ),
        "render": Node(("preview", "notes"), (), compute=_render_preview),
        "archive": Node(("archive", "notes"), (), compute=_archive_draft),
    }


def build_default_advisory_scenario(seed: int = 42) -> dict[str, Any]:
    """Return a deterministic default multi-audience advisory localization scenario."""
    require_strict_int(seed, "seed")
    rng = random.Random(seed)
    minor = 10 + rng.randrange(20)
    patch = rng.randrange(10)
    release_tag = f"v2.{minor}.{patch}"
    return {
        "thread": f"advisory-{release_tag}",
        "title": f"Security Advisory {release_tag}: TLS Rotation and Token Migration",
        "primary_audience": "enterprise-admins",
        "primary_approval": "yes",
        "variants": [
            {
                "variant_id": "sdk_maintainers",
                "fork_stage": "audience",
                "audience": "sdk-maintainers",
                "notes": ["Include migration shim timeline"],
                "approval": "yes",
            },
            {
                "variant_id": "self_hosted_ops",
                "fork_stage": "audience",
                "audience": "self-hosted-operators",
                "notes": ["Flag zero-downtime key rollover"],
                "approval": "yes",
            },
            {
                "variant_id": "public_changelog",
                "fork_stage": "audience",
                "audience": "public-changelog",
                "notes": ["Hold CVE details until embargo lifts"],
                "approval": "no",
            },
            {
                "variant_id": "enterprise_legal_hold",
                "fork_stage": "post_qa",
                "notes": ["Legal hold: verify EU notification window"],
                "approval": "no",
            },
            {
                "variant_id": "enterprise_fast_track",
                "fork_stage": "post_qa",
                "notes": ["Expedited CISO sign-off attached"],
                "approval": "yes",
            },
        ],
    }


def _validate_advisory_args(
    *,
    thread: str,
    title: str,
    primary_audience: str,
    primary_approval: str,
    variants: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    step_cap: int,
    store_path: Path | str | None,
) -> tuple[str, str, str, str, list[dict[str, Any]], int, Path | None]:
    clean_thread = require_nonempty_str(thread, "thread")
    clean_title = require_nonempty_str(title, "title")
    clean_primary_audience = require_nonempty_str(primary_audience, "primary_audience")
    clean_primary_approval = require_decision(primary_approval, "primary_approval")
    clean_cap = require_strict_int(step_cap, "step_cap", min_value=6)
    clean_path = require_optional_path(store_path, "store_path")

    raw_variants = require_concrete_sequence(variants, "variants", min_len=1)
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_variants):
        item = require_mapping(
            entry,
            f"variants[{idx}]",
            required_keys={"variant_id", "fork_stage", "approval"},
            allowed_keys={"variant_id", "fork_stage", "audience", "notes", "approval"},
        )
        vid = require_nonempty_str(item["variant_id"], f"variants[{idx}].variant_id")
        if vid == "source":
            raise ValueError("variant_id 'source' is reserved for the primary branch")
        if vid in seen_ids:
            raise ValueError(f"Duplicate variant_id: {vid!r}")
        seen_ids.add(vid)

        stage = item["fork_stage"]
        if not isinstance(stage, str) or stage not in ("audience", "post_qa"):
            raise ValueError(
                f"variants[{idx}].fork_stage must be 'audience' or 'post_qa'"
            )

        approval = require_decision(item["approval"], f"variants[{idx}].approval")
        raw_notes = item.get("notes", [])
        notes = require_notes(raw_notes, f"variants[{idx}].notes", allow_empty=True)

        if stage == "audience":
            if "audience" not in item or item["audience"] is None:
                raise ValueError(
                    f"variants[{idx}].audience is required when fork_stage='audience'"
                )
            audience = require_nonempty_str(item["audience"], f"variants[{idx}].audience")
        else:
            supplied = item.get("audience")
            if supplied is not None:
                supplied_str = require_nonempty_str(supplied, f"variants[{idx}].audience")
                if supplied_str != clean_primary_audience:
                    raise ValueError(
                        f"variants[{idx}] cannot change audience during 'post_qa' fork"
                    )
            audience = clean_primary_audience

        normalized.append(
            {
                "variant_id": vid,
                "fork_stage": stage,
                "audience": audience,
                "notes": notes,
                "approval": approval,
            }
        )

    return (
        clean_thread,
        clean_title,
        clean_primary_audience,
        clean_primary_approval,
        normalized,
        clean_cap,
        clean_path,
    )


def _execute_full_rerun_baseline(
    *,
    thread: str,
    title: str,
    primary_audience: str,
    primary_approval: str,
    variants: list[dict[str, Any]],
    step_cap: int,
    store_path: Path,
) -> dict[str, Any]:
    """Run every branch independently from root using identical Review mechanics."""
    nodes = build_advisory_graph()
    review = Review(store_path, nodes, version="advisory-v1", cap=step_cap)
    branches_spec = [
        {"variant_id": "source", "audience": primary_audience, "approval": primary_approval},
        *variants,
    ]
    total_executions = 0
    total_pauses = 0
    total_commits = 0
    outcomes: dict[str, dict[str, Any]] = {}

    for spec in branches_spec:
        ask_audience = review.start(thread, title)
        total_commits += 1
        total_pauses += 1
        ask_approval = review.answer(ask_audience.pause, spec["audience"])
        total_commits += 1
        total_pauses += 1
        leaf = review.answer(ask_approval.pause, spec["approval"])
        total_commits += 1
        counts = review.store.counts(thread, leaf.branch)
        total_executions += sum(counts.values())
        state = leaf.state
        outcomes[spec["variant_id"]] = {
            "branch": leaf.branch,
            "audience": state["audience"],
            "heading": state["heading"],
            "approval": state["approval"],
            "disposition_value": state.get("preview") or state.get("archive"),
            "executions": counts,
        }

    return {
        "total_node_executions": total_executions,
        "total_human_pauses": total_pauses,
        "total_commits": total_commits,
        "total_checkpoints": review.store.next_id - 1,
        "outcomes": outcomes,
    }


def run_advisory_baseline(
    *,
    thread: str | None = None,
    title: str | None = None,
    primary_audience: str | None = None,
    primary_approval: str | None = None,
    variants: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    seed: int = 42,
    step_cap: int = 20,
    store_path: Path | str | None = None,
) -> dict[str, Any]:
    """Execute the fair full-rerun baseline independently (for symmetric benchmarking)."""
    defaults = build_default_advisory_scenario(seed=seed)
    c_thread, c_title, c_aud, c_app, c_variants, c_cap, c_path = _validate_advisory_args(
        thread=defaults["thread"] if thread is None else thread,
        title=defaults["title"] if title is None else title,
        primary_audience=defaults["primary_audience"] if primary_audience is None else primary_audience,
        primary_approval=defaults["primary_approval"] if primary_approval is None else primary_approval,
        variants=defaults["variants"] if variants is None else variants,
        step_cap=step_cap,
        store_path=store_path,
    )
    if c_path is None:
        with TemporaryDirectory() as tmpdir:
            res = _execute_full_rerun_baseline(
                thread=c_thread,
                title=c_title,
                primary_audience=c_aud,
                primary_approval=c_app,
                variants=c_variants,
                step_cap=c_cap,
                store_path=Path(tmpdir) / "baseline.json",
            )
    else:
        if c_path.exists():
            raise ValueError("store_path already exists; provide an unused path")
        res = _execute_full_rerun_baseline(
            thread=c_thread,
            title=c_title,
            primary_audience=c_aud,
            primary_approval=c_app,
            variants=c_variants,
            step_cap=c_cap,
            store_path=c_path,
        )
    return fresh_copy(res)


def _execute_checkpoint_localization(
    *,
    thread: str,
    title: str,
    primary_audience: str,
    primary_approval: str,
    variants: list[dict[str, Any]],
    step_cap: int,
    store_path: Path,
    include_baseline: bool,
) -> dict[str, Any]:
    if store_path.exists():
        raise ValueError("store_path already exists; provide an unused path")

    nodes = build_advisory_graph()
    review = Review(store_path, nodes, version="advisory-v1", cap=step_cap)

    ask_audience = review.start(thread, title)
    ask_approval = review.answer(ask_audience.pause, primary_audience)
    source_leaf = review.answer(ask_approval.pause, primary_approval)
    solution_commits = 3
    solution_pauses = 2

    source_snapshot_before = encode(review.store.get(thread, source_leaf.id).as_dict())
    source_lineage = list(review.store.lineage(thread, source_leaf.branch))
    audience_cp = next(r for r in source_lineage if r.next_nodes == ("classify",) and not r.pending)
    post_qa_cp = next(r for r in source_lineage if r.next_nodes == ("approval",) and not r.pending)

    source_counts = review.store.counts(thread, source_leaf.branch)
    branches: list[dict[str, Any]] = [
        {
            "variant_id": "source",
            "fork_stage": "root",
            "branch": source_leaf.branch,
            "leaf_checkpoint_id": source_leaf.id,
            "state": source_leaf.state,
            "executions": source_counts,
            "execution_total": sum(source_counts.values()),
            "versus_source": review.store.compare(thread, source_leaf.branch, source_leaf.branch),
        }
    ]
    total_solution_executions = sum(source_counts.values())

    for spec in variants:
        if spec["fork_stage"] == "audience":
            patch: dict[str, Any] = {"audience": spec["audience"]}
            if spec["notes"]:
                patch["notes"] = list(spec["notes"])
            paused = review.fork(thread, audience_cp.id, patch)
        else:
            patch = {"notes": list(spec["notes"])} if spec["notes"] else {}
            paused = review.fork(thread, post_qa_cp.id, patch)
        solution_commits += 1
        solution_pauses += 1

        leaf = review.answer(paused.pause, spec["approval"])
        solution_commits += 1

        counts = review.store.counts(thread, leaf.branch)
        total_solution_executions += sum(counts.values())
        branches.append(
            {
                "variant_id": spec["variant_id"],
                "fork_stage": spec["fork_stage"],
                "branch": leaf.branch,
                "leaf_checkpoint_id": leaf.id,
                "state": leaf.state,
                "executions": counts,
                "execution_total": sum(counts.values()),
                "versus_source": review.store.compare(thread, source_leaf.branch, leaf.branch),
            }
        )

    source_snapshot_after = encode(review.store.get(thread, source_leaf.id).as_dict())
    source_byte_identical = source_snapshot_after == source_snapshot_before

    published_count = sum(1 for b in branches if "preview" in b["state"])
    archived_count = sum(1 for b in branches if "archive" in b["state"])
    solution_checkpoints = review.store.next_id - 1

    metrics: dict[str, Any] = {
        "total_branches": len(branches),
        "audience_fork_count": sum(1 for v in variants if v["fork_stage"] == "audience"),
        "post_qa_fork_count": sum(1 for v in variants if v["fork_stage"] == "post_qa"),
        "published_count": published_count,
        "archived_count": archived_count,
        "solution_node_executions": total_solution_executions,
        "solution_human_pauses": solution_pauses,
        "solution_commits": solution_commits,
        "solution_checkpoints": solution_checkpoints,
        "source_byte_identical": source_byte_identical,
        "audience_checkpoint_id": audience_cp.id,
        "post_qa_checkpoint_id": post_qa_cp.id,
    }

    if include_baseline:
        with TemporaryDirectory() as base_tmp:
            baseline = _execute_full_rerun_baseline(
                thread=thread,
                title=title,
                primary_audience=primary_audience,
                primary_approval=primary_approval,
                variants=variants,
                step_cap=step_cap,
                store_path=Path(base_tmp) / "baseline.json",
            )
        parity_ok = True
        for b in branches:
            base_out = baseline["outcomes"][b["variant_id"]]
            sol_disp = b["state"].get("preview") or b["state"].get("archive")
            if (
                b["state"]["audience"] != base_out["audience"]
                or b["state"]["heading"] != base_out["heading"]
                or b["state"]["approval"] != base_out["approval"]
                or sol_disp != base_out["disposition_value"]
            ):
                parity_ok = False
                break

        base_execs = baseline["total_node_executions"]
        saved_execs = base_execs - total_solution_executions
        reduction_pct = round((saved_execs / base_execs) * 100.0, 2) if base_execs else 0.0
        metrics.update(
            {
                "baseline_node_executions": base_execs,
                "node_executions_saved": saved_execs,
                "node_execution_reduction_pct": reduction_pct,
                "baseline_human_pauses": baseline["total_human_pauses"],
                "human_pauses_saved": baseline["total_human_pauses"] - solution_pauses,
                "baseline_commits": baseline["total_commits"],
                "commits_saved": baseline["total_commits"] - solution_commits,
                "baseline_checkpoints": baseline["total_checkpoints"],
                "checkpoints_saved": baseline["total_checkpoints"] - solution_checkpoints,
                "baseline_parity_verified": parity_ok,
            }
        )

    return fresh_copy(
        {
            "slug": USE_CASE_META["slug"],
            "title": USE_CASE_META["title"],
            "summary": USE_CASE_META["summary"],
            "metrics": metrics,
            "result": {
                "thread": thread,
                "document_title": title,
                "branches": branches,
            },
        }
    )


def run_release_advisory_localization(
    *,
    thread: str | None = None,
    title: str | None = None,
    primary_audience: str | None = None,
    primary_approval: str | None = None,
    variants: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    seed: int = 42,
    step_cap: int = 20,
    store_path: Path | str | None = None,
    include_baseline: bool = True,
) -> dict[str, Any]:
    """Run multi-audience release advisory localization via checkpoint forking."""
    if type(include_baseline) is not bool:
        raise ValueError("include_baseline must be a bool")
    defaults = build_default_advisory_scenario(seed=seed)
    c_thread, c_title, c_aud, c_app, c_variants, c_cap, c_path = _validate_advisory_args(
        thread=defaults["thread"] if thread is None else thread,
        title=defaults["title"] if title is None else title,
        primary_audience=defaults["primary_audience"] if primary_audience is None else primary_audience,
        primary_approval=defaults["primary_approval"] if primary_approval is None else primary_approval,
        variants=defaults["variants"] if variants is None else variants,
        step_cap=step_cap,
        store_path=store_path,
    )
    if c_path is None:
        with TemporaryDirectory() as tmpdir:
            return _execute_checkpoint_localization(
                thread=c_thread,
                title=c_title,
                primary_audience=c_aud,
                primary_approval=c_app,
                variants=c_variants,
                step_cap=c_cap,
                store_path=Path(tmpdir) / "advisory.json",
                include_baseline=include_baseline,
            )
    return _execute_checkpoint_localization(
        thread=c_thread,
        title=c_title,
        primary_audience=c_aud,
        primary_approval=c_app,
        variants=c_variants,
        step_cap=c_cap,
        store_path=c_path,
        include_baseline=include_baseline,
    )


def run_default(seed: int = 42) -> dict[str, Any]:
    """CLI entrypoint wrapper running the default release advisory scenario."""
    return run_release_advisory_localization(seed=seed, include_baseline=True)
