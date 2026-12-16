"""A local review with two human decisions and no external rendering."""
from .runtime import Node, Review


def graph():
    return {
        "audience": Node(("audience", "notes"), ("draft",), question="audience"),
        "draft": Node(("heading", "notes"), ("approval",),
                      compute=lambda s: {"heading": f"{s['title']} for {s['audience']}"}),
        "approval": Node(("approval", "notes"), ("render", "archive"),
                         question="approval",
                         choose=lambda s: "render" if s["approval"] == "yes" else "archive"),
        "render": Node(("preview",), (), compute=lambda s: {"preview": "# " + s["heading"]}),
        "archive": Node(("archive",), (), compute=lambda s: {"archive": s["heading"]}),
    }


def run_demo(path):
    review = Review(path, graph())
    thread = "review"
    ask = review.start(thread, "Forest ecosystems")
    confirm = review.answer(ask.pause, "students")
    source = review.answer(confirm.pause, "yes")
    history = list(review.store.lineage(thread, source.branch))
    audience = next(r for r in history if r.next_nodes == ("draft",))
    draft = next(r for r in history if r.next_nodes == ("approval",) and not r.pending)

    revise = review.fork(thread, audience.id, {"audience": "teachers"})
    teachers = review.answer(revise.pause, "yes")
    reconsider = review.fork(thread, draft.id, {"notes": ["Review later"]})
    archived = review.answer(reconsider.pause, "no")

    results = {}
    for label, leaf in [("source", source), ("new_audience", teachers), ("declined", archived)]:
        results[label] = {
            "branch": leaf.branch,
            "state": leaf.state,
            "executions": review.store.counts(thread, leaf.branch),
            "versus_source": review.store.compare(thread, source.branch, leaf.branch),
        }
    return results
