"""Immutable checkpoint values and field-level state reducers."""
from dataclasses import dataclass
import json


def encode(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      allow_nan=False, separators=(",", ":"))


def text(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected nonempty text")
    return value


def decision(value):
    if value not in ("yes", "no"):
        raise ValueError("Approval must be yes or no")
    return value


def notes(value):
    if not isinstance(value, list):
        raise ValueError("Notes must be a list of strings")
    return [text(note) for note in value]


FIELDS = {"title": text, "audience": text, "heading": text, "notes": notes,
          "approval": decision, "preview": text, "archive": text}


def reduce_state(state: dict, patch: dict, allowed) -> dict:
    if not isinstance(patch, dict) or not set(patch) <= set(allowed) & FIELDS.keys():
        raise ValueError("The selected producer cannot write this patch")
    updated = dict(state)
    for key, value in patch.items():
        checked = FIELDS[key](value)
        if key == "notes":
            updated[key] = [*updated.get(key, []), *checked]
        else:
            updated[key] = checked
    return updated


@dataclass(frozen=True)
class Pause:
    thread: str
    branch: str
    checkpoint: int
    node: str


@dataclass(frozen=True)
class Checkpoint:
    thread: str
    id: int
    parent: int | None
    branch: str
    producers: tuple[str, ...]
    payload: str
    next_nodes: tuple[str, ...]
    pending: str | None = None
    executed: str | None = None

    @property
    def state(self) -> dict:
        # JSON storage makes nested values independent on every read.
        return json.loads(self.payload)

    @property
    def pause(self) -> Pause | None:
        if self.pending is None:
            return None
        return Pause(self.thread, self.branch, self.id, self.pending)

    def as_dict(self):
        return {"thread": self.thread, "id": self.id, "parent": self.parent,
                "branch": self.branch, "producers": list(self.producers),
                "state": self.state, "next_nodes": list(self.next_nodes),
                "pending": self.pending, "executed": self.executed}

    @classmethod
    def parse(cls, row):
        return cls(row["thread"], row["id"], row["parent"], row["branch"],
                   tuple(row["producers"]), encode(row["state"]),
                   tuple(row["next_nodes"]), row["pending"], row["executed"])
