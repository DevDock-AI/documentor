"""Typical situations on catalog-poc with real models: what does each one cost, why, and does it end as it should?

Every change starts from the same documented copy and the same stored answers.

uv run python evals/bench.py --label NAME [--repo LOCAL_CLONE]
"""
import json
import shutil
import subprocess
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

from common import arguments, clone, save, settings
from documentor.cli import run
from documentor.repository import Repository


def edit(repo: Path, file: str, *pairs: tuple[str, str]) -> None:
    text = (repo / file).read_text()
    for old, new in pairs:
        assert text.count(old) == 1, f"{file}: {old!r} occurs {text.count(old)} times"
        text = text.replace(old, new)
    (repo / file).write_text(text)


def contract(repo: Path) -> dict:
    """The API as a machine sees it: no descriptions, so two differently worded runs can be compared."""
    def bare(x):
        if isinstance(x, dict):
            return {k: bare(v) for k, v in sorted(x.items()) if k not in ("description", "summary", "example", "examples", "info")}
        return [bare(v) for v in x] if isinstance(x, list) else x
    return bare(json.loads((repo / "documentor/swagger/swagger.json").read_text()))


def files(repo: Path) -> dict:
    return {str(p.relative_to(repo)): p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git" not in p.parts and "runs" not in p.parts}


def main() -> None:
    a = arguments(__doc__)
    tmp, rows, first = Path(tempfile.mkdtemp(prefix="documentor-bench-")), [], {}
    state, base = tmp / "state", clone(a.repo, "catalog-poc")

    def go(scenario: str, want: str, ok, target: Path, st: Path = state, **kw):
        r = run(str(target), settings(st), quiet=True, **kw)
        s, calls = r.summary, [e for e in r.t.events if e["kind"] == "model_call" and e["outcome"] != "cached"]
        groups = {}
        for e in calls:
            kind = "review" if e["task"].startswith("review") else "correction" if e["task"].startswith("correct") else "evidence" if "more evidence" in e["task"] else e["task"].split()[0]
            g, u = groups.setdefault(kind, {"calls": 0, "input": 0, "cached_input": 0, "output": 0, "retries": 0}), e.get("usage") or {}
            for k, n in (("calls", 1), ("input", u.get("input", 0) + u.get("cache_write", 0)), ("cached_input", u.get("cache_read", 0)), ("output", u.get("output", 0)), ("retries", e.get("attempt", 1) > 1)):
                g[k] += int(n)
        why = []
        for e in calls:  # how much of the request differs from the one the first run sent for the same task
            old = first.get(e["task"])
            if old is None:
                why.append({"task": e["task"], "because": "not asked in the first run"})
            elif e.get("prompt"):
                x, y = old.splitlines(), e["prompt"].splitlines()
                same = sum(m.size for m in SequenceMatcher(None, x, y, autojunk=False).get_matching_blocks())
                why.append({"task": e["task"], "because": "the request is the same; the stored answer was missing or damaged" if x == y else f"{len(y) - same} of {len(y)} lines of the request are new"})
        if not rows:
            first.update({e["task"]: e.get("prompt", "") for e in calls})
        graph = next((e for e in r.t.events if e.get("name") == "graphify rebuilt"), None)
        row = {"scenario": scenario, "expected": want, "as_expected": bool(ok(r)), "status": r.status, "why": r.why[:300], "seconds": s["seconds"], "calls": s["model_calls"], "cache_hits": s["cached_calls"], "tokens": s["total_tokens"],
               "cost_usd": s["cost_usd"] if s["calls_without_cost"] < max(1, s["model_calls"]) else None, "corrections": s["corrections"], "files_changed": len(r.changed), "by_kind": groups, "cache_misses": why if rows else [],
               "graph": {"files": graph["files"], "ms": graph["ms"]} if graph else None, "checks": {k: sum(c["outcome"] == k for c in r.checks) for k in ("passed", "failed", "unverified")}}
        rows.append(row)
        print(f"{'ok ' if row['as_expected'] else 'BAD'} {scenario}: {r.status}, {s['seconds']} s, {s['model_calls']} calls, {s['total_tokens']} tokens {r.why[:160]}", flush=True)
        return r

    paid = lambda r: [e["task"] for e in r.t.events if e["kind"] == "model_call" and e["outcome"] != "cached"]  # noqa: E731
    go("Fresh run", "everything written", lambda r: r.status == "passed" and r.changed, base)
    if rows[0]["status"] != "passed":
        raise SystemExit("the first run did not pass, so nothing can be compared with it")

    def copy(name: str) -> tuple[Path, Path]:
        shutil.copytree(base, tmp / name / "catalog-poc")
        shutil.copytree(state, tmp / name / "state", ignore=shutil.ignore_patterns("runs", "work", "journal", "lock-*"))
        return tmp / name / "catalog-poc", tmp / name / "state"

    def same_as_clean(repo: Path, name: str) -> bool:
        """The updated specification equals the one of a run that never saw the old source."""
        other = tmp / name / "clean" / "catalog-poc"
        shutil.copytree(repo, other)
        shutil.rmtree(other / "documentor")
        (other / "AGENTS.md").unlink()
        for f in ("internal/httpapi/handlers.go", "cmd/server/main.go"):
            text = (repo / f).read_text()
            for block in json.loads((repo / "documentor/manifest.json").read_text())["blocks"].get(f, []):
                text = text.replace(block, "", 1)
            (other / f).write_text(text)
        r = run(str(other), settings(tmp / name / "clean-state"), quiet=True)
        rows[-1]["same_contract_as_clean_run"] = r.status == "passed" and contract(other) == contract(repo)
        print(f"    same contract as a clean run: {rows[-1]['same_contract_as_clean_run']} ({r.status}, {r.summary['total_tokens']} tokens)", flush=True)
        rows[-1]["clean_run_tokens"] = r.summary["total_tokens"]
        return rows[-1]["same_contract_as_clean_run"]

    go("Identical rerun", "no calls, no changes", lambda r: r.status == "passed" and not paid(r) and not r.changed, base)
    go("Clean clone, stored answers", "no calls, same files", lambda r: r.status == "passed" and not paid(r) and files(r.target) == files(base), clone(a.repo, "catalog-poc"))

    repo, st = copy("damaged")
    for f in (st / "cache").glob("*.json"):
        if '"task": "section errors"' in f.read_text():
            f.write_text(f.read_text()[:200])
    go("Damaged stored answer", "asked again, run passes", lambda r: r.status == "passed" and paid(r), repo, st, start="derive")

    repo, real, n = clone(a.repo, "catalog-poc"), Repository._put, [0]
    before = files(repo)

    def put(self, name, data):
        n[0] += 1
        if n[0] == 6:
            raise KeyboardInterrupt
        real(self, name, data)
    Repository._put = put
    go("Interrupted while writing", "project exactly as before", lambda r: r.status == "interrupted" and files(repo) == before, repo)
    Repository._put = real
    go("Same command after it", "no calls, everything written", lambda r: r.status == "passed" and not paid(r), repo)

    handlers, responses, spec = "internal/httpapi/handlers.go", "internal/httpapi/responses.go", "documentor/swagger/swagger.json"
    repo, st = copy("parameter")
    edit(repo, handlers, ("func (h *handlers) index(w http.ResponseWriter, _ *http.Request) {\n\tproducts := h.store.List()\n", '''func (h *handlers) index(w http.ResponseWriter, r *http.Request) {
	products := h.store.List()
	if raw := r.URL.Query().Get("limit"); raw != "" {
		limit, err := strconv.Atoi(raw)
		if err != nil || limit < 1 || limit > 50 {
			writeError(w, http.StatusBadRequest, "invalid_limit", "limit must be an integer between 1 and 50")
			return
		}
		products = products[:min(limit, len(products))]
	}
'''))
    r = go("New query parameter", "`limit` documented", lambda r: r.status == "passed" and '"limit"' in (repo / spec).read_text() and not any("/healthz" in t for t in paid(r) if t.startswith("contract")), repo, st)
    if r.status == "passed":
        same_as_clean(repo, "parameter")

    repo, st = copy("field")
    edit(repo, responses, ('type HealthResponse struct {\n\tStatus string `json:"status"`\n', 'type HealthResponse struct {\n\tStatus   string `json:"status"`\n\tProducts int    `json:"products"`\n'))
    edit(repo, handlers, ('HealthResponse{Status: "ok"}', 'HealthResponse{Status: "ok", Products: len(h.store.List())}'))
    r = go("New response field", "`products` documented", lambda r: r.status == "passed" and "products" in json.loads((repo / spec).read_text())["definitions"]["httpapi.HealthResponse"]["properties"], repo, st)
    if r.status == "passed":
        same_as_clean(repo, "field")
        edit(repo, responses, ('\tStatus   string `json:"status"`\n\tProducts int    `json:"products"`\n', '\tStatus string `json:"status"`\n'))
        edit(repo, handlers, ('HealthResponse{Status: "ok", Products: len(h.store.List())}', 'HealthResponse{Status: "ok"}'))
        go("Field removed again", "no calls, back to the first files", lambda r: r.status == "passed" and not paid(r) and contract(repo) == contract(base), repo, st)

    repo, st = copy("broken")
    edit(repo, handlers, ("\tunit := p.UnitPrice()\n", "\tunit := p.UnitPrice(\n"))
    before = files(repo)
    go("Broken source", "blocked, no calls, nothing written", lambda r: r.status == "blocked" and not paid(r) and files(repo) == before, repo, st)

    cold = rows[0]["tokens"]
    table = f"# Benchmark: {a.label}\n\n| Scenario | Expected | Result | Time | Calls (cached) | Tokens | Of a fresh run | Cost | Files changed | Checks passed / failed / unverified | Graph |\n" + "| --- " * 11 + "|\n"
    for r in rows:
        cost = "unknown" if r["cost_usd"] is None else f"${r['cost_usd']:.3f}"
        table += f"| {r['scenario']} | {r['expected']} | {'as expected' if r['as_expected'] else '**not as expected**'}: {r['status']} | {r['seconds']} s | {r['calls']} ({r['cache_hits']}) | {r['tokens']:,} | {r['tokens'] / cold:.0%} | {cost} | {r['files_changed']} | {' / '.join(str(v) for v in r['checks'].values())} | {str(r['graph']['files']) + ' files, ' + str(r['graph']['ms']) + ' ms' if r['graph'] else 'not rebuilt'} |\n"
    table += "\n## Where the tokens went\n\n| Scenario | Kind | Calls | Input | Cached input | Output | Retries |\n" + "| --- " * 7 + "|\n"
    for r in rows:
        for k, g in r["by_kind"].items():
            table += f"| {r['scenario']} | {k} | {g['calls']} | {g['input']:,} | {g['cached_input']:,} | {g['output']:,} | {g['retries']} |\n"
    table += "\n## Why stored answers were not used\n\n"
    for r in rows[1:]:
        table += "".join(f"- {r['scenario']}, {m['task']}: {m['because']}\n" for m in r["cache_misses"])
    clean = [r for r in rows if "same_contract_as_clean_run" in r]
    table += "\n## Compared with a run that starts from nothing on the same changed source\n\n" + "".join(f"- {r['scenario']}: parameters, types and statuses are {'equal' if r['same_contract_as_clean_run'] else '**different**'}; the clean run used {r['clean_run_tokens']:,} tokens\n" for r in clean)
    save("bench", a.label, rows, table)


if __name__ == "__main__":
    main()
