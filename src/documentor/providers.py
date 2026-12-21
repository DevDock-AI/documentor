"""Model transports behind one interface: ask(request) -> Reply. Adding one means one function and one entry in TRANSPORTS."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path

import httpx

from .config import Config, ConfigError
from .structured import CallError, Reply, Request, http_error, instructions, parse_json, response_format


def _cli(cmd: list[str], stdin: str, timeout: float, env: dict[str, str]) -> list[dict]:
    """Run a CLI in an empty folder, so that it cannot see any project, and return its JSON events."""
    base = {k: v for k, v in os.environ.items() if not k.startswith(("DOC_", "CLAUDECODE", "CLAUDE_CODE_"))}
    base |= {k: v for k, v in os.environ.items() if k == "CLAUDE_CODE_OAUTH_TOKEN"}
    with tempfile.TemporaryDirectory() as d:
        try:
            r = subprocess.run(cmd, input=stdin, cwd=d, capture_output=True, text=True, timeout=timeout, env=base | env)
        except FileNotFoundError:
            raise ConfigError(f"command not found: {cmd[0]}") from None
        except subprocess.TimeoutExpired:
            raise CallError(f"no answer within {timeout:.0f}s", retry=True) from None
    events = []
    for line in r.stdout.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    if not events:
        raise CallError(f"{Path(cmd[0]).name} exited with {r.returncode}: {(r.stderr or r.stdout)[-300:]}", retry=True)
    return events


def claude_cli(c: Config, q: Request, timeout: float) -> Reply:
    ev = _cli([c.s("CLAUDE_BIN", "claude"), "-p", "--model", q.model, *(["--effort", q.effort] if q.effort else []), "--output-format", "stream-json", "--verbose", "--system-prompt", q.system, "--tools", "", "--strict-mcp-config",
               "--setting-sources", "", "--disable-slash-commands", "--no-session-persistence", "--json-schema", json.dumps(q.schema)], q.text, timeout,
              {"DISABLE_PROMPT_CACHING": "1", "CLAUDE_CODE_MAX_OUTPUT_TOKENS": str(q.max_output)})
    res = next((e for e in reversed(ev) if e.get("type") == "result"), None)
    if not res:
        raise CallError("claude ended without a result event", retry=True)
    u = res.get("usage") or {}
    msgs = [e["message"] for e in ev if e.get("type") == "assistant"]
    used = [b for m in msgs for b in m.get("content", []) if b.get("type") == "tool_use"]
    rep = Reply({}, {"input": u.get("input_tokens", 0), "cache_read": u.get("cache_read_input_tokens", 0), "cache_write": u.get("cache_creation_input_tokens", 0), "output": u.get("output_tokens", 0)} if u else {},
                res.get("total_cost_usd"), "list-price equivalent reported by Claude Code", max(res.get("modelUsage") or {"": {}}, key=lambda m: (res.get("modelUsage") or {}).get(m, {}).get("outputTokens", 0)), next((e["request_id"] for e in ev if e.get("request_id")), ""), [b["name"] for b in used])
    data = res.get("structured_output") or next((b["input"] for b in reversed(used) if b["name"] == "StructuredOutput"), None)
    if res.get("is_error") or data is None:
        raise CallError(f"claude: {res.get('subtype')} {str(res.get('result') or res.get('errors') or '')[:300]}", retry=True, reply=rep)
    rep.data = data
    return rep


def codex_cli(c: Config, q: Request, timeout: float) -> Reply:
    with tempfile.NamedTemporaryFile("w", suffix=".json") as f:
        json.dump(q.schema, f)
        f.flush()
        ev = _cli([c.s("CODEX_BIN", "codex"), "exec", "--json", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check", "-s", "read-only", "-m", q.model, *(["-c", f'model_reasoning_effort="{q.effort}"'] if q.effort else []), "--output-schema", f.name, "-"],
                  f"{q.system}\nAnswer directly, without running commands.\n\n{q.text}", timeout, {})
    items = [e["item"] for e in ev if e.get("type") == "item.completed" and "item" in e]
    u = next((e["usage"] for e in reversed(ev) if e.get("type") == "turn.completed"), None)
    cached = (u or {}).get("cached_input_tokens", 0)
    rep = Reply({}, {"input": u["input_tokens"] - cached, "cache_read": cached, "cache_write": 0, "output": u["output_tokens"]} if u else {}, None, "", q.model,
                next((e.get("thread_id", "") for e in ev if e.get("type") == "thread.started"), ""), [i["type"] for i in items if i.get("type") not in ("agent_message", "reasoning")])
    text = next((i.get("text", "") for i in reversed(items) if i.get("type") == "agent_message"), "")
    if not text:
        err = next((e for e in reversed(ev) if e.get("type") in ("error", "turn.failed")), {})
        raise CallError(f"codex: {json.dumps(err)[:300] or 'no message'}", retry=False, reply=rep)
    rep.data = parse_json(text)
    return rep


def gpt_cli(c: Config, q: Request, timeout: float) -> Reply:
    raise ConfigError(f"gpt_cli: '{c.s('GPT_BIN', 'gpt')}' names no known protocol. Register an adapter for it in TRANSPORTS (providers.py), or use codex_cli or an openai_* provider")


def _post(url: str, headers: dict, body: dict, timeout: float) -> tuple[dict, str]:
    try:
        r = httpx.post(url, headers=headers, json=body, timeout=timeout)
    except httpx.HTTPError as e:
        raise CallError(f"{type(e).__name__} calling {httpx.URL(url).host}", retry=True) from None
    if r.status_code >= 400:
        raise http_error(r.status_code, r.text)
    try:
        return r.json(), r.headers.get("x-request-id") or r.headers.get("request-id") or ""
    except ValueError:
        raise CallError("the endpoint did not answer with JSON", retry=False) from None


def _openai(c: Config, path: str, body: dict, timeout: float):
    key = c.s("OPENAI_API_KEY")
    return _post(c.s("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/") + path, {"Authorization": f"Bearer {key}"} if key else {}, body, timeout)


def _official(c: Config) -> bool:
    return "api.openai.com" in c.s("OPENAI_BASE_URL", "https://api.openai.com/v1")


def openai_responses(c: Config, q: Request, timeout: float) -> Reply:
    d, rid = _openai(c, "/responses", {"model": q.model, **({"reasoning": {"effort": q.effort}} if q.effort else {}), "instructions": q.system + instructions(q.schema), "input": [{"role": "user", "content": t} for t in (q.prompt, q.note) if t], "store": False, "max_output_tokens": q.max_output,
                                       **({} if q.free else {"text": {"format": response_format(q, _official(c))}})}, timeout)
    u = d.get("usage") or {}
    cached = (u.get("input_tokens_details") or {}).get("cached_tokens", 0)
    rep = Reply({}, {"input": u["input_tokens"] - cached, "cache_read": cached, "cache_write": 0, "output": u["output_tokens"]} if u else {}, None, "", d.get("model", q.model), rid or d.get("id", ""))
    if d.get("status") not in (None, "completed"):
        raise CallError(f"response status {d.get('status')}: {d.get('incomplete_details') or d.get('error')}", reply=rep, kind="cut" if "max_output_tokens" in str(d.get("incomplete_details")) else "")
    rep.data = parse_json("".join(p.get("text", "") for o in d.get("output", []) if o.get("type") == "message" for p in o.get("content", [])))
    return rep


def openai_chat(c: Config, q: Request, timeout: float) -> Reply:
    """Also the route for compatible local servers; see structured.py for servers that only check the schema afterwards."""
    cap = "max_completion_tokens" if _official(c) else "max_tokens"  # compatible servers know the older name
    d, rid = _openai(c, "/chat/completions", {"model": q.model, cap: q.max_output, **({"reasoning_effort": q.effort} if q.effort else {}), **({} if q.free else {"response_format": {"type": "json_schema", "json_schema": {k: v for k, v in response_format(q, _official(c)).items() if k != "type"}}}),
                                              "messages": [{"role": "system", "content": q.system + instructions(q.schema)}, *({"role": "user", "content": t} for t in (q.prompt, q.note) if t)]}, timeout)
    u = d.get("usage") or {}
    cached = (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0) or 0
    rep = Reply({}, {"input": u["prompt_tokens"] - cached, "cache_read": cached, "cache_write": 0, "output": u["completion_tokens"]} if u else {}, None, "", d.get("model", q.model), rid or d.get("id", ""))
    if d["choices"][0].get("finish_reason") == "length":
        raise CallError("the answer was cut at the output limit", reply=rep, kind="cut")
    rep.data = parse_json(d["choices"][0]["message"].get("content") or "")
    return rep


def anthropic(c: Config, q: Request, timeout: float) -> Reply:
    d, rid = _post(c.s("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1").rstrip("/") + "/messages", {"x-api-key": c.s("ANTHROPIC_API_KEY"), "anthropic-version": c.s("ANTHROPIC_VERSION", "2023-06-01")},
                   {"model": q.model, **({"output_config": {"effort": q.effort}} if q.effort else {}), "max_tokens": q.max_output, "system": q.system + "\nCall the tool `answer` exactly once with your result.", "messages": [{"role": "user", "content": q.text}],
                    "tools": [{"name": "answer", "description": "Return the result.", "input_schema": q.schema}], "tool_choice": {"type": "auto"}}, timeout)
    u = d.get("usage") or {}
    rep = Reply({}, {"input": u.get("input_tokens", 0), "cache_read": u.get("cache_read_input_tokens") or 0, "cache_write": u.get("cache_creation_input_tokens") or 0, "output": u.get("output_tokens", 0)} if u else {}, None, "", d.get("model", q.model), rid or d.get("id", ""))
    if d.get("stop_reason") == "max_tokens":
        raise CallError("the answer was cut at the output limit", reply=rep, kind="cut")
    data = next((b["input"] for b in d.get("content", []) if b.get("type") == "tool_use"), None)
    rep.data = data if data is not None else parse_json("".join(b.get("text", "") for b in d.get("content", [])))
    return rep


CHECKED_AFTERWARDS = ("openai_responses", "openai_chat")  # may reject a finished answer; a request without response_format is the last resort
ENFORCE_OUTPUT = ("openai_responses", "openai_chat", "anthropic")
TRANSPORTS = {f.__name__: f for f in (claude_cli, codex_cli, gpt_cli, openai_responses, openai_chat, anthropic)}
