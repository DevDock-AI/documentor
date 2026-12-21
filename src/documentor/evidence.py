"""What each writing step sees. Every step gets its own small selection; nobody gets the whole repository by default."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from .index import Index
from .probe import Prober
from .trace import Trace

PLUMBING = re.compile(r"(middleware|logging|logger)", re.I)
LIVENESS = re.compile(r"/(health\w*|ready\w*|live\w*|ping|up|status|metrics)/?$", re.I)
BIG = 110_000  # characters of source above which the project is documented module by module


@dataclass
class Section:
    id: str
    title: str
    role: str
    brief: str
    also: str = ""
    seeds: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    facts: dict = field(default_factory=dict)
    back: bool = False
    review: bool = False
    near: bool = False                          # stay in the packages of the seeds
    budget: int = 42_000


def around(x: Index, f: str, lines: list[int]) -> str:
    """A short file whole, a long one only near the given lines."""
    text = x.text(f)
    if len(text) < 8000 or not lines:
        return f"// file {f}\n{text[:8000]}\n"
    rows = text.split("\n")
    keep = sorted({i for n in lines for i in range(max(0, n - 31), min(len(rows), n + 30))})
    return f"// file {f}\n" + "\n".join((f"[lines left out]\n{rows[i]}" if n and keep[n - 1] != i - 1 else rows[i]) for n, i in enumerate(keep)) + "\n"


def route_facts(x: Index, probes: bool = True) -> list[dict]:
    """Static facts about the API, small enough to accompany any section."""
    out = []
    for r in x.scan["routes"]:
        if not r["handler"]:
            continue  # reported as a gap, not described as an endpoint
        if not probes and LIVENESS.search(r["path"]):
            continue
        h = x.scan["handlers"].get(r["handler"], {})
        out.append({"route": f"{r['method']} {r['path']}", "handler": r["handler"], "framework": r.get("framework", ""), "params": [f"{p['name']} ({p['in']})" for p in h.get("params", [])],
                    "responses": sorted({f"{s['status']} {' '.join(t for t in (s.get('strings') or [])[:1] if re.fullmatch(r'[a-z][a-z0-9_.-]+', t))}".strip() for s in h.get("responses", [])})})
    return out


def handlers(x: Index, probes: bool = True) -> list[str]:
    return list(dict.fromkeys(x.owner(r["handler"]) for r in x.scan["routes"] if x.owner(r["handler"]) in x.decls and (probes or not LIVENESS.search(r["path"]))))


def mains(x: Index) -> list[str]:
    return [i for i, d in x.decls.items() if d["name"] == "main" and d["pkg"] in x.scan["mains"]]


def routers(x: Index) -> list[str]:
    return list(dict.fromkeys(r["in_func"] for r in x.scan["routes"] if r.get("in_func") in x.decls))


def route_files(x: Index) -> list[str]:
    return list(dict.fromkeys(r["file"] for r in x.scan["routes"] if r["file"] in x.files and not r.get("in_func")))[:3]


def imports(x: Index) -> dict[str, list[str]]:
    """Which packages each module imports, read from its import or use statements."""
    out = {}
    for m, files in sorted(x.modules.items()):
        text = "\n".join(x.text(f).split("\nfunc ")[0] if f.endswith(".go") else "" for f in files)
        names = {n for block in re.findall(r"^import (?:\(([^)]*)\)|.*)$", text, re.M) for n in re.findall(r'"([^"]+)"', block)} | set(re.findall(r'^import "([^"]+)"', text, re.M))
        if names:
            out[m] = sorted(names)
    return out


def sections(x: Index, triage: dict | None) -> list[Section]:
    api = bool(x.scan["routes"])
    entry = mains(x) + routers(x)
    h, work = handlers(x), handlers(x, False)  # a liveness probe holds no business rule, so a change to it leaves those sections alone
    arch = [i for i in (triage or {}).get("architecture", []) if i in x.decls] or entry + h
    rules = [i for i in (triage or {}).get("rules", []) if i in x.decls] or work or entry or list(x.decls)[:40]
    facts = {"routes": route_facts(x)} if api else {}
    core = {"routes": route_facts(x, False)} if api else {}
    modules = {"modules": {m: len(f) for m, f in sorted(x.modules.items())}}
    out = [
        Section("overview", "What it does and how to start", "GUIDE", "Say in two or three sentences what the service does and for whom. Then the prerequisites and one working setup sequence a newcomer can paste, ending with a first request and what it returns. Mention only tools and commands that the project files define.",
                seeds=entry, files=x.project_files, facts=facts, budget=20_000, near=True, review=True),
        Section("architecture", "Structure and request flow", "GUIDE", "Explain the structure: the packages or layers, what each owns and which way dependencies point. Then follow one request from the listener to the response, naming the functions in order, including middleware, logging and panic or exception handling, and what they do not do. End with the design decisions worth knowing (state, concurrency, dependency injection).",
                "a table of modules with their files", arch, route_files(x), facts | modules | {"imports": imports(x)}, review=True),
        Section("rules", "Business rules", "RULES", "Explain the domain rules: pricing, currencies, discounts, stock, limits, states, access, or whatever this project decides. Start with a short explanation of the core calculation or decision, in execution order, with exact units, precision and rounding. Show one example where a shortcut would give a wrong result; use only values that appear in <observed>, and request others only if none of those can show it. Put every individual rule in claims, 6 to 16 of them.",
                "the claims as a list with links to the code", rules, facts=core, review=True),
    ]
    if api:
        out.append(Section("errors", "Error model", "GUIDE", "Explain how errors reach the client: the body shape, which layer produces them, the order in which inputs are validated and which error wins, the difference between application errors and errors of the router or framework itself, and what happens on unexpected failures.",
                           "a table of every endpoint with parameters, statuses and error codes, and real sample responses", work + routers(x) + [i for i in x.decls if re.search(r"error|problem|exception|recover", i, re.I) and x.decls[i]["kind"] in ("func", "method", "type") and not x.adapter.is_test(x.decls[i]["file"])][:20], route_files(x), core, review=True))
    out += [
        Section("operations", "Configuration, testing and shipping", "GUIDE", "Cover: environment variables and how their values are chosen; timeouts, logs and shutdown; every test and quality command and what it runs; how to build and ship (binary, container, CI) with the exact commands and what the image contains. State which checks are enforced by a pipeline and which are only available as commands.",
                "a table of environment variables", [i for i in mains(x)], x.project_files, {"environment": x.scan["env"][:40], "test_files": x.tests[:40]}, near=True, review=True),
        Section("change", "Changing the service safely", "GUIDE", "Give practical recipes for the two or three most likely changes (for example a new request parameter, a new supported value, a new entity field): the exact places to touch in order, constants and messages that must stay in step, and which tests to run and extend. Then list what breaks easily. Then a short troubleshooting list.",
                "", rules, [*x.tests[:6], *x.project_files[:3]], core | {"test_files": x.tests[:40]}, review=True),
    ]
    return out


def module_sections(x: Index, names: list[str]) -> list[Section]:
    out = []
    for m in names:
        files = set(x.modules[m])
        ids = sorted((i for i, d in x.decls.items() if d["file"] in files and not (d.get("recv") and d["kind"] != "type" and f"{i.rsplit('.', 1)[0]}" in x.decls)), key=lambda i: (-len(x.callers(i)), i))
        out.append(Section(f"module-{re.sub(r'[^a-z0-9]+', '-', m.lower()).strip('-')}", m, "GUIDE", "Explain this module in 120 to 250 words: what it is responsible for, who calls it, how it does its job step by step and what can surprise someone who changes it. Put the rules it enforces in claims, 3 to 8 of them.",
                           "the claims as a list with links to the code", ids, review=True, budget=32_000, facts={"called_from": sorted({x.decls[c]["pkg"] for i in ids for c in x.callers(i) if x.decls[c]["file"] not in files})[:20]}))
    return out


def module_map(x: Index, limit: int = 44_000) -> str:
    """The map used for triage: names and sizes only, no code."""
    lines = []
    for m, files in sorted(x.modules.items()):
        keep = set(files)
        ids = sorted((i for i, d in x.decls.items() if d["file"] in keep and d["kind"] in ("type", "func")), key=lambda i: -len(x.callers(i)))
        lines.append(f"- module {m} [{len(files)} files, {sum((x.root / f).stat().st_size for f in files)} bytes]: {', '.join(ids[:12])}")
    text = "\n".join(lines)
    return text if len(text) <= limit else "\n".join(l[:max(80, limit // len(lines))] for l in lines)


def material(x: Index, s: Section, trace: Trace) -> str:
    docs = x.documents(s.files, s.budget // 2)
    ids = x.walk(s.seeds, s.back)
    if s.near:
        ids = [i for i in ids if x.decls[i]["pkg"] in {x.decls[q]["pkg"] for q in s.seeds}]
    if not s.id.startswith("module-"):  # nearest first; plumbing last unless the section is about it
        ids = sorted(ids, key=lambda i: (i not in s.seeds, bool(PLUMBING.search(i)) and s.id == "rules"))
    code = x.excerpts(ids, s.budget - len(docs), trace, f"context for {s.id}")
    facts = f"// facts extracted from the code\n{json.dumps(s.facts, indent=1, ensure_ascii=False)}\n" if s.facts else ""
    return "\n".join(t for t in (facts, docs, code) if t)


def sample(o: dict, limit: int = 1400) -> str:
    body = o["body"].strip()
    try:
        body = json.dumps(json.loads(body), indent=2, ensure_ascii=False)
    except ValueError:
        pass
    return f"{o['method']} {o['target']}\nHTTP {o['status']} {o['type']}\n{body if len(body) <= limit else body[:limit] + chr(10) + '[cut]'}"


def variations(prober, endpoints: list[dict]) -> str:
    """One response for every allowed value of an enumerated parameter, with a quantity above one: this is where rounding and units show."""
    out = []
    for e in endpoints:
        choice = next((p for p in e["params"] if p["in"] == "query" and p.get("enum")), None)
        count = next((p for p in e["params"] if p["in"] == "query" and p["type"] == "integer" and (p.get("maximum") or 0) >= 3), None)
        for path in dict.fromkeys(t.split("?")[0] for t in (e.get("probe") or {}).get("targets", []) if prober.seen.get(("GET", t), {}).get("status") == 200):
            for v in (choice["enum"][:4] if choice else []):
                o = prober.get(f"{path}?{choice['name']}={v}" + (f"&{count['name']}=3" if count else ""))
                if o["status"] == 200 and len(out) < 6:
                    out.append(sample(o, 600))
    return "\n\n".join(out)


def observed(prober: Prober | None, endpoints: list[dict], limit: int = 7000) -> str:
    """A few real responses per endpoint: the plain one, a rich one, and one per error status."""
    if not prober:
        return ""
    out, size = [], 0
    for e in endpoints:
        pr = e.get("probe") or {}
        seen, pick = set(), []
        for t in [*pr.get("targets", [])[:1], *([pr["showcase"]] if pr.get("showcase") else []), *pr.get("targets", [])]:
            o = prober.seen.get(("GET", t))
            if o and o.get("stable") and (o["status"] >= 300 and o["body"] not in seen or t in (pr.get("showcase"), (pr.get("targets") or [""])[0]) and t not in pick):
                seen.add(o["body"])
                pick.append(t)
        for t in pick[:8]:
            s = sample(prober.seen[("GET", t)], 900)
            if size + len(s) < limit:
                out.append(s)
                size += len(s)
    return "\n\n".join(out)
