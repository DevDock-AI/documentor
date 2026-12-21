"""The managed block in the agent instruction file (AGENTS.md or the spelling the project already uses)."""
from __future__ import annotations

import re
from pathlib import Path

from ..repository import BEGIN, END, agent_block


def commands(run) -> list[str]:
    """Commands that the project really defines."""
    out, x = [], run.x
    if "Makefile" in x.files:
        have = set(re.findall(r"(?m)^([a-z][\w-]*)\s*:(?!=)", x.text("Makefile")))
        out += [f"make {t}" for t in ("run", "check", "test", "lint", "build") if t in have]
    if run.adapter.name == "go" and "make check" not in out:
        out += ["go build ./...", "go vet ./...", "go test ./..."]
    if "composer.json" in x.files:
        import json
        try:
            out += [f"composer {s}" for s in ("test", "lint") if s in json.loads(x.text("composer.json")).get("scripts", {})]
        except ValueError:
            pass
    return out


def render(run, current: bytes, files: set[str]) -> tuple[bytes, str]:
    o = run.repo.out
    lines = [BEGIN, "## Project documentation for agents", "", f"- Guide: [{o}/DOCUMENTATION.md]({o}/DOCUMENTATION.md). Read the section you need, not the whole file."]
    if run.spec_file:
        lines.append(f"- API contract: [{run.spec_file}]({run.spec_file}), source: {run.spec_source}. Never edit it by hand.")
    if f"{o}/memory/index.md" in files:
        lines.append(f"- Task notes: start at [{o}/memory/index.md]({o}/memory/index.md) and follow only relevant links.")
    if f"{o}/graphify/README.md" in files:
        lines.append(f"- Code graph: [{o}/graphify/README.md]({o}/graphify/README.md). Use it to find callers before changing a symbol.")
    if f"{o}/postman/README.md" in files:
        lines.append(f"- API client: [{o}/postman/README.md]({o}/postman/README.md).")
    cmds = commands(run)
    if cmds:
        lines.append("- Commands: " + ", ".join(f"`{c}`" for c in cmds) + ".")
    top = [c for c in run.texts.get("rules", {}).get("claims", [])][:4]
    if top:
        lines += ["", "Rules that are easy to break:", *[f"- {c['title'].rstrip('.')}: `{c['symbol']}`" for c in top]]
    lines += ["", f"After a code change run documentor again. The notes are stale when `source_digest` in [{o}/manifest.json]({o}/manifest.json) no longer matches; the API annotations above the handlers belong to the generator.", END]
    block = "\n".join(lines)
    text = current.decode()
    span = agent_block(text)
    if span:  # replace in place: every byte around the block stays
        return (text[: span[0]] + block + text[span[1]:]).encode(), block
    return (text + ("" if not text or text.endswith("\n") else "\n") + ("\n" if text.strip() else "") + block + "\n").encode(), block
