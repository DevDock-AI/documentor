"""Answers that do not fit the schema: what is repeated, what is repaired and when the run gives up."""
import json

import httpx
import jsonschema
import pytest

from documentor import prompts as P
from documentor.config import Config
from documentor.llm import LLM
from documentor.structured import CallError, instructions, normalise, output_limit, parse_json, relaxed
from documentor.trace import Trace

SCHEMA = P.obj(method=P.enum("GET", "HEAD"), name=P.S, need_symbols=P.arr(P.S))
GOOD = '{"method": "GET", "name": "a", "need_symbols": []}'


def ok(text, finish="stop"):
    return 200, {"id": "r", "model": "m", "choices": [{"finish_reason": finish, "message": {"content": text}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}


def rejected(msg="model did not return valid JSON: Expecting value: line 1 column 1"):
    return 502, {"error": {"code": "structured_output_failed", "message": msg}}


CUT = rejected("structured output was incomplete (finish_reason=length); increase the output budget")
PAGE = (502, "<!DOCTYPE html><title>Bad gateway</title>")


@pytest.fixture
def server(tmp_path, monkeypatch):
    def start(*answers, **env):
        sent, script = [], iter(answers)

        def post(url, **kw):
            sent.append(kw["json"])
            status, body = next(script)
            return httpx.Response(status, request=httpx.Request("POST", url), **({"text": body} if isinstance(body, str) else {"json": body}))
        monkeypatch.setattr(httpx, "post", post)
        monkeypatch.setattr("time.sleep", lambda s: None)
        cfg = {"STATE_DIR": str(tmp_path / "s"), "PROVIDER": "openai_chat", "OPENAI_BASE_URL": "http://localhost:1/v1", "OVERRIDE_ALL_MODELS": "m", "EFFORT": "medium", **env}
        llm = LLM(Config({f"DOC_{k}": v for k, v in cfg.items()}), Trace(tmp_path / "t", "x", True))
        return llm, sent, lambda: llm.ask("GUIDE", "task", "system", "the prompt", SCHEMA)
    return start


def test_a_rejected_answer_is_asked_for_again_with_the_reason(server):
    llm, sent, ask = server(rejected(), ok(GOOD))
    assert ask() == json.loads(GOOD)
    assert len(sent[0]["messages"]) == 2 and "Expecting value: line 1 column 1. Reply with only a JSON object" in sent[1]["messages"][-1]["content"]
    logged = next(e for e in llm.t.events if e.get("name") == "model call repeated")
    assert "Expecting value" in logged["detail"] and "the prompt" not in json.dumps(logged)
    assert not {"temperature", "top_p"} & {k for b in sent for k in b}


def test_three_rejections_then_free_text(server):
    _, sent, ask = server(*[rejected()] * 3, ok("Here it is:\n```json\n" + GOOD.replace("GET", "get") + "\n```"))
    assert ask()["method"] == "GET"
    assert [("response_format" in b) for b in sent] == [True, True, True, False]


def test_a_clear_error_after_all_attempts(server):
    _, sent, ask = server(*[rejected()] * 3, ok("I cannot do that."))
    with pytest.raises(CallError, match="task: no usable answer from m after 4 attempts.*not JSON"):
        ask()


def test_a_cut_answer_gets_twice_the_room(server):
    _, sent, ask = server(CUT, ok('{"method": "G', "length"), ok(GOOD))
    ask()
    assert [b["max_tokens"] for b in sent] == [16384, 32768, 65536]
    assert output_limit("high") == 8192 + 12288


def test_a_gateway_page_hides_the_reason_and_is_handled_too(server):
    """A proxy can replace the server's 502 with its own page."""
    _, sent, ask = server(*[PAGE] * 3, ok(GOOD))
    assert ask()["name"] == "a" and "html" not in sent[1]["messages"][-1]["content"].lower() and "response_format" not in sent[3]


def test_other_errors_are_not_repeated(server):
    _, sent, ask = server((401, {"error": {"message": "bad key"}}))
    with pytest.raises(CallError, match="401: bad key"):
        ask()
    assert len(sent) == 1


def test_only_unambiguous_repairs():
    assert normalise({"method": "head", "name": "a", "more": 1}, SCHEMA) == {"method": "HEAD", "name": "a", "need_symbols": []}
    for bad in ({"method": "TRACE", "name": "a"}, {"method": "GET"}):
        with pytest.raises(jsonschema.ValidationError):
            jsonschema.validate(normalise(bad, SCHEMA), SCHEMA)
    assert "statements" not in normalise({"findings": []}, P.REVIEW_SCHEMA)  # a skipped check is not an empty one


@pytest.mark.parametrize("text", [GOOD, f"```json\n{GOOD}\n```", f"The set {{x}} is fine: {GOOD}", f"<think>{{a}}</think>{GOOD}", GOOD + "\nDone {really}."])
def test_json_is_found_in_the_text(text):
    assert parse_json(text) == json.loads(GOOD)


@pytest.mark.parametrize("text", ["", "no", "{'a': 1}", '{"a": {"b": 1}', '{"routes": [{"a": 1}, {"b": 2}'])
def test_broken_json_is_not_accepted_in_pieces(text):
    with pytest.raises(CallError):
        parse_json(text)


@pytest.mark.parametrize("schema", [P.CONTRACT_SCHEMA, P.SECTION_SCHEMA, P.REVIEW_SCHEMA, P.DEEP_SCHEMA, P.TRIAGE_SCHEMA, P.ROUTES_SCHEMA, P.SPEC_CHOICE_SCHEMA])
def test_the_example_fits_every_schema(schema):
    from documentor.structured import example
    jsonschema.validate(example(schema), schema)
    jsonschema.validate(example(schema), relaxed(schema))
    assert "Always include all fields" in instructions(schema)
