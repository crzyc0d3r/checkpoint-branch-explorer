"""Unit, edge-case, determinism, and benchmark tests for practical use cases."""
from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from benchmarks.bench_use_cases import _percentile, run_benchmarks
from branchlab.history import History
from use_cases import (
    USE_CASE_REGISTRY,
    dual_reviewer_approval_replay as uc2,
    list_use_cases,
    postmortem_counterfactual_audit as uc3,
    release_advisory_localization as uc1,
    run_all_use_cases,
)
from use_cases._validation import require_finite_float

REPO_ROOT = Path(__file__).resolve().parents[1]


def _offline_env(hash_seed: str | None = None) -> dict[str, str]:
    env = dict(os.environ)
    for key in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "OPENROUTER_API_KEY",
        "HF_TOKEN",
    ):
        env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    if hash_seed is not None:
        env["PYTHONHASHSEED"] = hash_seed
    return env


class TestValidationHelpers(unittest.TestCase):
    def test_require_finite_float_valid_and_invalid(self):
        self.assertEqual(require_finite_float(3, "x", min_value=0.0, max_value=10.0), 3.0)
        self.assertEqual(require_finite_float(2.5, "x", min_value=0.0, max_value=10.0), 2.5)
        for bad in (True, False, float("nan"), float("inf"), float("-inf"), "1.0", None, []):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    require_finite_float(bad, "x")
        with self.assertRaises(ValueError):
            require_finite_float(-0.1, "x", min_value=0.0)
        with self.assertRaises(ValueError):
            require_finite_float(10.1, "x", max_value=10.0)


