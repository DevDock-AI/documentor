"""Postman collection, environment template and import guide, derived from the verified specification."""
from __future__ import annotations

import json
import re

from ..spec import METHODS, _deref, effective, response_schema
from ..trace import sha


def example(spec: dict, s: dict | None, depth: int = 0):
    s = s or {}
    if "$ref" in s:
        return example(spec, _deref(spec, s["$ref"]), depth)
    for k in ("example", "default"):
        if k in s:
            return s[k]
    if s.get("enum"):
        return s["enum"][0]
    for k in ("anyOf", "oneOf"):
        if s.get(k):
            return example(spec, s[k][0], depth)
    t = s.get("type")
    t = t[0] if isinstance(t, list) else t
    props, _ = effective(spec, s)
    if props:
        return {k: example(spec, v, depth + 1) for k, v in props.items()} if depth < 4 else {}
    if t == "array":
        return [example(spec, s.get("items"), depth + 1)] if depth < 4 else []
    return {"integer": s.get("minimum", 1), "number": s.get("minimum", 1), "boolean": True, "object": {}}.get(t, "string")


def security(spec: dict) -> dict[str, dict]:
    return spec.get("securityDefinitions") or spec.get("components", {}).get("securitySchemes") or {}


def auth(scheme: dict) -> dict | None:
    if scheme.get("type") == "http" and scheme.get("scheme") == "bearer" or scheme.get("type") == "oauth2":
        return {"type": "bearer", "bearer": [{"key": "token", "value": "{{token}}", "type": "string"}]}
    if scheme.get("type") == "basic" or scheme.get("scheme") == "basic":
        return {"type": "basic", "basic": [{"key": "username", "value": "{{username}}"}, {"key": "password", "value": "{{password}}"}]}
    if scheme.get("type") == "apiKey":
        return {"type": "apikey", "apikey": [{"key": "key", "value": scheme["name"]}, {"key": "value", "value": "{{apiKey}}"}, {"key": "in", "value": scheme["in"]}]}
    return None


def tests(status: int, keys: list[str]) -> list[dict]:
    js = [f"pm.test('status is {status}', () => pm.response.to.have.status({status}));"]
    if keys:
        js.append(f"pm.test('required fields are present', () => {{ const b = pm.response.json(); {json.dumps(keys)}.forEach(k => pm.expect(b).to.have.property(k)); }});")
    return [{"listen": "test", "script": {"type": "text/javascript", "exec": js}}]


