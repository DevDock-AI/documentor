"""The LangGraph workflow. Models propose text; every file write, tool run, limit and pass decision happens here."""
from __future__ import annotations

import difflib
import json
import re
import shutil
import subprocess
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import TypedDict

import yaml
from langgraph.graph import END, START, StateGraph

from . import evidence as E
from . import doctor
from . import prompts as P
from . import spec as S
from .adapters import pick
from .config import ROOT, Config, ConfigError
from .execute import Executor
from .grounding import check_endpoint, check_section, drop, merge_endpoint, one_line, quoted, squash
from .index import Index, graphify
from .llm import LLM, BudgetError
from .probe import Prober, Server, parsed, url
from .providers import CallError
from .renderers import agents, guide, memory, postman, ui
from .repository import Conflict, Repository, git
from .steps import STEPS, targets
from .trace import SECRET, Trace, scrub, sha

GENERATOR = 7  # raise when templates or rules change, so that old results are not reused
CUT = "\n// more source exists but does not fit here\n"
REVIEW_SOURCE = 28_000  # characters of source in one review


class State(TypedDict, total=False):
    failures: list[dict]   # {owner: contract|prose|spec|export|gate, key, problem, literal}
    rounds: int
    goto: str
    status: str


class Blocked(Exception):
    """A required gate failed and no correction is allowed or left."""