class TestReleaseAdvisoryLocalization(unittest.TestCase):
    def test_default_scenario_exact_invariants_and_baseline_parity(self):
        out = uc1.run_release_advisory_localization(seed=42, include_baseline=True)
        self.assertEqual(out["slug"], "release_advisory_localization")
        m = out["metrics"]
        self.assertEqual(m["total_branches"], 6)
        self.assertEqual(m["audience_fork_count"], 3)
        self.assertEqual(m["post_qa_fork_count"], 2)
        self.assertEqual(m["published_count"], 4)
        self.assertEqual(m["archived_count"], 2)
        self.assertEqual(m["solution_node_executions"], 29)
        self.assertEqual(m["baseline_node_executions"], 42)
        self.assertEqual(m["node_executions_saved"], 13)
        self.assertEqual(m["node_execution_reduction_pct"], 30.95)
        self.assertEqual(m["solution_human_pauses"], 7)
        self.assertEqual(m["baseline_human_pauses"], 12)
        self.assertEqual(m["human_pauses_saved"], 5)
        self.assertEqual(m["solution_commits"], 13)
        self.assertEqual(m["baseline_commits"], 18)
        self.assertEqual(m["commits_saved"], 5)
        self.assertEqual(m["solution_checkpoints"], 42)
        self.assertEqual(m["baseline_checkpoints"], 60)
        self.assertEqual(m["checkpoints_saved"], 18)
        self.assertTrue(m["source_byte_identical"])
        self.assertTrue(m["baseline_parity_verified"])

        by_id = {b["variant_id"]: b for b in out["result"]["branches"]}
        self.assertEqual(
            by_id["source"]["executions"],
            {
                "audience": 1,
                "classify": 1,
                "draft": 1,
                "compliance_scan": 1,
                "readability_check": 1,
                "approval": 1,
                "render": 1,
            },
        )
        self.assertEqual(
            by_id["sdk_maintainers"]["executions"],
            {
                "classify": 1,
                "draft": 1,
                "compliance_scan": 1,
                "readability_check": 1,
                "approval": 1,
                "render": 1,
            },
        )
        self.assertEqual(
            by_id["sdk_maintainers"]["versus_source"]["ancestor"],
            m["audience_checkpoint_id"],
        )
        self.assertEqual(
            by_id["public_changelog"]["executions"],
            {
                "classify": 1,
                "draft": 1,
                "compliance_scan": 1,
                "readability_check": 1,
                "approval": 1,
                "archive": 1,
            },
        )
        self.assertNotIn("preview", by_id["public_changelog"]["state"])
        self.assertTrue(by_id["public_changelog"]["state"]["archive"].startswith("HOLD: [RELEASE UPDATE]"))

        # Post-QA forks skip all 5 prefix nodes and execute only approval + render/archive.
        self.assertEqual(
            by_id["enterprise_legal_hold"]["executions"],
            {"approval": 1, "archive": 1},
        )
        self.assertEqual(
            by_id["enterprise_legal_hold"]["versus_source"],
            {
                "ancestor": m["post_qa_checkpoint_id"],
                "changed": ["approval", "archive", "notes", "preview"],
            },
        )
        # Notes append reducer preserves upstream QA notes before appending the hold note.
        hold_notes = by_id["enterprise_legal_hold"]["state"]["notes"]
        self.assertIn("policy:regulated|channel:account-portal", hold_notes)
        self.assertIn("drafted:enterprise-admins", hold_notes)
        self.assertIn("Legal hold: verify EU notification window", hold_notes)
        self.assertEqual(hold_notes[-1], "disposition:archived")

        self.assertEqual(
            by_id["enterprise_fast_track"]["executions"],
            {"approval": 1, "render": 1},
        )
        self.assertEqual(
            by_id["enterprise_fast_track"]["versus_source"],
            {"ancestor": m["post_qa_checkpoint_id"], "changed": ["notes"]},
        )

        # Direct baseline call matches reported baseline counts and terminal parity.
        base = uc1.run_advisory_baseline(seed=42)
        self.assertEqual(base["total_node_executions"], 42)
        self.assertEqual(base["total_commits"], 18)
        self.assertEqual(base["total_checkpoints"], 60)
        for vid, branch in by_id.items():
            self.assertEqual(branch["state"]["heading"], base["outcomes"][vid]["heading"])
            self.assertEqual(branch["state"]["approval"], base["outcomes"][vid]["approval"])
            sol_disp = branch["state"].get("preview") or branch["state"].get("archive")
            self.assertEqual(sol_disp, base["outcomes"][vid]["disposition_value"])

    def test_commit_counts_match_actual_history_append_calls(self):
        orig_append = History.append
        sol_calls = 0

        def counting_sol(self_hist, additions):
            nonlocal sol_calls
            sol_calls += 1
            return orig_append(self_hist, additions)

        with patch.object(History, "append", counting_sol):
            sol = uc1.run_release_advisory_localization(seed=42, include_baseline=False)
        self.assertEqual(sol_calls, sol["metrics"]["solution_commits"])

        base_calls = 0

        def counting_base(self_hist, additions):
            nonlocal base_calls
            base_calls += 1
            return orig_append(self_hist, additions)

        with patch.object(History, "append", counting_base):
            base = uc1.run_advisory_baseline(seed=42)
        self.assertEqual(base_calls, base["total_commits"])

    def test_single_variant_explicit_store_path_and_no_overwrite(self):
        with TemporaryDirectory() as tmpdir:
            store = Path(tmpdir) / "advisory.json"
            out = uc1.run_release_advisory_localization(
                thread="t-single",
                title="Patch v1.0.1 Security Fix",
                primary_audience="enterprise-admins",
                primary_approval="yes",
                variants=[
                    {
                        "variant_id": "hold_only",
                        "fork_stage": "post_qa",
                        "notes": ["Check embargo"],
                        "approval": "no",
                    }
                ],
                store_path=store,
                include_baseline=True,
            )
            self.assertTrue(store.is_file())
            self.assertEqual(out["metrics"]["solution_node_executions"], 9)
            self.assertEqual(out["metrics"]["baseline_node_executions"], 14)
            self.assertEqual(out["metrics"]["node_executions_saved"], 5)
            with self.assertRaises(ValueError):
                uc1.run_release_advisory_localization(store_path=store, include_baseline=False)
            with self.assertRaises(ValueError):
                uc1.run_advisory_baseline(store_path=store)

    def test_deep_defensive_copy_isolation(self):
        scenario = uc1.build_default_advisory_scenario(seed=42)
        snapshot = copy.deepcopy(scenario)
        first = uc1.run_release_advisory_localization(
            thread=scenario["thread"],
            title=scenario["title"],
            primary_audience=scenario["primary_audience"],
            primary_approval=scenario["primary_approval"],
            variants=scenario["variants"],
            include_baseline=True,
        )
        self.assertEqual(scenario, snapshot)

        # Mutate deeply nested output structures; subsequent run must be unaffected.
        first["result"]["branches"][0]["state"]["notes"].append("CORRUPTED")
        first["result"]["branches"][1]["executions"]["audience"] = 999
        first["metrics"]["published_count"] = -1

        second = uc1.run_release_advisory_localization(
            thread=scenario["thread"],
            title=scenario["title"],
            primary_audience=scenario["primary_audience"],
            primary_approval=scenario["primary_approval"],
            variants=scenario["variants"],
            include_baseline=True,
        )
        self.assertNotIn("CORRUPTED", second["result"]["branches"][0]["state"]["notes"])
        self.assertNotIn("audience", second["result"]["branches"][1]["executions"])
        self.assertEqual(second["metrics"]["published_count"], 4)

    def test_invalid_inputs_rejected(self):
        good_variant = {
            "variant_id": "v1",
            "fork_stage": "audience",
            "audience": "sdk-devs",
            "notes": ["note"],
            "approval": "yes",
        }
        bad_calls = [
            lambda: uc1.run_release_advisory_localization(seed=True),
            lambda: uc1.run_release_advisory_localization(seed=1.5),
            lambda: uc1.run_release_advisory_localization(seed=float("nan")),
            lambda: uc1.run_release_advisory_localization(step_cap=True),
            lambda: uc1.run_release_advisory_localization(step_cap=5),
            lambda: uc1.run_release_advisory_localization(include_baseline=1),
            lambda: uc1.run_release_advisory_localization(thread="   "),
            lambda: uc1.run_release_advisory_localization(title=""),
            lambda: uc1.run_release_advisory_localization(primary_audience="  "),
            lambda: uc1.run_release_advisory_localization(primary_approval="YES"),
            lambda: uc1.run_release_advisory_localization(primary_approval=True),
            lambda: uc1.run_release_advisory_localization(variants=[]),
            lambda: uc1.run_release_advisory_localization(variants=(v for v in [good_variant])),
            lambda: uc1.run_release_advisory_localization(variants="not-a-list"),
            lambda: uc1.run_release_advisory_localization(variants=[good_variant, good_variant]),
            lambda: uc1.run_release_advisory_localization(
                variants=[{**good_variant, "variant_id": "source"}]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[{**good_variant, "variant_id": ["unhashable"]}]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[{**good_variant, "fork_stage": "invalid"}]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[{"variant_id": "v1", "fork_stage": "audience", "approval": "yes"}]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[
                    {
                        "variant_id": "v1",
                        "fork_stage": "post_qa",
                        "audience": "different-audience",
                        "approval": "yes",
                    }
                ]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[{**good_variant, "notes": ["   "]}]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[{**good_variant, "notes": (n for n in ["x"])}]
            ),
            lambda: uc1.run_release_advisory_localization(
                variants=[{**good_variant, "extra_key": 1}]
            ),
            lambda: uc1.run_release_advisory_localization(store_path="   "),
            lambda: uc1.run_release_advisory_localization(store_path=123),
        ]
        for idx, fn in enumerate(bad_calls):
            with self.subTest(case=idx):
                with self.assertRaises(ValueError):
                    fn()


