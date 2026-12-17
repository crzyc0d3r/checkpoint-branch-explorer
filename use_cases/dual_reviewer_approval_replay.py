"""Use Case 2: Multi-reviewer approval replay with strict pause isolation.

Demonstrates replaying a frozen pre-approval checkpoint into independent
reviewer branches for quorum sign-off, verifying single-use Pause identity
enforcement, cross-handle persistence reload with stale-writer detection,
and zero-write terminal replay idempotency.
"""
from __future__ import annotations

from dataclasses import replace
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
    require_optional_path,
    require_strict_int,
)

USE_CASE_META: dict[str, str] = {
    "slug": "dual_reviewer_approval_replay",
    "title": "Multi-Reviewer Approval Replay & Pause Isolation",
    "summary": (
        "Replays a frozen pre-approval checkpoint into isolated reviewer branches "
        "for quorum sign-off while enforcing single-use pause identity and "
        "stale-writer protection."
    ),
    "module": "use_cases/dual_reviewer_approval_replay.py",
}


def _scope_check(state: dict[str, Any]) -> dict[str, Any]:
    scope = "production-tier" if "prod" in state["audience"].lower() else "standard-tier"
    return {"notes": [f"scope:{scope}"]}


def _draft_change_summary(state: dict[str, Any]) -> dict[str, Any]:
    heading = f"Change Request [{state['audience']}]: {state['title']}"
    return {"heading": heading, "notes": [f"summary_drafted:{state['audience']}"]}


def _impact_assessment(state: dict[str, Any]) -> dict[str, Any]:
    title_lower = state["title"].lower()
    risk = "high-impact" if any(k in title_lower for k in ("schema", "auth", "key", "db", "prod")) else "moderate-impact"
    return {"notes": [f"impact:{risk}"]}


def _rollback_plan(state: dict[str, Any]) -> dict[str, Any]:
    return {"notes": [f"rollback:snapshot-verified:{len(state['heading'])}"]}


def _render_approved(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "preview": f"APPROVED: {state['heading']}",
        "notes": ["signoff:approved"],
    }


def _archive_declined(state: dict[str, Any]) -> dict[str, Any]:
    return {
        "archive": f"DECLINED: {state['heading']}",
        "notes": ["signoff:declined"],
    }


def build_signoff_graph() -> dict[str, Node]:
    """Build an 8-node change-management sign-off workflow graph."""
    return {
        "audience": Node(("audience", "notes"), ("scope_check",), question="audience"),
        "scope_check": Node(("notes",), ("draft",), compute=_scope_check),
        "draft": Node(("heading", "notes"), ("impact_assessment",), compute=_draft_change_summary),
        "impact_assessment": Node(("notes",), ("rollback_plan",), compute=_impact_assessment),
        "rollback_plan": Node(("notes",), ("approval",), compute=_rollback_plan),
        "approval": Node(
            ("approval", "notes"),
            ("render", "archive"),
            question="approval",
            choose=lambda s: "render" if s["approval"] == "yes" else "archive",
        ),
        "render": Node(("preview", "notes"), (), compute=_render_approved),
        "archive": Node(("archive", "notes"), (), compute=_archive_declined),
    }


def build_default_signoff_scenario(seed: int = 42) -> dict[str, Any]:
    """Return a deterministic multi-reviewer change-control sign-off scenario."""
    require_strict_int(seed, "seed")
    rng = random.Random(seed)
    ticket_num = 1000 + rng.randrange(9000)
    ticket_id = f"CHG-{ticket_num}"
    return {
        "thread": f"change-{ticket_id}",
        "title": f"{ticket_id} Production Auth Schema Migration",
        "audience": "production-sre",
        "min_approvals": 3,
        "reviewers": [
            {"reviewer_id": "security-lead", "approval": "yes"},
            {"reviewer_id": "platform-sre", "approval": "yes"},
            {"reviewer_id": "compliance-officer", "approval": "no"},
            {"reviewer_id": "release-manager", "approval": "yes"},
        ],
    }


