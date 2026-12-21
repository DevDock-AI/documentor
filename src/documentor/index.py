"""Facts in a queryable form: declarations, files and a SQLite graph that selects what a model gets to read."""
from __future__ import annotations

import json
import re
import shutil
import sqlite3
import time
import threading
from collections import deque
from pathlib import Path

from .trace import Trace, scrub

PROJECT_FILE = re.compile(r"(^|/)(Makefile|GNUmakefile|Dockerfile[^/]*|docker-compose[^/]*\.ya?ml|compose[^/]*\.ya?ml|go\.mod|composer\.json|package\.json|phpunit\.xml(\.dist)?|phpstan\.neon(\.dist)?|\.golangci\.ya?ml|\.env\.(example|dist)|README[^/]*|CONTRIBUTING[^/]*)$|^\.github/workflows/|^\.gitlab-ci\.yml$", re.I)


class Index:
    def __init__(self, root: Path, files: list[str], scan: dict, adapter, db: Path):
        self.root, self.scan, self.adapter = root, scan, adapter
        self.files = files
        self.decls: dict[str, dict] = {d["id"]: d for d in scan["decls"]}
        self.source = [f for f in files if adapter.is_source(f) and not adapter.is_test(f)]
        self.tests = [f for f in files if adapter.is_source(f) and adapter.is_test(f)]
        self.project_files = sorted((f for f in files if PROJECT_FILE.search(f)), key=lambda f: (f.count("/"), f))
        self.modules = adapter.modules({f: (root / f).stat().st_size for f in self.source})
        self._text: dict[str, str] = {}
        self.names: dict[str, list[str]] = {}
        for i, d in self.decls.items():
            for n in {d["name"], i, i.split("#", 1)[-1], f"{d.get('pkg_name', '')}.{i.split('#', 1)[-1]}", f"{d['recv']}::{d['name']}" if d.get("recv") else d["name"]}:
                self.names.setdefault(n, []).append(i)
        db.unlink(missing_ok=True)
        self.db = sqlite3.connect(db, check_same_thread=False)
        self.lock = threading.Lock()
        self.db.executescript("create table nodes(id text primary key, name text, kind text, file text, line int);"
                              "create table edges(src text, dst text, relation text, origin text, primary key(src, dst));create index back on edges(dst);create index byname on nodes(name);create index byfile on nodes(file)")
        self.db.executemany("insert into nodes values(?,?,?,?,?)", [(i, d["name"], d["kind"], d["file"], d["line"]) for i, d in self.decls.items()])
        self.db.executemany("insert or ignore into edges values(?,?,?,?)", [(i, r, "uses", "adapter") for i, d in self.decls.items() for r in d["refs"] if r in self.decls])
        self.db.commit()

    def text(self, f: str) -> str:
        if f not in self._text:
            self._text[f] = (self.root / f).read_text(encoding="utf-8", errors="replace")
        return self._text[f]

    def code(self, i: str) -> str:
        d = self.decls[i]
        data = (self.root / d["file"]).read_bytes()
        return data[d["doc_start"] if d["doc_start"] >= 0 else d["start"]: d["end"]].decode(errors="replace")

    def resolve(self, name: str) -> str | None:
        n = name.strip().strip("`").removesuffix("()").replace("->", "::").lstrip("\\*")
        hits = self.names.get(n) or self.names.get(n.split("\\")[-1]) or self.names.get(re.split(r"[.:#]+", n)[-1]) or []
        return min(hits, key=lambda i: (self.adapter.is_test(self.decls[i]["file"]), len(i))) if hits else None

    def owner(self, i: str) -> str:
        """An anonymous function (pkg#New$1) is shown through the declaration that contains it."""
        return i if i in self.decls else i.split("$")[0]

    def callers(self, i: str) -> list[str]:
        return self._ids("select src from edges where dst=? order by src", i)

    def uses(self, i: str) -> list[str]:
        return self._ids("select dst from edges where src=? order by dst", i)

    def _ids(self, sql: str, i: str) -> list[str]:
        with self.lock:  # several sections are prepared at the same time
            return [r[0] for r in self.db.execute(sql, (i,)).fetchall()]

    def walk(self, seeds: list[str], back: bool = False) -> list[str]:
        """Breadth-first over the graph: what the seeds use, nearest first (and who uses them, if asked)."""
        seeds = [self.owner(s) for s in seeds]
        seen, todo = dict.fromkeys(s for s in seeds if s in self.decls), deque(s for s in seeds if s in self.decls)
        while todo:
            i = todo.popleft()
            for n in self.uses(i) + (self.callers(i) if back else []):
                if n not in seen and not self.adapter.is_test(self.decls[n]["file"]):
                    seen[n] = None
                    todo.append(n)
        return list(seen)

    def excerpts(self, ids: list[str], budget: int, trace: Trace | None = None, why: str = "") -> str:
        """Source of the given declarations, without line numbers so that moved code keeps its cache identity."""
        out, size, used, covered = [], 0, [], []
        for i in ids:
            d = self.decls[i]
            if any(f == d["file"] and a <= d["start"] and d["end"] <= b for f, a, b in covered):
                continue
            s = f"// symbol {i} in {d['file']}\n{self.code(i)}\n"
            if size + len(s) > budget:
                continue
            covered.append((d["file"], d["start"], d["end"]))
            out.append(s)
            used.append(i)
            size += len(s)
        if trace:
            trace.event("graph_query", name=why, seeds=ids[:3], returned=len(ids), shown=used[:60], characters=size)
        return scrub("\n".join(out))

    def documents(self, names: list[str], budget: int) -> str:
        out, size = [], 0
        for f in names:
            t = self.text(f)
            t = t if len(t) < 6000 else t[:6000] + "\n[cut]"
            if size + len(t) <= budget:
                out.append(f"// file {f}\n{t}\n")
                size += len(t)
        return scrub("\n".join(out))

    def total_source(self) -> int:
        return sum((self.root / f).stat().st_size for f in self.source)

    # Graphify ------------------------------------------------------------------
    def add_graphify(self, graph: dict) -> dict:
        """Import a Graphify export. Edges the adapter does not know are kept only if the source names the target."""
        place: dict[tuple[str, str], str] = {(d["file"], d["name"].lower()): i for i, d in self.decls.items()}
        ids = {}
        for n in graph.get("nodes", []):
            name = re.split(r"[.:]+", str(n.get("label", "")).rstrip("()"))[-1].lower()
            i = place.get((n.get("source_file", ""), name))
            if i:
                ids[n["id"]] = i
        stats = {"nodes": len(graph.get("nodes", [])), "edges": len(graph.get("links", [])), "matched_nodes": len(ids), "already_known": 0, "added": 0, "rejected": 0}
        for e in graph.get("links", []):
            a, b = ids.get(e["source"]), ids.get(e["target"])
            if not a or not b or a == b:
                continue
            if self.db.execute("select 1 from edges where src=? and dst=?", (a, b)).fetchone():
                stats["already_known"] += 1
            elif re.search(rf"\b{re.escape(self.decls[b]['name'])}\b", self.code(a)) and self.decls[b].get("recv", "") in ("", self.decls[a].get("recv") or self.decls[a]["name"]):
                self.db.execute("insert or ignore into edges values(?,?,?,?)", (a, b, e.get("relation", "uses"), "graphify, confirmed in source"))
                stats["added"] += 1
            else:
                stats["rejected"] += 1
        self.db.commit()
        return stats