class TestDualReviewerApprovalReplay(unittest.TestCase):
    def test_default_quorum_security_and_baseline_parity(self):
        out = uc2.run_dual_reviewer_approval_replay(seed=42, include_baseline=True)
        self.assertEqual(out["slug"], "dual_reviewer_approval_replay")
        m = out["metrics"]
        self.assertEqual(m["reviewer_count"], 4)
        self.assertEqual(m["min_approvals"], 3)
        self.assertEqual(m["approved_count"], 3)
        self.assertEqual(m["declined_count"], 1)
        self.assertTrue(m["quorum_reached"])
        self.assertEqual(m["consensus_outcome"], "approved")
        self.assertEqual(m["unique_pause_identities"], 4)
        self.assertEqual(m["pause_attacks_attempted"], 18)
        self.assertEqual(m["pause_attacks_blocked"], 18)
        self.assertTrue(m["stale_writer_detected"])
        self.assertTrue(m["terminal_replay_noop"])
        self.assertTrue(m["first_leaf_byte_identical"])
        self.assertTrue(m["baseline_parity_verified"])

        self.assertEqual(m["solution_node_executions"], 13)
        self.assertEqual(m["baseline_node_executions"], 28)
        self.assertEqual(m["node_executions_saved"], 15)
        self.assertEqual(m["node_execution_reduction_pct"], 53.57)
        self.assertEqual(m["solution_human_pauses"], 5)
        self.assertEqual(m["baseline_human_pauses"], 8)
        self.assertEqual(m["human_pauses_saved"], 3)
        self.assertEqual(m["solution_commits"], 9)
        self.assertEqual(m["baseline_commits"], 12)
        self.assertEqual(m["commits_saved"], 3)
        self.assertEqual(m["solution_checkpoints"], 22)
        self.assertEqual(m["baseline_checkpoints"], 40)
        self.assertEqual(m["checkpoints_saved"], 18)

        by_rev = {r["reviewer_id"]: r for r in out["result"]["reviewers"]}
        self.assertEqual(
            by_rev["security-lead"]["executions"],
            {
                "audience": 1,
                "scope_check": 1,
                "draft": 1,
                "impact_assessment": 1,
                "rollback_plan": 1,
                "approval": 1,
                "render": 1,
            },
        )
        pre_cp = m["pre_approval_checkpoint_id"]
        self.assertEqual(by_rev["platform-sre"]["executions"], {"approval": 1, "render": 1})
        self.assertEqual(
            by_rev["platform-sre"]["versus_first"],
            {"ancestor": pre_cp, "changed": []},
        )
        self.assertEqual(by_rev["compliance-officer"]["executions"], {"approval": 1, "archive": 1})
        self.assertEqual(
            by_rev["compliance-officer"]["versus_first"],
            {"ancestor": pre_cp, "changed": ["approval", "archive", "notes", "preview"]},
        )
        self.assertEqual(by_rev["release-manager"]["executions"], {"approval": 1, "render": 1})
        self.assertEqual(
            by_rev["release-manager"]["versus_first"],
            {"ancestor": pre_cp, "changed": []},
        )

        # Direct baseline call matches counts and terminal outputs.
        base = uc2.run_signoff_baseline(seed=42)
        self.assertEqual(base["total_node_executions"], 28)
        self.assertEqual(base["total_commits"], 12)
        self.assertEqual(base["total_checkpoints"], 40)
        for rid, rec in by_rev.items():
            self.assertEqual(rec["state"]["heading"], base["outcomes"][rid]["heading"])
            sol_disp = rec["state"].get("preview") or rec["state"].get("archive")
            self.assertEqual(sol_disp, base["outcomes"][rid]["disposition_value"])

    def test_commit_counts_match_actual_history_append_calls(self):
        orig_append = History.append
        sol_ok = 0

        def counting_sol_ok(self_hist, additions):
            nonlocal sol_ok
            res = orig_append(self_hist, additions)
            sol_ok += 1
            return res

        with patch.object(History, "append", counting_sol_ok):
            sol = uc2.run_dual_reviewer_approval_replay(seed=42, include_baseline=False)
        self.assertEqual(sol_ok, sol["metrics"]["solution_commits"])

        base_ok = 0

        def counting_base_ok(self_hist, additions):
            nonlocal base_ok
            res = orig_append(self_hist, additions)
            base_ok += 1
            return res

        with patch.object(History, "append", counting_base_ok):
            base = uc2.run_signoff_baseline(seed=42)
        self.assertEqual(base_ok, base["total_commits"])

    def test_blocked_quorum_and_single_reviewer_boundary(self):
        blocked = uc2.run_dual_reviewer_approval_replay(seed=42, min_approvals=4)
        self.assertFalse(blocked["metrics"]["quorum_reached"])
        self.assertEqual(blocked["metrics"]["consensus_outcome"], "blocked")

        single = uc2.run_dual_reviewer_approval_replay(
            thread="chg-single",
            title="Minor Config Tune",
            audience="staging-sre",
            reviewers=[{"reviewer_id": "solo-lead", "approval": "no"}],
            min_approvals=1,
            include_baseline=True,
        )
        self.assertEqual(single["metrics"]["reviewer_count"], 1)
        self.assertEqual(single["metrics"]["approved_count"], 0)
        self.assertEqual(single["metrics"]["declined_count"], 1)
        self.assertFalse(single["metrics"]["quorum_reached"])
        self.assertEqual(single["metrics"]["pause_attacks_blocked"], 3)
        self.assertTrue(single["metrics"]["stale_writer_detected"])
        self.assertTrue(single["metrics"]["terminal_replay_noop"])
        self.assertEqual(single["metrics"]["node_executions_saved"], 0)
        self.assertTrue(single["metrics"]["baseline_parity_verified"])

    def test_deep_defensive_copy_isolation(self):
        scenario = uc2.build_default_signoff_scenario(seed=42)
        snapshot = copy.deepcopy(scenario)
        first = uc2.run_dual_reviewer_approval_replay(
            thread=scenario["thread"],
            title=scenario["title"],
            audience=scenario["audience"],
            reviewers=scenario["reviewers"],
            min_approvals=scenario["min_approvals"],
        )
        self.assertEqual(scenario, snapshot)
        first["result"]["reviewers"][0]["state"]["notes"].append("TAMPER")
        first["metrics"]["approved_count"] = 0

        second = uc2.run_dual_reviewer_approval_replay(
            thread=scenario["thread"],
            title=scenario["title"],
            audience=scenario["audience"],
            reviewers=scenario["reviewers"],
            min_approvals=scenario["min_approvals"],
        )
        self.assertNotIn("TAMPER", second["result"]["reviewers"][0]["state"]["notes"])
        self.assertEqual(second["metrics"]["approved_count"], 3)

    def test_invalid_inputs_rejected(self):
        rev = {"reviewer_id": "r1", "approval": "yes"}
        bad_calls = [
            lambda: uc2.run_dual_reviewer_approval_replay(seed=False),
            lambda: uc2.run_dual_reviewer_approval_replay(seed=float("inf")),
            lambda: uc2.run_dual_reviewer_approval_replay(min_approvals=True),
            lambda: uc2.run_dual_reviewer_approval_replay(min_approvals=0),
            lambda: uc2.run_dual_reviewer_approval_replay(min_approvals=5),
            lambda: uc2.run_dual_reviewer_approval_replay(step_cap=True),
            lambda: uc2.run_dual_reviewer_approval_replay(step_cap=5),
            lambda: uc2.run_dual_reviewer_approval_replay(include_baseline="yes"),
            lambda: uc2.run_dual_reviewer_approval_replay(thread=""),
            lambda: uc2.run_dual_reviewer_approval_replay(title="  "),
            lambda: uc2.run_dual_reviewer_approval_replay(audience=""),
            lambda: uc2.run_dual_reviewer_approval_replay(reviewers=[]),
            lambda: uc2.run_dual_reviewer_approval_replay(reviewers=(x for x in [rev])),
            lambda: uc2.run_dual_reviewer_approval_replay(reviewers=[rev, rev]),
            lambda: uc2.run_dual_reviewer_approval_replay(
                reviewers=[{"reviewer_id": "r1", "approval": "maybe"}]
            ),
            lambda: uc2.run_dual_reviewer_approval_replay(
                reviewers=[{"reviewer_id": ["bad"], "approval": "yes"}]
            ),
            lambda: uc2.run_dual_reviewer_approval_replay(
                reviewers=[{"reviewer_id": "r1", "approval": "yes", "extra": 1}]
            ),
        ]
        for idx, fn in enumerate(bad_calls):
            with self.subTest(case=idx):
                with self.assertRaises(ValueError):
                    fn()