def render(spec: dict, base: str, title: str, endpoints: dict, prober, mode: str) -> dict[str, bytes]:
    folders: dict[str, list] = {}
    schemes = security(spec) if mode != "off" else {}
    variables = {"baseUrl": "http://127.0.0.1:8080"}
    server = (spec.get("servers") or [{}])[0].get("url", "")
    if server:
        variables["baseUrl"] = server if server.startswith("http") else variables["baseUrl"] + server
    unsupported = [n for n, s in schemes.items() if not auth(s)]
    for path, ops in spec["paths"].items():
        for m, op in ops.items():
            if m not in METHODS:
                continue
            e = endpoints.get(f"{m.upper()} {path}", {})
            params = [_deref(spec, p["$ref"]) if "$ref" in p else p for p in [*ops.get("parameters", []), *op.get("parameters", [])]]
            samples = {s["name"]: s["value"] for s in e.get("samples", [])}
            value = lambda p: str(samples.get(p["name"], example(spec, p.get("schema") or p)))  # noqa: E731
            url = {"raw": "{{baseUrl}}" + re.sub(r"\{(\w+)\}", r":\1", path), "host": ["{{baseUrl}}"], "path": [re.sub(r"^\{(\w+)\}$", r":\1", s) for s in path.strip("/").split("/")],
                   "variable": [{"key": p["name"], "value": value(p), "description": p.get("description", "")} for p in params if p["in"] == "path"],
                   "query": [{"key": p["name"], "value": value(p), "description": p.get("description", ""), "disabled": not p.get("required", False)} for p in params if p["in"] == "query"]}
            req = {"method": m.upper(), "url": url, "description": op.get("description", ""), "header": [{"key": "Accept", "value": "application/json"}] + [{"key": p["name"], "value": value(p), "disabled": not p.get("required", False)} for p in params if p["in"] == "header"]}
            body = next((p.get("schema") for p in params if p["in"] == "body"), None) or next((c.get("schema") for c in (op.get("requestBody") or {}).get("content", {}).values()), None)
            if body:
                req["body"] = {"mode": "raw", "raw": json.dumps(example(spec, body), indent=2, ensure_ascii=False), "options": {"raw": {"language": "json"}}}
            used = [n for x in (op.get("security") if op.get("security") is not None else spec.get("security") or []) for n in x]
            a = next((auth(schemes[n]) for n in used if n in schemes and auth(schemes[n])), None)
            if a:
                req["auth"] = a
                variables |= {v["value"][2:-2]: "" for v in a[a["type"]] if str(v["value"]).startswith("{{")}
            name = op.get("summary") or op.get("operationId") or f"{m.upper()} {path}"
            ok = next((int(c) for c in op.get("responses", {}) if c.isdigit() and int(c) < 400), None)
            schema = response_schema(op, ok) if ok else None
            items = [{"id": sha(f"{m} {path}")[:32], "name": name, "request": req, "event": tests(ok, sorted(effective(spec, schema)[1]) if schema else []) if ok else [], "response": []}]
            if prober:  # one real failure, so error handling can be tried at once
                for t in (e.get("probe") or {}).get("targets", []):
                    o = prober.seen.get(("GET", t))
                    if o and 400 <= o["status"] < 500 and m == "get":
                        p, _, q = t.partition("?")
                        u = {"raw": "{{baseUrl}}" + t, "host": ["{{baseUrl}}"], "path": p.strip("/").split("/")} | ({"query": [dict(zip(("key", "value"), x.split("=", 1))) for x in q.split("&")]} if q else {})
                        items.append({"id": sha(f"{m} {t}")[:32], "name": f"{name} ({o['status']})", "request": {"method": "GET", "header": [], "url": u}, "event": tests(o["status"], []), "response": []})
                        break
            tag = (op.get("tags") or [next((s for s in path.split("/") if s and not s.startswith("{") and not re.fullmatch(r"v\d+", s)), "root")])[0]
            folders.setdefault(tag, []).extend(items)
    col = {"info": {"_postman_id": sha(title)[:32], "name": title, "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json"}, "item": [{"name": t, "item": i} for t, i in sorted(folders.items())], "variable": []}
    env = {"id": sha(title + "env")[:32], "name": f"{title} local", "values": [{"key": k, "value": v, "enabled": True, "type": "default" if k == "baseUrl" else "secret"} for k, v in variables.items()], "_postman_variable_scope": "environment"}
    guide = ["# Postman", "", "1. In Postman choose Import and select `collection.json` and `environment.json`.", f"2. Select the environment \"{env['name']}\" and set `baseUrl` to the running service.", "3. Send a request. Optional query parameters are included but switched off.", "",
             "Each request checks the documented status and the required fields. From the command line: `npx newman run collection.json -e environment.json`.", ""]
    guide.append("The specification declares no authentication, so the collection contains none." if not schemes else "Fill in the secret variables of the environment yourself: " + ", ".join(f"`{k}`" for k in variables if k != "baseUrl") + ". They are empty on purpose; never commit values." if len(variables) > 1 else "The specification declares security schemes, but no operation uses one that can be set up automatically.")
    if unsupported:
        guide.append(f"Set up by hand: {', '.join(unsupported)}.")
    dump = lambda v: (json.dumps(v, indent=1, ensure_ascii=False) + "\n").encode()  # noqa: E731
    return {f"{base}/collection.json": dump(col), f"{base}/environment.json": dump(env), f"{base}/README.md": ("\n".join(guide) + "\n").encode()}
