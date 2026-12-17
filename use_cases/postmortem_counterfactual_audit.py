"""Use Case 3: Incident postmortem counterfactual audit and step-cap verification.

Demonstrates dynamic conditional route switching on fork, explicit as_node
disambiguation on multi-producer checkpoints, append vs replace reducer
semantics, newest-first lineage forensics, and atomic step-cap rollback.
"""
from __future__ import annotations

from pathlib import Path
import random
from tempfile import TemporaryDirectory
from typing import Any

from branchlab.runtime import Node, Review
from branchlab.state import Checkpoint, FIELDS, encode

from ._validation import (
    fresh_copy,
    require_concrete_sequence,
    require_decision,
    require_mapping,
    require_nonempty_str,
    require_optional_path,
    require_strict_int,
)

USE_CASE_META: dict[str, str] = {
    "slug": "postmortem_counterfactual_audit",
    "title": "Incident Counterfactual Audit & Step-Cap Verification",
    "summary": (
        "Audits incident remediation alternatives using conditional route "
        "rerouting on fork, explicit as_node disambiguation for multi-producer "
        "checkpoints, and atomic step-cap rollback checks."
    ),
    "module": "use_cases/postmortem_counterfactual_audit.py",
}

_ESCALATED_KEYWORDS = ("external", "executive", "regulator", "customer", "board")


def _is_escalated_audience(audience: str) -> bool:
    low = audience.lower()
    return any(tok in low for tok in _ESCALATED_KEYWORDS)


def _triage_incident(state: dict[str, Any]) -> dict[str, Any]:
    sev = "sev1-escalated" if _is_escalated_audience(state["audience"]) else "sev2-internal"
    return {"notes": [f"triage:{sev}"]}


def _choose_triage_route(state: dict[str, Any]) -> str:
    return "escalated_draft" if _is_escalated_audience(state["audience"]) else "standard_draft"


def _standard_draft(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "heading": f"Internal Postmortem: {state['title']} ({state['audience']})",
        "notes": ["route:standard"],
    }


def _escalated_draft(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "heading": f"External Advisory: {state['title']} ({state['audience']})",
        "notes": ["route:escalated"],
    }


def _legal_review(state: dict[str, Any]) -> dict[str, Any]:
    return {"notes": [f"legal_review:cleared:{state['audience']}"]}


def _render_report(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "preview": f"# {state['heading']}",
        "notes": ["outcome:published"],
    }


def _archive_report(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "archive": f"RETRACTED: {state['heading']}",
        "notes": ["outcome:retracted"],
    }


def build_incident_graph() -> dict[str, Node]:
    """Build an 8-node incident postmortem graph with two conditional routers."""
    return {
        "audience": Node(("audience", "notes"), ("triage",), question="audience"),
        "triage": Node(
            ("notes",),
            ("standard_draft", "escalated_draft"),
            compute=_triage_incident,
            choose=_choose_triage_route,
        ),
        "standard_draft": Node(("heading", "notes"), ("approval",), compute=_standard_draft),
        "escalated_draft": Node(("heading", "notes"), ("legal_review",), compute=_escalated_draft),
        "legal_review": Node(("notes",), ("approval",), compute=_legal_review),
        "approval": Node(
            ("approval", "notes"),
            ("render", "archive"),
            question="approval",
            choose=lambda s: "render" if s["approval"] == "yes" else "archive",
        ),
        "render": Node(("preview", "notes"), (), compute=_render_report),
        "archive": Node(("archive", "notes"), (), compute=_archive_report),
    }


