"""Applying annotations and checking the generated OpenAPI file against facts and observations."""
from __future__ import annotations

import copy
import re
from collections import defaultdict
from pathlib import Path

import jsonschema

from .adapters.base import Adapter, Insertion
from .probe import chosen, parsed


METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


def apply(root: Path, insertions: list[Insertion]) -> dict[str, list[str]]:
    """Insert comment blocks; returns the exact text added per file so it can be removed again."""
    by_file: dict[str, list[Insertion]] = defaultdict(list)
    for i in insertions:
        by_file[i.file].append(i)
    blocks = {}
    for f, items in sorted(by_file.items()):
        data = (root / f).read_bytes()
        for i in sorted(items, key=lambda x: -x.offset):
            data = data[: i.offset] + i.text.encode() + data[i.offset:]
        (root / f).write_bytes(data)
        blocks[f] = [i.text for i in sorted(items, key=lambda x: x.offset)]
    return blocks


def operation(spec: dict, e: dict) -> dict | None:
    m = "get" if e["method"] == "ANY" else e["method"].lower()
    return spec.get("paths", {}).get(e["path"], {}).get(m)


def _params(op: dict) -> dict[tuple[str, str], dict]:
    out = {}
    for p in op.get("parameters", []):
        where = "form" if p["in"] == "formData" else p["in"]
        out[(p["name"], where)] = {**p, **p.get("schema", {})}
    for c in op.get("requestBody", {}).get("content", {}).values():
        for n, s in c.get("schema", {}).get("properties", {}).items():
            out[(n, "form")] = s
    return out


def response_schema(op: dict, status: int) -> dict | None:
    r = op.get("responses", {}).get(str(status))
    if r is None:
        return None
    if "content" in r:
        return next(iter(r["content"].values()), {}).get("schema")
    return r.get("schema")


def against_facts(spec: dict, endpoints: list[dict], owned: set[tuple[str, str]], adapter: Adapter) -> list[str]:
    """The spec must say what the facts say, nothing more and nothing less."""
    bad = []
    for e in endpoints:
        if (e["method"], e["path"]) not in owned:
            continue
        at, op = f"{e['method']} {e['path']}", operation(spec, e)
        if not op:
            bad.append(f"{at}: missing from the spec")
            continue
        have = _params(op)
        want = {(p["name"], p["in"]): p for p in e["params"]}
        if adapter.name == "php" and e["method"] in ("GET", "HEAD", "ANY"):
            want = {k: v for k, v in want.items() if k[1] != "form"}
        have = {k: v for k, v in have.items() if k[1] != "body" and not (k[1] == "form" and k not in want and e.get("body_type"))}
        for k in want.keys() - have.keys():
            bad.append(f"{at}: parameter {k[0]} ({k[1]}) is missing from the spec")
        for k in have.keys() - want.keys():
            bad.append(f"{at}: the spec invents parameter {k[0]} ({k[1]})")
        for k in want.keys() & have.keys():
            w, h = want[k], have[k]
            if w["default"] not in (None, "") and w["in"] != "path" and "default" in h and str(h["default"]).lower() != w["default"].lower() and not _same(h["default"], w["default"]):
                bad.append(f"{at}: {k[0]} default is {h['default']!r} in the spec, {w['default']!r} in the facts")
            if h.get("enum") and [str(x) for x in h["enum"]] != w["enum"]:
                bad.append(f"{at}: {k[0]} enum differs")
            for b in ("minimum", "maximum"):
                if w["type"] in ("integer", "number") and w[b] != h.get(b):
                    bad.append(f"{at}: {k[0]} {b} is {h.get(b)} in the spec, {w[b]} in the facts")
        codes = {int(c) for c in op.get("responses", {}) if c.isdigit()}
        facts = {r["status"] for r in e["responses"]}
        if codes != facts:
            bad.append(f"{at}: the spec lists statuses {sorted(codes)}, the facts {sorted(facts)}")
    return bad


def _same(a, b) -> bool:
    try:
        return float(a) == float(b)
    except (TypeError, ValueError):
        return False