def graphify(ex, binary: str, root: Path, files: list[str], cache: Path, digest: str, trace: Trace) -> dict:
    """Offline code-only extraction on a sanitized mirror; the result is cached by source digest."""
    keep = cache / f"graph-{digest[:24]}.json"
    if keep.exists():
        trace.event("cache_hit", name="graphify", digest=digest[:16])
        return json.loads(keep.read_text())
    exe = shutil.which(binary) or str(Path(__import__("sys").executable).parent / binary)
    mirror = root.parent / "mirror"
    for f in files:
        (mirror / f).parent.mkdir(parents=True, exist_ok=True)
        (mirror / f).write_text(scrub((root / f).read_text(encoding="utf-8", errors="replace")))
    t = time.time()
    r = ex.run([exe, "extract", ".", "--code-only"], mirror, label="graphify extract --code-only", GRAPHIFY_BACKEND="none", GRAPHIFY_QUERY_LOG_DISABLE="1")
    f = mirror / "graphify-out" / "graph.json"
    if r.returncode or not f.exists():
        raise RuntimeError(f"graphify failed: {(r.stderr or r.stdout)[-300:]}")
    g = json.loads(f.read_text())
    if not {"nodes", "links"} <= g.keys() or not g["nodes"]:
        raise RuntimeError("graphify produced an unexpected or empty graph")
    g = {"directed": True, "nodes": sorted(({k: n[k] for k in ("id", "label", "source_file", "source_location", "community") if k in n} for n in g["nodes"]), key=lambda n: n["id"]),
         "links": sorted(({k: e[k] for k in ("source", "target", "relation", "confidence", "source_file", "source_location") if k in e} for e in g["links"]), key=lambda e: (e["source"], e["target"], e.get("relation", "")))}
    keep.write_text(json.dumps(g))
    trace.event("index", name="graphify rebuilt", files=len(files), ms=int((time.time() - t) * 1000))
    return g