def _validate_signoff_args(
    *,
    thread: str,
    title: str,
    audience: str,
    reviewers: list[dict[str, Any]] | tuple[dict[str, Any], ...],
    min_approvals: int,
    step_cap: int,
    store_path: Path | str | None,
) -> tuple[str, str, str, list[dict[str, str]], int, int, Path | None]:
    clean_thread = require_nonempty_str(thread, "thread")
    clean_title = require_nonempty_str(title, "title")
    clean_audience = require_nonempty_str(audience, "audience")
    clean_cap = require_strict_int(step_cap, "step_cap", min_value=6)
    clean_path = require_optional_path(store_path, "store_path")

    raw_reviewers = require_concrete_sequence(reviewers, "reviewers", min_len=1)
    normalized: list[dict[str, str]] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(raw_reviewers):
        item = require_mapping(
            entry,
            f"reviewers[{idx}]",
            required_keys={"reviewer_id", "approval"},
            allowed_keys={"reviewer_id", "approval"},
        )
        rid = require_nonempty_str(item["reviewer_id"], f"reviewers[{idx}].reviewer_id")
        if rid in seen_ids:
            raise ValueError(f"Duplicate reviewer_id: {rid!r}")
        seen_ids.add(rid)
        decision = require_decision(item["approval"], f"reviewers[{idx}].approval")
        normalized.append({"reviewer_id": rid, "approval": decision})

    clean_quorum = require_strict_int(
        min_approvals,
        "min_approvals",
        min_value=1,
        max_value=len(normalized),
    )
    return (
        clean_thread,
        clean_title,
        clean_audience,
        normalized,
        clean_quorum,
        clean_cap,
        clean_path,
    )