def build_default_postmortem_scenario(seed: int = 42) -> dict[str, Any]:
    """Return a deterministic incident counterfactual audit scenario."""
    require_strict_int(seed, "seed")
    rng = random.Random(seed)
    incident_id = f"INC-2026-{100 + rng.randrange(900)}"
    return {
        "thread": f"postmortem-{incident_id}",
        "title": f"{incident_id} Regional Queue Stall Postmortem",
        "baseline_audience": "internal-oncall",
        "baseline_approval": "yes",
        "merged_note": "imported:dual-writer-audit-snapshot",
        "strict_cap": 2,
        "normal_cap": 20,
        "counterfactuals": [
            {
                "scenario_id": "escalate_to_external",
                "fork_target": "merged",
                "as_node": "audience",
                "patch": {
                    "audience": "external-customers",
                    "notes": ["Escalate after SLA breach threshold crossed"],
                },
                "approval": "yes",
            },
            {
                "scenario_id": "retract_internal_draft",
                "fork_target": "merged",
                "as_node": "standard_draft",
                "patch": {
                    "notes": ["Root cause timeline unverified; hold publication"],
                },
                "approval": "no",
            },
            {
                "scenario_id": "executive_briefing_hold",
                "fork_target": "audience",
                "as_node": None,
                "patch": {
                    "audience": "executive-board",
                    "notes": ["Prepare board briefing before external release"],
                },
                "approval": "no",
            },
        ],
    }


def _validate_patch_dict(patch: Any, name: str) -> dict[str, Any]:
    if not isinstance(patch, dict):
        raise ValueError(f"{name} must be a dict, got {type(patch).__name__}")
    cleaned: dict[str, Any] = {}
    for key, val in patch.items():
        if not isinstance(key, str):
            raise ValueError(f"{name} keys must be strings")
        if key not in FIELDS:
            raise ValueError(f"{name} contains unsupported state field {key!r}")
        cleaned[key] = FIELDS[key](val)
    return cleaned


def _validate_postmortem_args(
    *,
    thread: str,
    title: str,
    baseline_audience: str,
    baseline_approval: str,
    merged_note: str,
    counterfactuals: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    strict_cap: int,
    normal_cap: int,
    store_path: Path | str | None,
) -> tuple[str, str, str, str, str, list[dict[str, Any]], int, int, Path | None]:
    clean_thread = require_nonempty_str(thread, "thread")
    clean_title = require_nonempty_str(title, "title")
    clean_base_aud = require_nonempty_str(baseline_audience, "baseline_audience")
    clean_base_app = require_decision(baseline_approval, "baseline_approval")
    clean_merged_note = require_nonempty_str(merged_note, "merged_note")
    clean_strict_cap = require_strict_int(strict_cap, "strict_cap", min_value=1, max_value=3)
    clean_normal_cap = require_strict_int(normal_cap, "normal_cap", min_value=6)
    clean_path = require_optional_path(store_path, "store_path")

    baseline_pre_producer = (
        "legal_review" if _is_escalated_audience(clean_base_aud) else "standard_draft"
    )
    allowed_merged_producers = {baseline_pre_producer, "audience"}
    nodes = build_incident_graph()

    raw_cfs = require_concrete_sequence(counterfactuals, "counterfactuals", min_len=1)
    normalized: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_cfs):
        item = require_mapping(
            entry,
            f"counterfactuals[{idx}]",
            required_keys={"scenario_id", "fork_target", "patch", "approval"},
            allowed_keys={"scenario_id", "fork_target", "as_node", "patch", "approval"},
        )
        sid = require_nonempty_str(item["scenario_id"], f"counterfactuals[{idx}].scenario_id")
        if sid == "baseline":
            raise ValueError("scenario_id 'baseline' is reserved")
        if sid in seen_ids:
            raise ValueError(f"Duplicate scenario_id: {sid!r}")
        seen_ids.add(sid)

        target = item["fork_target"]
        if not isinstance(target, str) or target not in ("audience", "merged"):
            raise ValueError(
                f"counterfactuals[{idx}].fork_target must be 'audience' or 'merged'"
            )

        as_node = item.get("as_node")
        if target == "merged":
            if not isinstance(as_node, str) or as_node not in allowed_merged_producers:
                raise ValueError(
                    f"counterfactuals[{idx}].as_node must be one of "
                    f"{sorted(allowed_merged_producers)} for fork_target='merged'"
                )
            producer_node = as_node
        else:
            if as_node is not None:
                if not isinstance(as_node, str) or as_node != "audience":
                    raise ValueError(
                        f"counterfactuals[{idx}].as_node must be None or 'audience' for fork_target='audience'"
                    )
            producer_node = "audience"

        patch = _validate_patch_dict(item["patch"], f"counterfactuals[{idx}].patch")
        allowed_fields = set(nodes[producer_node].outputs)
        if not set(patch.keys()) <= allowed_fields:
            raise ValueError(
                f"counterfactuals[{idx}].patch fields {sorted(patch.keys())} "
                f"exceed producer {producer_node!r} outputs {sorted(allowed_fields)}"
            )

        approval = require_decision(item["approval"], f"counterfactuals[{idx}].approval")
        normalized.append(
            {
                "scenario_id": sid,
                "fork_target": target,
                "as_node": as_node,
                "patch": patch,
                "approval": approval,
            }
        )

    return (
        clean_thread,
        clean_title,
        clean_base_aud,
        clean_base_app,
        clean_merged_note,
        normalized,
        clean_strict_cap,
        clean_normal_cap,
        clean_path,
    )


