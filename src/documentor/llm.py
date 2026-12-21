"""One door to every model: routing, budget, content-addressed cache, retries, schema check and trace."""
from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import replace
from pathlib import Path

import jsonschema
import yaml

from .config import Config, ConfigError
from .providers import CHECKED_AFTERWARDS, ENFORCE_OUTPUT, TRANSPORTS
from .structured import CallError, Reply, Request, again, normalise, output_limit
from .trace import Trace, scrub, sha


CHARS, OVERHEAD = 2.7, 1300  # measured: characters of code per token, tokens the CLI adds itself

LEAST_OUTPUT = 2000  # strict mode does not start a call that could not finish
FIRST_RATE, TYPICAL_OUTPUT = 1e-5, 3000  # USD per token assumed before a model's first answer, deliberately high


class BudgetError(Exception):
    """A limit was reached; the run stops and the previous result stays in place."""


class LLM:
    def __init__(self, cfg: Config, trace: Trace, transport=None, fresh: bool = False):
        self.c, self.t, self.transport, self.fresh = cfg, trace, transport, fresh
        self.slots, self.lock = threading.Semaphore(max(1, int(cfg.n("MAX_PARALLEL_CALLS", 2)))), threading.Lock()
        self.tokens, self.cost, self.reserved = 0, 0.0, 0
        self.unpriced = False
        self.held, self.rates = 0.0, {}  # money promised to calls in flight; dearest price per token seen for each model
        self.deadline = trace.t0 + cfg.n("MAX_RUN_SECONDS", 900)
        table = cfg.s("PRICE_TABLE")
        self.prices = yaml.safe_load(Path(table).read_text()) or {} if table else {}
        (cfg.state / "cache").mkdir(parents=True, exist_ok=True)

    def room(self) -> int:
        """Characters that fit in one call."""
        return int((self.c.n("MAX_INPUT_TOKENS_PER_CALL", 24000) - OVERHEAD) * CHARS)

    def ask(self, role: str, task: str, system: str, prompt: str, schema: dict, extra: str = "") -> dict:
        """`extra` (for example the previous wording) reaches the model but is not part of the cache identity."""
        r, prompt = self.c.route(role), scrub(prompt)
        key = sha([r.provider, r.model, r.effort, system, prompt, schema])
        file = self.c.state / "cache" / f"{key}.json"
        hit = None if self.fresh else self._stored(file, schema, task)
        if hit:
            self.t.event("model_call", role=role, task=task, provider=r.provider, model=r.model, effort=r.effort, resolved=hit.get("resolved", ""), outcome="cached", ms=0, usage={}, input_hash=key[:16], output_hash=sha(hit["data"])[:16], **self._text(prompt, hit["data"]))
            return hit["data"]
        full = prompt + ("\n\n" + scrub(extra) if extra else "")
        if len(system) + len(full) > self.room():
            full = prompt  # the previous wording is a convenience, the evidence is not
        need = int((len(system) + len(full)) / CHARS) + OVERHEAD
        if need > self.c.n("MAX_INPUT_TOKENS_PER_CALL", 24000):
            raise BudgetError(f"{task}: about {need} input tokens exceed DOC_MAX_INPUT_TOKENS_PER_CALL")
        tries = 1 + int(self.c.n("MAX_RETRIES", 2))
        last = tries + (tries > 1 and r.provider in CHECKED_AFTERWARDS)  # one more, without response_format
        q = Request(r.model, system, full, schema, r.effort, int(self.c.n("MAX_OUTPUT_TOKENS_PER_CALL", output_limit(r.effort))))
        with self.slots:
            for attempt in range(1, last + 1):
                try:
                    data, resolved = self._call(role, task, r, q, key, attempt, need)
                    tmp = file.with_suffix(f".{threading.get_ident()}.tmp")
                    tmp.write_text(json.dumps({"data": data, "resolved": resolved, "role": role, "task": task}, ensure_ascii=False))
                    os.replace(tmp, file)
                    return data
                except CallError as e:
                    if not e.retry:
                        raise
                    if attempt == last or attempt >= tries and not e.kind:
                        raise CallError(f"{task}: no usable answer from {r.model} after {attempt} attempts. The last one failed with: {e}", reply=e.reply) from None
                    free = attempt >= tries
                    q = again(q, e, free)
                    self.t.event("decision", name="model call repeated", outcome="without response_format" if free else f"attempt {attempt + 1} of {tries}", detail=f"{task}: {e}", max_output=q.max_output)
                    time.sleep(min(1 if e.kind in ("answer", "cut") else 2 ** attempt, max(0, self.deadline - time.time())))
        raise AssertionError

    def _stored(self, file: Path, schema: dict, task: str) -> dict | None:
        """A stored answer, if it is whole and still has the required shape."""
        try:
            hit = json.loads(file.read_text())
            jsonschema.validate(hit["data"], schema)
            return hit
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, jsonschema.ValidationError) as e:
            self.t.event("decision", name="stored answer is damaged", detail=f"{task}: {type(e).__name__}; asking again")
            return None

    def _reserve(self, r, q: Request, need: int) -> tuple[int, int, float]:
        """Input tokens, output tokens and money set aside for one call; the lock makes parallel calls see each other."""
        with self.lock:
            cap, money, out = self.c.n("MAX_TOTAL_TOKENS", 400000), self.c.max_cost, TYPICAL_OUTPUT
            if time.time() > self.deadline:
                raise BudgetError("DOC_MAX_RUN_SECONDS reached")
            rate_in = rate_out = self.rates.get(r.model, FIRST_RATE) if money is not None else 0.0
            if self.c.strict:
                if r.provider not in ENFORCE_OUTPUT:
                    raise ConfigError(f"DOC_BUDGET_MODE=strict needs a provider that limits the length of an answer ({', '.join(ENFORCE_OUTPUT)}); {r.provider} cannot. Use estimate mode with it")
                if money is not None:
                    p = self.prices.get(r.model)
                    if not p or "output" not in p or "input" not in p:
                        raise ConfigError(f"DOC_BUDGET_MODE=strict cannot hold DOC_MAX_COST_USD: the price of {r.model} is unknown. Add it to DOC_PRICE_TABLE, or leave DOC_MAX_COST_USD blank to limit tokens only")
                    rate_in, rate_out = max(float(p["input"]), float(p.get("cache_write", 0))) / 1e6, float(p["output"]) / 1e6
                need = (len(q.system) + len(q.prompt) + len(json.dumps(q.schema))) // 2 + OVERHEAD  # two characters per token is dense text
                out = min(q.max_output, cap - self.tokens - self.reserved - need)
                if rate_out:
                    out = min(out, (money - self.cost - self.held - need * rate_in) / rate_out)
                out = int(max(out, LEAST_OUTPUT))
            if self.tokens + self.reserved + need + out > cap:
                raise BudgetError(f"DOC_MAX_TOTAL_TOKENS={cap:.0f} would be exceeded ({self.tokens} used)")
            hold = need * rate_in + out * rate_out
            if money is not None and self.cost + self.held + hold > money:
                raise BudgetError(f"DOC_MAX_COST_USD={money:g} would be exceeded (${self.cost:.2f} used, ${self.held + hold:.2f} needed for calls in flight and the next one)")
            self.reserved += need + out
            self.held += hold
            return need, out, hold

    def _call(self, role, task, r, q, key, attempt, need):
        kept, out, hold = self._reserve(r, q, need)
        try:
            return self._send(role, task, r, replace(q, max_output=out) if self.c.strict else q, key, attempt, need, kept + out, hold)
        finally:  # also after Ctrl-C
            with self.lock:
                self.reserved -= kept + out
                self.held -= hold

    def _send(self, role, task, r, q, key, attempt, need, worst, hold):
        base = dict(role=role, task=task, provider=r.provider, model=r.model, effort=r.effort, attempt=attempt, input_hash=key[:16], prompt_tokens_estimate=need)
        t, rep, err = time.time(), None, None
        self.t.event("model_start", **base)
        try:
            send = self.transport or TRANSPORTS[r.provider]
            rep = send(self.c, q, min(self.c.n("MAX_CALL_SECONDS", 120), max(5.0, self.deadline - time.time())))
            rep.data = normalise(rep.data, q.schema)
            try:
                jsonschema.validate(rep.data, q.schema)
            except jsonschema.ValidationError as e:
                raise CallError(f"the answer breaks the schema at {'/'.join(map(str, e.absolute_path))}: {e.message[:200]}", kind="answer") from None
        except CallError as e:
            err, rep = e, e.reply or rep
        except ConfigError as e:
            err = e
        rep = rep or Reply({})
        self._price(r, rep)
        with self.lock:
            unknown = worst if self.c.strict else need  # a failed call or a silent provider may still have used them
            self.tokens += sum(rep.usage.values()) if rep.usage else unknown
            self.cost += rep.cost if rep.cost is not None else hold if self.c.strict else 0
            if rep.cost and rep.usage:
                self.rates[r.model] = max(self.rates.get(r.model, 0), rep.cost / (need + TYPICAL_OUTPUT))
        if err is None and not rep.usage and self.c.b("REQUIRE_COMPLETE_USAGE", False):
            err = ConfigError(f"{r.provider} reported no usage and DOC_REQUIRE_COMPLETE_USAGE is on")
        if rep.usage and rep.cost is None and self.c.max_cost is not None and not self.unpriced:
            self.unpriced = True
            self.t.event("decision", name="cost limit not applied", detail=f"the price of {r.model} is unknown, so DOC_MAX_COST_USD has no effect; the token and time limits still hold")
        self.t.event("model_call", **base, resolved=rep.resolved, request_id=rep.request_id, outcome="failed" if err else "ok", ms=int((time.time() - t) * 1000), usage=rep.usage, cost_usd=rep.cost, cost_basis=rep.basis,
                     observed_tools=rep.tools, output_hash=sha(rep.data)[:16], diagnostic=str(err) if err else "", **self._text(q.prompt, rep.data))
        if err:
            raise err
        return rep.data, rep.resolved

    def _text(self, prompt: str, data: dict) -> dict:
        """What was asked and answered, for the trace viewer."""
        return ({"prompt": prompt} if self.c.b("LOG_PROMPTS", True) else {}) | ({"response": data} if self.c.b("LOG_RESPONSES", True) else {})

    def _price(self, r, rep: Reply) -> None:
        """API transports report tokens only; DOC_PRICE_TABLE turns them into an estimate."""
        p = self.prices.get(rep.resolved) or self.prices.get(r.model)
        if rep.cost is None and p and rep.usage:
            rep.cost = sum(n * float(p.get(k, p.get("input", 0) if k != "output" else 0)) for k, n in rep.usage.items()) / 1e6
            rep.basis = f"estimate from price table ({p.get('date', 'undated')})"
