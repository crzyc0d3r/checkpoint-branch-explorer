from dataclasses import FrozenInstanceError
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from branchlab.demo import graph, run_demo
from branchlab.runtime import Review


class HistoryTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.path = self.root / "nested" / "history.json"
        self.review = Review(self.path, graph())

    def test_newest_first_with_shared_prefix_and_independent_roots(self):
        first = self.review.start("t", "Forest")
        later = self.review.answer(first.pause, "students")
        branch = self.review.replay("t", later.parent)
        other = self.review.start("t", "Rain")
        store = Review(self.path, graph()).store
        ids = [r.id for r in store.lineage("t", branch.branch)]
        self.assertEqual(ids[:3], [branch.id, branch.parent, later.parent])
        self.assertEqual(ids, sorted(set(ids), reverse=True))
        self.assertEqual(store.compare("t", first.branch, branch.branch)["ancestor"], later.parent)
        self.assertIsNone(store.compare("t", first.branch, other.branch)["ancestor"])

    def test_deep_immutability(self):
        start = self.review.start("t", "Forest")
        start.state["notes"].append("tamper")
        start.as_dict()["state"]["title"] = "rewritten"
        self.assertEqual(self.review.store.get("t", start.id).state,
                         {"title": "Forest", "notes": []})
        with self.assertRaises(FrozenInstanceError):
            start.payload = "bad"

    def test_reject_corrupt_graph(self):
        self.review.start("t", "Forest")
        raw = self.path.read_bytes()
        for key, bad in [("id", 1), ("parent", 2), ("parent", 5), ("thread", "other"),
                         ("next_nodes", ["mystery"]), ("pending", "archive")]:
            with self.subTest(key=key):
                data = json.loads(raw)
                data["records"][1][key] = bad
                self.path.write_text(json.dumps(data), encoding="utf-8")
                with self.assertRaises(ValueError):
                    Review(self.path, graph())
        self.path.write_bytes(raw)
        with self.assertRaises(ValueError):
            Review(self.path, graph(), version="v2")

    def test_new_process_can_answer_and_resume(self):
        pause = self.review.start("t", "Forest")
        code = """
from branchlab.demo import graph
from branchlab.runtime import Review
from pathlib import Path
import sys
r = Review(Path(sys.argv[1]), graph())
row = r.store.tip("t", sys.argv[2])
print(r.answer(row.pause, "students").pending)
"""
        out = subprocess.check_output(
            [sys.executable, "-B", "-c", code, str(self.path), pause.branch],
            cwd=Path(__file__).resolve().parents[1], text=True, timeout=15)
        self.assertEqual(out.strip(), "approval")
        latest = Review(self.path, graph()).store.tip("t", pause.branch)
        self.assertEqual(latest.state["heading"], "Forest for students")
        with self.assertRaisesRegex(ValueError, "changed on disk"):
            self.review.answer(pause.pause, "teachers")

    def test_failed_replace_has_no_visible_partial_progress(self):
        pause = self.review.start("t", "Forest")
        before = self.path.read_bytes()
        with patch("branchlab.history.os.replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                self.review.answer(pause.pause, "students")
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.review.store.tip("t", pause.branch), pause)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_repeatable_demo_and_isolated_writes(self):
        sentinel = self.root / "outside.txt"
        sentinel.write_bytes(b"unchanged")
        first = run_demo(self.path)
        second = run_demo(self.path.parent / "second.json")
        self.assertEqual(first, second)
        self.assertEqual(self.path.read_bytes(), (self.path.parent / "second.json").read_bytes())
        self.assertEqual(sentinel.read_bytes(), b"unchanged")
        self.assertEqual(set(self.root.iterdir()), {sentinel, self.path.parent})
        self.assertEqual(first["declined"]["versus_source"]["changed"],
                         ["approval", "archive", "notes", "preview"])