def _execute_postmortem_baseline(
    *,
    thread: str,
    title: str,
    baseline_audience: str,
    baseline_approval: str,
    counterfactuals: list[dict[str, Any]],
    normal_cap: int,
    store_path: Path,
) -> dict[str, Any]:
    """Run baseline and every counterfactual independently from root."""
    nodes = build_incident_graph()
    review = Review(store_path, nodes, version="incident-v1", cap=normal_cap)
    runs_spec = [
        {"scenario_id": "baseline", "audience": baseline_audience, "approval": baseline_approval},
        *[
            {
                "scenario_id": cf["scenario_id"],
                "audience": cf["patch"].get("audience", baseline_audience),
                "approval": cf["approval"],
            }
            for cf in counterfactuals
        ],
    ]

    total_executions = 0
    total_pauses = 0
    total_commits = 0
    outcomes: dict[str, dict[str, Any]] = {}

    for spec in runs_spec:
        ask_aud = review.start(thread, title)
        total_commits += 1
        total_pauses += 1
        ask_app = review.answer(ask_aud.pause, spec["audience"])
        total_commits += 1
        total_pauses += 1
        leaf = review.answer(ask_app.pause, spec["approval"])
        total_commits += 1
        counts = review.store.counts(thread, leaf.branch)
        total_executions += sum(counts.values())
        state = leaf.state
        route = "escalated" if "escalated_draft" in counts else "standard"
        outcomes[spec["scenario_id"]] = {
            "branch": leaf.branch,
            "audience": state["audience"],
            "route": route,
            "approval": state["approval"],
            "disposition": "published" if "preview" in state else "retracted",
            "heading": state["heading"],
            "executions": counts,
        }

    return {
        "total_node_executions": total_executions,
        "total_human_pauses": total_pauses,
        "total_commits": total_commits,
        "total_checkpoints": review.store.next_id - 1,
        "outcomes": outcomes,
    }