class TestPostmortemCounterfactualAudit(unittest.TestCase):
    def test_default_counterfactuals_rerouting_disambiguation_and_cap(self):
        out = uc3.run_postmortem_counterfactual_audit(seed=42, include_baseline=True)
        self.assertEqual(out["slug"], "postmortem_counterfactual_audit")
        m = out["metrics"]
        self.assertEqual(m["counterfactual_count"], 3)
        self.assertEqual(m["rerouted_counterfactuals"], 2)
        self.assertTrue(m["ambiguous_fork_rejected"])
        self.assertTrue(m["unauthorized_patch_rejected"])
        self.assertTrue(m["step_cap_rollback_verified"])
        self.assertTrue(m["all_lineages_monotonic"])
        self.assertTrue(m["baseline_byte_identical"])
        self.assertTrue(m["baseline_parity_verified"])

        self.assertEqual(m["solution_node_executions"], 17)
        self.assertEqual(m["baseline_node_executions"], 22)
        self.assertEqual(m["node_executions_saved"], 5)
        self.assertEqual(m["node_execution_reduction_pct"], 22.73)
        self.assertEqual(m["solution_human_pauses"], 5)
        self.assertEqual(m["baseline_human_pauses"], 8)
        self.assertEqual(m["human_pauses_saved"], 3)
        self.assertEqual(m["solution_commits"], 10)
        self.assertEqual(m["baseline_commits"], 12)
        self.assertEqual(m["commits_saved"], 2)
        self.assertEqual(m["solution_checkpoints"], 27)
        self.assertEqual(m["baseline_checkpoints"], 34)
        self.assertEqual(m["checkpoints_saved"], 7)

        by_sid = {b["scenario_id"]: b for b in out["result"]["branches"]}
        self.assertEqual(by_sid["baseline"]["route"], "standard")
        self.assertEqual(
            by_sid["baseline"]["executions"],
            {"audience": 1, "triage": 1, "standard_draft": 1, "approval": 1, "render": 1},
        )

        # Escalated counterfactual dynamically switches triage route to escalated_draft + legal_review.
        esc = by_sid["escalate_to_external"]
        self.assertEqual(esc["route"], "escalated")
        self.assertTrue(esc["rerouted_from_baseline"])
        self.assertEqual(
            esc["executions"],
            {"triage": 1, "escalated_draft": 1, "legal_review": 1, "approval": 1, "render": 1},
        )
        self.assertIn("imported:dual-writer-audit-snapshot", esc["state"]["notes"])
        self.assertIn("Escalate after SLA breach threshold crossed", esc["state"]["notes"])
        self.assertIn("legal_review:cleared:external-customers", esc["state"]["notes"])
        self.assertTrue(esc["state"]["heading"].startswith("External Advisory:"))

        # Standard-draft disambiguation skips prefix and drafts, executing only approval + archive.
        ret = by_sid["retract_internal_draft"]
        self.assertEqual(ret["route"], "standard")
        self.assertFalse(ret["rerouted_from_baseline"])
        self.assertEqual(ret["executions"], {"approval": 1, "archive": 1})
        self.assertEqual(ret["state"]["heading"], by_sid["baseline"]["state"]["heading"])
        self.assertTrue(ret["state"]["archive"].startswith("RETRACTED: Internal Postmortem:"))

        # Single-producer audience fork reroutes to escalated + archive.
        exec_hold = by_sid["executive_briefing_hold"]
        self.assertEqual(exec_hold["route"], "escalated")
        self.assertTrue(exec_hold["rerouted_from_baseline"])
        self.assertEqual(
            exec_hold["executions"],
            {"triage": 1, "escalated_draft": 1, "legal_review": 1, "approval": 1, "archive": 1},
        )
        self.assertEqual(exec_hold["versus_baseline"]["ancestor"], m["audience_checkpoint_id"])

        # Direct baseline call matches counts and parity.
        base = uc3.run_postmortem_baseline(seed=42)
        self.assertEqual(base["total_node_executions"], 22)
        self.assertEqual(base["total_commits"], 12)
        self.assertEqual(base["total_checkpoints"], 34)
        for sid, branch in by_sid.items():
            self.assertEqual(branch["route"], base["outcomes"][sid]["route"])
            self.assertEqual(branch["disposition"], base["outcomes"][sid]["disposition"])

    def test_commit_counts_match_actual_history_append_calls(self):
        orig_append = History.append
        sol_ok = 0

        def counting_sol_ok(self_hist, additions):
            nonlocal sol_ok
            res = orig_append(self_hist, additions)
            sol_ok += 1
            return res

        with patch.object(History, "append", counting_sol_ok):
            sol = uc3.run_postmortem_counterfactual_audit(seed=42, include_baseline=False)
        self.assertEqual(sol_ok, sol["metrics"]["solution_commits"])

        base_ok = 0

        def counting_base_ok(self_hist, additions):
            nonlocal base_ok
            res = orig_append(self_hist, additions)
            base_ok += 1
            return res

        with patch.object(History, "append", counting_base_ok):
            base = uc3.run_postmortem_baseline(seed=42)
        self.assertEqual(base_ok, base["total_commits"])

    def test_escalated_baseline_can_reroute_down_to_standard(self):
        out = uc3.run_postmortem_counterfactual_audit(
            thread="inc-down",
            title="INC-900 Cache Expiry",
            baseline_audience="external-customers",
            baseline_approval="yes",
            merged_note="imported:audit",
            counterfactuals=[
                {
                    "scenario_id": "deescalate_internal",
                    "fork_target": "merged",
                    "as_node": "audience",
                    "patch": {"audience": "internal-oncall", "notes": ["No customer impact"]},
                    "approval": "yes",
                },
                {
                    "scenario_id": "legal_hold_only",
                    "fork_target": "merged",
                    "as_node": "legal_review",
                    "patch": {"notes": ["Hold pending legal memo"]},
                    "approval": "no",
                },
            ],
            strict_cap=3,
            normal_cap=12,
            include_baseline=True,
        )
        self.assertEqual(out["result"]["baseline_route"], "escalated")
        self.assertEqual(out["metrics"]["rerouted_counterfactuals"], 1)
        self.assertTrue(out["metrics"]["step_cap_rollback_verified"])
        self.assertTrue(out["metrics"]["baseline_parity_verified"])
        by_sid = {b["scenario_id"]: b for b in out["result"]["branches"]}
        self.assertEqual(by_sid["deescalate_internal"]["route"], "standard")
        self.assertEqual(by_sid["legal_hold_only"]["executions"], {"approval": 1, "archive": 1})

    def test_deep_defensive_copy_isolation(self):
        scenario = uc3.build_default_postmortem_scenario(seed=42)
        snapshot = copy.deepcopy(scenario)
        first = uc3.run_postmortem_counterfactual_audit(
            thread=scenario["thread"],
            title=scenario["title"],
            baseline_audience=scenario["baseline_audience"],
            baseline_approval=scenario["baseline_approval"],
            merged_note=scenario["merged_note"],
            counterfactuals=scenario["counterfactuals"],
            strict_cap=scenario["strict_cap"],
            normal_cap=scenario["normal_cap"],
        )
        self.assertEqual(scenario, snapshot)
        first["result"]["branches"][1]["state"]["notes"].append("TAMPER")
        first["result"]["branches"][1]["lineage_ids"].clear()
        first["metrics"]["rerouted_counterfactuals"] = 99

        second = uc3.run_postmortem_counterfactual_audit(
            thread=scenario["thread"],
            title=scenario["title"],
            baseline_audience=scenario["baseline_audience"],
            baseline_approval=scenario["baseline_approval"],
            merged_note=scenario["merged_note"],
            counterfactuals=scenario["counterfactuals"],
            strict_cap=scenario["strict_cap"],
            normal_cap=scenario["normal_cap"],
        )
        self.assertNotIn("TAMPER", second["result"]["branches"][1]["state"]["notes"])
        self.assertGreater(len(second["result"]["branches"][1]["lineage_ids"]), 0)
        self.assertEqual(second["metrics"]["rerouted_counterfactuals"], 2)

    def test_invalid_inputs_rejected(self):
        good_cf = {
            "scenario_id": "cf1",
            "fork_target": "audience",
            "as_node": None,
            "patch": {"audience": "external-customers"},
            "approval": "yes",
        }
        bad_calls = [
            lambda: uc3.run_postmortem_counterfactual_audit(seed=True),
            lambda: uc3.run_postmortem_counterfactual_audit(seed=float("nan")),
            lambda: uc3.run_postmortem_counterfactual_audit(strict_cap=True),
            lambda: uc3.run_postmortem_counterfactual_audit(strict_cap=0),
            lambda: uc3.run_postmortem_counterfactual_audit(strict_cap=4),
            lambda: uc3.run_postmortem_counterfactual_audit(normal_cap=5),
            lambda: uc3.run_postmortem_counterfactual_audit(normal_cap=False),
            lambda: uc3.run_postmortem_counterfactual_audit(include_baseline=0),
            lambda: uc3.run_postmortem_counterfactual_audit(merged_note="  "),
            lambda: uc3.run_postmortem_counterfactual_audit(counterfactuals=[]),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=(x for x in [good_cf])
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[good_cf, good_cf]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[{**good_cf, "scenario_id": "baseline"}]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[{**good_cf, "fork_target": "unknown"}]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[
                    {
                        "scenario_id": "cf_missing_as_node",
                        "fork_target": "merged",
                        "as_node": None,
                        "patch": {"notes": ["x"]},
                        "approval": "yes",
                    }
                ]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[
                    {
                        "scenario_id": "cf_bad_scope",
                        "fork_target": "merged",
                        "as_node": "standard_draft",
                        "patch": {"audience": "external-customers"},
                        "approval": "yes",
                    }
                ]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[{**good_cf, "patch": {"nonexistent_field": "x"}}]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[{**good_cf, "patch": "not-a-dict"}]
            ),
            lambda: uc3.run_postmortem_counterfactual_audit(
                counterfactuals=[{**good_cf, "approval": "invalid"}]
            ),
        ]
        for idx, fn in enumerate(bad_calls):
            with self.subTest(case=idx):
                with self.assertRaises(ValueError):
                    fn()


