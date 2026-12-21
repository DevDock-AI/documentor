import json
import re
import threading

import httpx
import pytest

from documentor import providers
from documentor.config import ROOT, Config, ConfigError
from documentor.grounding import drop, lint, quoted
from documentor.llm import LLM, BudgetError
from documentor.providers import CallError, Reply, Request
from documentor.trace import Trace, scrub

SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}


def test_every_documented_setting_is_used():
    src = "\n".join(p.read_text() for p in (ROOT / "src").rglob("*.py"))
    keys = re.findall(r"^DOC_(\w+)=", (ROOT / ".env.example").read_text(), re.M)
    unused = [k for k in keys if not re.search(rf"[\"']{k}[\"']", src) and not re.fullmatch(r"(TRIAGE|GUIDE|RULES|REPAIR|REVIEW|DEEP)_(MODEL|PROVIDER|EFFORT)", k)]
    assert unused == []


def test_lint_finds_invented_literals():
    mat = "const maxQty = 10\nfunc Convert(bani int64) {}"
    assert lint("`Convert` accepts up to 10 items.", mat) == []
    assert [f["literal"] for f in lint("`Transform` accepts up to 25 items.", mat)] == ["Transform", "25"]
    assert lint("Run `curl localhost/x?a=1&b=2`.", mat + "curl localhost/x?a=1&b=2")[0]["problem"].endswith("single quotes")


def test_drop_removes_only_the_unproven_sentence():
    out = drop({"markdown": "Good one. The limit is 99. Good two.\n\n- The limit is 99.\n- Stays.", "claims": []}, ["The limit is 99."])
    assert out["markdown"] == "Good one. Good two.\n\n- Stays."


def test_quote_must_be_in_the_material():
    assert quoted("if qty > maxQty {", "x\n  if qty >  maxQty {\n")
    assert not quoted("if qty >= maxQty {", "x\n  if qty >  maxQty {\n")


def test_secrets_are_removed_from_prompts_but_code_is_not():
    assert "hunter22hunter" not in scrub("API_KEY=hunter22hunter22")
    assert scrub("token := r.Header.Get(name)") == "token := r.Header.Get(name)"


def test_configuration_errors():
    with pytest.raises(ConfigError, match="API_KEY"):
        Config({"DOC_PROVIDER": "anthropic"}).validate()
    with pytest.raises(ConfigError, match="alias"):
        Config({"DOC_PROVIDER": "openai_chat", "DOC_OPENAI_BASE_URL": "http://localhost:1/v1"}).validate()
    with pytest.raises(ConfigError, match="true or false"):
        Config({"DOC_LOW_USAGE": "maybe"}).route("GUIDE")


def model(tmp_path, answers, **env):
    it = iter(answers)

    def send(c, q, timeout):
        a = next(it)
        if isinstance(a, Exception):
            raise a
        return a
    return LLM(Config({"DOC_STATE_DIR": str(tmp_path), **{f"DOC_{k}": v for k, v in env.items()}}), Trace(tmp_path / "run", "x", True), send)


