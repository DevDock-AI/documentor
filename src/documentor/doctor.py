"""What this machine needs. `documentor doctor` shows everything; a run checks the same list before it starts.
Only `doctor --install` installs something, after it has shown the commands and got a yes."""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import httpx

from .config import ROLES, ROOT, Config

GO, GO_SCANNER, PHP = (1, 22), (1, 26), (8, 2)


@dataclass
class Need:
    name: str
    ok: bool
    found: str = ""    # version or place, or what is wrong
    fix: str = ""      # a command to run or a page to open
    required: bool = True


def _out(*cmd: str) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
        return (r.stdout + r.stderr).strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _version(text: str) -> tuple[int, ...]:
    m = re.search(r"(\d+)\.(\d+)", text)
    return (int(m[1]), int(m[2])) if m else ()


def _get(brew: str, page: str) -> str:
    return f"brew install {brew}" if sys.platform == "darwin" and shutil.which("brew") else page


def git() -> Need:
    ok = bool(shutil.which("git")) and bool(_out("git", "--version"))  # macOS has a stand-in that only offers to install it
    return Need("Git", ok, _out("git", "--version").removeprefix("git version ") if ok else "not installed", "xcode-select --install" if sys.platform == "darwin" else "https://git-scm.com/downloads")


def go(required: bool = True) -> list[Need]:
    fix = _get("go", "https://go.dev/dl/")
    if not shutil.which("go"):
        return [Need("Go", False, "not installed", fix, required)]
    text = _out("go", "env", "GOVERSION")
    v = _version(text)
    if v < GO:
        return [Need("Go", False, f"{text or 'unknown version'}, needs {GO[0]}.{GO[1]} or newer", fix, required)]
    if v < GO_SCANNER and _out("go", "env", "GOTOOLCHAIN").startswith("local"):
        return [Need("Go", False, f"{text}, and GOTOOLCHAIN=local stops it from fetching Go {GO_SCANNER[0]}.{GO_SCANNER[1]} for the scanner", "go env -w GOTOOLCHAIN=auto", required)]
    return [Need("Go", True, text, required=required)]


def php(required: bool = True) -> list[Need]:
    text = _out("php", "-r", "echo PHP_VERSION;") if shutil.which("php") else ""
    ok = _version(text) >= PHP
    return [Need("PHP", ok, text if ok else f"{text}, needs {PHP[0]}.{PHP[1]} or newer" if text else "not installed", _get("php", "https://www.php.net/downloads"), required),
            Need("Composer", bool(shutil.which("composer")), "installed" if shutil.which("composer") else "not installed", _get("composer", "https://getcomposer.org/download/"), required)]


LANGUAGES = {"go": go, "php": php}


def models(c: Config, deep: bool = False) -> list[Need]:
    """The programs or servers behind the configured roles. `deep` also asks whether they are logged in or answer; no model is called."""
    out = []
    for p in dict.fromkeys(c.route(r).provider for r in ROLES):
        if p in ("claude_cli", "codex_cli"):
            name, var, page, status, login = {"claude_cli": ("Claude Code", "CLAUDE_BIN", "https://code.claude.com/docs/en/setup", ("auth", "status"), "auth login"),
                                              "codex_cli": ("Codex", "CODEX_BIN", "npm install -g @openai/codex", ("login", "status"), "login")}[p]
            exe = c.s(var, p.removesuffix("_cli"))
            if not shutil.which(exe):
                out.append(Need(name, False, f"command not found: {exe}", f"{page}  (or another DOC_PROVIDER in .env)"))
            elif deep and not _out(exe, *status):
                out.append(Need(name, False, "no login found", f"{exe} {login}"))
            else:
                out.append(Need(name, True, "installed, logged in" if deep else "installed"))
        elif p == "gpt_cli":
            out.append(Need(p, False, "has no adapter yet", "set another DOC_PROVIDER in .env"))
        elif deep:
            kind = "ANTHROPIC" if p == "anthropic" else "OPENAI"
            try:
                httpx.get(c.s(f"{kind}_BASE_URL", "https://api.anthropic.com/v1" if kind == "ANTHROPIC" else "https://api.openai.com/v1"), timeout=8)  # any answer will do; no key is sent
                out.append(Need(p, True, "the server answers; key and model were not tried"))
            except (httpx.HTTPError, httpx.InvalidURL) as e:
                out.append(Need(p, False, f"the server does not answer ({type(e).__name__})", f"check DOC_{kind}_BASE_URL in .env"))
    return out


