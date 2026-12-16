"""Single-writer, append-only lineage stored by atomic file replacement."""
from collections import Counter
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .state import Checkpoint, FIELDS, encode, reduce_state, text


class History:
    def __init__(self, path: Path, version: str, node_names):
        self.path = Path(path)
        self.version = text(version)
        self.nodes = frozenset(node_names)
        self._original = self.path.read_bytes() if self.path.exists() else None
        self._rows = ()
        if self._original is not None:
            data = json.loads(self._original)
            if data["version"] != version:
                raise ValueError("Graph version mismatch")
            self._rows = tuple(Checkpoint.parse(r) for r in data["records"])
        self._tips = self._validate(self._rows)

    def _validate(self, rows):
        tips = {}
        for expected, row in enumerate(rows, 1):
            text(row.thread)
            text(row.branch)
            if type(row.id) is not int or row.id != expected:
                raise ValueError("Checkpoint IDs must be consecutive and unique")
            if row.parent is not None:
                # Strictly smaller parents rule out cycles and forward edges.
                if type(row.parent) is not int or not 1 <= row.parent < expected:
                    raise ValueError("Invalid parent")
                if rows[row.parent - 1].thread != row.thread:
                    raise ValueError("Cross-thread parent")
            key = row.thread, row.branch
            if key in tips and tips[key].id != row.parent:
                raise ValueError("A fork requires a fresh branch")
            if not set(row.producers + row.next_nodes) <= self.nodes:
                raise ValueError("Unknown node")
            if len(row.next_nodes) > 1 or len(set(row.producers)) != len(row.producers):
                raise ValueError("Invalid sequential frontier or producer set")
            if row.pending is not None and row.next_nodes != (row.pending,):
                raise ValueError("Pending node and frontier disagree")
            if row.executed is not None and row.executed not in self.nodes:
                raise ValueError("Invalid execution counter")
            state = row.state
            reduce_state({}, state, FIELDS)
            if "title" not in state:
                raise ValueError("Missing document title")
            tips[key] = row
        return tips

    @property
    def next_id(self):
        return len(self._rows) + 1

    def get(self, thread, checkpoint_id):
        if type(checkpoint_id) is not int or not 1 <= checkpoint_id < self.next_id:
            raise ValueError("Unknown checkpoint")
        row = self._rows[checkpoint_id - 1]
        if row.thread != thread:
            raise ValueError("Wrong thread")
        return row

    def tip(self, thread, branch):
        try:
            return self._tips[thread, branch]
        except KeyError:
            raise ValueError("Unknown branch") from None

    def lineage(self, thread, branch):
        row = self.tip(thread, branch)
        while True:
            yield row
            if row.parent is None:
                return
            row = self.get(thread, row.parent)

    def counts(self, thread, branch):
        self.tip(thread, branch)
        return dict(Counter(r.executed for r in self._rows
                            if r.thread == thread and r.branch == branch and r.executed))

    def compare(self, thread, left, right):
        ancestors = {r.id for r in self.lineage(thread, left)}
        common = next((r.id for r in self.lineage(thread, right) if r.id in ancestors), None)
        a, b = self.tip(thread, left).state, self.tip(thread, right).state
        return {"ancestor": common,
                "changed": sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))}

    def append(self, additions):
        rows = self._rows + tuple(additions)
        tips = self._validate(rows)
        raw = encode({"version": self.version, "records": [r.as_dict() for r in rows]})
        current = self.path.read_bytes() if self.path.exists() else None
        if current != self._original:
            raise ValueError("History changed on disk. Reopen before continuing.")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with NamedTemporaryFile(dir=self.path.parent, suffix=".tmp", delete=False) as stream:
                tmp = Path(stream.name)
                stream.write(raw.encode("utf-8"))
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, self.path)
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        self._rows, self._tips = rows, tips
        self._original = raw.encode("utf-8")