class Run:
    def __init__(self, target: Path, cfg: Config, trace: Trace, transport=None, fresh: bool = False, start: str = ""):
        self.c, self.t, self.fresh, self.start = cfg, trace, fresh or bool(start), start
        self.repo = Repository(target, cfg)
        self.work = cfg.state / "work" / trace.run_id
        self.root, self.cand = self.work / "pristine", self.work / "candidate"
        self.root.mkdir(parents=True)
        trace.hide |= {str(self.work.resolve()): "WORK", str(self.work): "WORK", str(target): "REPO", str(ROOT): "ORCHESTRATOR"}
        self.ex = Executor(trace, [self.work], cfg.s("SANDBOX", "auto"))
        self.llm = LLM(cfg, trace, transport, fresh)
        self.visited: set[str] = set()
        self.server = self.prober = self.kept = self.spec = None
        self.drift: dict[str, str] = {}
        self.endpoints: dict[str, dict] = {}
        self.raw: dict[str, dict] = {}         # last model answer per unit, for corrections
        self.mat: dict[str, str] = {}
        self.reviewed: set[str] = set()
        self.judged: dict[str, tuple[list[str], list[E.Section]]] = {}  # what was read together with each text in its first review
        self.sections: list[E.Section] = []
        self.texts: dict[str, dict] = {}
        self.todo_contracts: dict[str, list[str]] = {}
        self.todo_sections: dict[str, list[str]] = {}
        self.unreviewed: set[str] = set()
        self.last: set[str] = set()
        self.disputes: list[dict] = []
        self.answered = False
        self.gaps: list[str] = []
        self.checks: list[dict] = []
        self.insertions, self.blocks, self.changed, self.outputs = [], {}, [], {}
        self.spec_file, self.spec_source, self.graph, self.previous = "", "", None, {}
        self.lock = threading.Lock()
        self.ports, self.backup, self.reused = True, None, False

    # Graph -----------------------------------------------------------------------
    def build(self):
        """The graph is exactly the table in steps.py, which also draws the diagram."""
        g = StateGraph(State)
        for name in STEPS:
            g.add_node(name, self._node(name))
            g.add_conditional_edges(name, self._next(name), {d: END if d == "end" else d for d in targets(name)})
        g.add_edge(START, "snapshot")
        return g.compile()

    @staticmethod
    def _next(name):
        """Failures go to `correct`. Where several other ways exist, the step names one in `goto`."""
        ways = [d for d in targets(name) if d != "correct"]
        return lambda s: "correct" if s.get("failures") else ways[0] if len(ways) == 1 else s["goto"]

    def _node(self, name):
        def call(state: State) -> State:
            self.visited.add(name)
            if name == self.start:  # earlier steps were replayed from stored answers; from here on models are asked again
                self.llm.fresh = True
                self.t.event("decision", name=f"resume from {name}", detail="steps before this one used their stored answers")
            with self.t.node(name):
                out = getattr(self, name)(state) or {}
            for f in out.get("failures") or []:
                self.t.event("failure", name=f"{f['owner']} {f['key']}", detail=f["problem"][:400])
            return {"failures": [], **out}
        return call

    def execute(self) -> str:
        """Returns the status; a failed run never touches the target."""
        status, why = "passed", ""
        try:
            status = self.build().invoke({"rounds": 0, "failures": []}, {"recursion_limit": 60}).get("status", "passed")
        except (Blocked, Conflict, BudgetError, ConfigError, CallError) as e:
            status, why = ("blocked" if isinstance(e, (Blocked, Conflict)) else "budget_exceeded" if isinstance(e, BudgetError) else "failed"), str(e)
        except KeyboardInterrupt:
            status, why = "interrupted", "interrupted by the user"
        except Exception as e:
            status, why = "failed", f"{type(e).__name__}: {e}"
            (self.t.dir / "crash.txt").write_text(self.t.clean(traceback.format_exc()))
        finally:
            if self.server:
                self.server.stop()
        missing = [c["name"] for c in self.checks if c["outcome"] == "unverified"]
        if status == "passed" and missing:
            status, why = "partial", "written, but these checks could not be made: " + ", ".join(missing)
        self.status, self.why = status, why
        if why:
            self.t.event("stop", name=status, detail=why[:1200])
        return status

    def check(self, name: str, ok: bool, detail: str = "", skipped: bool = False, absent: bool = False) -> bool:
        self.checks = [c for c in self.checks if c["name"] != name] + [{"name": name, "outcome": "inapplicable" if absent else "unverified" if skipped else "passed" if ok else "failed", "detail": self.t.clean(detail)[:600]}]
        self.t.event("check", **self.checks[-1])
        return ok

    def gap(self, text: str) -> None:
        if text not in self.gaps:
            self.gaps.append(text)
            self.t.event("gap", name="", detail=text)

    def parallel(self, f, items: list) -> list:
        with ThreadPoolExecutor(max(1, int(self.c.n("MAX_PARALLEL_CALLS", 2)))) as pool:
            return list(pool.map(f, items))

    # Nodes -----------------------------------------------------------------------
    def snapshot(self, _):
        self.ports = self.ex.preflight()
        self.snap = self.repo.snapshot(self.root)
        self.adapter = pick(self.c.s("LANGUAGE_ADAPTER", "auto"), self.snap.files)(self.ex)
        self.adapter.verify = self.c.b("RUN_TESTS", True)
        if hasattr(self.adapter, "swag_bin"):
            self.adapter.swag_bin = self.c.s("SWAG_BIN", "swag")
        if self.snap.unread:
            names = ", ".join(self.snap.unread[:10])
            self.gap(f"{len(self.snap.unread)} file(s) were not read because they are links or larger than 5 MB: {names}.")
            if any(self.adapter.is_source(f) for f in self.snap.unread):
                self.check("every source file was read", True, names, skipped=True)
        self.generator = sha([GENERATOR, P.VERSION, self.adapter.name, self.c.profile, self.c.public()["features"], self.c.output])[:16]
        self.t.event("snapshot", name="source", files=len(self.snap.files), digest=self.snap.digest[:16], head=self.snap.head[:12], dirty=self.snap.dirty, adapter=self.adapter.name)
        same = not self.fresh and self.repo.unchanged(self.snap, self.generator)
        self.t.event("decision", name="reuse" if same else "analyze", detail="the published result belongs to this exact source; verifying it again without a model" if same else "no verified result for this source")
        shutil.copytree(self.root, self.cand)
        if same and self.c.s("RECHECK", "delivery") == "quick" and self.c.profile != "submission":
            self.check("documents unchanged", True, "hashes match")
            self.checks.append({"name": "all other checks", "outcome": "inherited", "detail": "made when this result was generated, not repeated now (DOC_RECHECK=quick)"})
            self.t.event("check", **self.checks[-1])
            self.inherit(lambda n: True)
            return {"goto": "end", "status": "passed"}
        return {"goto": "reuse" if same else "baseline"}

    def inherit(self, wanted) -> None:
        """What the published result left open stays open when it is reused."""
        for g in self.snap.manifest.get("gaps", []):
            self.gap(g)
        for n in self.snap.manifest.get("unverified", []):
            if wanted(n):
                self.check(n, True, "not verified when this result was generated", skipped=True)

    def reuse(self, _):
        m = self.snap.manifest
        self.inherit(lambda n: not n.startswith(("original: ", "result: ", "every source file", "live service", self.HTTP, "every readable route")))  # those are checked again
        files = {*m["artifacts"], *m["blocks"], f"{self.repo.out}/manifest.json"} | ({m["agent_file"]} if m.get("agent_file") else set())
        self.outputs = {f: (self.repo.target / f).read_bytes() for f in files if (self.repo.target / f).is_file()}
        self.blocks, self.spec_file, self.spec_source, self.reused = m["blocks"], m.get("spec", ""), m.get("spec_source", ""), True
        self.adapter.prepare(self.root)
        self.scan = self.adapter.scan(self.root, self.snap.files)
        self.scanned = list(self.scan["routes"])

    def baseline(self, _):
        if not self.llm.transport and (need := doctor.missing(doctor.models(self.c))):
            raise ConfigError(need)
        self.reused = False
        self.adapter.prepare(self.root)
        bad = []
        for c in self.adapter.checks(self.root):
            if c.warnings:  # it builds, so it can be documented; the result must give exactly the same warnings
                self.check(f"original: {c.name}", True, "warnings that were there before: " + c.detail, skipped=True)
                self.gap(f"`{c.name}` already fails on the original source: {one_line(c.detail, 200)}")
            elif not self.check(f"original: {c.name}", c.ok, c.detail, c.skipped, c.absent):
                bad.append(c)
        if bad:
            raise Blocked("the original project does not pass its own checks, so nothing was generated and no model was called: " + "; ".join(f"{c.name}: {c.detail[:300]}" for c in bad)
                          + ("" if self.ports else ". This environment does not allow local ports, which may be the only reason")
                          + (". If the tests only fail because a database or another service is missing here, run again with --skip-tests" if self.ports and all(re.search("test|pest|phpunit", c.name) for c in bad) else ""))
        if any(c["outcome"] == "unverified" and c["name"].startswith("original: ") and not c["detail"].startswith("warnings") for c in self.checks):
            self.gap("The project's own tests were not run (DOC_RUN_TESTS=false or no installed test runner); the other checks still apply.")

    def index(self, _):
        self.scan = self.adapter.scan(self.root, self.snap.files)
        self.scanned = list(self.scan["routes"])
        for e in self.scan["errors"][:5]:
            self.gap(f"The scanner reported: {one_line(e, 200)}")
        x = self.x = Index(self.root, self.snap.files, self.scan, self.adapter, self.work / "index.sqlite")
        self.t.event("index", name="adapter", declarations=len(x.decls), routes=len(self.scan["routes"]), source_bytes=x.total_source(), modules=len(x.modules))
        if self.c.feature("GRAPHIFY"):
            try:
                self.graph = graphify(self.ex, self.c.s("GRAPHIFY_BIN", "graphify"), self.root, [*x.source, *x.tests], self.c.state / "cache", self.snap.digest, self.t)
            except RuntimeError as e:
                raise Blocked(f"{e}. Fix it or set DOC_GRAPHIFY=false") from None
            self.t.event("index", name="graphify", **x.add_graphify(self.graph))
        self.discover()
        self.previous = guide.read_sections(self.repo.target / self.repo.out / "DOCUMENTATION.md")
        triage = self.triage() if x.total_source() > E.BIG else None
        self.sections = E.sections(x, triage)
        if triage:
            mods = [m for m in dict.fromkeys(triage["modules"]) if m in x.modules][: int(self.c.n("MAX_MODULES", 12))]
            self.sections[3:3] = E.module_sections(x, mods)
            left = sorted(set(x.modules) - set(mods))
            if left:
                self.gap(f"{len(left)} of {len(x.modules)} modules have no section of their own: {', '.join(left)}. Raise DOC_MAX_MODULES to cover more.")
        self.todo_sections = {s.id: [] for s in self.sections}
        routes = [r for r in self.scan["routes"] if r["handler"]]
        for r in self.scan["routes"]:
            if not r["handler"]:
                self.gap(f"{r['method']} {r['path']} ({r['file']}): its handler could not be resolved, so it is not documented as an endpoint.")
        self.scan["routes"] = routes
        if not routes:
            self.t.event("decision", name="no HTTP API", detail="no routes found; API outputs do not apply")
            return {"goto": "draft"}
        if self.keep_spec():
            return {"goto": "draft"}
        self.choose_spec()
        for r in sorted(routes, key=lambda r: (r["path"].count("{"), r["path"])):
            self.todo_contracts[f"{r['method']} {r['path']}"] = []
        return {"goto": "contracts"}

    HTTPISH = {"go": r"http\.ResponseWriter|RequestCtx|ListenAndServe", "php": r"REQUEST_URI|PATH_INFO|REQUEST_METHOD|ServerRequestInterface|HttpFoundation"}
    ROUTE_CONFIG = re.compile(r"(^|/)(routes?|routing)[^/]*(/[^/]+)?\.(ya?ml|xml|json)$")

    def discover(self) -> None:
        """What the scanner could not follow goes to a model: it proposes, the source decides. What stays open is listed as a gap."""
        x, known = self.x, {f"{r['method']} {r['path']}" for r in self.scan["routes"] if r["handler"]}
        suspects = [{**s, "id": i} for i, s in enumerate(self.scan.get("suspects") or [], 1)]
        config = [f for f in x.files if self.ROUTE_CONFIG.search(f) and not self.adapter.is_test(f) and re.search(r"controller|handler", x.text(f))][:6]
        if not (suspects or config or not self.scan["routes"]):
            return
        asked, files = suspects[:60], list(dict.fromkeys([*(s["file"] for s in suspects[:60]), *config]))
        if not files:
            hits = {f: len(re.findall(self.HTTPISH[self.adapter.name], x.text(f))) for f in x.source}
            files = sorted((f for f in hits if hits[f]), key=lambda f: (-hits[f], f))[:8]
        if not files:
            return
        near = {f: [s["line"] for s in asked if s["file"] == f] for f in files}
        seeds = [i for i in dict.fromkeys(i for s in asked for i in (s["in_func"], *(s.get("candidates") or []))) if i in x.decls]
        ids = [i for i in dict.fromkeys([*seeds, *(c for s in seeds for c in x.callers(s)), *x.walk(seeds)]) if i in x.decls]
        shown = scrub("\n".join(E.around(x, f, near[f]) for f in files)[:60_000]) + "\n" + x.excerpts(ids, 40_000, self.t, "context for unclear routes")
        listed = [{k: s[k] for k in ("id", "file", "line", "text", "why", "route", "candidates") if s.get(k)} for s in asked]
        ans = self.llm.ask("TRIAGE", "find routes", P.ROUTES, self.fit(P.ROUTES, shown, places=listed, already_known=sorted(known)[:200]), P.ROUTES_SCHEMA)
        by_id, solved = {s["id"]: s for s in asked}, {}
        evidence = "\n".join(q for r in ans["routes"] for q in r["quotes"] if quoted(q, shown))  # parts of one path are often checked in different places, and quoted once
        for r in ans["routes"]:
            s, path = by_id.get(r["place"]), "/" + r["path"].strip().lstrip("/")
            names: dict[str, int] = {}
            for n in re.findall(r"\{(\w+)\}", path):
                names[n] = names.get(n, 0) + 1
            for n in (n for n, c in names.items() if c > 1):  # a specification needs different names
                count = iter(range(1, 99))
                path = re.sub(rf"\{{{n}\}}", lambda _, n=n, c=count: f"{{{n}{next(c)}}}", path)
            h, why = self.proven(r, s, path, shown, evidence)
            key = f"{r['method']} {path}"
            self.t.event("decision", name="route found by the model", outcome=f"rejected: {why}" if why else "accepted", detail=f"{key} -> {r['handler']}")
            if why:
                continue
            solved.setdefault(r["place"], []).append(key)
            if key in known:
                continue
            known.add(key)
            self.scan["routes"] = [o for o in self.scan["routes"] if o["handler"] or f"{o['method']} {o['path']}" != key]
            file, inline, start = r["file"], False, 0
            if self.adapter.name == "go":  # where an annotation can stand: at the place that was asked about, else at the top of the handler
                inline = bool(s) and x.owner(h) == s["in_func"]  # the code that answers is part of a larger function
                file, start = (s["file"], self.statement(s["file"], s["line"])) if s else self.inside(h)
            self.scan["routes"].append({"method": r["method"], "path": path, "raw": path, "handler": h, "literal": inline, "file": file, "line": s["line"] if s else 0, "stmt_start": start, "in_func": "", "framework": "discovered"})
        for s in suspects:
            place = f"`{one_line(s['text'], 120)}` in {s['file']}:{s['line']}"
            if s["id"] in solved:
                if "built while" in s["why"]:
                    self.gap(f"{place}: {s['why']}. A model read these routes from the source: {', '.join(solved[s['id']])}. There may be more.")
            elif s.get("route"):
                pass  # a route without a handler is reported with the routes
            elif not s["sure"] and s["id"] in ans["not_routes"]:
                self.t.event("decision", name="not a route", outcome="dismissed by the model", detail=place)
            elif s["sure"]:
                self.gap(f"{place} is an HTTP route, but {s['why']}. It is not documented.")
            else:
                self.gap(f"{place}: {s['why']}. Routes behind it may be missing here.")
        if not suspects and not self.scan["routes"]:
            self.gap(f"The code answers HTTP requests ({', '.join(files[:3])}), but no route could be proven from the source.")

    def proven(self, r: dict, s: dict | None, path: str, shown: str, evidence: str) -> tuple[str, str]:
        """The handler of a proposed route, and why the route cannot be accepted ('' if the source proves it)."""
        x, text = self.x, "\n".join(r["quotes"])
        if s and s.get("candidates"):
            h = next((c for c in s["candidates"] if c == r["handler"] or re.split(r"[#]", c)[-1] == re.sub(r"::|->", ".", r["handler"].split("\\")[-1]).split("/")[-1].split("#")[-1].lstrip("(*").replace(")", "")), "")
        else:
            script = f"{str(Path(r['file']).parent)}#{Path(r['file']).name}"
            h = script if r["handler"] in (r["file"], Path(r["file"]).name) and script in x.decls else x.resolve(r["handler"])
        if r["file"] not in x.files:
            return "", "unknown file"
        if not h or x.decls[h]["kind"] not in ("func", "method", "script") or self.adapter.is_test(x.decls[h]["file"]):
            return "", "its handler is not in the source"
        if not r["quotes"] or not all(quoted(q, shown) for q in r["quotes"]):
            return "", "a quote is not in the source"
        if not (s and s.get("route")) and any(p not in evidence for p in re.sub(r"\{[^}]*\}", "/", path).split("/") if p):
            return "", "no quote contains a part of its path"
        if s and s.get("route") and s["route"] != f"{r['method']} {path}":
            return "", "it is not the route that was asked for"
        d = x.decls[h]
        if s and s.get("candidates"):  # several classes fit: the quotes must show where this one is put to use
            if not re.search(rf"(?<!class )(?<!type )(?<!\w){re.escape(d['recv'])}(?!\w)", re.sub(r"func \([^)]*\)", "", text)):
                return "", f"no quote shows that {d['recv']} is used here"
        elif d["kind"] != "script" and d["file"] != r["file"] and d["name"] not in x.text(r["file"]) + text:
            return "", "nothing connects the path with this handler"
        return h, ""

    def inside(self, h: str) -> tuple[str, int]:
        """The first line in the body of a function."""
        d = self.x.decls[h]
        data = (self.root / d["file"]).read_bytes()
        at = data.find(b"{\n", d["start"], d["end"])
        return d["file"], at + 2 + len(data[at + 2:]) - len(data[at + 2:].lstrip()) if at >= 0 else d["start"]

    def statement(self, f: str, line: int) -> int:
        """Byte offset of the first character of a line, where a comment can stand above it."""
        rows = (self.root / f).read_bytes().split(b"\n")
        return sum(len(b) + 1 for b in rows[: line - 1]) + len(rows[line - 1]) - len(rows[line - 1].lstrip())

    def triage(self) -> dict:
        x = self.x
        mat = f"{E.module_map(x)}\n\n// entry points\n{json.dumps(E.route_facts(x)[:60], ensure_ascii=False)}\n{x.documents(x.project_files[:2], 5000)}"
        return self.llm.ask("TRIAGE", "choose what to read", P.TRIAGE, P.build(mat), P.TRIAGE_SCHEMA)

    # Specification source ----------------------------------------------------------
    def keep_spec(self) -> bool:
        """A project that already has an OpenAPI or Swagger file keeps it; it is checked for drift, not replaced."""
        found = []
        top = self.repo.target
        pools = [(top, self.snap.files)]
        git_top = git(top, "rev-parse", "--show-toplevel", check=False).strip()
        if git_top and Path(git_top).resolve() != top.resolve():  # a service inside a monorepo
            names = git(Path(git_top), "ls-files", "*.json", "*.yaml", "*.yml", check=False).splitlines()
            pools.append((Path(git_top), names))
        mine = {self.suffix(r["path"]) for r in self.scan["routes"]}
        for base, names in pools:
            for n in names:
                if re.search(r"(openapi|swagger|api-?docs?)[^/]*\.(json|ya?ml)$", n, re.I) and f"{self.repo.out}/" not in n and "node_modules" not in n:
                    try:
                        text = (base / n).read_text()
                        d = json.loads(text) if n.endswith(".json") else yaml.safe_load(text)
                    except Exception:
                        continue
                    if isinstance(d, dict) and d.get("paths") and (d.get("openapi") or d.get("swagger")):
                        hit = sum(any(a.endswith(self.suffix(p)) for a in mine) for p in d["paths"])
                        if hit >= max(1, len(d["paths"]) // 2):
                            found.append((hit, n, d))
            if found:
                break
        if not found:
            return False
        _, name, self.spec = max(found, key=lambda f: f[0])
        self.kept, self.spec_source = name, f"existing project file {name}"
        self.t.event("decision", name="keep specification", detail=f"{name} already describes this API; it stays the source of truth")
        bad = S.valid(self.spec)
        self.check("existing specification is valid", not bad, "; ".join(bad[:5]), skipped=bool(bad))
        for b in bad[:5]:
            self.gap(f"{name}: {b}")
        have = {(m.upper(), self.suffix(p)) for p, ops in self.spec["paths"].items() for m in ops if m in S.METHODS}
        for r in self.scan["routes"]:
            if not any((r["method"] == m or r["method"] == "ANY") and self.suffix(r["path"]).endswith(p) for m, p in have):
                self.gap(f"{r['method']} {r['path']} is registered in {r['file']} but missing from {name}.")
        code = {(r["method"], self.suffix(r["path"])) for r in self.scan["routes"]}
        for m, p in sorted(have):
            if not any((a == m or a == "ANY") and q.endswith(p) for a, q in code):
                self.gap(f"{name} describes {m} {p}, which was not found in the code.")
        self.drift = self.status_drift()
        if self.drift:
            self.gap(f"{name} and the code disagree about the statuses of {len(self.drift)} operations; the API reference marks them.")
        self._spec_path(self.spec)
        return True

    def status_drift(self) -> dict[str, str]:
        """Statuses the handlers send that the project's own specification does not list, and success statuses it lists that no code sends."""
        out = {}
        for p, ops in self.spec["paths"].items():
            for m, op in ops.items():
                fits = [r for r in self.scan["routes"] if m in S.METHODS and r["method"] in (m.upper(), "ANY") and self.suffix(r["path"]).endswith(self.suffix(p))]
                if not fits or "default" in op.get("responses", {}):
                    continue
                h = self.scan["handlers"].get(min(fits, key=lambda r: len(r["path"]))["handler"], {})
                sent = {x["status"] for x in h.get("responses", [])}
                said = {int(c) for c in op.get("responses", {}) if str(c).isdigit()}
                # Errors that only the specification names may come from middleware, so they are not reported.
                wrong = {c for c in said - sent if c < 400} if any(c < 400 for c in sent) else set()
                parts = [f"the code sends {', '.join(map(str, sorted(sent - said)))}, which the specification does not list"] if sent - said else []
                parts += [f"the specification lists {', '.join(map(str, sorted(wrong)))}, which the handler does not send"] if wrong else []
                if parts:
                    out[f"{m.upper()} {p}"] = "; ".join(parts)
        return out

    @staticmethod
    def suffix(p: str) -> str:
        return re.sub(r"\{[^}]*\}", "{}", p).rstrip("/") or "/"

    def _spec_path(self, spec: dict) -> None:
        kind = "swagger" if spec.get("swagger") else "openapi"
        want = self.c.s("SPEC_FORMAT", "auto")
        if want not in ("auto", kind):
            self.gap(f"DOC_SPEC_FORMAT={want} was requested, but the generator of this project emits {kind}.")
        self.spec_file = f"{self.repo.out}/{kind}/{kind}.json"

    def choose_spec(self) -> None:
        self.spec_source = "swag v1.16.6 from the annotations in the Go code" if self.adapter.name == "go" else "swagger-php from the annotations in the source"
        if self.adapter.name != "php":
            return
        names = list(dict.fromkeys(r["file"] for r in self.scan["routes"]))[:4]
        mat = f"routes:\n{json.dumps(E.route_facts(self.x)[:20])}\n{self.x.documents([f for f in self.x.files if f.endswith('composer.json')][:1] + names, 14000)}"
        a = self.llm.ask("TRIAGE", "choose where API annotations live", P.SPEC_CHOICE, P.build(mat), P.SPEC_CHOICE_SCHEMA)
        self.t.event("decision", name=f"annotations: {a['choice']}", detail=a["reason"])
        why = self.adapter.no_room(self.scan, self.root) if a["choice"] != "standalone" else ""
        if why:
            self.t.event("decision", name="annotations: standalone", detail=why)
        if a["choice"] == "standalone" or why:
            self.adapter.standalone = f"{self.repo.out}/openapi/annotations.php"
            self.spec_source = f"swagger-php from {self.adapter.standalone}"

    # Contracts ----------------------------------------------------------------------
    def contracts(self, _):
        if self.server is None:
            self.server = Server(self.adapter, self.root, self.scan, self.work / "build", self.t).__enter__()
            if self.server.up:
                self.prober = Prober(self.server, self.t)
            else:
                self.check("live service", True, self.server.why, skipped=True)
                self.gap(f"The service could not be started here ({one_line(self.server.why, 160)}), so statements are checked against the source only.")
        todo, self.todo_contracts = self.todo_contracts, {}
        problems = dict(zip(todo, self.parallel(lambda k: self.contract(k, todo[k]), list(todo))))
        self.endpoints = dict(sorted(self.endpoints.items(), key=lambda kv: kv[1]["path"]))  # calls finish in any order; later prompts must not depend on it
        if self.prober:
            for k in todo:  # ordered by path, so list responses supply ids for detail routes
                e = self.endpoints[k]
                wrong, e["probe"] = self.prober.endpoint(e)
                if e["method"] in ("GET", "ANY") and not e["probe"]["probed"] and e["probe"].get("why"):
                    self.gap(f"{k}: {e['probe']['why']}, so its behaviour is described from the source only.")
                problems[k] += wrong
                self.choose_types(e)
            self.routing = self.prober.routing([e["path"] for e in self.endpoints.values() if "{" not in e["path"] and e["method"] == "GET"])
        self.unreviewed |= {f"op:{k}" for k in todo}
        return {"failures": [{"owner": "contract", "key": k, "problem": p} for k, ps in problems.items() for p in ps]}

    def choose_types(self, e: dict) -> None:
        """A handler may send several types with one status. The recorded response shows which one this route sends."""
        types, st = self.scan["types"], self.scan["handlers"].get(e["handler"], {"responses": []})
        for r in e["responses"]:
            may = {s["type_id"]: s for s in st["responses"] if s["status"] == r["status"] and s.get("type_id") in types}
            body = next((b for t in e["probe"]["targets"] if (o := self.prober.seen.get(("GET", t))) and o["status"] == r["status"] and isinstance(b := parsed(o), dict)), None)
            for f in r["fields"]:
                if body and isinstance(v := body.get(f["name"]), list) and v and all(isinstance(x, str) for x in v):
                    f["items"] = "string"
            if len(may) > 1 and body is not None:
                misfit = lambda i: len(set(body) ^ {f["json"] for f in types[i]["fields"] if not f["optional"] or f["json"] in body})  # noqa: E731
                best = min(sorted(may), key=lambda i: (misfit(i), i != r["type_id"]))
                r.update(type_id=best, swag_id=may[best]["swag_id"], list=bool(may[best].get("list")))

    def contract(self, key: str, problems: list[str]) -> list[str]:
        x = self.x
        routes = [r for r in self.scan["routes"] if f"{r['method']} {r['path']}" == key]
        r, st = routes[0], self.scan["handlers"].get(routes[0]["handler"], {"params": [], "responses": [], "reach": []})
        hard = len(st["params"]) > 1 or len({s["status"] for s in st["responses"]}) > 2 or any(x.scan["types"].get(s.get("type_id"), {}).get("fields") and any(f.get("variants") for f in x.scan["types"][s["type_id"]]["fields"]) for s in st["responses"])
        role = "RULES" if hard else "GUIDE"
        if key not in self.mat:
            first = [i for i in dict.fromkeys(map(x.owner, [r["handler"], *st["reach"]])) if i in x.decls]
            ids = x.walk(first)
            types = [i for i in ids if x.decls[i]["kind"] == "type"]
            self.mat[key] = x.excerpts(list(dict.fromkeys([*first, *types, *ids])), 40_000, self.t, f"context for {key}")
        in_path = [{"name": n, "in": "path"} for n in re.findall(r"\{(\w+)\}", r["path"]) if n not in {p["name"] for p in st["params"] if p["in"] == "path"}]
        facts = {"params": in_path + [{k: p.get(k) for k in ("name", "in", "default", "rules") if p.get(k) is not None} for p in st["params"]],
                 "responses": [{k: s.get(k) for k in ("status", "strings", "keys") if s.get(k)} for s in st["responses"]]}
        route = f"{key}\nregistered in {r['file']}, handler {r['handler']}"
        if problems:
            ans = self.llm.ask("REPAIR", f"correct {key}", P.CONTRACT, self.fit(P.CONTRACT, self.mat[key], P.rejected(self.raw[key], problems), route=route, static_facts=facts), P.CONTRACT_SCHEMA)
            self.t.event("correction", name=key, outcome="rewritten", detail="; ".join(problems)[:500], before=sha(self.raw[key])[:16], after=sha(ans)[:16])
        else:
            ans = self.llm.ask(role, f"contract {key}", P.CONTRACT, self.fit(P.CONTRACT, self.mat[key], route=route, static_facts=facts), P.CONTRACT_SCHEMA)
            more = self.more(ans["need_symbols"], self.mat[key], key)
            if more:
                self.mat[key] += "\n" + more
                ans = self.llm.ask(role, f"contract {key} with more evidence", P.CONTRACT, self.fit(P.CONTRACT, self.mat[key], route=route, static_facts=facts), P.CONTRACT_SCHEMA)
        self.raw[key] = ans
        bad, checked = check_endpoint(x, routes, st, ans, self.mat[key])
        self.endpoints[key] = merge_endpoint(r, st, checked, self.scan["types"])
        return bad

    def fit(self, system: str, material: str, tail: str = "", **parts) -> str:
        """Build the prompt; when it would pass the input limit, cut the middle of the material, never the task or the newest evidence."""
        over = len(system) + len(P.build(material, **parts)) + len(tail) - self.llm.room()
        if over > 0:
            end = max(0, len(material) - 10_000)
            start = material.rfind("\n// symbol ", 0, max(0, end - over - 60))
            self.t.event("decision", name="material shortened", detail=f"{end - max(start, 0)} characters left out to stay under DOC_MAX_INPUT_TOKENS_PER_CALL")
            material = material[:max(start, 0)] + CUT + material[end:]
            still = len(system) + len(P.build(material, **parts)) + len(tail) - self.llm.room()
            material = material[max(0, still):] if still > 0 else material
        return P.build(material, **parts) + tail

    def more(self, names: list[str], have: str, who: str) -> str:
        """Answer an evidence request: definitions that exist and were not shown yet."""
        ids = [i for i in dict.fromkeys(self.x.resolve(n) for n in names[:8]) if i and f"// symbol {i} in" not in have]
        text = self.x.excerpts(ids, 8000, self.t, f"evidence requested by {who}") if ids else ""
        return text if text and squash(text) not in squash(have) else ""

    # Specification --------------------------------------------------------------------
    def render(self, _):
        shutil.rmtree(self.cand)
        shutil.copytree(self.root, self.cand)
        eps = list(self.endpoints.values())
        self.insertions = self.adapter.annotate(eps, self.scan, self.root, self.title)
        new = [i for i in self.insertions if i.offset < 0]
        for i in new:
            (self.cand / i.file).parent.mkdir(parents=True, exist_ok=True)
            (self.cand / i.file).write_text(i.text)
        edits = [i for i in self.insertions if i.offset >= 0]
        for i in edits:
            why = self.adapter.forbidden_comment(i.text)
            if why:
                raise Blocked(f"{i.file}: {why}")
        self.blocks = S.apply(self.cand, edits)
        self.preserved()
        self.outputs_spec = {i.file: i.text.encode() for i in new}
        gen = self.generate("spec", first=True)
        if gen is None:
            return self.render(_)
        self._spec_path(self.spec)
        self.outputs_spec[self.spec_file] = gen
        owned = {(e["method"], e["path"]) for e in eps}
        bad = S.valid(self.spec) + S.against_facts(self.spec, eps, owned, self.adapter) + S.fields(self.spec, eps, self.scan["types"])
        extra = {(m.upper(), p) for p, ops in self.spec["paths"].items() for m in ops if m in S.METHODS} - {("GET" if m == "ANY" else m, p) for m, p in owned}
        bad += [f"the specification invents {m} {p}" for m, p in sorted(extra)]
        self.check("specification matches the code facts", not bad, "; ".join(bad[:6]))
        if self.prober:
            seen = S.against_observations(self.spec, eps, self.prober.seen)
            self.check("real responses fit the specification", not seen, "; ".join(seen[:6]))
            bad += seen
            with Server(self.adapter, self.cand, self.scan, self.work / "build-candidate", self.t) as other:
                self.compare(other)
        return {"failures": [{"owner": "spec", "key": next((k for k in self.endpoints if b.startswith(k)), "specification"), "problem": b} for b in bad]}

    def generate(self, name: str, first: bool = False) -> bytes | None:
        """Run the standard generator in an empty folder; its output is never edited."""
        out = self.work / name
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir()
        err = self.adapter.generate_spec(self.cand, out, self.scan)
        if err and first and (types := self.adapter.avoid(err, self.scan)):
            self.gap(f"The specification generator cannot read {', '.join(types)}; these responses are described field by field, without a named schema.")
            return None
        if err:
            raise Blocked("the specification generator failed: " + err)
        data = (out / "swagger.json").read_bytes()
        self.spec = json.loads(data)
        return data if data.endswith(b"\n") else data + b"\n"

    def preserved(self) -> None:
        """Only comments were added: tokens are equal and removing the blocks gives back every original byte."""
        files = [f for f in self.snap.files if self.adapter.is_source(f)]
        a, b = self.adapter.fingerprints(self.root, files), self.adapter.fingerprints(self.cand, files)
        bad = [f for f in files if a[f] != b[f]]
        for f in self.snap.files:
            data = (self.cand / f).read_bytes()
            for t in self.blocks.get(f, []):
                data = data.replace(t.encode(), b"", 1)
            if f == self.repo.agent_file():
                data = self.repo.strip_agent(data, {})
            if data != (self.root / f).read_bytes():
                bad.append(f)
        if not self.check("source unchanged except for comments", not bad, ", ".join(bad) or f"{len(files)} files, {len(self.blocks)} annotated"):
            raise Blocked("generated comments changed the program: " + ", ".join(bad))

    # Guide ------------------------------------------------------------------------------
    @property
    def title(self) -> str:
        m = re.search(r"^#\s+(.+)$", next((self.x.text(f) for f in self.x.project_files if f.lower() == "readme.md"), ""), re.M)
        name = re.sub(r"<[^>]+>|!?\[([^\]]*)\](\([^)]*\)|\[[^\]]*\])?", r"\1", m[1]).strip() if m else ""  # without logos, badges and links
        return name or self.repo.target.name

    def draft(self, _):
        todo, self.todo_sections = self.todo_sections, {}
        items = [s for s in self.sections if s.id in todo]
        res = self.parallel(lambda s: self.section(s, todo[s.id]), items)
        self.unreviewed |= {s.id for s in items if s.review}
        return {"failures": [f for fs in res for f in fs]}

    def section(self, s: E.Section, problems: list[str]) -> list[dict]:
        ask = {"brief": s.brief, "reader_also_sees": s.also, "section": s.title}
        if s.id not in self.mat:
            m = E.material(self.x, s, self.t)
            obs = E.observed(self.prober, [e for e in self.endpoints.values() if s.id == "overview" or not E.LIVENESS.search(e["path"])]) if s.id in ("overview", "rules", "errors") else ""
            if self.prober and s.id == "rules":
                with self.lock:
                    obs += "\n\n" + E.variations(self.prober, list(self.endpoints.values()))
            if self.prober and s.id in ("architecture", "errors"):  # answers no handler produces
                obs += "\n\nanswered by the router, not by a handler:\n" + "\n".join(f"{k}: HTTP {o['status']} {o['type']}" for k, o in self.routing.items())
            self.mat[s.id] = m + (f"\n<observed>\nresponses of the running service\n{obs}\n</observed>" if obs else "")
        if problems:
            ans = self.llm.ask("REPAIR", f"correct section {s.id}", P.SECTION, self.fit(P.SECTION, self.mat[s.id], P.rejected(self.raw[s.id], problems), **ask), P.SECTION_SCHEMA)
            self.t.event("correction", name=f"section {s.id}", outcome="rewritten", detail="; ".join(problems)[:500], before=sha(self.raw[s.id])[:16], after=sha(ans)[:16])
        else:
            old = self.previous.get(s.id, "")
            extra = f"<current_text>\n{old}\n</current_text>" if old else ""
            ans = self.llm.ask(s.role, f"section {s.id}", P.SECTION, self.fit(P.SECTION, self.mat[s.id], **ask), P.SECTION_SCHEMA, extra)
            more = self.more(ans["need_symbols"], self.mat[s.id], s.id) + self.requests(ans["need_requests"], self.mat[s.id], s.id)
            if not more and len(ans["markdown"].strip()) < 60:
                more = "// nothing further is available: write the section from what is shown"
            if more:
                self.mat[s.id] += "\n" + more
                ans = self.llm.ask(s.role, f"section {s.id} with more evidence", P.SECTION, self.fit(P.SECTION, self.mat[s.id], P.LAST, **ask), P.SECTION_SCHEMA, extra)
        if "claims" not in s.brief:
            ans = {**ans, "claims": []}
        self.raw[s.id] = ans
        found, self.texts[s.id] = check_section(self.x, ans, self.mat[s.id])
        return [{"owner": "prose", "key": s.id, **f} for f in found]

    def requests(self, paths: list[str], have: str, who: str) -> str:
        if not self.prober:
            return ""
        out = []
        for p in paths[:3]:
            p = re.sub(r"^GET\s+", "", p.strip())
            if re.fullmatch(r"/[^\s#]*", p) and not p.startswith("//") and f"GET {p}\n" not in have:
                with self.lock:
                    o = self.prober.get(p)
                self.t.event("tool_call", tool=f"GET {p}", args=[f"requested by {who}"], exit_code=0 if o["status"] else 1, detail=f"HTTP {o['status']}")
                if o["status"]:
                    out.append(E.sample(o))
        return "\n<observed>\n" + "\n\n".join(out) + "\n</observed>" if out else ""

    # Review -------------------------------------------------------------------------------
    def review(self, _):
        todo, self.unreviewed = self.unreviewed, set()
        groups, ops = [], sorted(k for k in todo if k.startswith("op:"))
        core = [s for s in self.sections if s.id in todo and not s.id.startswith("module-")]
        if self.whole() and (core or ops):  # two focused reviews find more than one long one
            flow = [s for s in core if s.id in ("overview", "architecture", "errors", "operations")]
            rest, many = [s for s in core if s not in flow], len(ops) > 6
            groups += [(ops[i:i + 6], []) for i in range(0, len(ops), 6)] if many else []
            groups += [g for g in (([] if many else ops, rest), ([], flow)) if any(g)]
        else:
            groups += [(ops[i:i + 6], []) for i in range(0, len(ops), 6)] + [([], [s]) for s in core]
        groups += [([], [s]) for s in self.sections if s.id in todo and s.id.startswith("module-")]
        res = self.parallel(lambda g: self.review_group(*g), groups)
        return {"failures": [f for fs in res for f in fs]}

    def whole(self) -> bool:
        """All source fits into one review. Otherwise each section is judged on exactly the source its writer had."""
        return self.x.total_source() <= REVIEW_SOURCE

    def status_claims(self, text: str) -> list[str]:
        """Sentences that name a status or error code of this API. The reviewer must judge each one; a free reading can skip over them."""
        known = {str(r["status"]) for e in self.endpoints.values() for r in e["responses"]} | {c for e in self.endpoints.values() for r in e["responses"] for c in r["codes"]}
        text = re.sub(r"```.*?```", "", text, flags=re.S)
        parts = [p.strip(" -*") for line in text.splitlines() if not line.lstrip().startswith(("#", "|")) for p in re.split(r"(?<=[.!?:])\s+(?=[A-Z`])", line)]
        return [p for p in dict.fromkeys(parts) if len(p) > 12 and known & set(re.findall(r"\w+", p))]

    def review_group(self, ops: list[str], secs: list[E.Section]) -> list[dict]:
        x, parts = self.x, []
        for k in ops:
            e = self.endpoints[k[3:]]
            parts.append(f'<text id="{k}">\n{e["description"]}\n' + "\n".join([f"{p['name']}: {p['description']}" for p in e["params"]] + [f"{r['status']}: {r['description']}" for r in e["responses"]]) + "\n</text>")
        for s in secs:
            t = self.texts[s.id]
            parts.append(f'<text id="{s.id}">\n{t["markdown"]}\n' + "\n".join(c["statement"] for c in t["claims"]) + "\n</text>")
        if len(parts) > 1 and sum(map(len, parts)) > self.llm.room() // 2:  # the code must fit beside the texts
            o, s = (len(ops) + 1) // 2, (len(secs) + 1) // 2
            halves = [(ops, []), ([], secs)] if ops and secs else [(ops[:o], secs[:s]), (ops[o:], secs[s:])]
            return [f for h in halves for f in self.review_group(*h)]
        if len(secs) == 1 and not ops and not self.whole():
            mat = self.mat[secs[0].id]
        else:
            seeds = lambda ops, secs: [*(self.endpoints[k[3:]]["handler"] for k in ops), *(i for s in secs for i in s.seeds)]  # noqa: E731
            # A correction is judged on what its first reviewer saw, its own code first. With less, a true sentence looks unsupported.
            for k in (*ops, *(s.id for s in secs)):
                self.judged.setdefault(k, (ops, secs))
            then = [self.judged[k] for k in (*ops, *(s.id for s in secs))]
            near = list({s.id: s for s in [*secs, *(s for _, group in then for s in group)]}.values())
            ids = list(dict.fromkeys([*x.walk(seeds(ops, secs)), *x.walk([i for o, g in then for i in seeds(o, g)])]))
            mat = x.excerpts(ids, REVIEW_SOURCE, self.t, "context for review") + "\n" + x.documents([*x.project_files[:4], *(x.tests if any(s.id == "change" for s in near) else [])], 14_000)
            obs = "\n".join(dict.fromkeys(re.findall(r"<observed>.*?</observed>", "\n".join(self.mat[s.id] for s in near), re.S)))
            mat += f"\n// test files: {', '.join(x.tests[:40])}\n" + obs[:10_000]
        risky = [(s.id, t) for s in secs for t in self.status_claims(self.texts[s.id]["markdown"])][:40]
        # The strong model reads each API contract and main section once: on the same text the cheaper one missed errors it had found.
        # Module sections and rechecks of a correction go to the cheaper one.
        keys = {*ops, *(s.id for s in secs)}
        first = not keys <= self.reviewed and not all(k.startswith("module-") for k in keys)
        self.reviewed |= keys
        prompt = self.fit(P.REVIEW, mat, texts="\n\n".join(parts), check_each="\n".join(f"{i}. {t}" for i, (_, t) in enumerate(risky, 1)))
        ans = self.llm.ask("REVIEW" if first else "REPAIR", "review " + (", ".join([*ops, *(s.id for s in secs)]))[:90], P.REVIEW, prompt, P.REVIEW_SCHEMA)
        # Missing evidence proves nothing when the reviewer saw only a part. A contradiction still counts, because it quotes the code.
        partial = CUT in prompt or bool(ops) and not self.whole()
        for a in ans["statements"]:
            if not a["holds"] and 0 < a["number"] <= len(risky):
                where, t = risky[a["number"] - 1]
                if not any(f["where"] == where and (squash(f["text"]) in squash(t) or squash(t) in squash(f["text"])) for f in ans["findings"]):
                    ans["findings"].append({"where": where, "text": t, "verdict": "contradicted", "reason": "The code does this when: " + a["condition"], "quote": a["quote"], "correction": a["correction"]})
        out, text = [], {k: p for k, p in zip([*ops, *(s.id for s in secs)], parts)}
        for f in ans["findings"]:
            valid = f["where"] in text and len(f["text"]) > 8 and squash(f["text"]) in squash(text[f["where"]]) and (f["verdict"] == "unsupported" or quoted(f["quote"], mat))
            if valid and f["verdict"] == "unsupported" and partial:
                self.t.event("review_finding", name=f["where"], outcome="discarded, judged without all the source", detail=f"{f['text'][:200]} | {f['reason'][:200]}")
                continue
            self.t.event("review_finding", name=f["where"], outcome=f["verdict"] if valid else "discarded, no valid reference", detail=f"{f['text'][:200]} | {f['reason'][:200]}")
            if valid:
                op = f["where"].startswith("op:")
                out.append({"owner": "contract" if op else "prose", "key": f["where"].removeprefix("op:"), "literal": f["text"], "reviewed": True, "source": mat,
                            "problem": f"A reviewer found \"{f['text']}\" {f['verdict']}: {f['reason']} Correct statement: {f['correction']}"})
        return out

    # Corrections ------------------------------------------------------------------------------
    def correct(self, state: State):
        """Send each failure to its owner. Stop on repetition or when the rounds are used up."""
        fails, n = state["failures"], state["rounds"] + 1
        now = {sha([f["owner"], f["key"], f.get("literal") or f["problem"]]) for f in fails}
        hard = [f for f in fails if f["owner"] in ("gate", "export")]
        if hard:
            raise Blocked("; ".join(f["problem"] for f in hard[:5]))
        stuck = n > int(self.c.n("MAX_CORRECTION_ROUNDS", 3)) or (now <= self.last and bool(self.last))
        self.last = now
        if stuck and not self.answered and any(f.get("reviewed") for f in fails):
            stuck = False  # formal mistakes used up the rounds; the first review still gets one rewrite
        self.answered |= any(f.get("reviewed") for f in fails)
        if stuck:
            return self.settle(fails, n)
        self.t.event("decision", name=f"correction round {n}", detail=f"{len(fails)} finding(s) for {', '.join(sorted({f['key'] for f in fails}))}"[:300])
        for f in fails:
            box = self.todo_sections if f["owner"] == "prose" else self.todo_contracts
            if f["owner"] == "spec" and f["key"] not in self.endpoints:
                raise Blocked(f["problem"])
            box.setdefault(f["key"], []).append(f["problem"])
        return {"rounds": n, "goto": "contracts" if self.todo_contracts else "draft"}

    def settle(self, fails: list[dict], n: int):
        """No more rewriting: a difficult dispute may go to the DEEP model once, then unproven text is removed."""
        disputes = [f for f in fails if f.get("reviewed")]
        if disputes and self.c.s("DEEP_POLICY", "on_conflict") != "off" and not self.c.single_model and self.c.n("MAX_DEEP_CALLS", 1) >= 1 and not self.disputes:
            self.disputes = disputes
            mat = "\n".join(dict.fromkeys(f["source"] for f in disputes))[:44_000]
            a = self.llm.ask("DEEP", f"decide {len(disputes)} dispute(s)", P.DEEP, P.build(mat, disputes="\n".join(f"{i + 1}. {f['problem']}" for i, f in enumerate(disputes))), P.DEEP_SCHEMA)
            for d in a["decisions"]:
                if d["verdict"] == "statement_holds" and 0 < d["number"] <= len(disputes) and quoted(d["quote"], mat):
                    fails = [f for f in fails if f is not disputes[d["number"] - 1]]
                    self.t.event("decision", name="dispute", detail=f"statement kept: {d['reason']}")
        contracts = False
        for f in fails:
            if f["owner"] == "prose" and f.get("literal"):
                self.texts[f["key"]] = drop(self.texts[f["key"]], [f["literal"]])
                if len(self.texts[f["key"]]["markdown"]) < 60:
                    raise Blocked(f"section {f['key']} could not be proven: {f['problem']}")
                self.t.event("correction", name=f"section {f['key']}", outcome="removed", detail=f["literal"][:300])
            elif f["owner"] == "contract" and f.get("reviewed"):
                e = self.endpoints[f["key"]]
                for o in (e, *e["params"], *e["responses"]):
                    if squash(f["literal"]) in squash(o["description"]):
                        o["description"] = " ".join(s for s in re.split(r"(?<=[.!?])\s+", o["description"]) if squash(f["literal"]) not in squash(s) and squash(s) not in squash(f["literal"])) or "See the source."
                        contracts = True
                self.t.event("correction", name=f["key"], outcome="removed", detail=f["literal"][:300])
            elif f["owner"] == "spec" and self.c.profile != "submission" and self.open_shape(f["key"], f["problem"]):
                contracts = True
            elif f["owner"] == "contract" and self.c.profile != "submission":
                self.unproven(f["key"], f["problem"])
                contracts = True
            else:
                raise Blocked(f"{f['key']}: {f['problem']} (after {n - 1} correction rounds)")
        if contracts:
            return {"rounds": n, "goto": "render"}
        return {"rounds": n, "goto": "draft" if self.todo_sections else "review" if not all(s.id in self.texts for s in self.sections) else "derive"}

    def open_shape(self, key: str, problem: str) -> bool:
        """Real answers do not fit the described fields, for example because callers choose the keys: publish the status without a schema."""
        m = re.search(r"GET (\S+) \((\d{3})\): ", problem)
        hit = [r for r in self.endpoints.get(key, {}).get("responses", []) if m and r["status"] == int(m[2])]
        for r in hit:
            if r["fields"] or r["type_id"]:
                r.update(fields=[], type_id="", swag_id="")
                self.gap(f"{key}: real answers with status {m[2]} have no fixed set of fields, so the specification gives no schema for them.")
        return bool(hit)

    def unproven(self, key: str, problem: str) -> None:
        """One stubborn detail must not cost the other routes their documentation: take it out and say so."""
        e, name = self.endpoints[key], re.match(r"`([^`]+)`", problem)
        for p in e["params"]:
            if name and p["name"] == name[1]:
                p.update(default=None, enum=[], minimum=None, maximum=None)
        seen = re.search(r"GET (\S+) returns (\d{3}), which is not among", problem)
        if seen and int(seen[2]) not in {r["status"] for r in e["responses"]}:
            e["responses"] = sorted([*e["responses"], {"status": int(seen[2]), "description": f"Observed for GET {seen[1]}.", "codes": [], "fields": [], "type_id": "", "swag_id": "", "list": False, "plain": False}], key=lambda r: r["status"])
        self.gap(f"{key}: a detail could not be proven and was left out: {one_line(problem, 200)}")
        self.t.event("correction", name=key, outcome="detail removed", detail=problem[:300])

    # Assembly and final gates --------------------------------------------------------------------
    def derive(self, _):
        out, o = {}, self.repo.out
        for f in self.blocks:
            out[f] = (self.cand / f).read_bytes()
        if self.spec:
            if self.kept:
                out[self.spec_file] = (json.dumps(self.spec, indent=2, ensure_ascii=False) + "\n").encode()
            else:
                out |= self.outputs_spec
        out[f"{o}/DOCUMENTATION.md"] = guide.render(self).encode()
        if self.spec and self.c.feature("SWAGGER_UI"):
            out |= ui.render(self.spec, str(Path(self.spec_file).parent), self.title)
        if self.spec and self.c.feature("POSTMAN"):
            out |= postman.render(self.spec, f"{o}/postman", self.title, self.endpoints, self.prober, self.c.s("POSTMAN_AUTH", "detect"))
        if self.graph and self.c.profile == "full":
            out |= memory.graph_export(self.graph, f"{o}/graphify", self.snap)
        if self.c.feature("MEMORY"):
            out |= memory.render(memory.notes(self), f"{o}/memory")
            self.seed = {f"{o}/memory/{memory.SEED}": out.pop(f"{o}/memory/{memory.SEED}")}
        agent = self.repo.agent_file()
        out[agent], block = agents.render(self, (self.repo.target / agent).read_bytes() if (self.repo.target / agent).exists() else b"", set(out))
        out = {f: self._clean(f, d) for f, d in out.items()}
        artifacts = {f: sha(d) for f, d in sorted(out.items())}
        manifest = {"schema": 1, "generator": self.generator, "adapter": self.adapter.name, "source_digest": self.snap.digest, "profile": self.c.profile, "spec": self.spec_file, "spec_source": self.spec_source,
                    "agent_file": agent, "agent_block": sha(block), "artifacts": artifacts, "blocks": self.blocks, "gaps": self.gaps,
                    "unverified": [c["name"] for c in self.checks if c["outcome"] == "unverified"], "discovered": sorted(f"{r['method']} {r['path']}" for r in self.scan["routes"] if r.get("framework") == "discovered"),
                    "requests": sorted(f"{m} {t}" for (m, t), a in self.prober.seen.items() if a["status"] and a.get("stable")) if self.prober else []}
        out[f"{o}/manifest.json"] = (json.dumps(manifest, indent=1, ensure_ascii=False, sort_keys=True) + "\n").encode()
        for f in self.snap.manifest.get("blocks", {}):  # a file whose last annotation was retired goes back to its own text
            if f not in out and (self.cand / f).is_file():
                out[f] = (self.cand / f).read_bytes()
        self.outputs = out

    def _clean(self, f: str, d: bytes) -> bytes:
        """Last guard for generated files: no credentials and no local paths. Annotated source stays byte-exact."""
        if f in self.blocks or f == self.spec_file or "/assets/" in f or not f.startswith(self.repo.out):
            return d
        text = d.decode()
        for k in (str(self.work.resolve()), str(self.work), str(self.repo.target), str(Path.home())):
            text = text.replace(k, "")
        return scrub(text).encode()

    def verify(self, _):
        """Everything is checked again on the assembled tree, because new files can affect a build."""
        for f, d in self.outputs.items():
            (self.cand / f).parent.mkdir(parents=True, exist_ok=True)
            (self.cand / f).write_bytes(d)
        self.preserved()
        bad = []
        for c in self.adapter.checks(self.cand):
            if c.warnings and [b.warnings for b in self.adapter.checks(self.root, c.name)] == [c.warnings]:
                self.check(f"result: {c.name}", True, "the same warnings as on the original source", skipped=True)
            elif not self.check(f"result: {c.name}", c.ok, c.detail, c.skipped, c.absent):
                bad.append(c)
        if bad:
            raise Blocked("the documented project fails " + ", ".join(f"{c.name}: {c.detail}" for c in bad))
        if self.spec_file and not self.spec_source.startswith("existing"):
            if self.reused and self.spec_source.endswith("annotations.php"):
                self.adapter.standalone = self.spec_source.split(" from ")[-1]
            again = self.generate("spec-again")
            if not self.check("specification regenerates identically", json.loads(again) == json.loads(self.outputs[self.spec_file])):
                raise Blocked("the specification differs from what its annotations generate")
        self.same_behaviour()
        broken = guide.broken_links(self.cand, [f for f in self.outputs if f.lower().endswith(".md")])
        self.check("links in the documents resolve", not broken, "; ".join(broken[:5]))
        if self.reused:
            self.check("documents unchanged", True, "reused")
        return {"failures": [{"owner": "export", "key": "links", "problem": b} for b in broken]}

    HTTP = "same HTTP behaviour before and after"

    def compare(self, other: Server) -> None:
        """Send the recorded requests to the other service. No comparison is never a success."""
        if not other.up:
            self.check(self.HTTP, False, "the documented service does not start: " + other.why)
            raise Blocked("the documented service does not start, but the original does: " + other.why)
        res = self.prober.replay_on(other)
        self.t.event("replay", name=str(res), counts=res.counts, requests=res.rows[:200])
        if res.differences:
            self.check(self.HTTP, False, "; ".join(res.differences[:5]))
            raise Blocked("the documented service behaves differently: " + "; ".join(res.differences[:5]))
        self.check(self.HTTP, True, str(res), skipped=not res.counts.get("equal"))
        routes = {(r["method"], r["path"]) for r in self.web()}
        unsafe = sorted(f"{m} {p}" for m, p in routes if m not in ("GET", "ANY", "HEAD"))
        if unsafe:
            self.gap(f"Not called, because a request could change data: {', '.join(unsafe[:20])}. Their behaviour was compared in the source only.")
        missed = sorted(f"{m} {p}" for m, p in routes if m in ("GET", "ANY") and not res.covers(m, p))
        self.check("every readable route gave a successful answer to compare", not missed, ", ".join(missed[:20]), skipped=bool(missed))

    def web(self) -> list[dict]:
        """Routes found by the scanner, plus those a model found and the source proved."""
        return [r for r in self.scanned if r["handler"]] + [r for r in self.scan["routes"] if r.get("framework") == "discovered"]

    def same_behaviour(self) -> None:
        """The original and the finished project answer the same requests the same way. A reused result repeats its recorded requests."""
        m = self.snap.manifest if self.reused else {}
        routes = [(r["method"], r["path"]) for r in self.web()] + [tuple(k.split(" ", 1)) for k in m.get("discovered", [])]
        if not routes:
            self.check(self.HTTP, True, "the project has no HTTP routes", absent=True)
            return
        if self.server is None:
            self.server = Server(self.adapter, self.root, self.scan, self.work / "build", self.t).__enter__()
            self.prober = Prober(self.server, self.t) if self.server.up else None
            if self.prober:
                asked = [k.split(" ", 1) for k in m.get("requests", [])]
                if not asked:  # nothing recorded: plain requests to the readable routes, and one that must fail
                    asked = [("GET", url(p, {})) for k, p in routes if k in ("GET", "ANY")] + [("GET", "/documentor-no-such-path")]
                for method, target in asked:
                    self.prober.get(target, method)
        if not self.prober:
            self.check("live service", True, self.server.why, skipped=True)
            self.check(self.HTTP, True, "the service could not be started here", skipped=True)
            return
        with Server(self.adapter, self.cand, self.scan, self.work / "build-final", self.t) as other:
            self.compare(other)

    def audit(self, _):
        """The strict requirements, checked once more on the finished tree by other means than the steps that produced it."""
        o, notes, code = self.repo.out, [], self.adapter.is_source
        need = lambda name, bad: self.check(f"requirement: {name}", not bad, "; ".join(sorted(bad)[:8])) or notes.append(name)  # noqa: E731
        changed = {f for f, d in self.outputs.items() if f in self.snap.files and (self.root / f).read_bytes() != d}
        agent = self.repo.agent_file()
        need("only comments are added to source files", {f"{f}:{n} {line.strip()[:60]}" for f in changed - {agent} for n, line in foreign_lines((self.root / f).read_text(), self.outputs[f].decode())})
        need("no file outside the documentation folder is created", {f for f in self.outputs if not f.startswith(f"{o}/") and f != agent and f not in self.snap.files})
        files = [f"{o}/DOCUMENTATION.md", f"{o}/manifest.json", agent] + ([self.spec_file] if self.scan["routes"] else [])
        files += [f"{o}/{p}" for p, on in (("memory/index.md", self.c.feature("MEMORY")), ("graphify/graph.json", self.c.feature("GRAPHIFY") and self.c.profile == "full"), ("postman/collection.json", self.scan["routes"] and self.c.feature("POSTMAN"))) if on]
        need("every required file exists", {f for f in files if not self.outputs.get(f, b"").strip()})
        need("Markdown files end in lowercase .md", {f for f in self.outputs if f.lower().endswith(".md") and not f.endswith(".md") and f not in self.snap.files})
        have = guide.read_sections(self.cand / o / "DOCUMENTATION.md")
        need("the guide covers every required topic", {t for t in ("overview", "architecture", "rules", "operations", "change", *(["errors"] if self.scan["routes"] else [])) if len(have.get(t, "").strip()) < 60})
        ways = lambda scan: {f"{r['method']} {r['path']}" for r in scan["routes"] if r.get("framework") != "discovered"}  # noqa: E731
        after = self.adapter.scan(self.cand, [f for f in self.snap.files if code(f)])
        need("the service has the same routes as before", ways(after) ^ ways({"routes": self.scanned}))
        if self.spec_file and not self.spec_source.startswith("existing"):
            said = {f"{m.upper()} {p}" for p, ops in json.loads(self.outputs[self.spec_file])["paths"].items() for m in ops if m in S.METHODS}
            real = {f"{r['method']} {r['path']}" for r in self.scanned if r["handler"]} | set(json.loads(self.outputs[f"{o}/manifest.json"])["discovered"])
            need("the specification lists every route and invents none", {r for r in said ^ real if not r.startswith("ANY ") and f"ANY {r.split(' ', 1)[1]}" not in real})
        need("no credentials in generated files", {f for f, d in self.outputs.items() if "/assets/" not in f and SECRET.search(d.decode(errors="replace"))})
        own = [c for c in self.checks if c["name"].startswith("result: ")]
        need("the project still passes its own checks", {c["name"] for c in own if c["outcome"] == "failed"})
        if any(c["outcome"] == "unverified" for c in own):
            self.check("requirement: the project still passes its own checks", True, "not all of them could run", skipped=True)
        again = self.work / "again"
        for f, d in ({f: (self.root / f).read_bytes() for f in self.snap.files} | self.outputs).items():
            (again / f).parent.mkdir(parents=True, exist_ok=True)
            (again / f).write_bytes(d)
            if (self.root / f).is_file():
                (again / f).chmod((self.root / f).stat().st_mode)
        git(again, "init", "-q")  # its own repository, so that no outer .gitignore hides the files
        git(again, "add", "-A", "-f", ".")  # tracked, as in the target: a project may track files that its own .gitignore names
        repeat = Repository(again, self.c)
        need("a second run recognises this result", set() if repeat.unchanged(repeat.snapshot(self.work / "again-clean"), self.generator) else {"source digest or file hashes differ"})
        missing = [c["name"] for c in self.checks if c["outcome"] == "unverified"]
        if missing and self.c.profile == "submission":
            raise Blocked("the submission profile needs every check, and these could not be made: " + ", ".join(missing))
        if notes:
            raise Blocked("a strict requirement is not met, so nothing was written: " + "; ".join(notes))

    def publish(self, _):
        self.repo.still_current(self.snap, self.outputs)
        self.writes = self.repo.plan(self.snap, self.outputs)
        self.write_patch()
        self.repo.still_current(self.snap, {*self.outputs, *self.writes})
        if self.c.s("WRITE_MODE", "apply") == "apply":
            lost = [f for f in self.snap.edited if f in self.writes]
            if lost:
                self.backup = self.c.state / "backups" / self.t.run_id
                self.repo.back_up(self.snap, lost, self.backup)
            self.repo.publish(self.snap, self.writes)
            for f, data in getattr(self, "seed", {}).items():  # not owned: never compared, replaced or removed
                memory.seed(self.repo.target / f, data)
        self.changed = sorted(self.writes)
        self.t.event("publish", name=self.c.s("WRITE_MODE", "apply"), changed=self.changed[:80], artifacts=len(self.outputs))
        return {"status": "passed"}

    def write_patch(self) -> None:
        """result.patch: the change as a Git patch against the target as it was found."""
        a, b = self.work / "a", self.work / "b"
        for f, d in self.writes.items():
            cur = self.repo.target / f
            for base, data in ((a, cur.read_bytes() if cur.is_file() else None), (b, d)):
                if data is not None:
                    (base / f).parent.mkdir(parents=True, exist_ok=True)
                    (base / f).write_bytes(data)
        a.mkdir(exist_ok=True), b.mkdir(exist_ok=True)
        r = subprocess.run(["git", "diff", "--no-index", "--binary", "--no-renames", "a", "b"], cwd=self.work, capture_output=True)
        if r.returncode not in (0, 1):
            raise Blocked("git could not write the patch: " + r.stderr.decode(errors="replace")[-300:])
        text = re.sub(rb"(?m)^(diff --git )a/(?:a|b)/(.+) b/(?:a|b)/\2$", rb"\1a/\2 b/\2", r.stdout)
        text = re.sub(rb"(?m)^--- a/a/", b"--- a/", re.sub(rb"(?m)^\+\+\+ b/b/", b"+++ b/", text))
        (self.t.dir / "result.patch").write_bytes(text)
        git(a, "init", "-q")  # prove it: the patch must turn the old files into the new ones
        if text:
            git(a, "apply", "--whitespace=nowarn", str((self.t.dir / "result.patch").resolve()))
        kept = {f.lower() for f, d in self.writes.items() if d is not None}  # a file that only changes its spelling
        wrong = [f for f, d in self.writes.items() if not (d is None and f.lower() in kept) and ((a / f).read_bytes() if (a / f).is_file() else None) != d]
        if wrong:
            raise Blocked("the patch does not reproduce " + ", ".join(wrong[:5]))


def foreign_lines(before: str, after: str) -> list[tuple[int, str]]:
    """Changed lines that are not added comments. Compares plain text on purpose: the syntax check in `verify` works on parsed code."""
    out, new = [], after.splitlines()
    for tag, _, _, a, b in difflib.SequenceMatcher(None, before.splitlines(), new, autojunk=False).get_opcodes():
        if tag in ("delete", "replace"):
            out.append((a + 1, "an original line was removed or changed"))
        elif tag == "insert":
            out += [(n + 1, new[n]) for n in range(a, b) if not re.match(r"\s*(//|/\*\*?|\*|$)", new[n])]
    return out


def new_run_id() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + sha(str(time.time_ns()))[:4]
