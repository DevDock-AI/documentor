"""Deterministic grounding: model claims are accepted only if the source shown to the model supports them."""
from __future__ import annotations

import re
from http import HTTPStatus

from .index import Index
from .probe import num

NUM = re.compile(r"(?<![\w.])\d[\d_,]*(?:\.\d+)?(?![\w])")
NOISE_HEADERS = {"accept", "content-type", "authorization", "user-agent"}
META = re.compile(r"\b(the|this|supplied|provided|given|shown) (material|excerpt|snippet)s?\b|\bnot (shown|visible) (in|here)\b|\b(supplied|provided) (code|source|files)\b|<previous>", re.I)


def squash(s: str) -> str:
    return re.sub(r"\s+", "", s)


def one_line(s: str, limit: int = 400) -> str:
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= limit else s[: limit - 3].rsplit(" ", 1)[0] + "..."


def plain(v):
    """Remove sentences in which a model talks about its input instead of the project."""
    if isinstance(v, str):
        if not META.search(v):
            return v
        return " ".join(s for s in re.split(r"(?<=[.!?])\s+", v) if not META.search(s)).strip()
    if isinstance(v, list):
        return [plain(x) for x in v]
    return {k: (x if k == "quote" else plain(x)) for k, x in v.items()} if isinstance(v, dict) else v


def numbers(s: str) -> set[str]:
    return {re.sub(r"[_,]", "", n).rstrip(".") for n in NUM.findall(s)}


def quoted(quote: str, material: str) -> bool:
    q = squash(quote.strip().strip("`"))
    return len(q) >= 3 and q in squash(material)


def number_ok(n: str, material_numbers: set[str]) -> bool:
    if n in material_numbers or n in ("0", "1", "2"):
        return True
    try:
        v = float(n)
    except ValueError:
        return False
    return any(_f(m) == v for m in material_numbers)


def _f(m: str) -> float | None:
    try:
        return float(m)
    except ValueError:
        return None


def status_named(status: int, text: str) -> bool:
    try:
        phrase = re.sub(r"[^a-z]", "", HTTPStatus(status).phrase.lower())
    except ValueError:
        phrase = "\0"
    return str(status) in text or phrase in re.sub(r"[^a-z]", "", text.lower())


def merge_endpoint(route: dict, static: dict, ans: dict, types: dict) -> dict:
    """Combine verified model claims with static facts; static facts win on names, types and shapes."""
    e = {k: route[k] for k in ("method", "path", "raw", "handler", "literal", "file", "stmt_start", "framework")}
    e.update(auth=ans.get("auth", "").strip(), summary=one_line(ans["summary"], 120).rstrip("."), description=ans["description"].strip(), tag=ans["tag"].strip(), flow=ans["flow"], samples=ans["samples"])
    e["params"] = sorted(ans["params"], key=lambda x: ("path", "query", "header", "form").index(x["in"]))
    by_status: dict[int, dict] = {}
    for r in ans["responses"]:
        by_status[r["status"]] = {"status": r["status"], "description": r["description"], "codes": r["codes"], "fields": r["fields"], "type_id": "", "swag_id": "", "list": False, "plain": False}
    for r in static.get("responses", []):
        t = by_status.get(r["status"])
        if t is None:
            continue
        if r.get("type_id") and not t["type_id"]:
            t.update(type_id=r["type_id"], swag_id=r["swag_id"], list=bool(r.get("list")))
        t["plain"] = t["plain"] or bool(r.get("plain"))
        if not t["type_id"] and r.get("keys") and not t["fields"]:
            t["fields"] = [{"name": k, "type": "object"} for k in r["keys"]]
    for t in by_status.values():
        if t["type_id"]:
            t["plain"], t["fields"] = False, []
    e["responses"] = [by_status[s] for s in sorted(by_status)]
    e["body_type"], e["body_swag"] = static.get("body_type") or "", static.get("body_swag") or ""
    e["variants"] = {}
    for r in e["responses"]:
        for f in types.get(r["type_id"], {}).get("fields", []):
            if f.get("variants"):
                e["variants"][f["json"]] = {types[v]["swag_id"]: [x["json"] for x in types[v]["fields"]] for v in f["variants"] if v in types}
    return e