def run_postmortem_baseline(
    *,
    thread: str | None = None,
    title: str | None = None,
    baseline_audience: str | None = None,
    baseline_approval: str | None = None,
    merged_note: str | None = None,
    counterfactuals: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    strict_cap: int | None = None,
    normal_cap: int | None = None,
    seed: int = 42,
    store_path: Path | str | None = None,
) -> dict[str, Any]:
    """Execute the fair full-rerun baseline independently (for symmetric benchmarking)."""
    defaults = build_default_postmortem_scenario(seed=seed)
    c_thread, c_title, c_aud, c_app, _, c_cfs, _, c_ncap, c_path = _validate_postmortem_args(
        thread=defaults["thread"] if thread is None else thread,
        title=defaults["title"] if title is None else title,
        baseline_audience=defaults["baseline_audience"] if baseline_audience is None else baseline_audience,
        baseline_approval=defaults["baseline_approval"] if baseline_approval is None else baseline_approval,
        merged_note=defaults["merged_note"] if merged_note is None else merged_note,
        counterfactuals=defaults["counterfactuals"] if counterfactuals is None else counterfactuals,
        strict_cap=defaults["strict_cap"] if strict_cap is None else strict_cap,
        normal_cap=defaults["normal_cap"] if normal_cap is None else normal_cap,
        store_path=store_path,
    )
    if c_path is None:
        with TemporaryDirectory() as tmpdir:
            res = _execute_postmortem_baseline(
                thread=c_thread,
                title=c_title,
                baseline_audience=c_aud,
                baseline_approval=c_app,
                counterfactuals=c_cfs,
                normal_cap=c_ncap,
                store_path=Path(tmpdir) / "incident_baseline.json",
            )
    else:
        if c_path.exists():
            raise ValueError("store_path already exists; provide an unused path")
        res = _execute_postmortem_baseline(
            thread=c_thread,
            title=c_title,
            baseline_audience=c_aud,
            baseline_approval=c_app,
            counterfactuals=c_cfs,
            normal_cap=c_ncap,
            store_path=c_path,
        )
    return fresh_copy(res)


