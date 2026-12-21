"""Running tools. Target code (build, tests, the service) runs with a scrubbed environment in a sandbox."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

from .config import ConfigError
from .trace import Trace

KEEP = ("PATH", "HOME", "USER", "LANG", "LC_ALL", "TMPDIR", "GOPATH", "GOMODCACHE", "GOCACHE", "GOPROXY", "GOFLAGS", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY")
PRIVATE = (".ssh", ".aws", ".gnupg", ".claude", ".claude.json", ".codex", ".kube", ".docker", ".netrc", ".config/gh", ".config/gcloud", "Library/Keychains", "Library/Application Support", "Documents", "Desktop", "Downloads")


class Executor:
    def __init__(self, trace: Trace, writable: list[Path], sandbox: str = "auto"):
        self.trace, self.writable = trace, writable
        self.sandbox = sandbox != "off" and sys.platform == "darwin" and shutil.which("sandbox-exec") is not None
        if not self.sandbox:
            trace.event("gap", name="sandbox", detail="no sandbox (not macOS, or DOC_SANDBOX=off); project commands run with a scrubbed environment only")

    def preflight(self) -> bool:
        """Can this machine run project code at all? A problem here is ours, not the project's. Returns whether local ports may be opened."""
        if self.sandbox:
            r = subprocess.run(self._wrap(["/usr/bin/true"], False), capture_output=True, text=True)
            if r.returncode:
                raise ConfigError(f"the macOS sandbox cannot start here ({r.stderr.strip()[-160:]}), probably because documentor itself runs inside a sandbox. The project was not tested and no model was called. Run it from a normal terminal, or set DOC_SANDBOX=off if the outer sandbox is enough")
        try:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
            return True
        except OSError as e:
            self.trace.event("gap", name="local ports", detail=f"this environment does not allow local ports ({e}); the service and tests that open a port cannot run")
            return False

    def env(self, **extra: str) -> dict[str, str]:
        return {k: os.environ[k] for k in KEEP if k in os.environ} | extra

    def _wrap(self, cmd: list[str], network: bool) -> list[str]:
        if not self.sandbox:
            return cmd
        home = Path.home()
        rules = ["(version 1)", "(allow default)", "(deny file-write*)", '(allow file-write* (literal "/dev/null") (literal "/dev/stdout") (literal "/dev/stderr") (regex #"^/dev/(tty|fd|dtrace).*") (subpath "/private/tmp") (subpath "/private/var/folders"))']
        rules += [f'(allow file-write* (subpath "{p.resolve()}"))' for p in self.writable]
        rules += [f'(deny file-read* (subpath "{home / p}"))' for p in PRIVATE]
        if not network:
            rules += ["(deny network-outbound)", '(allow network-outbound (remote ip "localhost:*"))', "(allow network-outbound (remote unix-socket))"]
        return ["sandbox-exec", "-p", "\n".join(rules), *cmd]

    def run(self, cmd: list[str], cwd: Path, *, target_code: bool = False, network: bool = False, timeout: int = 600, label: str = "", **env: str) -> subprocess.CompletedProcess:
        t = time.time()
        real = self._wrap(cmd, network) if target_code else cmd
        if target_code:  # project code must not write into caches shared with the user's other work
            env = {"GOCACHE": str(self.writable[0] / "gocache"), **env}
        try:
            r = subprocess.run(real, cwd=cwd, env=self.env(**env), capture_output=True, text=True, errors="replace", timeout=timeout, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired as e:
            out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else e.stdout or ""
            r = subprocess.CompletedProcess(cmd, 124, out, f"timed out after {timeout}s")
        except FileNotFoundError:
            raise ConfigError(f"required tool not found: {cmd[0]}") from None
        name = label or " ".join(Path(c).name if i == 0 else c for i, c in enumerate(cmd[:5]))
        self.trace.event("tool_call", tool=name[:160], args=[a[:200] for a in cmd[:12]], exit_code=r.returncode, ms=int((time.time() - t) * 1000), sandboxed=target_code and self.sandbox, output_hash=self.trace.blob(r.stdout + r.stderr), **({"diagnostic": (r.stderr or r.stdout)[-400:]} if r.returncode else {}))
        return r

    def spawn(self, cmd: list[str], cwd: Path, log: Path, **env: str) -> subprocess.Popen:
        return subprocess.Popen(self._wrap(cmd, False), cwd=cwd, env=self.env(**env), stdout=log.open("w"), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
