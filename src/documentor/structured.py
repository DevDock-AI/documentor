"""JSON answers from OpenAI-compatible servers: one place that asks for them, reads them and decides what to change after a failure.

Some servers do not steer the model while it writes. They check the finished answer against the schema and, if it does not fit,
send HTTP 502 `structured_output_failed` and no answer. So the request explains the shape in words too, and a failed one is
repeated with the reason. llm.py sends every repetition, so each passes the same limits and appears in the trace.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass, field, replace

REASONING = {"": 4096, "none": 0, "minimal": 1024, "low": 2048, "medium": 4096, "high": 8192, "xhigh": 16384, "max": 16384}  # tokens; they count against the output limit
ANSWER, MOST = 12288, 65536  # the largest answer seen is about 10,500 tokens with its reasoning
OPTIONAL = {"not_routes", "need_symbols", "need_requests", "claims", "codes", "fields", "flow", "samples", "enum"}  # lists that may be left out: that means empty


@dataclass
class Request:
    model: str
    system: str
    prompt: str
    schema: dict
    effort: str = ""
    max_output: int = 16384  # limit that the API providers enforce; the CLIs have none
    note: str = ""           # why the previous answer was rejected
    free: bool = False       # last resort: no response_format, only the words

    @property
    def text(self) -> str:
        return self.prompt + (f"\n\n{self.note}" if self.note else "")


@dataclass
class Reply:
    data: dict
    usage: dict = field(default_factory=dict)  # input, cache_read, cache_write, output; never overlapping
    cost: float | None = None
    basis: str = ""
    resolved: str = ""
    request_id: str = ""
    tools: list[str] = field(default_factory=list)


class CallError(Exception):
    """kind: 'answer' for an answer of the wrong shape, 'cut' for one that hit the output limit, 'gateway' for a 5xx without a reason, else ''."""

    def __init__(self, msg: str, retry: bool = False, reply: Reply | None = None, kind: str = ""):
        super().__init__(msg)
        self.retry, self.reply, self.kind = retry or bool(kind), reply, kind


def output_limit(effort: str) -> int:
    return max(16384, REASONING.get(effort, 4096) + ANSWER)


# Request -----------------------------------------------------------------------------------------

def example(s: dict):
    """The shape of an answer, with words in place of values."""
    t = s.get("type")
    t = t[0] if isinstance(t, list) else t
    if "enum" in s:
        return s["enum"][0]
    if t == "object":
        return {k: example(v) for k, v in s.get("properties", {}).items()}
    return {"array": lambda: [example(s["items"])], "string": lambda: "text", "integer": lambda: 1, "number": lambda: 1, "boolean": lambda: True}.get(t, lambda: None)()


def allowed(s: dict, name: str = "") -> list[str]:
    out = [f"{name}: {', '.join(json.dumps(v) for v in s['enum'])}"] if "enum" in s else []
    for k, v in s.get("properties", {}).items():
        out += allowed(v, k)
    return list(dict.fromkeys(out + (allowed(s["items"], name) if "items" in s else [])))


def instructions(schema: dict) -> str:
    values = allowed(schema)
    return ("\nReply with only one JSON object: double quotes, no text before or after it, no code fence. Always include all fields; use an empty list or null when there is nothing."
            "\nIts shape, with placeholders instead of values (an empty list is fine where nothing applies):\n" + json.dumps(example(schema))
            + ("\nThese fields take only the listed values, spelled exactly so:\n- " + "\n- ".join(values) if values else "")
            + "\nThe full schema:\n" + json.dumps(schema))


def relaxed(schema: dict) -> dict:
    """The schema a checking server gets: what normalise() can fill in is not required."""
    s = copy.deepcopy(schema)

    def walk(x: dict) -> None:
        for k, v in x.get("properties", {}).items():
            walk(v)
            if fillable(k, v):
                x["required"] = [n for n in x.get("required", []) if n != k]
        if "items" in x:
            walk(x["items"])
    walk(s)
    return s


def response_format(q: Request, official: bool) -> dict:
    """OpenAI itself steers the output and wants every field required; other servers may only check it afterwards."""
    return {"type": "json_schema", "name": "answer", "strict": official, "schema": q.schema if official else relaxed(q.schema)}


# Answer ------------------------------------------------------------------------------------------

def fillable(name: str, s: dict) -> bool:
    return isinstance(s.get("type"), list) and "null" in s["type"] or s.get("type") == "array" and name in OPTIONAL


def parse_json(text: str) -> dict:
    """The first JSON object in an answer, also between other words or in a code fence."""
    text = re.sub(r"^.*</think>", "", text or "", flags=re.S)
    why, at = "no object in it", text.find("{")
    if at >= 0:
        try:
            v, _ = json.JSONDecoder(strict=False).raw_decode(text, at)
            return v
        except ValueError as e:
            why = str(e)
        prose = not re.match(r"\{\s*\"", text[at:])  # words with braces can stand before the object; a broken object is not searched for pieces
        for m in re.finditer(r"\{\s*\"", text[at + 1:]) if prose else ():
            try:
                v, _ = json.JSONDecoder(strict=False).raw_decode(text, at + 1 + m.start())
            except ValueError:
                continue
            return v
    raise CallError(f"the reply is not JSON: {why}", kind="answer")


def normalise(v, s: dict):
    """Repair only what has one possible meaning: an absent optional list, the case of a fixed value, a number in quotes, an extra field."""
    if isinstance(v, dict) and "properties" in s:
        props, out = s["properties"], {}
        for k, sub in props.items():
            if k in v and not (v[k] is None and sub.get("type") == "array" and k in OPTIONAL):
                out[k] = normalise(v[k], sub)
            elif fillable(k, sub):
                out[k] = [] if sub.get("type") == "array" else None
        return out if s.get("additionalProperties") is False else {**v, **out}
    if isinstance(v, list) and "items" in s:
        return [normalise(x, s["items"]) for x in v]
    if isinstance(v, str) and "enum" in s and v not in s["enum"]:
        return next((e for e in s["enum"] if isinstance(e, str) and e.lower() == v.strip().lower()), v)
    if isinstance(v, str) and s.get("type") == "integer" and re.fullmatch(r"-?\d+", v.strip()):
        return int(v)
    return v


# Failure -----------------------------------------------------------------------------------------

def http_error(status: int, body: str) -> CallError:
    try:
        e = json.loads(body)
        e = e.get("error") or e.get("detail") or e
        e = e.get("error", e) if isinstance(e, dict) else {"message": str(e)}
        code, msg = str(e.get("code") or ""), str(e.get("message") or "")[:500]
    except (ValueError, AttributeError):
        code, msg = "", ""
    if code == "structured_output_failed":
        return CallError(f"HTTP {status} {code}: {msg}", kind="cut" if "finish_reason=length" in msg else "answer")
    text = msg or ("a web page instead of an answer" if body.lstrip().startswith("<") else body[:300])
    return CallError(f"HTTP {status}{' ' + code if code else ''}: {text}", retry=status in (408, 409, 429) or status >= 500, kind="gateway" if status in (500, 502) else "")


def again(q: Request, e: CallError, free: bool = False) -> Request:
    """The next request after a failed one."""
    if not e.kind:
        return q
    why = "" if e.kind == "gateway" else re.sub(r"^HTTP \d+ structured_output_failed: ", "", str(e))
    note = (f"Your previous answer was rejected: {why}. " if why else "") + "Reply with only a JSON object that matches the schema."
    return replace(q, note=note, free=free, max_output=min(MOST, q.max_output * 2) if e.kind == "cut" else q.max_output)
