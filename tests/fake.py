"""A scripted model: correct answers read from the prompt, plus optional lies to prove that the checks catch them."""
import json
import re
import threading

from documentor import prompts as P
from documentor.providers import Reply

NAMES = {P.TRIAGE: "triage", P.CONTRACT: "contract", P.SECTION: "section", P.REVIEW: "review", P.DEEP: "deep", P.SPEC_CHOICE: "spec_choice", P.ROUTES: "routes"}


def part(prompt, tag):
    m = re.search(rf"<{tag}>\n(.*?)\n</{tag}>", prompt, re.S)
    return m[1] if m else ""


class Fake:
    def __init__(self, **lies):
        self.lies, self.calls, self.lock = lies, [], threading.Lock()

    def __call__(self, cfg, q, timeout):
        role = NAMES[q.system]
        with self.lock:
            self.calls.append((role, q.model, q.prompt))
        data = getattr(self, role)(q.prompt)
        if role in self.lies:
            data = self.lies[role](data, q.prompt) or data
        return Reply(data, {"input": 100, "cache_read": 0, "cache_write": 0, "output": 10}, 0.001, "fake", q.model)

    def roles(self):
        return [r for r, _, _ in self.calls]

    def triage(self, p):
        return {"architecture": [], "rules": [], "modules": []}

    def spec_choice(self, p):
        return {"choice": "standalone", "reason": "front controller"}

    def routes(self, p):
        places = json.loads(part(p, "places") or "[]")
        at = next((s["id"] for s in places if "/quote" in s["text"]), 0)
        found = [{"place": at, "method": "GET", "path": "/quote", "handler": "QuoteController::show", "file": "public/index.php", "quotes": ["$path === '/quote'"]}] if "$path === '/quote'" in p else []
        return {"routes": [*found, {"place": 0, "method": "GET", "path": "/invented", "handler": "QuoteController::show", "file": "public/index.php", "quotes": ["$path === '/invented'"]}], "not_routes": []}

    def review(self, p):
        return {"statements": [], "findings": []}

    def deep(self, p):
        return {"decisions": []}

    def section(self, p):
        return {"markdown": "This section explains the project in plain words, so that a new colleague can start to work on it.", "claims": [], "need_symbols": [], "need_requests": []}

    def contract(self, p):
        st = json.loads(part(p, "static_facts"))
        params = []
        for q in st.get("params", []):
            n = q["name"] == "qty"
            params.append({"name": q["name"], "in": q["in"], "type": "integer" if n else "string", "required": q["in"] == "path", "default": "1" if n else None, "enum": [],
                           "minimum": 1 if n else None, "maximum": 10 if n else None, "description": "An input.", "quote": ""})
        rs = {r["status"]: {"status": r["status"], "description": "As coded.", "codes": [s for s in r.get("strings") or [] if "_" in s], "fields": [{"name": k, "type": "string"} for k in r.get("keys") or []], "quote": ""} for r in st.get("responses", [])}
        if "http_response_code(422)" in p:
            rs[422] = {"status": 422, "description": "Bad quantity.", "codes": ["invalid_qty"], "fields": [], "quote": "http_response_code(422)"}
            rs[200] = {"status": 200, "description": "The quote.", "codes": [], "fields": [], "quote": ""}
        return {"summary": "Returns data", "description": "Returns the data of the shop.", "tag": "shop", "auth": "", "params": params, "responses": list(rs.values()), "flow": [],
                "samples": [{"name": "sku", "value": "a1"}], "need_symbols": []}