def check_endpoint(p: Index, routes: list[dict], static: dict, ans: dict, material: str) -> tuple[list[str], dict]:
    """Every parameter, value and status must be backed by the scanner or by a verbatim quote."""
    ans = plain(ans)
    problems, nums = [], numbers(material)
    if len(ans["description"]) > 750:
        problems.append(f"the description has {len(ans['description'])} characters; the limit is 600")
    path_names = set(re.findall(r"\{(\w+)\}", routes[0]["path"]))
    known = {(q["name"], q["in"]): q for q in static.get("params", []) if not (q["in"] == "header" and q["name"].lower() in NOISE_HEADERS)}
    names = {n for n, _ in known} | path_names
    params, seen = [], set()
    for q in ans["params"]:
        q = {**q}
        if q["in"] == "header" and q["name"].lower() in NOISE_HEADERS:
            continue
        if q["name"] in path_names:
            q["in"], q["required"], q["default"] = "path", True, None
        if (q["name"], q["in"]) in seen:
            continue
        bad = []
        if q["in"] == "path" and q["name"] not in path_names:
            bad.append("is not in the route path")
        elif q["name"] not in names:
            if static.get("body_type") and q["in"] == "form":
                continue  # the body type already describes it
            if not (quoted(q["quote"], material) and q["name"] in q["quote"]):
                bad.append("is not read by the handler (no static fact and no quote containing its name)")
        for v in [*q["enum"], *([q["default"]] if q["default"] not in (None, "") else [])]:
            if re.fullmatch(r"[A-Za-z_]\w*(\.[A-Za-z_]\w*)+", v) and v == q["default"]:
                bad.append(f"default `{v}` is a name in the code; give its value, or none if the material does not show it")
                q["default"] = None
            elif v not in material and v.lower() not in material.lower() and not (re.fullmatch(r"[1-5]\d\d", v) and status_named(int(v), material)):
                bad.append(f"value `{v}` does not occur in the material")
        for k in ("minimum", "maximum"):
            if q[k] is not None and not number_ok(f"{num(q[k])}", nums):
                bad.append(f"{k} {num(q[k])} does not occur in the material")
        st = known.get((q["name"], q["in"]))
        if st and st.get("default") not in (None, "") and q["default"] is not None and q["default"] != st["default"]:
            bad.append(f"default is `{st['default']}` in the code, not `{q['default']}`")
        if bad:
            problems.append(f"parameter `{q['name']}` " + "; ".join(bad))
            if any("not in the route" in b or "not read" in b for b in bad):
                continue
            q["enum"] = [v for v in q["enum"] if v.lower() in material.lower()]
            q["default"] = st.get("default") if st else None
            for k in ("minimum", "maximum"):
                if q[k] is not None and not number_ok(f"{num(q[k])}", nums):
                    q[k] = None
        seen.add((q["name"], q["in"]))
        params.append(q)
    have = {q["name"] for q in params}
    for n in sorted(path_names - have):
        problems.append(f"path parameter `{n}` is missing")
        params.append(_bare(n, "path", True, None, f"Path segment `{n}`."))
    for (n, where), q in known.items():
        if n not in have and n not in path_names and where != "path":
            problems.append(f"{where} parameter `{n}` is read by the code but missing from the answer")
            params.append(_bare(n, where, "required" in (q.get("rules") or ""), q.get("default"), f"Read by `{q['source'].split('#')[-1]}`." + (f" Validation: `{q['rules']}`." if q.get("rules") else "")))
    responses, statuses = [], set()
    static_status = {r["status"] for r in static.get("responses", [])}
    for r in ans["responses"]:
        if r["status"] in statuses:
            problems.append(f"status {r['status']} is listed twice; merge the causes")
            continue
        if r["status"] not in static_status and not (status_named(r["status"], material) or r["status"] == 200 or (r["status"] == 422 and any(q.get("rules") for q in static.get("params", [])))):
            problems.append(f"status {r['status']} does not occur in the handler")
            continue
        r = {**r, "codes": [c for c in r["codes"] if c in material], "fields": [f for f in r["fields"] if f["name"] in material]}
        statuses.add(r["status"])
        responses.append(r)
    for r in static.get("responses", []):
        code = next((s for s in r.get("strings") or [] if re.fullmatch(r"[a-z][a-z0-9]*([_.-][a-z0-9]+)+|[A-Z][A-Z0-9_]{3,}", s)), None)
        hit = next((x for x in responses if x["status"] == r["status"]), None)
        if hit is None:
            problems.append(f"status {r['status']} is returned by the code but missing from the answer")
            responses.append({"status": r["status"], "description": one_line("; ".join(r.get("strings") or [])) or _phrase(r["status"]), "codes": [code] if code else [], "fields": [], "quote": ""})
        elif code and code not in hit["codes"]:
            problems.append(f"error code `{code}` (status {r['status']}) is missing from codes")
            hit["codes"].append(code)
    if not any(r["status"] < 400 for r in responses) and not (static_status and min(static_status) >= 400):  # some routes only refuse
        problems.append("no success response is described")
        responses.append({"status": 200, "description": "Success.", "codes": [], "fields": [], "quote": ""})
    flow = []
    for f in ans["flow"]:
        sid = p.resolve(f["symbol"])
        if sid:
            flow.append({"step": f["step"], "symbol": sid})
    samples = [s for s in ans["samples"] if s["name"] in {q["name"] for q in params}]
    return problems, {**ans, "params": params, "responses": responses, "flow": flow, "samples": samples}


