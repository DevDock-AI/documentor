"""Redacted event journal, run summary and the trace.json that is handed over."""
from __future__ import annotations

import contextlib
import hashlib
import json
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

SECRET = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]+|(?i:bearer)\s+[\w.-]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----)", re.S)
ASSIGN = re.compile(r"(?m)^(\s*(?:export\s+)?[\"']?[A-Z0-9_]*(?:SECRET|PASSWORD|PASSWD|TOKEN|API_KEY|APP_KEY|ACCESS_KEY|PRIVATE_KEY|DSN)[A-Z0-9_]*[\"']?\s*[=:]\s*)(\S.*)$")
USAGE = ("input", "cache_read", "cache_write", "output")


QUOTED = re.compile(r"""(?i)((?:password|passwd|secret|api_?key|access_?token|private_?key)["']?\s*(?:=>|:=|=|:)\s*["'])([^"'\s]{12,})(["'])""")
URL_LOGIN = re.compile(r"(?<=://)[^\s/:@\"']+:[^\s/@\"']+(?=@)")


def scrub(s: str) -> str:
    """Remove credentials. Applied to model inputs, to the trace and to exported files."""
    return ASSIGN.sub(r"\1<redacted>", QUOTED.sub(r"\1<redacted>\3", URL_LOGIN.sub("<redacted>", SECRET.sub("<redacted>", s))))


def sha(x) -> str:
    return hashlib.sha256(x if isinstance(x, bytes) else (x if isinstance(x, str) else json.dumps(x, sort_keys=True, ensure_ascii=False)).encode()).hexdigest()


class Trace:
    def __init__(self, folder: Path, run_id: str, quiet: bool = False):
        self.dir, self.run_id, self.quiet = folder, run_id, quiet
        folder.mkdir(parents=True, exist_ok=True)
        self.events: list[dict] = []
        self.step, self.t0, self.lock = "", time.time(), threading.Lock()
        self.hide: dict[str, str] = {str(Path.home()): "~"}
        self.file = (folder / "events.jsonl").open("a")

    def clean(self, v):
        if isinstance(v, str):
            for k in sorted(self.hide, key=len, reverse=True):
                v = v.replace(k, self.hide[k])
            return scrub(v)
        if isinstance(v, dict):
            return {k: self.clean(x) for k, x in v.items()}
        return [self.clean(x) for x in v] if isinstance(v, (list, tuple)) else v

    def blob(self, text: str) -> str:
        return sha(text)[:16]

    def event(self, kind: str, **data) -> int:
        with self.lock:
            e = {"id": len(self.events) + 1, "at": round(time.time() - self.t0, 2), "step": data.pop("step", self.step), "kind": kind, **self.clean(data)}
            self.events.append(e)
            self.file.write(json.dumps(e, ensure_ascii=False) + "\n")
            self.file.flush()
        if not self.quiet:
            self.show(e)
        return e["id"]

    def show(self, e: dict) -> None:
        k, t = e["kind"], f"{e['at']:7.1f}s"
        if k == "step_start":
            print(f"{t}  ▸ {e['step']}", flush=True)
        elif k == "model_call":
            u = e.get("usage") or {}
            print(f"{t}    {e['role'].lower()} {e['model']}: {e['task']} → {e['outcome']}" + ("" if e["outcome"] == "cached" else f" ({sum(u.values())} tokens, {e['ms'] / 1000:.0f}s)"), flush=True)
        elif k in ("check", "correction", "decision", "gap", "failure"):
            print(f"{t}    {k}: {e.get('name', '')} {e.get('outcome', '')} {str(e.get('detail', ''))[:260]}".rstrip(), flush=True)

    @contextlib.contextmanager
    def node(self, name: str):
        self.step, t = name, time.time()
        self.event("step_start")
        try:
            yield
        except BaseException as x:
            self.event("step_end", ms=int((time.time() - t) * 1000), outcome="failed", detail=f"{type(x).__name__}: {x}"[:600])
            raise
        self.event("step_end", ms=int((time.time() - t) * 1000), outcome="ok")

    def summary(self) -> dict:
        calls = [e for e in self.events if e["kind"] == "model_call"]
        paid = [c for c in calls if c["outcome"] != "cached"]
        tokens = {k: sum((c.get("usage") or {}).get(k, 0) for c in paid) for k in USAGE}
        known = [c["cost_usd"] for c in paid if c.get("cost_usd") is not None]
        by: dict[str, dict] = {}
        for c in paid:
            m = by.setdefault(c.get("resolved") or c["model"], {"calls": 0, "tokens": 0, "cost_usd": 0.0, "roles": []})
            m["calls"] += 1
            m["tokens"] += sum((c.get("usage") or {}).values())
            m["cost_usd"] = round(m["cost_usd"] + (c.get("cost_usd") or 0), 6)
            m["roles"] = sorted({*m["roles"], c["role"]})
        return {"seconds": round(time.time() - self.t0, 1), "model_calls": len(paid), "cached_calls": len(calls) - len(paid), "failed_calls": sum(c["outcome"] == "failed" for c in paid),
                "retries": sum(c.get("attempt", 1) > 1 for c in paid), "corrections": sum(e["kind"] == "correction" for e in self.events), "tool_calls": sum(e["kind"] == "tool_call" for e in self.events),
                "tokens": tokens, "total_tokens": sum(tokens.values()), "cost_usd": round(sum(known), 6), "cost_basis": sorted({c["cost_basis"] for c in paid if c.get("cost_basis")}),
                "calls_without_usage": sum(not c.get("usage") for c in paid), "calls_without_cost": len(paid) - len(known), "by_model": by}

    def finish(self, status: str, **info) -> dict:
        doc = {"schema": 1, "run": {"id": self.run_id, "status": status, "started": datetime.fromtimestamp(self.t0, timezone.utc).isoformat(timespec="seconds"), **self.clean(info)}, "summary": self.summary(), "events": self.events}
        (self.dir / "trace.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        self.file.close()
        return doc
