"""The workflow picture and the description of every step, drawn from steps.py. Used by `documentor explain` and by the trace viewer."""
from __future__ import annotations

import json
from ..config import ROOT, Config
from ..steps import EDGES, STEPS, targets

MAIN = [s for s in STEPS if s not in ("reuse", "correct")]


def reach(step: str) -> set[str]:
    seen, todo = set(), [step]
    while todo:
        new = [t for t in targets(todo.pop()) if t not in seen]
        seen |= set(new)
        todo += new
    return seen


# The cycle of the graph: every step that `correct` can lead to and that can lead back to `correct`.
LOOP = [s for s in MAIN if s in reach("correct") and "correct" in reach(s)] + ["correct"]


def contract_example() -> dict | None:
    """One real contract of the example run and the comment that code wrote from it."""
    calls = [e for e in example_calls() if e.get("kind") == "model_call" and e.get("task") == "contract GET /products/{id}" and e.get("response")]
    patch = ROOT / "examples/catalog-poc/result.patch"
    if not calls or not patch.is_file():
        return None
    c = calls[-1]["response"]
    short = {"summary": c["summary"], "params": [{k: p[k] for k in ("name", "in", "type", "required", "default", "enum", "minimum", "maximum", "quote") if p.get(k) not in (None, [])} for p in c["params"][:2]],
             "responses": [{k: r[k] for k in ("status", "codes", "quote")} for r in c["responses"][:2]]}
    line = next((ln for ln in patch.read_text().splitlines() if '"// product returns one product' in ln), "")
    comment = json.loads(line.strip().lstrip("+").strip().rstrip(",")) if line else ""
    keep = [ln for ln in comment.splitlines() if not ln.startswith("//\t@Description") and not ln.startswith("//\t@x-")]
    return {"contract": json.dumps(short, indent=1, ensure_ascii=False), "comment": "\n".join(keep[:9] + ["//\t...", keep[-1]]) if keep else ""}


# What the parts of a message mean. The tags are written by prompts.build and prompts.rejected.
PARTS = {
    "route": "The endpoint to describe",
    "static_facts": "What code already found with certainty; the answer may not contradict it",
    "brief": "What this section has to cover",
    "section": "The title of the section",
    "reader_also_sees": "What is printed next to the text, so it is not repeated",
    "texts": "The texts to review",
    "check_each": "Sentences about statuses and error codes; each must be judged",
    "disputes": "The sentences that writer and reviewer disagree about",
    "material": "The source code and recorded responses this answer may use, and nothing else",
    "your_last_answer": "The answer that was rejected",
    "rejected": "Why it was rejected",
}


def example_calls() -> list[dict]:
    """Real calls of the published example run, so that the page shows messages that were really sent."""
    out = []
    for f in ("first-part/trace.json", "trace.json"):
        p = ROOT / "examples/catalog-poc" / f
        out += json.loads(p.read_text())["events"] if p.is_file() else []
    return out


def example(ask, step: str, events: list[dict]) -> dict | None:
    """The shortest saved call of this kind, preferably by its main role."""
    fits = [e for e in events if e.get("kind") == "model_call" and e.get("step") == step and e.get("task", "").startswith(ask.task) and e.get("prompt") and e.get("response")]
    return min(fits, key=lambda e: (e["role"] != ask.roles[0], len(e["prompt"])), default=None)


def data(c: Config, events: list[dict] | None = None) -> dict:
    """Everything the page shows about the steps, with the models of this configuration. Without a run, the calls come from the example."""
    steps, calls = [], example_calls() if events is None else events
    pick = lambda e: e and (e["id"] if events is not None else {k: e.get(k) for k in ("task", "role", "resolved", "prompt", "response")})  # noqa: E731
    for name, s in STEPS.items():
        asks = [{"name": a.name, "when": a.when, "sees": a.sees, "system": a.system, "schema": json.dumps(a.schema, indent=1), "example": pick(example(a, name, calls)),
                 "roles": [f"{r}: {c.route(r).provider} / {c.route(r).model}, effort {c.route(r).effort or 'provider default'}" for r in a.roles]} for a in s.asks]
        steps.append({"id": name, "title": s.title, "does": s.does, "gets": s.gets, "gives": s.gives, "rules": s.rules, "tools": s.tools, "stops": s.stops, "asks": asks,
                      "next": [[b, t] for a, b, t in EDGES if a == name], "main": name in MAIN, "loop": name in LOOP})
    return {"steps": steps, "parts": PARTS, "rounds": int(c.n("MAX_CORRECTION_ROUNDS", 3)), "retries": int(c.n("MAX_RETRIES", 2)), "contract": contract_example() if events is None else None}
