"""Bounded execution. Each public call stages a complete continuation."""
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .history import History
from .state import Checkpoint, FIELDS, Pause, encode, reduce_state, text


@dataclass(frozen=True)
class Node:
    outputs: tuple[str, ...]
    successors: tuple[str, ...]
    compute: Callable[[dict], dict] | None = None
    question: str | None = None
    choose: Callable[[dict], str] | None = None

    def next_nodes(self, state):
        if self.choose is None:
            return self.successors
        target = self.choose(state)
        if target not in self.successors:
            raise ValueError("Router selected an undeclared successor")
        return (target,)


class Review:
    def __init__(self, path: Path, nodes: dict[str, Node], *, version="review-v1", cap=20):
        if type(cap) is not int or cap < 1:
            raise ValueError("Expected a positive step limit")
        if "audience" not in nodes:
            raise ValueError("Missing audience entry node")
        self.nodes = dict(nodes)
        for name, node in self.nodes.items():
            text(name)
            if not node.outputs or not set(node.outputs) <= FIELDS.keys():
                raise ValueError("Unknown output field")
            if (not set(node.successors) <= self.nodes.keys()
                    or (len(node.successors) > 1 and node.choose is None)
                    or (node.choose is not None and not callable(node.choose))):
                raise ValueError("Invalid graph routing")
            if node.question is None:
                if not callable(node.compute):
                    raise ValueError("Missing computation")
            elif node.question not in node.outputs or node.compute is not None:
                raise ValueError("Invalid input node")
        self.cap = cap
        self.store = History(path, version, self.nodes)
        for row in self.store._rows:
            if row.pending and self.nodes[row.pending].question is None:
                raise ValueError("Only input nodes can pause")

    def _advance(self, thread, branch, parent, state, producers, frontier):
        first = self.store.next_id
        staged = [Checkpoint(thread, first, parent, branch, producers, encode(state), frontier)]
        while staged[-1].next_nodes and staged[-1].pending is None:
            if len(staged) > self.cap:
                raise ValueError("Step limit exceeded")
            prev = staged[-1]
            name, = prev.next_nodes
            node = self.nodes[name]
            state = prev.state
            if node.question is not None:
                staged.append(Checkpoint(thread, prev.id + 1, prev.id, branch,
                                         prev.producers, prev.payload, (name,), name, name))
            else:
                patch = node.compute(prev.state)
                state = reduce_state(state, patch, node.outputs)
                staged.append(Checkpoint(thread, prev.id + 1, prev.id, branch,
                                         (name,), encode(state), node.next_nodes(state),
                                         executed=name))
        self.store.append(staged)
        return staged[-1]

    def start(self, thread: str, title: str):
        text(thread)
        return self._advance(thread, f"b{self.store.next_id}", None,
                             {"title": text(title), "notes": []}, (), ("audience",))

    def answer(self, pause: Pause, response: str):
        if not isinstance(pause, Pause):
            raise ValueError("Expected an input pause")
        row = self.store.get(pause.thread, pause.checkpoint)
        if row.pause != pause or self.store.tip(pause.thread, pause.branch) != row:
            raise ValueError("Stale or mismatched pause")
        node = self.nodes[pause.node]
        state = reduce_state(row.state, {node.question: response}, node.outputs)
        return self._advance(row.thread, row.branch, row.id, state, (pause.node,),
                             node.next_nodes(state))

    def replay(self, thread, checkpoint_id):
        row = self.store.get(thread, checkpoint_id)
        if not row.next_nodes:
            return row
        return self._advance(thread, f"b{self.store.next_id}", row.id, row.state,
                             row.producers, row.next_nodes)

    def fork(self, thread, checkpoint_id, patch, *, as_node=None):
        row = self.store.get(thread, checkpoint_id)
        if as_node is None:
            if len(row.producers) != 1:
                raise ValueError("Ambiguous producer. Supply as_node.")
            as_node, = row.producers
        if as_node not in self.nodes or (row.producers and as_node not in row.producers):
            raise ValueError("Unknown or incompatible producer")
        node = self.nodes[as_node]
        state = reduce_state(row.state, patch, node.outputs)
        if node.question and node.question not in state:
            raise ValueError("Missing producer input")
        return self._advance(thread, f"b{self.store.next_id}", row.id, state,
                             (as_node,), node.next_nodes(state))
