from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from branchlab.demo import graph
from branchlab.runtime import Review
from branchlab.state import Checkpoint, encode


class ReviewTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "history.json"
        self.r = Review(self.path, graph())
        self.s = self.r.store
        self.question = self.r.start("t", "Forest")
        self.approval = self.r.answer(self.question.pause, "students")
        self.original = self.r.answer(self.approval.pause, "yes")
        self.draft = self.s.get("t", self.approval.parent)
        self.audience = self.s.get("t", self.draft.parent)

    def test_audience_fork_recomputes_only_suffix(self):
        old = encode(self.original.as_dict())
        fork = self.r.fork("t", self.audience.id, {"audience": "teachers"})
        leaf = self.r.answer(fork.pause, "yes")
        self.assertEqual(leaf.state["preview"], "# Forest for teachers")
        self.assertEqual(self.original.state["preview"], "# Forest for students")
        self.assertEqual(encode(self.s.get("t", self.original.id).as_dict()), old)
        self.assertEqual(self.s.counts("t", leaf.branch), {"draft": 1, "approval": 1, "render": 1})
        self.assertEqual(self.s.compare("t", leaf.branch, self.original.branch),
                         {"ancestor": self.audience.id,
                          "changed": ["audience", "heading", "preview"]})

    def test_fork_after_draft_reuses_heading_and_archives(self):
        fork = self.r.fork("t", self.draft.id, {"notes": ["check examples"]})
        leaf = self.r.answer(fork.pause, "no")
        self.assertEqual(leaf.state["archive"], self.original.state["heading"])
        self.assertNotIn("preview", leaf.state)
        self.assertEqual(self.s.counts("t", leaf.branch), {"approval": 1, "archive": 1})
        self.assertEqual(self.s.counts("t", self.original.branch),
                         {"audience": 1, "draft": 1, "approval": 1, "render": 1})

    def test_two_replays_request_fresh_answers(self):
        left = self.r.replay("t", self.draft.id)
        right = self.r.replay("t", self.draft.id)
        self.assertNotEqual(left.pause, right.pause)
        before = self.path.read_bytes()
        for bad in (self.approval.pause, replace(left.pause, branch=right.branch),
                    replace(right.pause, node="audience"), replace(left.pause, thread="else")):
            with self.assertRaises(ValueError):
                self.r.answer(bad, "yes")
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(self.r.answer(left.pause, "yes").state["approval"], "yes")
        self.assertEqual(self.r.answer(right.pause, "no").state["approval"], "no")
        with self.assertRaises(ValueError):
            self.r.answer(left.pause, "yes")

    def test_terminal_replay_is_a_noop(self):
        before = self.path.read_bytes()
        counts = self.s.counts("t", self.original.branch)
        self.assertEqual(self.r.replay("t", self.original.id), self.original)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.s.counts("t", self.original.branch), counts)

    def test_reducers_and_ambiguous_producers(self):
        # A fixture imported from a simultaneous pair of writers.
        row = Checkpoint("t", self.s.next_id, self.draft.id, "mixed", ("draft", "audience"),
                         encode({**self.draft.state, "notes": ["one"]}), ("approval",))
        self.s.append([row])
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "Ambiguous"):
            self.r.fork("t", row.id, {"notes": ["two"]})
        self.assertEqual(before, self.path.read_bytes())
        fork = self.r.fork("t", row.id, {"audience": "staff", "notes": ["two"]},
                           as_node="audience")
        self.assertEqual(fork.state["notes"], ["one", "two"])
        self.assertEqual(fork.state["heading"], "Forest for staff")
        self.assertEqual(row.state["notes"], ["one"])

    def test_bad_continuations_do_not_write(self):
        before = self.path.read_bytes()
        for action in [
            lambda: self.r.fork("t", self.draft.id, {"audience": "teachers"}),
            lambda: self.r.fork("t", self.draft.id, {"notes": "bad"}),
            lambda: self.r.fork("t", self.draft.id, {}, as_node="missing"),
            lambda: self.r.fork("t", self.draft.id, {}, as_node="audience"),
            lambda: self.r.replay("other", self.draft.id),
            lambda: self.r.replay("t", 0),
            lambda: self.r.start("t", "   "),
        ]:
            with self.assertRaises(ValueError):
                action()
        self.assertEqual(before, self.path.read_bytes())

    def test_step_cap_rolls_back_entire_continuation(self):
        limited = Review(self.path, graph(), cap=1)
        pause = limited.start("t", "New")
        before = self.path.read_bytes()
        with self.assertRaisesRegex(ValueError, "limit"):
            limited.answer(pause.pause, "teachers")
        self.assertEqual(before, self.path.read_bytes())
        self.assertEqual(limited.store.tip("t", pause.branch), pause)

    def test_invalid_answer_can_be_corrected(self):
        fork = self.r.replay("t", self.approval.id)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            self.r.answer(fork.pause, "maybe")
        self.assertEqual(before, self.path.read_bytes())
        self.assertIn("archive", self.r.answer(fork.pause, "no").state)

    def test_invalid_graph_edges_rejected_at_construction(self):
        nodes = graph()
        nodes["draft"] = replace(nodes["draft"], successors=("absent",))
        with self.assertRaises(ValueError):
            Review(self.path, nodes)