class TestCLIAndBenchmarks(unittest.TestCase):
    def test_registry_and_seeded_repeatability(self):
        meta = list_use_cases()
        self.assertEqual(len(meta), 3)
        meta[0]["slug"] = "mutated"
        self.assertEqual(list_use_cases()[0]["slug"], "release_advisory_localization")

        r1 = run_all_use_cases(seed=42)
        r2 = run_all_use_cases(seed=42)
        self.assertEqual(r1, r2)

        r99 = run_all_use_cases(seed=99)
        self.assertNotEqual(
            r1["use_cases"][0]["result"]["thread"],
            r99["use_cases"][0]["result"]["thread"],
        )
        self.assertEqual(
            r1["use_cases"][0]["metrics"]["node_executions_saved"],
            r99["use_cases"][0]["metrics"]["node_executions_saved"],
        )

        with self.assertRaises(ValueError):
            run_all_use_cases(seed=True)
        with self.assertRaises(ValueError):
            run_all_use_cases(slug="does_not_exist")

    def test_use_cases_cli_json_and_hashseed_invariance(self):
        p1 = subprocess.run(
            [sys.executable, "-B", "-m", "use_cases", "--json", "--seed", "42"],
            cwd=REPO_ROOT,
            env=_offline_env("1"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        p2 = subprocess.run(
            [sys.executable, "-B", "-m", "use_cases", "--json", "--seed", "42"],
            cwd=REPO_ROOT,
            env=_offline_env("42"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        self.assertEqual(p1.stdout, p2.stdout)
        parsed = json.loads(p1.stdout)
        self.assertEqual(
            [e["slug"] for e in parsed["use_cases"]],
            [
                "release_advisory_localization",
                "dual_reviewer_approval_replay",
                "postmortem_counterfactual_audit",
            ],
        )

        # Human-readable CLI output must be pure ASCII and exit 0.
        human = subprocess.run(
            [sys.executable, "-B", "-m", "use_cases", "--seed", "42"],
            cwd=REPO_ROOT,
            env=_offline_env("42"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        human.stdout.encode("ascii")
        self.assertIn("release_advisory_localization", human.stdout)

    def test_percentile_helper_and_benchmark_api(self):
        self.assertEqual(_percentile([5.0], 0.95), 5.0)
        self.assertAlmostEqual(_percentile([1.0, 2.0, 3.0, 4.0], 0.50), 2.5)
        self.assertAlmostEqual(_percentile([1.0, 2.0, 3.0, 4.0], 0.95), 3.85)
        with self.assertRaises(ValueError):
            _percentile([], 0.50)

        with self.assertRaises(ValueError):
            run_benchmarks(runs=0)
        with self.assertRaises(ValueError):
            run_benchmarks(runs=True)
        with self.assertRaises(ValueError):
            run_benchmarks(seed=False)
        with self.assertRaises(ValueError):
            run_benchmarks(slug="unknown")

        result = run_benchmarks(runs=2, seed=42)
        self.assertEqual(result["runs"], 2)
        self.assertEqual(result["seed"], 42)
        self.assertEqual(len(result["benchmarks"]), 3)
        for entry in result["benchmarks"]:
            self.assertIn(entry["slug"], USE_CASE_REGISTRY)
            self.assertEqual(entry["runs"], 2)
            for key in ("mean_ms", "p50_ms", "p95_ms", "ops_per_sec", "peak_memory_kb",
                        "baseline_mean_ms", "baseline_p50_ms", "baseline_p95_ms",
                        "baseline_ops_per_sec", "baseline_peak_memory_kb",
                        "speedup_vs_baseline"):
                val = entry[key]
                self.assertIsInstance(val, (int, float))
                self.assertTrue(math.isfinite(val) and val > 0, f"{entry['slug']}.{key}={val}")
            self.assertGreaterEqual(entry["p95_ms"], entry["p50_ms"])
            self.assertGreaterEqual(entry["baseline_p95_ms"], entry["baseline_p50_ms"])
            qm = entry["quality_metrics"]
            self.assertTrue(qm["baseline_parity_verified"])
            self.assertGreater(qm["node_executions_saved"], 0)
            self.assertGreater(qm["commits_saved"], 0)

    def test_benchmark_cli_json_ascii_hashseed_and_invalid_runs(self):
        b1 = subprocess.run(
            [sys.executable, "-B", "-m", "benchmarks.bench_use_cases", "--json", "--runs", "2", "--seed", "42"],
            cwd=REPO_ROOT,
            env=_offline_env("1"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        b2 = subprocess.run(
            [sys.executable, "-B", "-m", "benchmarks.bench_use_cases", "--json", "--runs", "2", "--seed", "42"],
            cwd=REPO_ROOT,
            env=_offline_env("42"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        parsed1 = json.loads(b1.stdout)
        parsed2 = json.loads(b2.stdout)
        self.assertEqual(len(parsed1["benchmarks"]), 3)
        # Quality metrics must be byte-for-byte deterministic across PYTHONHASHSEED.
        self.assertEqual(
            [b["quality_metrics"] for b in parsed1["benchmarks"]],
            [b["quality_metrics"] for b in parsed2["benchmarks"]],
        )

        # Human table output must be pure ASCII and exit 0.
        table = subprocess.run(
            [sys.executable, "-B", "-m", "benchmarks.bench_use_cases", "--runs", "2", "--seed", "42"],
            cwd=REPO_ROOT,
            env=_offline_env("42"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        table.stdout.encode("ascii")
        self.assertIn("Offline Benchmarks", table.stdout)

        # Invalid --runs must fail with non-zero exit code.
        bad = subprocess.run(
            [sys.executable, "-B", "-m", "benchmarks.bench_use_cases", "--runs", "0"],
            cwd=REPO_ROOT,
            env=_offline_env("42"),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            timeout=15,
        )
        self.assertNotEqual(bad.returncode, 0)

    def test_no_workspace_pollution(self):
        before = sorted(
            p.relative_to(REPO_ROOT).as_posix()
            for p in REPO_ROOT.rglob("*")
            if ".git" not in p.parts and "__pycache__" not in p.parts
        )
        run_all_use_cases(seed=42)
        run_benchmarks(runs=1, seed=42)
        after = sorted(
            p.relative_to(REPO_ROOT).as_posix()
            for p in REPO_ROOT.rglob("*")
            if ".git" not in p.parts and "__pycache__" not in p.parts
        )
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