def _bare(n, where, req, default, desc) -> dict:
    return {"name": n, "in": where, "type": "string", "required": req, "default": default, "enum": [], "minimum": None, "maximum": None, "description": desc, "quote": ""}


def _phrase(s: int) -> str:
    try:
        return HTTPStatus(s).phrase + "."
    except ValueError:
        return f"Status {s}."




CODE = re.compile(r"`([^`\n]+)`")
URL = re.compile(r"https?://[^\s)>\]`\"']+")
COMMON = {"curl", "git", "go", "make", "docker", "php", "composer", "cd", "localhost", "http", "https", "json", "true", "false", "null", "get", "post", "put", "patch", "delete", "head"}


def lint(text: str, material: str) -> list[dict]:
    """Every literal a section states must come from what its writer was shown. Each finding names the literal."""
    if "os.Interrupt" in material:
        material += " SIGINT"  # the same signal under its system name
    out, low, nums = [], material.lower(), numbers(material)
    double = re.findall(r"(?<!`)``(?!`)(.+?)(?<!`)``(?!`)", text)  # code that contains a backtick itself
    for span in dict.fromkeys([*double, *CODE.findall(re.sub(r"(?<!`)``(?!`).+?(?<!`)``(?!`)", "", text))]):
        if squash(span).lower() in squash(low):
            continue
        missing = [w for w in re.findall(r"[A-Za-z_][\w-]*", span) if len(w) > 2 and w.lower() not in low and w.lower() not in COMMON]
        if missing and span != span.strip() and f"`{span}`" in text:  # prose between two code spans, so one of them contains a backtick
            out.append({"literal": span, "problem": f"the backticks around \"{span.strip()}\" do not pair up. Code that contains a backtick, such as a struct tag, must stand between double backticks or be left out"})
        elif missing:
            out.append({"literal": span, "problem": f"`{span}` is not in the material ({', '.join(missing[:3])})"})
    prose = re.sub(r"^\s*\d+\.\s", "", re.sub(r"\]\([^)]*\)", "]", text), flags=re.M)
    for n in sorted(numbers(prose)):
        if not number_ok(n, nums) and not (re.fullmatch(r"[1-5]\d\d", n) and status_named(int(n), material)):
            out.append({"literal": n, "problem": f"the number {n} is not in the material"})
    for u in URL.findall(text):
        if u.rstrip(".,") not in material and not re.match(r"https?://(localhost|127\.0\.0\.1)", u):
            out.append({"literal": u, "problem": f"the URL {u} is not in the material"})
    for c in re.findall(r"curl [^'\"\n`]*\?[^'\"\s`]*&\S*", text):
        out.append({"literal": c, "problem": f"`{c}` is cut at & by the shell; put the URL in single quotes"})
    m = META.search(prose)
    if m:
        out.append({"literal": m[0], "problem": f"talks about its input: \"{m[0]}\"; describe the project instead"})
    return out


