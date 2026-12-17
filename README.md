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

![A document-review workflow forks at the audience checkpoint and again at the approval checkpoint.](docs/architecture.svg)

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

## Practical Use Cases

Three standalone offline workflows under `use_cases/` build custom deterministic `Node` graphs on top of `branchlab.runtime.Review`, `branchlab.history.History`, and `branchlab.state` (`Checkpoint`, `Pause`, `encode`) and compare checkpoint branching against an equivalent full-rerun baseline:

1. **Multi-Audience Release Advisory Localization** (`use_cases/release_advisory_localization.py`): Runs an 8-node advisory pipeline (`audience -> classify -> draft -> compliance_scan -> readability_check -> approval -> render/archive`), then fans out 3 audience-level forks and 2 post-QA hold/fast-track forks from saved checkpoints. Preserves the primary published branch byte-for-byte while skipping 13 of 42 node executions (`-30.95%`) and 5 of 12 human pauses.
2. **Multi-Reviewer Approval Replay & Pause Isolation** (`use_cases/dual_reviewer_approval_replay.py`): Replays a frozen pre-approval checkpoint into independent reviewer branches for 4-reviewer quorum sign-off (`3/4` threshold), verifying fresh single-use `Pause` tokens, rejecting stale/cross-branch/wrong-node/wrong-thread answers with zero disk writes, testing cross-handle reload and optimistic stale-writer detection, and confirming terminal replay is a zero-write no-op. Cuts node executions from 28 to 13 (`-53.57%`).
3. **Incident Counterfactual Audit & Step-Cap Verification** (`use_cases/postmortem_counterfactual_audit.py`): Uses a dual-router incident postmortem graph where `triage` dynamically switches between `standard_draft` and `escalated_draft -> legal_review` on fork, appends a dual-writer `Checkpoint` to exercise `as_node` disambiguation and producer-scope enforcement, verifies atomic rollback when a strict step `cap` overflows, and validates newest-first monotonic lineage. Cuts node executions from 22 to 17 (`-22.73%`).

Run all three use cases (human-readable summary or structured JSON):

```sh
python -m use_cases
python -m use_cases --json --seed 42
```

## Benchmarks

The offline benchmark harness (`benchmarks/bench_use_cases.py`) compares each checkpoint-branching workflow against a symmetric full-rerun baseline that runs every branch from `Review.start()` on the exact same `Node` graph and atomic JSON store. Scenario construction is excluded from timed loops, solution and baseline runs are order-interleaved, and peak memory is measured in a separate `tracemalloc` pass so tracing overhead does not distort latency.

```sh
python -m benchmarks.bench_use_cases
python -m benchmarks.bench_use_cases --json --runs 15 --seed 42
```

Measured locally on Windows (Python 3.13, 15 interleaved runs per workload, `--seed 42`, standard library only; exact wall-clock timings depend on local disk `fsync` latency while step, commit, checkpoint, and parity counts are deterministic):

| Use case | Mean (ms) | p50 (ms) | p95 (ms) | Baseline mean (ms) | Speedup | Peak memory (KB) | Steps saved (vs. baseline) | Commits (sol / base) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `release_advisory_localization` | 51.249 | 50.586 | 56.329 | 73.988 | 1.44x | 165.58 | 13 / 42 (-30.95%) | 13 / 18 |
| `dual_reviewer_approval_replay` | 40.154 | 40.764 | 42.630 | 43.576 | 1.09x | 107.00 | 15 / 28 (-53.57%) | 9 / 12 |
| `postmortem_counterfactual_audit` | 39.462 | 39.652 | 42.413 | 48.211 | 1.22x | 129.67 | 5 / 22 (-22.73%) | 10 / 12 |

## Code map

| File | Responsibility |
| --- | --- |
| `branchlab/__init__.py` | Package description. |
| `branchlab/state.py` | Immutable checkpoints, pause identities, JSON encoding and field reducers. |
| `branchlab/history.py` | Atomic file persistence, lineage validation, branch counts and state comparison. |
| `branchlab/runtime.py` | Graph checks, execution bounds, answers, forks and replays. |
| `branchlab/demo.py` | Document-review graph and scripted branch scenarios. |
| `branchlab/__main__.py` | Temporary or saved demo history and JSON output. |
| `use_cases/__init__.py` | Use-case registry and batch runner API. |
| `use_cases/__main__.py` | CLI entrypoint supporting human summary and `--json` output. |
| `use_cases/_validation.py` | Strict input validation and defensive-copy helpers. |
| `use_cases/release_advisory_localization.py` | Multi-audience and post-QA advisory fan-out via checkpoint forking. |
| `use_cases/dual_reviewer_approval_replay.py` | Multi-reviewer quorum sign-off via replay, pause isolation and stale-writer checks. |
| `use_cases/postmortem_counterfactual_audit.py` | Counterfactual incident rerouting, `as_node` disambiguation and step-cap rollback audit. |
| `benchmarks/__init__.py` | Benchmark package export. |
| `benchmarks/bench_use_cases.py` | Interleaved wall-clock (`perf_counter`) and isolated `tracemalloc` benchmark CLI. |
| `tests/test_history.py` | Ancestry, corruption, process restart, failed writes and deterministic output. |
| `tests/test_runtime.py` | Branch isolation, repeated approvals, reducer rules and invalid continuations. |
| `tests/test_use_cases.py` | End-to-end invariants, commit parity, edge/invalid inputs, determinism and benchmark CLI tests. |

## Sources

[LangGraph time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel) describes replaying a suffix, forking with a state update and requesting fresh input. [LangGraph persistence](https://docs.langchain.com/oss/python/langgraph/persistence) describes thread-scoped checkpoints. [DBOS workflow management](https://docs.dbos.dev/conductor/workflow-management) distinguishes a new fork from rewinding an existing execution in place. Branchlab preserves the original path and omits destructive rewind. Its JSON format, example workflow and counting rules are local design choices.
