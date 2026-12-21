"""Linked Markdown notes for agents and people. The folder opens as an Obsidian vault too."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from ..trace import sha
from .guide import api, claims, Links


def notes(run) -> list[dict]:
    """Records: id, title, category, priority, body with {{id}} links, sources, depends_on."""
    x, T = run.x, run.texts
    out = []

    def add(id_, title, pri, sid="", body="", sources=(), deps=()):
        text = body or T[sid]["markdown"]
        links = Links(run, f"{run.repo.out}/memory/{Path(id_).parent}")
        if sid and T[sid]["claims"]:
            text += "\n\n### Rules\n\n" + claims(run, sid, links)
        sec = next((s for s in run.sections if s.id == sid), None)
        src = sorted({x.decls[i]["file"] for i in [*(sec.seeds if sec else []), *[c["symbol"] for c in (T[sid]["claims"] if sid else [])]] if i in x.decls} | set(sec.files if sec else []) | set(sources))[:12]
        out.append({"id": id_, "title": title, "category": id_.split("/")[0], "priority": pri, "body": text, "source_refs": src, "depends_on": list(deps)})

    add("project/quick-start", "Quick start", 1, "overview")
    add("architecture/request-flow", "Structure and request flow", 2, "architecture", deps=["project/quick-start"])
    add("domain/rules", "Business rules", 3, "rules", deps=["architecture/request-flow"])
    for s in run.sections:
        if s.id.startswith("module-"):
            add(f"domain/{s.id.removeprefix('module-')}", s.title, 3, s.id, deps=["domain/rules"])
    if "errors" in T:
        add("api/errors", "Error model", 3, "errors", deps=["architecture/request-flow"])
    if run.spec:
        add("api/endpoints", "Endpoints", 3, body=api(run, Links(run, f"{run.repo.out}/memory/api")), sources=sorted({r["file"] for r in run.scan["routes"]}), deps=["api/errors"] if "errors" in T else [])
    add("operations/setup", "Configuration, testing and shipping", 4, "operations", deps=["project/quick-start"])
    add("quality/changes", "Changing the service safely", 4, "change", deps=["domain/rules", "operations/setup"])
    top = sorted(x.decls, key=lambda i: (-len(x.callers(i)), i))[:30]
    ref = Links(run, f"{run.repo.out}/memory/references")
    add("references/symbols", "Most used symbols", 5, body="| Symbol | Kind | Used by |\n| --- | --- | --- |\n" + "\n".join(f"| {ref.symbol(i, i)} | {x.decls[i]['kind']} | {len(x.callers(i))} |" for i in top), deps=["architecture/request-flow"])
    return out


def render(records: list[dict], base: str) -> dict[str, bytes]:
    out, by = {}, {n["id"]: n for n in records}
    back: dict[str, list[str]] = {}
    for n in records:
        for d in n["depends_on"]:
            back.setdefault(d, []).append(n["id"])
    link = lambda at, i: f"[{by[i]['title']}]({os.path.relpath(i + '.md', Path(at).parent)})"  # noqa: E731
    for n in records:
        meta = {"id": n["id"], "category": n["category"], "priority": n["priority"], "source_refs": n["source_refs"], "depends_on": n["depends_on"], "fact_hash": sha(n["body"])[:16]}
        head = "---\n" + "".join(f"{k}: {json.dumps(v)}\n" for k, v in meta.items()) + "---\n"
        rel = [f"- Read first: {link(n['id'], d)}" for d in n["depends_on"]] + [f"- Used by: {link(n['id'], d)}" for d in back.get(n["id"], [])]
        out[f"{base}/{n['id']}.md"] = (f"{head}\n# {n['title']}\n\n{n['body']}\n" + ("\n## Related notes\n\n" + "\n".join(rel) + "\n" if rel else "")).encode()
    cats = sorted({n["category"] for n in records}, key=lambda c: min(n["priority"] for n in records if n["category"] == c))
    for c in cats:  # one note per folder, so that a graph shows the groups
        mine = sorted((n for n in records if n["category"] == c), key=lambda n: (n["priority"], n["id"]))
        out[f"{base}/{c}/{c}.md"] = (f"# {CATEGORY.get(c, c.title())}\n\n" + "\n".join(f"- {link(f'{c}/{c}', n['id'])}" for n in mine) + "\n\nBack to [the project memory](../index.md).\n").encode()
    groups = "\n".join(f"- [{CATEGORY.get(c, c.title())}]({c}/{c}.md): " + ", ".join(link("index", n["id"]) for n in records if n["category"] == c) for c in cats)
    rows = "\n".join(f"| {n['priority']} | {link('index', n['id'])} | {n['category']} | about {len(n['body']) // 4} |" for n in sorted(records, key=lambda n: (n["priority"], n["id"])))
    out[f"{base}/index.md"] = f"# Project memory\n\nRead priority 1, then only the notes that concern your task. Each note lists its sources and related notes.\n\n## Groups\n\n{groups}\n\n## All notes\n\n| Priority | Note | Category | Tokens |\n| --- | --- | --- | --- |\n{rows}\n".encode()
    out[f"{base}/catalog.json"] = (json.dumps([{k: n[k] for k in ("id", "title", "category", "priority", "source_refs", "depends_on")} | {"tokens": len(n["body"]) // 4} for n in records], indent=1, ensure_ascii=False) + "\n").encode()
    out[f"{base}/{SEED}"] = obsidian(cats)
    return out


CATEGORY = {"api": "API", "project": "Project", "architecture": "Architecture", "domain": "Domain", "operations": "Operations", "quality": "Quality", "references": "References"}
COLORS = [0x4C8DF6, 0x3FB950, 0xF0883E, 0xBC8CFF, 0xE3B341, 0xF778BA, 0x39C5CF, 0xA5A5A5]
SEED = ".obsidian/graph.json"  # written once, only if missing: Obsidian keeps its own settings in it afterwards


def obsidian(cats: list[str]) -> bytes:
    """Graph settings: one colour per folder, and only notes that exist (links to source files lead out of the vault)."""
    groups = [{"query": f"path:{c}/", "color": {"a": 1, "rgb": COLORS[i % len(COLORS)]}} for i, c in enumerate(cats)]
    return (json.dumps({"hideUnresolved": True, "showOrphans": True, "colorGroups": groups}, indent=1) + "\n").encode()


def seed(path: Path, data: bytes) -> None:
    """Create the settings, or add the colour groups to settings Obsidian wrote without any. Nothing else of the user's is changed."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return
    try:
        cur = json.loads(path.read_text())
    except (ValueError, OSError):
        return
    if isinstance(cur, dict) and not cur.get("colorGroups"):
        path.write_text(json.dumps(cur | {"colorGroups": json.loads(data)["colorGroups"]}, indent=2))


def graph_export(graph: dict, base: str, snap) -> dict[str, bytes]:
    text = f"""# Code graph

`graph.json` is a Graphify export made offline from the source with digest `{snap.digest[:16]}`: {len(graph['nodes'])} nodes and {len(graph['links'])} directed edges, each with file and line.

```sh
graphify explain "SymbolName" --graph graph.json
graphify path "SymbolA" "SymbolB" --graph graph.json
```

Edges marked `INFERRED` are guesses of the extractor. Check them in the source before relying on them.
"""
    return {f"{base}/graph.json": (json.dumps(graph, indent=0, ensure_ascii=False) + "\n").encode(), f"{base}/README.md": text.encode()}
