"""Ask the running service. Only safe methods (GET, HEAD, OPTIONS) are ever sent."""
from __future__ import annotations

import http.client
import json
import os
import re
import signal
import socket
import time
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from .adapters.base import Adapter
from .trace import Trace

LIMIT = 450


def num(v) -> str:
    return f"{v:g}" if abs(v) < 1e6 else str(int(v))


SKIP_HEADERS = {"date", "x-powered-by", "host", "set-cookie", "x-request-id"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    """The target service, started in the sandbox for the duration of a `with` block."""

    def __init__(self, adapter: Adapter, root: Path, scan: dict, build: Path, trace: Trace):
        self.roots = [str(root), str(root.resolve())]
        self.adapter, self.root, self.scan, self.build, self.trace = adapter, root, scan, build, trace
        self.proc, self.port, self.why = None, 0, ""

    def __enter__(self) -> "Server":
        for _ in range(3):  # another program may take the free port before the service does
            self._start()
            if self.up or "address already in use" not in self.why.lower():
                break
        return self

    def _start(self) -> None:
        self.why = ""
        self.build.mkdir(parents=True, exist_ok=True)
        try:
            self.port = free_port()
        except OSError as e:
            self.why = f"this environment does not allow local ports ({e})"
            return
        svc = self.adapter.service(self.root, self.scan, self.build, self.port)
        if not svc:
            self.why = "no way to start the service on a chosen port was found"
            return
        log = self.build / "service.log"
        self.proc = self.adapter.ex.spawn(svc.cmd, svc.cwd, log, **svc.env)
        for _ in range(300):
            if self.proc.poll() is not None:
                self.why = "the service exited at start: " + log.read_text(errors="replace")[-300:].strip()
                self.proc = None
                break
            try:
                socket.create_connection(("127.0.0.1", self.port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        else:
            self.why = "the service did not listen within 30 seconds"
            self.stop()
        self.trace.event("tool_call", tool="start service", args=[Path(svc.cmd[0]).name], exit_code=0 if self.proc else 1, ms=0, detail=self.why or "listening")

    def stop(self) -> None:
        if self.proc:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.proc.wait(5)
            except Exception:
                try:
                    os.killpg(self.proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            self.proc = None

    def __exit__(self, *_) -> None:
        self.stop()

    @property
    def up(self) -> bool:
        return self.proc is not None

    def get(self, target: str, method: str = "GET") -> dict:
        if method not in ("GET", "HEAD", "OPTIONS"):
            raise ValueError("only safe methods may be probed")
        try:
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=8)
            c.request(method, target, headers={"Accept": "application/json"})
            r = c.getresponse()
            raw, skip = r.read(400_000), SKIP_HEADERS
            if r.getheader("Content-Encoding") in ("gzip", "deflate"):  # the chosen port may be inside, and it changes the compressed length
                try:
                    raw, skip = zlib.decompressobj(47).decompress(raw), SKIP_HEADERS | {"content-length"}
                except zlib.error:
                    pass
            body = raw.decode(errors="replace").replace(f":{self.port}", ":PORT")
            for p in self.roots:
                body = body.replace(p, "ROOT")
            return {"method": method, "target": target, "status": r.status, "type": (r.getheader("Content-Type") or "").split(";")[0],
                    "headers": {k.lower(): v.replace(f":{self.port}", ":PORT") for k, v in r.getheaders() if k.lower() not in skip}, "body": body}
        except (OSError, http.client.HTTPException) as e:
            return {"method": method, "target": target, "status": 0, "type": "", "headers": {}, "body": f"{type(e).__name__}"}


def parsed(o: dict):
    try:
        return json.loads(o["body"])
    except ValueError:
        return None


def size(o: dict) -> int:
    """Number of fields or items; a bare number or text has none."""
    d = parsed(o)
    return len(d) if isinstance(d, (dict, list)) else 0


def chosen(o: dict) -> bool:
    """The caller asked for exactly this status (`/status/418`, `?code=503`), so it says nothing about the route."""
    return str(o["status"]) in re.split(r"[/?&=]", o["target"])


def url(path: str, path_values: dict[str, str], query: dict[str, str] | None = None) -> str:
    p = re.sub(r"\{(\w+)\}", lambda m: quote(path_values.get(m[1]) or "1", safe=""), path)
    return p + ("?" + "&".join(f"{quote(k)}={quote(v)}" for k, v in query.items()) if query else "")


def harvest(observations: list[dict]) -> dict[str, list[str]]:
    """Identifiers found in earlier responses, as candidates for path parameters."""
    out: dict[str, list[str]] = {}

    def walk(v):
        if isinstance(v, dict):
            for k, x in v.items():
                if isinstance(x, (str, int)) and not isinstance(x, bool) and len(str(x)) < 80:
                    out.setdefault(k.lower(), []).append(str(x))
                walk(x)
        elif isinstance(v, list):
            for x in v[:20]:
                walk(x)

    for o in observations:
        if o["status"] == 200:
            walk(parsed(o))
    return out


def _first_difference(a: dict, b: dict) -> str:
    for k in sorted(set(a["headers"]) | set(b["headers"])):
        if a["headers"].get(k) != b["headers"].get(k):
            return f"header {k} was {a['headers'].get(k)!r}, is {b['headers'].get(k)!r}"
    x, y = a["body"], b["body"]
    i = next((i for i, (p, q) in enumerate(zip(x, y)) if p != q), min(len(x), len(y)))
    return f"body was …{x[max(0, i - 60):i + 60]!r}, is …{y[max(0, i - 60):i + 60]!r}"


BAD = {"integer": "two", "number": "two", "boolean": "maybe"}


class Prober:
    """Generates requests from claims, compares the answers with the claims."""

    def __init__(self, server: Server, trace: Trace):
        self.s, self.trace = server, trace
        self.seen: dict[tuple[str, str], dict] = {}
        self.others: list[dict[str, str]] = []

    def get(self, target: str, method: str = "GET") -> dict:
        k = (method, target)
        if k not in self.seen:
            if len(self.seen) >= LIMIT:
                return {"method": method, "target": target, "status": 0, "type": "", "headers": {}, "body": "probe limit reached"}
            o = self.seen[k] = self.s.get(target, method)
            again = self.s.get(target, method) if o["status"] else o
            o["stable"] = (again["status"], again["headers"], again["body"]) == (o["status"], o["headers"], o["body"])
        return self.seen[k]

    def endpoint(self, e: dict) -> tuple[list[str], dict]:
        """Problems (claims the service contradicts) and runtime facts."""
        facts: dict = {"probed": False, "targets": [], "precedence": []}
        if e["method"] not in ("GET", "ANY"):
            return [], facts
        problems: list[str] = []
        pvals, base = self._base(e)
        before = set(self.seen)
        if not base or not 200 <= base["status"] < 300:
            if not (base and 300 <= base["status"] < 400 and base["status"] in {r["status"] for r in e["responses"]}):  # a documented redirect is the normal answer
                facts["why"] = f"a valid-looking request returned {base['status'] if base else 'no answer'}"
            facts["targets"] = [base["target"]] if base and base["status"] else []
            return [], facts
        facts["probed"] = True
        path, required = e["path"], {s["name"]: s["value"] for s in e["samples"] if any(p["name"] == s["name"] and p["in"] == "query" and p["required"] for p in e["params"])}
        targets = [base["target"]]
        rich = pvals
        for vals in self.others:  # more resources show optional fields and variants
            o = self.get(url(path, vals, required))
            targets.append(o["target"])
            if o["status"] < 300 and size(o) > size(self.get(url(path, rich, required))):
                rich = vals
        invalid: dict[str, dict] = {}

        def q(**kw) -> dict:
            o = self.get(url(path, pvals, {**required, **kw}))
            targets.append(o["target"])
            return o

        codes_400 = {r["status"] for r in e["responses"] if 400 <= r["status"] < 500}
        for p in e["params"]:
            n = p["name"]
            if p["in"] == "path":
                if p["type"] in ("integer", "number"):
                    for v in ("abc", "0", "-1", "999999"):
                        o = self.get(url(path, {**pvals, n: v}))
                        targets.append(o["target"])
                        if v == "abc" and o["status"] >= 400:
                            invalid[n] = {"path": {n: v}, "obs": o}
                else:
                    targets.append(self.get(url(path, {**pvals, n: "no-such-value-1"}))["target"])
                continue
            if p["in"] != "query":
                continue
            empty, _ = q(**{n: ""}), q(**{n: " "})
            if p["default"] not in (None, "") and not p["required"]:
                o = q(**{n: p["default"]})
                if base["stable"] and o["stable"] and o["status"] and (o["status"], o["body"]) != (base["status"], base["body"]):
                    problems.append(f"`{n}` default: GET {base['target']} (parameter absent) and GET {o['target']} give different responses, so `{p['default']}` is not the default")
            for v in p["enum"][:12]:
                o = q(**{n: v})
                if o["status"] >= 400:
                    problems.append(f"`{n}`={v} is listed as allowed but GET {o['target']} returns {o['status']} {o['body'][:120]}")
                if v.lower() != v:
                    q(**{n: v.lower()})
            if p["enum"]:
                q(**{n: f" {p['enum'][0]} "})
            bad = q(**{n: BAD.get(p["type"], "no-such-value-1")})
            if bad["status"] >= 400:
                invalid[n] = {"query": {n: BAD.get(p["type"], "no-such-value-1")}, "obs": bad}
                if bad["status"] not in codes_400:
                    problems.append(f"GET {bad['target']} returns {bad['status']}, which is not among the documented responses")
            if p["type"] in ("integer", "number"):
                q(**{n: "+1"})
                for k, step in (("minimum", -1), ("maximum", 1)):
                    if p[k] is None or p[k] != int(p[k]):
                        continue
                    at, past = q(**{n: str(int(p[k]))}), q(**{n: str(int(p[k]) + step)})
                    if at["status"] >= 400 and not chosen(at):
                        problems.append(f"`{n}` {k} {num(p[k])}: the bound itself is rejected (GET {at['target']} returns {at['status']})")
                    elif past["status"] < 400 and bad["status"] >= 400 and past["status"]:
                        problems.append(f"`{n}` {k} {num(p[k])}: GET {past['target']} is accepted with {past['status']}")
            facts.setdefault("empty", {})[n] = "same as absent" if base["stable"] and empty["body"] == base["body"] else f"status {empty['status']}"
        show = {p["name"]: p["enum"][min(1, len(p["enum"]) - 1)] if p["enum"] else num(p["minimum"] + 1) for p in e["params"]
                if p["in"] == "query" and (p["enum"] or (p["minimum"] is not None and (p["maximum"] is None or p["minimum"] + 1 <= p["maximum"])))}
        if show:  # one realistic request that uses the parameters, for the documentation
            o = self.get(url(path, rich, {**required, **show}))
            if o["status"] < 300:
                facts["showcase"] = o["target"]
                targets.append(o["target"])
        names = list(invalid)
        for i, a in enumerate(names):  # which error wins when two inputs are invalid
            for b in names[i + 1:]:
                A, B = invalid[a], invalid[b]
                o = self.get(url(path, {**pvals, **A.get("path", {}), **B.get("path", {})}, {**required, **A.get("query", {}), **B.get("query", {})}))
                targets.append(o["target"])
                if A["obs"]["body"] != B["obs"]["body"] and o["body"] in (A["obs"]["body"], B["obs"]["body"]):
                    facts["precedence"].append([a, b] if o["body"] == A["obs"]["body"] else [b, a])
        missing = next((self.seen[("GET", t)] for t in targets if self.seen.get(("GET", t), {}).get("status") == 404), None)
        if missing:
            for a in names:
                A = invalid[a]
                if "path" in A and A["obs"]["status"] != 404:
                    facts["precedence"].append([a, "existence of the resource"])
                if "query" in A:
                    v = {**pvals, **{n: "999999" if any(p["name"] == n and p["type"] == "integer" for p in e["params"]) else "no-such-value-1" for n in pvals}}
                    o = self.get(url(path, v, A["query"]))
                    targets.append(o["target"])
                    if o["status"] != 404:
                        facts["precedence"].append([a, "existence of the resource"])
        for p in e["params"]:  # spellings a caller may wonder about, as the service really treats them
            if p["in"] == "query":
                tries = ["+1"] if p["type"] in ("integer", "number") else [f" {p['enum'][0]} ", p["enum"][0].lower()] if p["enum"] else []
                for v in [*tries, " "] if tries else []:
                    o = self.seen.get(("GET", url(path, pvals, {**required, p["name"]: v})))
                    if o and o["status"]:
                        facts.setdefault("spellings", []).append([p["name"], v, o["status"]])
        for t in targets:
            o = self.seen.get(("GET", t))
            if o and o["status"] and not chosen(o) and o["status"] not in {r["status"] for r in e["responses"]} and not any(f"returns {o['status']}, which is not among" in x for x in problems):
                problems.append(f"GET {t} returns {o['status']}, which is not among the documented responses")
        facts["targets"] = list(dict.fromkeys(t for t in targets if ("GET", t) in self.seen and self.seen[("GET", t)]["status"]))
        self.trace.event("tool_call", tool=f"probe {e['method']} {e['path']}", args=[f"{len(set(self.seen) - before)} requests"], exit_code=0, ms=0, detail="; ".join(f"{self.seen[('GET', t)]['status']} {t}" for t in facts["targets"])[:1500])
        return problems, facts

    def _base(self, e: dict) -> tuple[dict[str, str], dict | None]:
        self.others = []
        names = re.findall(r"\{(\w+)\}", e["path"])
        req = {s["name"]: s["value"] for s in e["samples"] if any(p["name"] == s["name"] and p["in"] == "query" and p["required"] for p in e["params"])}
        if not names:
            return {}, self.get(url(e["path"], {}, req))
        found = harvest(list(self.seen.values()))
        sample = {s["name"]: s["value"] for s in e["samples"]}
        cands = {n: list(dict.fromkeys([*([sample[n]] if sample.get(n) else []), *found.get(n.lower(), [])[:3], *found.get(re.sub(r"(?i)_?id$", "", n).lower() or "id", [])[:2], *found.get("id", [])[:5], *found.get("slug", [])[:2], "1"])) for n in names}
        last = None
        for i in range(max(len(c) for c in cands.values())):
            vals = {n: c[min(i, len(c) - 1)] for n, c in cands.items()}
            last = self.get(url(e["path"], vals, req))
            if 200 <= last["status"] < 300:
                if len(names) == 1:
                    self.others = [{names[0]: v} for v in cands[names[0]][i + 1:][:6]]
                return vals, last
        return {n: c[0] for n, c in cands.items()}, last

    def routing(self, paths: list[str]) -> dict[str, dict]:
        """How the router itself answers, outside any handler."""
        out = {"unknown path": self.get("/documentor-no-such-path")}
        for p in sorted(paths, key=lambda x: x == "/")[:1]:
            if p != "/" and self.get(p)["status"] < 300 and self.get(p + "/")["status"] >= 300:
                out["trailing slash"] = self.get(p + "/")
            out["HEAD request"] = self.get(p, "HEAD")
            o = self.get(p, "OPTIONS")
            if o["status"] in (404, 405):
                out["unsupported method" + (f" (`Allow: {o['headers']['allow']}`)" if o["headers"].get("allow") else "")] = o
        return out

    def warm_up(self, e: dict) -> None:
        """The first request of a process may differ (cold caches); it must not become evidence."""
        self.s.get(url(e["path"], {}))

    def replay_on(self, other: Server) -> "Replay":
        """Differential check: the same requests against the other service. What could not be compared is counted, not ignored."""
        out = Replay()
        for (m, t), o in self.seen.items():
            if not o["status"]:
                out.add(m, t, "no answer", "the original did not answer")
                continue
            if not o.get("stable"):
                out.add(m, t, "unstable", "the original answers differently each time")
                continue
            n = other.get(t, m)
            same = lambda a: (a["status"], a["headers"], a["body"]) == (o["status"], o["headers"], o["body"])  # noqa: E731
            alike = same if o["status"] < 500 else lambda a: a["status"] == o["status"]
            if not alike(n):
                n = other.get(t, m)  # once more: the first request of a process may differ
            if not alike(n) and self.s and any((now := self.s.get(t, m))["status"] and not alike(now) for _ in range(8)):
                out.add(m, t, "unstable", "the original itself changes its answer, by chance or with the time")
                continue
            if o["status"] >= 500:  # crash pages carry line numbers, which comments move
                out.add(m, t, "status only" if n["status"] == o["status"] else "different", "" if n["status"] == o["status"] else f"{o['status']} became {n['status']}")
                continue
            out.add(m, t, "equal" if same(n) else "different", "" if same(n) else f"{o['status']} became {n['status'] or 'no answer'}" if n["status"] != o["status"] else _first_difference(o, n), o["status"])
        return out


@dataclass
class Replay:
    """Result of one comparison. Only `equal` and `different` were compared in full."""
    rows: list[dict] = field(default_factory=list)

    def add(self, method: str, target: str, result: str, why: str = "", status: int = 0) -> None:
        self.rows.append({"method": method, "target": target, "result": result, "why": why, "status": status})

    @property
    def differences(self) -> list[str]:
        return [f"{r['method']} {r['target']}: {r['why']}" for r in self.rows if r["result"] == "different"]

    @property
    def counts(self) -> dict[str, int]:
        return {k: n for k in ("equal", "different", "status only", "unstable", "no answer") if (n := sum(r["result"] == k for r in self.rows))}

    def covers(self, method: str, path: str) -> bool:
        """A successful answer of this route was compared in full."""
        rx = re.compile("".join("[^/?]+" if p.startswith("{") else re.escape(p) for p in re.split(r"(\{[^}]*\})", path)) + r"/?(\?.*)?$")
        return any(r["method"] == ("GET" if method == "ANY" else method) and r["result"] == "equal" and r["status"] < 400 and rx.match(r["target"]) for r in self.rows)

    def __str__(self) -> str:
        n = self.counts
        left = ", ".join(f"{v} {k}" for k, v in n.items() if k not in ("equal", "different"))
        return f"{n.get('equal', 0) + n.get('different', 0)} of {len(self.rows)} requests compared in full" + (f"; {left}" if left else "")

