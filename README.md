# Checkpoint branch explorer

A document-review agent has already produced a heading for students. How much work must it repeat if the reviewer changes the audience to teachers? What if the heading is fine, but the reviewer wants to decline it?

Branchlab is a local interpretation of graph time travel. It stores immutable snapshots and executes only the steps after a selected checkpoint. A synthetic reviewer answers two questions. Preview and archive steps write ordinary values into the branch state. No external document is changed.

## Quickstart

Run from the project root with Python 3.11 or newer. Everything uses the standard library. The first command uses a temporary store. The second saves the demo to a new file and refuses to replace an existing file.

```sh
python -m branchlab
python -m branchlab --store review.json
python -m unittest discover -s tests -v
```

The demo prints JSON with each branch's final state, node counts, common ancestor and keys that differ from the source. These are the results for a fresh file.

| Branch | Starting point | Nodes invoked on this branch | Result |
| --- | --- | --- | --- |
| Source, b1 | Initial title | audience, draft, approval, render | Preview for students |
| New audience, b8 | Checkpoint 3, audience selected | draft, approval, render | Preview for teachers |
| Declined, b13 | Checkpoint 4, heading drafted | approval, archive | Original heading archived |

## Workflow

```mermaid
flowchart TD
    Title[Document title] --> Audience[Ask for audience]
    Audience --> A[Checkpoint 3]
    A --> Draft[Draft student heading]
    A -->|Fork with teachers| Revised[Draft teacher heading]
    Draft --> B[Checkpoint 4]
    B --> Approve[Request approval]
    B -->|Fork with review note| Decline[Request fresh approval]
    Revised --> Confirm[Request fresh approval]
    Approve -->|Yes| Preview[Student preview]
    Confirm -->|Yes| Alternate[Teacher preview]
    Decline -->|No| Archive[Archive student draft]
```

Each row records a thread, branch, consecutive ID, parent, producers, JSON state, next node, possible pending input and the node invoked at this step. Parent IDs must refer to earlier checkpoints in the same thread. This prevents cycles. The runtime validates node names and the graph version when opening a file. Historical state reads return independent copies.

* **Answer** accepts one response for the current pause identified by thread, branch, checkpoint and node. An old response cannot satisfy a fresh pause. Input requests count once when the question is asked.
* **Replay** uses the saved frontier in a separate branch and runs the remaining nodes, including any question it encounters. A terminal checkpoint returns immediately.
* **Fork** creates a child checkpoint using a producer's allowed fields. Text fields replace their prior values. Review notes append. Supply `as_node` when the selected checkpoint does not identify one producer. The runtime recomputes the next node after applying the patch.
* **Compare** walks both lineages to their most recent shared checkpoint. Counts include only actual node executions on each branch. Branches can share a prefix without counting those steps again.

## Using a saved review

After running the demo with `--store review.json`, replay the original approval in a new branch from a separate Python interpreter.

```python
from pathlib import Path
from branchlab.demo import graph
from branchlab.runtime import Review

review = Review(Path("review.json"), graph())
pause = review.replay("review", 4)
leaf = review.answer(pause.pause, "no")
print(review.store.compare("review", "b1", leaf.branch))
print(review.store.counts("review", leaf.branch))
```

The history is logically append-only. A command stages its entire continuation up to the next pause or terminal state before replacing the JSON file through a flushed temporary sibling. Invalid answers and failed continuations leave the prior file intact. The default step limit is 20 node calls per continuation. Use a single writer and reopen the history if another process changed it. The file format targets small experiments and rewrites the history on each commit. It supports a sequential frontier, including checkpoints with multiple recorded producers.

## Code map

| File | Responsibility |
| --- | --- |
| `branchlab/__init__.py` | Package description. |
| `branchlab/state.py` | Immutable checkpoints, pause identities, JSON encoding and field reducers. |
| `branchlab/history.py` | Atomic file persistence, lineage validation, branch counts and state comparison. |
| `branchlab/runtime.py` | Graph checks, execution bounds, answers, forks and replays. |
| `branchlab/demo.py` | Document-review graph and scripted branch scenarios. |
| `branchlab/__main__.py` | Temporary or saved demo history and JSON output. |
| `tests/test_history.py` | Ancestry, corruption, process restart, failed writes and deterministic output. |
| `tests/test_runtime.py` | Branch isolation, repeated approvals, reducer rules and invalid continuations. |

## Sources

[LangGraph time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel) describes replaying a suffix, forking with a state update and requesting fresh input. [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) describes thread-scoped checkpoints. [DBOS workflow management](https://docs.dbos.dev/conductor/workflow-management) distinguishes a new fork from rewinding an existing execution in place. Branchlab preserves the original path and omits destructive rewind. Its JSON format, example workflow and counting rules are local design choices.