def _execute_signoff_baseline(
    *,
    thread: str,
    title: str,
    audience: str,
    reviewers: list[dict[str, str]],
    step_cap: int,
    store_path: Path,
) -> dict[str, Any]:
    """Run every reviewer's full workflow independently from root."""
    nodes = build_signoff_graph()
    review = Review(store_path, nodes, version="signoff-v1", cap=step_cap)
    total_executions = 0
    total_pauses = 0
    total_commits = 0
    outcomes: dict[str, dict[str, Any]] = {}

    for rev in reviewers:
        ask_aud = review.start(thread, title)
        total_commits += 1
        total_pauses += 1
        ask_app = review.answer(ask_aud.pause, audience)
        total_commits += 1
        total_pauses += 1
        leaf = review.answer(ask_app.pause, rev["approval"])
        total_commits += 1
        counts = review.store.counts(thread, leaf.branch)
        total_executions += sum(counts.values())
        state = leaf.state
        outcomes[rev["reviewer_id"]] = {
            "branch": leaf.branch,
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


def run_signoff_baseline(
    *,
    thread: str | None = None,
    title: str | None = None,
    audience: str | None = None,
    reviewers: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    min_approvals: int | None = None,
    seed: int = 42,
    step_cap: int = 20,
    store_path: Path | str | None = None,
) -> dict[str, Any]:
    """Execute the fair full-rerun baseline independently (for symmetric benchmarking)."""
    defaults = build_default_signoff_scenario(seed=seed)
    c_reviewers_raw = defaults["reviewers"] if reviewers is None else reviewers
    c_quorum_raw = (
        defaults["min_approvals"]
        if min_approvals is None and reviewers is None
        else (min_approvals if min_approvals is not None else len(c_reviewers_raw) if isinstance(c_reviewers_raw, (list, tuple)) and c_reviewers_raw else 1)
    )
    c_thread, c_title, c_aud, c_revs, _, c_cap, c_path = _validate_signoff_args(
        thread=defaults["thread"] if thread is None else thread,
        title=defaults["title"] if title is None else title,
        audience=defaults["audience"] if audience is None else audience,
        reviewers=c_reviewers_raw,
        min_approvals=c_quorum_raw,
        step_cap=step_cap,
        store_path=store_path,
    )
    if c_path is None:
        with TemporaryDirectory() as tmpdir:
            res = _execute_signoff_baseline(
                thread=c_thread,
                title=c_title,
                audience=c_aud,
                reviewers=c_revs,
                step_cap=c_cap,
                store_path=Path(tmpdir) / "signoff_baseline.json",
            )
    else:
        if c_path.exists():
            raise ValueError("store_path already exists; provide an unused path")
        res = _execute_signoff_baseline(
            thread=c_thread,
            title=c_title,
            audience=c_aud,
            reviewers=c_revs,
            step_cap=c_cap,
            store_path=c_path,
        )
    return fresh_copy(res)


def _assert_rejected_without_write(action, store_path: Path) -> bool:
    before = store_path.read_bytes()
    try:
        action()
    except ValueError:
        return store_path.read_bytes() == before
    return False


def _execute_approval_replay(
    *,
    thread: str,
    title: str,
    audience: str,
    reviewers: list[dict[str, str]],
    min_approvals: int,
    step_cap: int,
    store_path: Path,
    include_baseline: bool,
) -> dict[str, Any]:
    if store_path.exists():
        raise ValueError("store_path already exists; provide an unused path")

    nodes = build_signoff_graph()
    initial_review = Review(store_path, nodes, version="signoff-v1", cap=step_cap)

    ask_aud = initial_review.start(thread, title)
    first_pause_row = initial_review.answer(ask_aud.pause, audience)
    pre_approval_cp_id = first_pause_row.parent
    solution_commits = 2
    solution_pauses = 2

    # Reload from persisted disk store in an independent Review handle before answering.
    active_review = Review(store_path, nodes, version="signoff-v1", cap=step_cap)
    reloaded_tip = active_review.store.tip(thread, first_pause_row.branch)
    first_pause = reloaded_tip.pause

    first_reviewer = reviewers[0]
    first_leaf = active_review.answer(first_pause, first_reviewer["approval"])
    solution_commits += 1
    first_leaf_snapshot_before = encode(
        active_review.store.get(thread, first_leaf.id).as_dict()
    )

    # Verify optimistic concurrency rejects a stale writer handle without modifying disk.
    bytes_after_first = store_path.read_bytes()
    stale_writer_detected = False
    try:
        initial_review.answer(first_pause_row.pause, first_reviewer["approval"])
    except ValueError as exc:
        stale_writer_detected = (
            "changed on disk" in str(exc) and store_path.read_bytes() == bytes_after_first
        )

    # Verify consumed pause and tampered pauses fail cleanly without disk writes.
    pause_attacks_attempted = 0
    pause_attacks_blocked = 0

    for bad_pause in (
        first_pause,
        replace(first_pause, node="audience"),
        replace(first_pause, thread=f"{thread}-tampered"),
    ):
        pause_attacks_attempted += 1
        if _assert_rejected_without_write(
            lambda p=bad_pause: active_review.answer(p, "yes"),
            store_path,
        ):
            pause_attacks_blocked += 1

    seen_pauses = {first_pause}
    first_counts = active_review.store.counts(thread, first_leaf.branch)
    total_solution_executions = sum(first_counts.values())
    reviewer_records: list[dict[str, Any]] = [
        {
            "reviewer_id": first_reviewer["reviewer_id"],
            "mode": "primary_reloaded",
            "branch": first_leaf.branch,
            "pause_checkpoint_id": first_pause.checkpoint,
            "leaf_checkpoint_id": first_leaf.id,
            "approval": first_leaf.state["approval"],
            "disposition": "approved" if "preview" in first_leaf.state else "declined",
            "state": first_leaf.state,
            "executions": first_counts,
            "execution_total": sum(first_counts.values()),
            "versus_first": active_review.store.compare(
                thread, first_leaf.branch, first_leaf.branch
            ),
        }
    ]

    for rev in reviewers[1:]:
        replayed = active_review.replay(thread, pre_approval_cp_id)
        solution_commits += 1
        solution_pauses += 1
        fresh_pause = replayed.pause
        if fresh_pause is None or fresh_pause in seen_pauses:
            raise RuntimeError("Replay did not produce a fresh unique Pause identity")
        seen_pauses.add(fresh_pause)

        for bad_pause in (
            first_pause,
            replace(fresh_pause, branch=first_leaf.branch),
            replace(fresh_pause, node="audience"),
            replace(fresh_pause, thread=f"{thread}-other"),
        ):
            pause_attacks_attempted += 1
            if _assert_rejected_without_write(
                lambda p=bad_pause: active_review.answer(p, "yes"),
                store_path,
            ):
                pause_attacks_blocked += 1

        leaf = active_review.answer(fresh_pause, rev["approval"])
        solution_commits += 1

        # Verify the newly consumed pause cannot be answered a second time.
        pause_attacks_attempted += 1
        if _assert_rejected_without_write(
            lambda p=fresh_pause: active_review.answer(p, rev["approval"]),
            store_path,
        ):
            pause_attacks_blocked += 1

        counts = active_review.store.counts(thread, leaf.branch)
        total_solution_executions += sum(counts.values())
        reviewer_records.append(
            {
                "reviewer_id": rev["reviewer_id"],
                "mode": "checkpoint_replay",
                "branch": leaf.branch,
                "pause_checkpoint_id": fresh_pause.checkpoint,
                "leaf_checkpoint_id": leaf.id,
                "approval": leaf.state["approval"],
                "disposition": "approved" if "preview" in leaf.state else "declined",
                "state": leaf.state,
                "executions": counts,
                "execution_total": sum(counts.values()),
                "versus_first": active_review.store.compare(
                    thread, first_leaf.branch, leaf.branch
                ),
            }
        )

    # Verify terminal leaf replay is a strict zero-write no-op.
    bytes_before_noop = store_path.read_bytes()
    counts_before_noop = active_review.store.counts(thread, first_leaf.branch)
    noop_row = active_review.replay(thread, first_leaf.id)
    terminal_replay_noop = (
        noop_row == first_leaf
        and store_path.read_bytes() == bytes_before_noop
        and active_review.store.counts(thread, first_leaf.branch) == counts_before_noop
    )

    first_leaf_byte_identical = (
        encode(active_review.store.get(thread, first_leaf.id).as_dict())
        == first_leaf_snapshot_before
    )

    approved_count = sum(1 for r in reviewer_records if r["approval"] == "yes")
    declined_count = len(reviewer_records) - approved_count
    quorum_reached = approved_count >= min_approvals
    consensus_outcome = "approved" if quorum_reached else "blocked"
    solution_checkpoints = active_review.store.next_id - 1

    metrics: dict[str, Any] = {
        "reviewer_count": len(reviewer_records),
        "min_approvals": min_approvals,
        "approved_count": approved_count,
        "declined_count": declined_count,
        "quorum_reached": quorum_reached,
        "consensus_outcome": consensus_outcome,
        "unique_pause_identities": len(seen_pauses),
        "pause_attacks_attempted": pause_attacks_attempted,
        "pause_attacks_blocked": pause_attacks_blocked,
        "stale_writer_detected": stale_writer_detected,
        "terminal_replay_noop": terminal_replay_noop,
        "first_leaf_byte_identical": first_leaf_byte_identical,
        "pre_approval_checkpoint_id": pre_approval_cp_id,
        "solution_node_executions": total_solution_executions,
        "solution_human_pauses": solution_pauses,
        "solution_commits": solution_commits,
        "solution_checkpoints": solution_checkpoints,
    }

    if include_baseline:
        with TemporaryDirectory() as base_tmp:
            baseline = _execute_signoff_baseline(
                thread=thread,
                title=title,
                audience=audience,
                reviewers=reviewers,
                step_cap=step_cap,
                store_path=Path(base_tmp) / "signoff_baseline.json",
            )
        parity_ok = True
        for rec in reviewer_records:
            base_out = baseline["outcomes"][rec["reviewer_id"]]
            sol_disp = rec["state"].get("preview") or rec["state"].get("archive")
            if (
                rec["state"]["heading"] != base_out["heading"]
                or rec["state"]["approval"] != base_out["approval"]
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
                "change_title": title,
                "audience": audience,
                "consensus_outcome": consensus_outcome,
                "reviewers": reviewer_records,
            },
        }
    )