def optional(c: Config) -> list[Need]:
    exe = c.s("GRAPHIFY_BIN", "graphify")
    on, have = c.b("GRAPHIFY", True), bool(shutil.which(exe) or (Path(sys.executable).parent / exe).exists())
    box = sys.platform == "darwin" and bool(shutil.which("sandbox-exec"))
    return [Need("Graphify", have or not on, "installed" if have else "switched off" if not on else f"command not found: {exe}", "uv sync  (or DOC_GRAPHIFY=false in .env)", required=on),
            Need("Sandbox", box, "macOS sandbox" if box else "none on this system; project code runs without isolation", "run documentor in a container if you do not trust the project", required=False)]


def everything(c: Config, languages: list[str] | None = None) -> list[Need]:
    """Without a project the languages are unknown: one of them is enough."""
    if languages is None:
        groups = {n: f(False) for n, f in LANGUAGES.items()}
        if not any(all(x.ok for x in g) for g in groups.values()):
            for g in groups.values():
                for x in g:
                    x.required = True
        tools = [x for g in groups.values() for x in g]
    else:
        tools = [x for n in languages for x in LANGUAGES[n]()]
    return [git(), *tools, *models(c, deep=True), *optional(c)]


def missing(needs: list[Need]) -> str:
    """One message with all that has to be fixed, or ''."""
    bad = [n for n in needs if n.required and not n.ok]
    return "this machine is not ready. Nothing was changed and no model was called.\n" + "\n".join(f"  {n.name}: {n.found}\n    fix: {n.fix}" for n in bad) + "\nSee everything with: uv run documentor doctor" if bad else ""


def commands(needs: list[Need]) -> list[str]:
    """Missing programs that a package manager can install without further questions. Pages, logins and settings stay with the user."""
    return list(dict.fromkeys(n.fix for n in needs if n.required and not n.ok and (n.fix.startswith("brew install ") or n.fix.startswith("npm install ") and shutil.which("npm"))))


def install(cmds: list[str]) -> bool:
    for c in cmds:
        print(f"\n$ {c}", flush=True)
        if subprocess.run(c.split()).returncode:
            print(f"  failed: {c}")
            return False
    return True


def fetch(languages: list[str]) -> bool:
    """What a first run would fetch or build by itself, done now."""
    from .adapters.go import SWAG
    steps = {"go": [(["go", "build", "-o", "goscan", "."], "go"), (["go", "run", SWAG, "--version"], "go")], "php": [(["composer", "install", "--no-interaction", "--quiet"], "php")]}
    ok = True
    for n in languages:
        for cmd, folder in steps[n]:
            print(f"$ {' '.join(cmd)}", flush=True)
            ok &= subprocess.run(cmd, cwd=ROOT / "tools" / folder).returncode == 0
    return ok


def table(needs: list[Need], known: bool) -> str:
    lines = [f"  {'ok' if n.ok else 'MISSING' if n.required else 'optional':<9} {n.name:<12} {n.found}" + ("" if n.ok else f"\n{'':<24} fix: {n.fix}") for n in needs]
    lines.append("\n  Fetched on first use, nothing to install: Python packages, swag, the Go and PHP scanners.\n  Never needed: Obsidian, Postman, Docker.")
    if not known:
        lines.append("  Go is for Go projects, PHP and Composer for PHP projects; one language is enough. With --repo only that project's language is checked.")
    bad = sum(n.required and not n.ok for n in needs)
    return "\n".join(lines) + ("\n\nReady." if not bad else f"\n\n{bad} to fix.")