def _execute_counterfactual_audit(
    *,
    thread: str,
    title: str,
    baseline_audience: str,
    baseline_approval: str,
    merged_note: str,
    counterfactuals: list[dict[str, Any]],
    strict_cap: int,
    normal_cap: int,
    store_path: Path,
    include_baseline: bool,
) -> dict[str, Any]:
    if store_path.exists():
        raise ValueError("store_path already exists; provide an unused path")

    nodes = build_incident_graph()
    review = Review(store_path, nodes, version="incident-v1", cap=normal_cap)

    ask_aud = review.start(thread, title)
    ask_app = review.answer(ask_aud.pause, baseline_audience)
    baseline_leaf = review.answer(ask_app.pause, baseline_approval)
    solution_commits = 3
    solution_pauses = 2

    baseline_snapshot_before = encode(
        review.store.get(thread, baseline_leaf.id).as_dict()
    )
    baseline_lineage = list(review.store.lineage(thread, baseline_leaf.branch))
    audience_cp = next(
        r for r in baseline_lineage if r.next_nodes == ("triage",) and not r.pending
    )
    pre_approval_cp = next(
        r for r in baseline_lineage if r.next_nodes == ("approval",) and not r.pending
    )
    baseline_counts = review.store.counts(thread, baseline_leaf.branch)
    baseline_route = "escalated" if "escalated_draft" in baseline_counts else "standard"

    # Append a multi-producer checkpoint representing a dual-writer imported snapshot.
    pre_producer = pre_approval_cp.producers[0]
    merged_producers = (pre_producer, "audience")
    merged_state = pre_approval_cp.state
    merged_state["notes"] = [*merged_state.get("notes", []), merged_note]
    merged_cp = Checkpoint(
        thread,
        review.store.next_id,
        pre_approval_cp.id,
        f"b{review.store.next_id}",
        merged_producers,
        encode(merged_state),
        ("approval",),
    )
    review.store.append([merged_cp])
    solution_commits += 1

    # 1) Verify ambiguous fork without as_node fails with zero disk mutation.
    bytes_before_ambig = store_path.read_bytes()
    ambiguous_fork_rejected = False
    try:
        review.fork(thread, merged_cp.id, {"notes": ["unattributed-note"]})
    except ValueError as exc:
        ambiguous_fork_rejected = (
            "Ambiguous" in str(exc) and store_path.read_bytes() == bytes_before_ambig
        )

    # 2) Verify patching an unauthorized field for pre_producer fails without disk write.
    bytes_before_scope = store_path.read_bytes()
    unauthorized_patch_rejected = False
    try:
        review.fork(
            thread,
            merged_cp.id,
            {"audience": "external-customers"},
            as_node=pre_producer,
        )
    except ValueError:
        unauthorized_patch_rejected = store_path.read_bytes() == bytes_before_scope

    # 3) Verify strict step-cap rolls back an over-budget escalated continuation atomically.
    bounded = Review(store_path, nodes, version="incident-v1", cap=strict_cap)
    bytes_before_cap = store_path.read_bytes()
    next_id_before_cap = bounded.store.next_id
    step_cap_rollback_verified = False
    try:
        bounded.fork(
            thread,
            audience_cp.id,
            {"audience": "external-customers", "notes": ["Budget probe"]},
        )
    except ValueError as exc:
        step_cap_rollback_verified = (
            "Step limit exceeded" in str(exc)
            and store_path.read_bytes() == bytes_before_cap
            and bounded.store.next_id == next_id_before_cap
        )

    total_solution_executions = sum(baseline_counts.values())
    baseline_lineage_ids = [r.id for r in baseline_lineage]
    all_lineages_monotonic = baseline_lineage_ids == sorted(
        set(baseline_lineage_ids), reverse=True
    )

    branches: list[dict[str, Any]] = [
        {
            "scenario_id": "baseline",
            "fork_target": "root",
            "as_node": None,
            "branch": baseline_leaf.branch,
            "leaf_checkpoint_id": baseline_leaf.id,
            "route": baseline_route,
            "rerouted_from_baseline": False,
            "disposition": "published" if "preview" in baseline_leaf.state else "retracted",
            "state": baseline_leaf.state,
            "executions": baseline_counts,
            "execution_total": sum(baseline_counts.values()),
            "lineage_ids": baseline_lineage_ids,
            "versus_baseline": review.store.compare(
                thread, baseline_leaf.branch, baseline_leaf.branch
            ),
        }
    ]

    rerouted_count = 0
    for cf in counterfactuals:
        target_id = merged_cp.id if cf["fork_target"] == "merged" else audience_cp.id
        paused = review.fork(
            thread,
            target_id,
            fresh_copy(cf["patch"]),
            as_node=cf["as_node"],
        )
        solution_commits += 1
        solution_pauses += 1
        leaf = review.answer(paused.pause, cf["approval"])
        solution_commits += 1

        counts = review.store.counts(thread, leaf.branch)
        total_solution_executions += sum(counts.values())
        lineage_rows = list(review.store.lineage(thread, leaf.branch))
        lineage_ids = [r.id for r in lineage_rows]
        if lineage_ids != sorted(set(lineage_ids), reverse=True):
            all_lineages_monotonic = False

        if "escalated_draft" in counts:
            route = "escalated"
        elif "standard_draft" in counts:
            route = "standard"
        else:
            route = baseline_route

        rerouted = route != baseline_route
        if rerouted:
            rerouted_count += 1

        branches.append(
            {
                "scenario_id": cf["scenario_id"],
                "fork_target": cf["fork_target"],
                "as_node": cf["as_node"],
                "branch": leaf.branch,
                "leaf_checkpoint_id": leaf.id,
                "route": route,
                "rerouted_from_baseline": rerouted,
                "disposition": "published" if "preview" in leaf.state else "retracted",
                "state": leaf.state,
                "executions": counts,
                "execution_total": sum(counts.values()),
                "lineage_ids": lineage_ids,
                "versus_baseline": review.store.compare(
                    thread, baseline_leaf.branch, leaf.branch
                ),
            }
        )

    baseline_byte_identical = (
        encode(review.store.get(thread, baseline_leaf.id).as_dict())
        == baseline_snapshot_before
    )
    solution_checkpoints = review.store.next_id - 1

    metrics: dict[str, Any] = {
        "counterfactual_count": len(counterfactuals),
        "rerouted_counterfactuals": rerouted_count,
        "ambiguous_fork_rejected": ambiguous_fork_rejected,
        "unauthorized_patch_rejected": unauthorized_patch_rejected,
        "step_cap_rollback_verified": step_cap_rollback_verified,
        "all_lineages_monotonic": all_lineages_monotonic,
        "baseline_byte_identical": baseline_byte_identical,
        "audience_checkpoint_id": audience_cp.id,
        "merged_checkpoint_id": merged_cp.id,
        "solution_node_executions": total_solution_executions,
        "solution_human_pauses": solution_pauses,
        "solution_commits": solution_commits,
        "solution_checkpoints": solution_checkpoints,
    }

    if include_baseline:
        with TemporaryDirectory() as base_tmp:
            baseline = _execute_postmortem_baseline(
                thread=thread,
                title=title,
                baseline_audience=baseline_audience,
                baseline_approval=baseline_approval,
                counterfactuals=counterfactuals,
                normal_cap=normal_cap,
                store_path=Path(base_tmp) / "incident_baseline.json",
            )
        parity_ok = True
        for b in branches:
            base_out = baseline["outcomes"][b["scenario_id"]]
            if (
                b["state"]["audience"] != base_out["audience"]
                or b["route"] != base_out["route"]
                or b["state"]["approval"] != base_out["approval"]
                or b["disposition"] != base_out["disposition"]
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
                "incident_title": title,
                "baseline_route": baseline_route,
                "branches": branches,
            },
        }
    )