def test_retry_cache_and_accounting(tmp_path, monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    m = model(tmp_path, [CallError("busy", retry=True), Reply({"a": "text"}, {"input": 5}, 0.1), Reply({"a": 1}, {"input": 7}, 0.2)])
    assert m.ask("GUIDE", "t", "s", "p", SCHEMA) == {"a": 1}
    assert m.cost == pytest.approx(0.3)  # the invalid answer was paid for too
    assert m.ask("GUIDE", "t", "s", "p", SCHEMA) == {"a": 1}  # from the cache: the script has no more answers


def test_cost_limit_is_checked_before_the_call(tmp_path):
    m = model(tmp_path, [Reply({"a": 1}, {"input": 5000}, 0.6)] * 3, MAX_COST_USD="1")
    m.ask("GUIDE", "one", "s", "p1", SCHEMA)
    with pytest.raises(BudgetError, match="MAX_COST_USD"):
        m.ask("GUIDE", "two", "s", "p2", SCHEMA)
    assert m.cost == pytest.approx(0.6) and m.held == 0


def test_price_table_estimates_without_double_counting(tmp_path):
    table = tmp_path / "prices.yaml"
    table.write_text("m: {input: 1.0, cache_read: 0.1, output: 5.0, date: 2026-01-01}\n")
    m = model(tmp_path, [Reply({"a": 1}, {"input": 1000, "cache_read": 5000, "cache_write": 0, "output": 200})], PRICE_TABLE=str(table), GUIDE_MODEL="m")
    m.ask("GUIDE", "t", "s", "p", SCHEMA)
    assert m.cost == pytest.approx(0.0025)


@pytest.mark.parametrize("name,reply", [
    ("openai_responses", {"id": "r", "model": "x-1", "status": "completed", "output": [{"type": "message", "content": [{"type": "output_text", "text": '{"a": 3}'}]}], "usage": {"input_tokens": 10, "input_tokens_details": {"cached_tokens": 4}, "output_tokens": 2}}),
    ("openai_chat", {"id": "r", "model": "x-1", "choices": [{"finish_reason": "stop", "message": {"content": '{"a": 3}'}}], "usage": {"prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 4}, "completion_tokens": 2}}),
    ("anthropic", {"id": "r", "model": "x-1", "stop_reason": "tool_use", "content": [{"type": "tool_use", "name": "answer", "input": {"a": 3}}], "usage": {"input_tokens": 6, "cache_read_input_tokens": 4, "cache_creation_input_tokens": 0, "output_tokens": 2}}),
])
def test_api_transports(monkeypatch, name, reply):
    seen = {}

    def post(url, **kw):
        seen.update(url=str(url), **kw)
        return httpx.Response(200, json=reply, request=httpx.Request("POST", url))
    monkeypatch.setattr(httpx, "post", post)
    c = Config({"DOC_OPENAI_API_KEY": "k", "DOC_ANTHROPIC_API_KEY": "k"})
    r = providers.TRANSPORTS[name](c, Request("x", "s", "p", SCHEMA, "low"), 5)
    assert r.data == {"a": 3} and r.resolved == "x-1"
    assert (r.usage["input"], r.usage["cache_read"], r.usage["output"]) == (6, 4, 2)
    assert '"low"' in json.dumps(seen["json"])


def test_reasoning_effort_per_role():
    r = Config({}).route
    assert (r("TRIAGE").effort, r("GUIDE").effort, r("REVIEW").effort) == ("medium", "low", "low")  # TRIAGE is a haiku
    c = Config({"DOC_RULES_EFFORT": "high", "DOC_OVERRIDE_ALL_MODELS": "haiku", "DOC_GUIDE_EFFORT": "none"})
    assert (c.route("RULES").effort, c.route("GUIDE").effort, c.route("REVIEW").effort) == ("high", "", "medium")
    with pytest.raises(ConfigError, match="effort"):
        Config({"DOC_EFFORT": "extreme"}).route("GUIDE")


def test_workflow_table_covers_every_step_and_the_page_is_current():
    from documentor.renderers import viewer
    from documentor.steps import EDGES, STEPS
    from documentor.workflow import Run
    graph = Run.build(type("R", (), {"_node": lambda s, n: lambda st: st, "_next": staticmethod(Run._next)})()).get_graph()
    drawn = {(a, "__end__" if b == "end" else b) for a, b, _ in EDGES}
    assert {(e.source, e.target) for e in graph.edges if e.source != "__start__"} == drawn
    assert all(hasattr(Run, s) for s in STEPS)
    assert (ROOT / "docs/workflow.html").read_text() == viewer.explain(Config({})), "run: uv run documentor explain"


# Limits --------------------------------------------------------------------------------------------

def budget(tmp_path, send, **env):
    import yaml

    from documentor.llm import LLM
    from documentor.trace import Trace
    (tmp_path / "prices.yaml").write_text(yaml.safe_dump({"m": {"input": 1, "output": 10}}))
    cfg = Config({"DOC_STATE_DIR": str(tmp_path / "state"), "DOC_OVERRIDE_ALL_MODELS": "m", "DOC_PROVIDER": "openai_chat", "DOC_BUDGET_MODE": "strict", "DOC_MAX_RETRIES": "0",
                  "DOC_PRICE_TABLE": str(tmp_path / "prices.yaml"), **{f"DOC_{k}": v for k, v in env.items()}})
    return LLM(cfg, Trace(tmp_path / "run", "", True), send)


ANY = {"type": "object"}


def reply(out=100, usage=True):
    from documentor.providers import Reply
    return Reply({}, {"input": 100, "cache_read": 0, "cache_write": 0, "output": out} if usage else {}, None, "", "m")


def test_strict_mode_lowers_the_answer_limit_to_what_is_left(tmp_path):
    seen = []
    llm = budget(tmp_path, lambda c, q, t: seen.append(q.max_output) or reply(q.max_output), MAX_TOTAL_TOKENS="30000", MAX_COST_USD="")
    from documentor.llm import BudgetError
    with pytest.raises(BudgetError):
        for i in range(9):
            llm.ask("GUIDE", "t", "s", f"p{i}", ANY)
    assert seen[0] == 16384 and seen[-1] < 16384 and llm.tokens <= 30000 and llm.reserved == 0


def test_strict_parallel_calls_never_pass_the_limit(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    from documentor.llm import BudgetError
    gate = threading.Barrier(2, timeout=3)

    def send(c, q, t):
        try:
            gate.wait()
        except threading.BrokenBarrierError:
            pass
        return reply(q.max_output)  # always the longest answer allowed
    llm = budget(tmp_path, send, MAX_COST_USD="0.2", MAX_PARALLEL_CALLS="4")

    def one(i):
        try:
            llm.ask("GUIDE", "t", "s", f"p{i}", ANY)
        except BudgetError:
            return "stopped"
    with ThreadPoolExecutor(4) as pool:
        done = list(pool.map(one, range(8)))
    assert "stopped" in done and 0 < llm.cost <= 0.2 and abs(llm.held) < 1e-9 and llm.reserved == 0


@pytest.mark.parametrize("env, why", [({"PROVIDER": "claude_cli"}, "claude_cli cannot"), ({"OVERRIDE_ALL_MODELS": "other"}, "price of other is unknown")])
def test_strict_mode_refuses_what_it_cannot_enforce(tmp_path, env, why):
    sent = []
    llm = budget(tmp_path, lambda *a: sent.append(1) or reply(), **env)
    with pytest.raises(ConfigError, match=why):
        llm.ask("GUIDE", "t", "s", "p", ANY)
    assert not sent


def test_failed_and_silent_calls_count_once_and_release(tmp_path):
    from documentor.providers import CallError

    def timeout(c, q, t):
        raise CallError("timed out", retry=True)
    llm = budget(tmp_path, timeout, MAX_OUTPUT_TOKENS_PER_CALL="5000")
    with pytest.raises(CallError):
        llm.ask("GUIDE", "t", "s", "p", ANY)
    assert llm.reserved == 0 and llm.held == 0 and 5000 < llm.tokens < 12000 and llm.cost > 0.05  # it may have been billed
    llm = budget(tmp_path, lambda *a: reply(usage=False), MAX_OUTPUT_TOKENS_PER_CALL="5000")
    llm.ask("GUIDE", "t", "s", "p2", ANY)
    assert llm.reserved == 0 and llm.tokens > 5000


def test_cancelled_call_releases_its_reservation(tmp_path):
    def stop(*a):
        raise KeyboardInterrupt
    llm = budget(tmp_path, stop)
    with pytest.raises(KeyboardInterrupt):
        llm.ask("GUIDE", "t", "s", "p", ANY)
    assert llm.reserved == 0 and llm.held == 0


def test_estimate_mode_says_when_the_cost_limit_has_no_effect(tmp_path):
    llm = budget(tmp_path, lambda *a: reply(), BUDGET_MODE="estimate", PRICE_TABLE="")
    llm.ask("GUIDE", "t", "s", "p", ANY)
    assert llm.unpriced and any(e.get("name") == "cost limit not applied" for e in llm.t.events)


# HTTP evidence ---------------------------------------------------------------------------------------

def test_replay_counts_only_what_it_compared():
    from documentor.probe import Prober
    a = lambda status=200, body="x", stable=True: {"status": status, "headers": {}, "body": body, "stable": stable}  # noqa: E731
    p = Prober(None, None)
    p.seen = {("GET", "/a"): a(), ("GET", "/b"): a(stable=False), ("GET", "/c"): a(0), ("GET", "/d"): a(500), ("GET", "/p/7?x=1"): a(), ("GET", "/e"): a(404)}
    other = type("S", (), {"get": lambda self, t, m: a(500) if t == "/d" else a(404) if t == "/e" else a()})()
    r = p.replay_on(other)
    assert r.counts == {"equal": 3, "status only": 1, "unstable": 1, "no answer": 1} and not r.differences
    assert r.covers("GET", "/a") and r.covers("GET", "/p/{id}") and not any(r.covers("GET", x) for x in ("/b", "/c", "/d", "/e", "/p"))
    gone = type("S", (), {"get": lambda self, t, m: a(0)})()
    assert len(p.replay_on(gone).differences) == 4


def test_nested_backticks_are_explained_and_lists_close_up():
    material = 'type T struct {\n\tA int `json:"a"`\n}\nfunc Save() {}'
    bad = lint('The field `A int `json:"a"`` is written whenever `Save` runs. Then `x` ends.', material)
    assert any("do not pair up" in f["problem"] for f in bad)
    assert not lint('The field ``A int `json:"a"` `` belongs to `Save`.', material)
    ans = drop({"markdown": "1. Bind.\n2. Validate.\n3. Wrong item.\n   - detail\n4. Store.\n\nText.\n\n1. Other.", "claims": []}, ["Wrong item."])
    assert [x[:2] for x in ans["markdown"].splitlines() if x[:1].isdigit()] == ["1.", "2.", "3.", "1."]


def test_routes_that_only_refuse_need_no_success():
    from documentor.grounding import check_endpoint
    ans = {"summary": "s", "description": "d", "tag": "t", "auth": "", "flow": [], "samples": [], "params": [], "responses": [{"status": 501, "description": "Not built in.", "codes": [], "fields": [], "quote": ""}]}
    static = {"params": [], "responses": [{"status": 501, "strings": []}]}
    index = type("I", (), {"resolve": lambda self, n: ""})()
    problems, e = check_endpoint(index, [{"path": "/brotli"}], static, ans, "http.StatusNotImplemented")
    assert not problems and [r["status"] for r in e["responses"]] == [501]
    assert check_endpoint(index, [{"path": "/x"}], {"params": [], "responses": []}, ans, "http.StatusNotImplemented")[0]


def test_a_status_the_caller_asked_for_says_nothing():
    from documentor.probe import chosen
    assert chosen({"status": 503, "target": "/drip?code=503&n=1"}) and chosen({"status": 418, "target": "/status/418"})
    assert not chosen({"status": 500, "target": "/drip?code=503"}) and not chosen({"status": 400, "target": "/items/4000"})


def test_bare_json_values_have_no_size():
    from documentor.probe import size
    assert [size({"status": 200, "type": "application/json", "body": b}) for b in ("7", '"x"', "[1, 2]", '{"a": 1}', "oops")] == [0, 0, 2, 1, 0]


def test_compressed_answers_are_compared_by_content(tmp_path):
    import gzip
    import http.server

    from documentor.probe import Server

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            data = gzip.compress(f'{{"url": "http://127.0.0.1:{self.server.server_port}/"}}'.encode())
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    got = []
    for _ in range(2):
        web = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        s = Server(None, tmp_path, {}, tmp_path, None)
        s.port = web.server_port
        got.append(s.get("/"))
        web.shutdown()
    assert got[0] == got[1] and "127.0.0.1:PORT" in got[0]["body"] and "content-length" not in got[0]["headers"]