def valid(spec: dict) -> list[str]:
    """Structural validity: version, info, resolvable references, complete operations."""
    bad = []
    if not (spec.get("swagger") == "2.0" or str(spec.get("openapi", "")).startswith("3.")):
        bad.append("no supported version field")
    if not spec.get("info", {}).get("title"):
        bad.append("info.title is missing")

    def walk(v, at):
        if isinstance(v, dict):
            if isinstance(v.get("$ref"), str) and _deref(spec, v["$ref"]) is None:
                bad.append(f"{at}: unresolved reference {v['$ref']}")
            for k, x in v.items():
                walk(x, f"{at}/{k}")
        elif isinstance(v, list):
            for i, x in enumerate(v):
                walk(x, f"{at}/{i}")

    walk(spec, "#")
    for path, ops in spec.get("paths", {}).items():
        for m, op in ops.items():
            if m in ("get", "post", "put", "patch", "delete", "head", "options") and isinstance(op, dict):
                if not op.get("responses"):
                    bad.append(f"{m} {path}: no responses")
                names = {p["name"] for p in op.get("parameters", []) if p.get("in") == "path"}
                missing = set(re.findall(r"\{(\w+)\}", path)) - names
                if missing:
                    bad.append(f"{m} {path}: path parameter(s) {sorted(missing)} undeclared")
    return bad


def _deref(spec: dict, ref: str):
    cur = spec
    for part in ref.removeprefix("#/").split("/"):
        cur = cur.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(cur, dict) else None
    return cur


def _known_keys(spec: dict, s: dict) -> set[str] | None:
    """Property names a schema allows, or None when it is open."""
    if "$ref" in s:
        return _known_keys(spec, _deref(spec, s["$ref"]) or {})
    if "allOf" in s:
        out = set()
        for x in s["allOf"]:
            k = _known_keys(spec, x)
            if k is None:
                return None
            out |= k
        return out
    return set(s["properties"]) if s.get("properties") else None


def against_observations(spec: dict, endpoints: list[dict], seen: dict) -> list[str]:
    """Every JSON answer the service really gave must fit the schema published for it."""
    bad = []
    for e in endpoints:
        op = operation(spec, e)
        if not op or not e.get("probe", {}).get("probed"):
            continue
        for t in e["probe"]["targets"]:
            o = seen.get(("GET", t))
            if not o or (chosen(o) and str(o["status"]) not in op.get("responses", {})):
                continue
            at = f"{e['method']} {e['path']}: GET {t} ({o['status']})"
            if str(o["status"]) not in op.get("responses", {}):
                bad.append(f"{at}: status is not documented for {e['path']}")
                continue
            schema, body = response_schema(op, o["status"]), parsed(o)
            if schema is None or body is None:
                continue
            full = {**{k: copy.deepcopy(v) for k, v in spec.items() if k in ("definitions", "components")}, "allOf": [schema]}
            errs = [x for x in jsonschema.Draft4Validator(full).iter_errors(body) if x.instance is not None]
            if errs:
                bad.append(f"{at}: {'/'.join(map(str, errs[0].absolute_path))} {errs[0].message[:160]}")
            keys = _known_keys(spec, schema)
            if isinstance(body, dict) and keys is not None and set(body) - keys:
                bad.append(f"{at}: fields {sorted(set(body) - keys)} are missing from the schema")
    return list(dict.fromkeys(bad))


def effective(spec: dict, s: dict) -> tuple[dict, set[str]]:
    """Properties and required names of a schema after resolving references and allOf."""
    if "$ref" in s:
        return effective(spec, _deref(spec, s["$ref"]) or {})
    props, req = dict(s.get("properties", {})), set(s["required"]) if isinstance(s.get("required"), list) else set()
    for x in s.get("allOf", []):
        p, r = effective(spec, x)
        props |= p
        req |= r
    return props, req


def fields(spec: dict, endpoints: list[dict], types: dict) -> list[str]:
    """Response schemas must list exactly the wire fields of the Go type, with the right ones optional, at every depth."""
    bad = []

    def walk(at: str, s: dict, tid: str, seen: tuple):
        t = types.get(tid)
        if not t or tid in seen:
            return
        props, req = effective(spec, s)
        if s.get("type") == "array" and not props:
            return walk(at, s.get("items", {}), tid, seen)
        want = {f["json"]: f for f in t["fields"]}
        if set(props) != set(want):
            bad.append(f"{at}: schema fields differ from {t['name']}: missing {sorted(set(want) - set(props))}, invented {sorted(set(props) - set(want))}")
        if spec.get("swagger") and req and req != {k for k, f in want.items() if not f["optional"]}:
            bad.append(f"{at}: required fields of {t['name']} are {sorted(req)}")
        for k, f in want.items():
            if f.get("type_id") and k in props:
                sub = props[k]
                walk(at, sub.get("items", sub) if f.get("list") else sub, f["type_id"], (*seen, tid))

    for e in endpoints:
        op = operation(spec, e)
        for r in e["responses"]:
            s = response_schema(op, r["status"]) if op else None
            if s and r.get("type_id"):
                walk(f"{e['method']} {e['path']}", s, r["type_id"], ())
    return list(dict.fromkeys(bad))