def run_dual_reviewer_approval_replay(
    *,
    thread: str | None = None,
    title: str | None = None,
    audience: str | None = None,
    reviewers: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None = None,
    min_approvals: int | None = None,
    seed: int = 42,
    step_cap: int = 20,
    store_path: Path | str | None = None,
    include_baseline: bool = True,
) -> dict[str, Any]:
    """Run multi-reviewer quorum approval via checkpoint replay and pause isolation."""
    if type(include_baseline) is not bool:
        raise ValueError("include_baseline must be a bool")
    defaults = build_default_signoff_scenario(seed=seed)
    c_reviewers_raw = defaults["reviewers"] if reviewers is None else reviewers
    if min_approvals is None:
        if reviewers is None:
            c_quorum_raw = defaults["min_approvals"]
        elif isinstance(c_reviewers_raw, (list, tuple)) and len(c_reviewers_raw) > 0:
            c_quorum_raw = (len(c_reviewers_raw) // 2) + 1
        else:
            c_quorum_raw = 1
    else:
        c_quorum_raw = min_approvals

    c_thread, c_title, c_aud, c_revs, c_quorum, c_cap, c_path = _validate_signoff_args(
        thread=defaults["thread"] if thread is None else thread,
        title=defaults["title"] if title is None else title,
        audience=defaults["audience"] if audience is None else audience,
        reviewers=c_reviewers_raw,
        min_approvals=c_quorum_raw,
        step_cap=step_cap,
        store_path=store_path,
    )
    if c_path is None:
        with TemporaryDirectory() as tmpdir:
            return _execute_approval_replay(
                thread=c_thread,
                title=c_title,
                audience=c_aud,
                reviewers=c_revs,
                min_approvals=c_quorum,
                step_cap=c_cap,
                store_path=Path(tmpdir) / "signoff.json",
                include_baseline=include_baseline,
            )
    return _execute_approval_replay(
        thread=c_thread,
        title=c_title,
        audience=c_aud,
        reviewers=c_revs,
        min_approvals=c_quorum,
        step_cap=c_cap,
        store_path=c_path,
        include_baseline=include_baseline,
    )


def run_default(seed: int = 42) -> dict[str, Any]:
    """CLI entrypoint wrapper running the default multi-reviewer replay scenario."""
    return run_dual_reviewer_approval_replay(seed=seed, include_baseline=True)