def check_section(p: Index, ans: dict, material: str) -> tuple[list[dict], dict]:
    """Findings, and the answer with resolved symbols."""
    found, claims = lint(ans["markdown"], material), []
    for c in ans["claims"]:
        bad = []
        sid = p.resolve(c["symbol"])
        if not sid:
            bad.append(f"symbol `{c['symbol']}` does not exist")
        if not quoted(c["quote"], material):
            bad.append("its quote is not a verbatim piece of the material")
        bad += [x["problem"] for x in lint(c["statement"], material)]
        if bad:
            found.append({"literal": c["statement"], "problem": f"claim \"{one_line(c['title'], 80)}\": " + "; ".join(bad)})
        claims.append({**c, "symbol": sid or c["symbol"]})
    if len(ans["markdown"].strip()) < 60:
        found.append({"literal": "", "problem": "the section is empty or too short"})
    return found, {**ans, "markdown": demote(ans["markdown"].strip()), "claims": claims}


def renumber(lines: list[str]) -> list[str]:
    """Close the holes that removed items leave in numbered lists."""
    out, n, fence = [], {}, False
    for line in lines:
        fence ^= line.lstrip().startswith("```")
        m = None if fence else re.match(r"(\s*)(\d+)\.(\s)", line)
        if m:
            depth = len(m[1])
            n = {k: v for k, v in n.items() if k <= depth}
            n[depth] = n[depth] + 1 if depth in n and m[2] != "1" else 1
            line = f"{m[1]}{n[depth]}.{line[m.end(2) + 1:]}"
        elif line.strip() and not line[0].isspace() and not fence:
            n = {}
        out.append(line)
    return out


def drop(ans: dict, literals: list[str]) -> dict:
    """Last resort: remove the lines and claims that could not be proven. Nothing unproven is published."""
    lits = [squash(x) for x in literals if x]
    hit = lambda s: any(x in squash(s) for x in lits)  # noqa: E731
    lines, fence, block = [], False, []
    for line in ans["markdown"].split("\n"):  # a code block is removed as a whole
        if line.lstrip().startswith("```"):
            block.append(line)
            if fence and not hit("\n".join(block)):
                lines += block
            if fence:
                block = []
            fence = not fence
        elif fence:
            block.append(line)
        elif not hit(line):
            lines.append(line)
        elif not line.lstrip().startswith(("#", "|")):
            indent = re.match(r"\s*(?:[-*]|\d+\.)?\s*", line)[0]
            kept = " ".join(s for s in re.split(r"(?<=[.!?])\s+(?=[A-Z`])", line[len(indent):]) if not hit(s))
            if kept and kept != line[len(indent):]:
                lines.append(indent + kept)
    return {**ans, "markdown": re.sub(r"\n{3,}", "\n\n", "\n".join(renumber(lines))).strip(), "claims": [c for c in ans["claims"] if not hit(c["statement"]) and not hit(c["title"])]}


def demote(text: str) -> str:
    """Section headings start at level 3; code blocks are left alone."""
    out, fence = [], False
    for line in text.split("\n"):
        fence ^= line.lstrip().startswith("```")
        out.append(re.sub(r"^#{1,2} ", "### ", line) if not fence else line)
    return "\n".join(out)