def run_postmortem_counterfactual_audit(
    *,
    thread: str | None = None,
    title: str | None = None,
    baseline_audience: str | None = None,
    baseline_approval: str | None = None,
    merged_note: str | None = None,
    counterfactuals: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    strict_cap: int | None = None,
    normal_cap: int | None = None,
    seed: int = 42,
    store_path: Path | str | None = None,
    include_baseline: bool = True,
) -> dict[str, Any]:
    """Run incident postmortem counterfactual exploration with safety checks."""
    if type(include_baseline) is not bool:
        raise ValueError("include_baseline must be a bool")
    defaults = build_default_postmortem_scenario(seed=seed)
    (
        c_thread,
        c_title,
        c_aud,
        c_app,
        c_note,
        c_cfs,
        c_scap,
        c_ncap,
        c_path,
    ) = _validate_postmortem_args(
        thread=defaults["thread"] if thread is None else thread,
        title=defaults["title"] if title is None else title,
        baseline_audience=defaults["baseline_audience"] if baseline_audience is None else baseline_audience,
        baseline_approval=defaults["baseline_approval"] if baseline_approval is None else baseline_approval,
        merged_note=defaults["merged_note"] if merged_note is None else merged_note,
        counterfactuals=defaults["counterfactuals"] if counterfactuals is None else counterfactuals,
        strict_cap=defaults["strict_cap"] if strict_cap is None else strict_cap,
        normal_cap=defaults["normal_cap"] if normal_cap is None else normal_cap,
        store_path=store_path,
    )
    if c_path is None:
        with TemporaryDirectory() as tmpdir:
            return _execute_counterfactual_audit(
                thread=c_thread,
                title=c_title,
                baseline_audience=c_aud,
                baseline_approval=c_app,
                merged_note=c_note,
                counterfactuals=c_cfs,
                strict_cap=c_scap,
                normal_cap=c_ncap,
                store_path=Path(tmpdir) / "postmortem.json",
                include_baseline=include_baseline,
            )
    return _execute_counterfactual_audit(
        thread=c_thread,
        title=c_title,
        baseline_audience=c_aud,
        baseline_approval=c_app,
        merged_note=c_note,
        counterfactuals=c_cfs,
        strict_cap=c_scap,
        normal_cap=c_ncap,
        store_path=c_path,
        include_baseline=include_baseline,
    )


def run_default(seed: int = 42) -> dict[str, Any]:
    """CLI entrypoint wrapper running the default postmortem audit scenario."""
    return run_postmortem_counterfactual_audit(seed=seed, include_baseline=True)
