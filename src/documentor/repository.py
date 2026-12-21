"""The analyzed repository: checkout, immutable snapshot, owned comment blocks, manifest and publication."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config, ConfigError
from .trace import sha

MAX_FILE = 5_000_000
SKIP_DIRS = {".git", "vendor", "node_modules", ".venv", "__pycache__", ".idea", ".vscode", "graphify-out", "dist", ".next"}
PRIVATE = re.compile(r"(^|/)(\.env(\.(?!example$|dist$|sample$|template$)[^/]*)?|id_rsa[^/]*|[^/]*\.(pem|key|p12|pfx|sqlite3?|db|dump)|credentials[^/]*\.json|auth\.json)$", re.I)
BEGIN, END = "<!-- documentor:begin -->", "<!-- documentor:end -->"


class Conflict(Exception):
    """Generated and human edits collide; nothing is overwritten."""


def git(cwd: Path, *a: str, check: bool = True) -> str:
    r = subprocess.run(["git", *a], cwd=cwd, capture_output=True, text=True, errors="replace")
    if check and r.returncode:
        raise ConfigError(f"git {a[0]} failed: {r.stderr.strip()[-300:]}")
    return r.stdout if r.returncode == 0 else ""


def checkout(repo: str, ref: str, base: Path) -> Path:
    """A URL is cloned to its own new folder; a local path is used as it is."""
    if not re.match(r"(https?|ssh|git|file)://|[\w.-]+@[\w.-]+:", repo):
        p = Path(repo).expanduser().resolve()
        if not p.is_dir():
            raise ConfigError(f"{repo} is not a folder")
        if ref and git(p, "rev-parse", "HEAD").strip() != git(p, "rev-parse", ref + "^{commit}").strip():
            raise ConfigError("--ref differs from the checked out revision; check it out yourself, a local tree is never switched")
        return p
    base.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^\w.-]", "-", repo.rstrip("/").rsplit("/", 1)[-1].removesuffix(".git")) or "repo"
    dest = next(d for i in range(1, 10000) if not (d := base / (name if i == 1 else f"{name}-{i}")).exists())
    git(base, "clone", "-q", "--", repo, str(dest))
    if ref:
        git(dest, "checkout", "-q", "--detach", ref)
    return dest


def agent_block(text: str) -> tuple[int, int] | None:
    """Span of the managed region, None when there is none."""
    b, e = text.count(BEGIN), text.count(END)
    if b == e == 0:
        return None
    i, j = text.find(BEGIN), text.find(END)
    if b != 1 or e != 1 or j < i:
        raise Conflict("malformed documentor markers in the agent instruction file")
    return i, j + len(END)


@dataclass
class Snapshot:
    target: Path
    root: Path                                  # staged copy without any generated content
    files: list[str] = field(default_factory=list)
    source: dict[str, str] = field(default_factory=dict)  # hash of each project file as found in the target
    before: dict[str, str] = field(default_factory=dict)  # the same plus everything in the output folder
    modes: dict[str, int] = field(default_factory=dict)   # permissions of the files in `before`
    edited: list[str] = field(default_factory=list)       # generated documents that a person changed
    unread: list[str] = field(default_factory=list)       # too large, or a link
    manifest: dict = field(default_factory=dict)
    digest: str = ""
    head: str = ""
    dirty: bool = False


class Repository:
    def __init__(self, target: Path, cfg: Config):
        self.target, self.c, self.out = target, cfg, cfg.output
        self.manifest_path = target / self.out / "manifest.json"
        self.journal = cfg.state / "journal" / sha(str(target))[:16]
        # On macOS DOCUMENTATION.MD and DOCUMENTATION.md are one file.
        self.folds = self.manifest_path.is_file() and self.manifest_path.with_name("MANIFEST.JSON").is_file()
        self.overwrite = cfg.b("OVERWRITE", False)
        self.unread: list[str] = []

    def listing(self) -> list[str]:
        if git(self.target, "rev-parse", "--is-inside-work-tree", check=False).strip() == "true":
            names = [x for x in git(self.target, "ls-files", "-z", "-co", "--exclude-standard", ".").split("\0") if x]
        else:
            names = [str(p.relative_to(self.target)) for p in self.target.rglob("*") if p.is_file()]
        keep, self.unread = [], []
        for n in sorted(set(names)):
            p = Path(n)
            if SKIP_DIRS & set(p.parts[:-1]) or p.parts[0] == self.out or PRIVATE.search(n):
                continue
            f = self.target / n
            if f.is_file():
                (self.unread if f.is_symlink() or f.stat().st_size >= MAX_FILE else keep).append(n)
        return keep

    def manifest(self) -> dict:
        try:
            return json.loads(self.manifest_path.read_text())
        except (OSError, ValueError):
            return {}

    def agent_file(self) -> str:
        """Keep an existing spelling; two spellings are a collision."""
        have = [p.name for p in self.target.iterdir() if p.name.lower() == "agents.md"]
        if len(have) > 1:
            raise Conflict(f"several agent instruction files exist: {', '.join(sorted(have))}")
        return have[0] if have else self.c.s("AGENT_FILE", "AGENTS.md")

    def snapshot(self, dest: Path) -> Snapshot:
        m, s = self.manifest(), Snapshot(self.target, dest)
        s.manifest, blocks, agent = m, m.get("blocks", {}), self.agent_file()
        hashes = {}
        for n in self.listing():
            data = (self.target / n).read_bytes()
            s.source[n] = sha(data)
            for text in blocks.get(n, []):
                data = self._strip(n, data, text)
            if n == agent:
                data = self.strip_agent(data, m)
                if not data.strip():
                    continue
            (dest / n).parent.mkdir(parents=True, exist_ok=True)
            (dest / n).write_bytes(data)
            runs = os.access(self.target / n, os.X_OK)
            (dest / n).chmod(0o755 if runs else 0o644)
            s.files.append(n)
            hashes[n] = sha(data) + ("x" if runs else "")
        s.digest, s.unread = sha(hashes), self.unread
        s.before = s.source | self.documents()
        s.modes = {f: (self.target / f).stat().st_mode & 0o777 for f in s.before if (self.target / f).is_file()}
        owned = m.get("artifacts", {})
        s.edited = [f for f, h in owned.items() if f in s.before and f not in s.source and s.before[f] != h]
        if not m:  # documents nobody claims: written by a person, or the manifest was lost
            s.edited = [f for f in s.before if f not in s.source and f.lower() == f"{self.out}/documentation.md"]
        if s.edited and not self.overwrite:
            raise Conflict(f"edited by hand or not generated by documentor: {', '.join(sorted(s.edited)[:5])}. Nothing was changed. Move your text elsewhere, or run with --overwrite to replace it; a copy is kept")
        s.head = git(self.target, "rev-parse", "HEAD", check=False).strip()
        s.dirty = bool(git(self.target, "status", "--porcelain", "--", ".", check=False).strip())
        if not s.files:
            raise ConfigError("no readable files in the repository")
        return s

    @staticmethod
    def _strip(name: str, data: bytes, text: str) -> bytes:
        b = text.encode()
        if data.count(b) == 1:
            return data.replace(b, b"", 1)
        left = [l for l in text.splitlines() if re.search(r"@(Router|OA\\\w+\(|title)", l) and l.strip().encode() in data]
        if left or data.count(b) > 1:
            raise Conflict(f"{name}: a generated comment block was edited by hand near \"{(left or [text])[0].strip()[:80]}\". Restore it (git checkout) or delete the whole block, then run again")
        return data  # removed together with its handler

    @staticmethod
    def strip_agent(data: bytes, m: dict) -> bytes:
        """The human part, with one final newline, so that adding or removing the block never changes the source digest."""
        text = data.decode()
        span = agent_block(text)
        if not span:
            return (text.rstrip("\n") + "\n").encode()
        if m.get("agent_block") and sha(text[span[0]:span[1]]) != m["agent_block"]:
            raise Conflict("the managed block of the agent instruction file was edited by hand; move that text outside the markers")
        before, after = text[: span[0]].rstrip("\n"), text[span[1]:].strip("\n")
        return ("\n\n".join(t for t in (before, after) if t) + "\n").encode()

    def unchanged(self, s: Snapshot, generator: str) -> bool:
        """The published result still belongs to this source and nobody touched it."""
        m = s.manifest
        return bool(m) and m.get("source_digest") == s.digest and m.get("generator") == generator and all(
            (self.target / f).is_file() and sha((self.target / f).read_bytes()) == h for f, h in m.get("artifacts", {}).items())

    # Publication ---------------------------------------------------------------
    def plan(self, s: Snapshot, outputs: dict[str, bytes]) -> dict[str, bytes | None]:
        """Writes (or deletions of stale owned files) that differ from the target."""
        owned = s.manifest.get("artifacts", {})
        writes: dict[str, bytes | None] = {}
        respelled = {f.lower() for f in owned if f not in outputs}  # DOCUMENTATION.MD and .md are one file on macOS
        for f, data in outputs.items():
            p = self.target / f
            if f.lower() in respelled:
                writes[f] = data
                continue
            if p.is_file():
                cur = p.read_bytes()
                if cur == data:
                    continue
                inside = Path(f).parts[0] == self.out
                if inside and f not in owned and Path(f).name != "manifest.json":
                    if not self.overwrite:
                        raise Conflict(f"{f} exists but was not generated by documentor")
                    s.edited.append(f)
            writes[f] = data
        for f in owned:
            if f not in outputs and Path(f).parts[0] == self.out and (self.target / f).is_file():
                if sha((self.target / f).read_bytes()) == owned[f]:
                    writes[f] = None
        return writes

    def documents(self) -> dict[str, str]:
        """Hash of every file in the output folder, except the traces of earlier runs."""
        top = self.target / self.out
        return {str(p.relative_to(self.target)): sha(p.read_bytes()) for p in top.rglob("*") if p.is_file() and p.relative_to(top).parts[0] != "runs"} if top.is_dir() else {}

    def _hash(self, f: str) -> str | None:
        p = self.target / f
        return sha(p.read_bytes()) if p.is_file() else None

    def expected(self, s: Snapshot, f: str) -> str | None:
        """What the run saw at its start: a hash, or None for a file that did not exist. Never what is found later."""
        if f in s.before or not self.folds:
            return s.before.get(f)
        return next((h for k, h in s.before.items() if k.lower() == f.lower()), None)

    def still_current(self, s: Snapshot, files, done: dict[str, bytes | None] | None = None) -> None:
        """Every project file and every destination is as it was at the start of the run, apart from this run's own writes in `done`."""
        done = done or {}
        own = {f: None if d is None else sha(d) for f, d in done.items()}
        want = {f: h for f, h in (s.source | {f: h for f, h in own.items() if Path(f).parts[0] != self.out}).items() if h}
        now = {n: self._hash(n) for n in self.listing()}
        moved = [n for n in sorted(now.keys() | want.keys()) if now.get(n) != want.get(n)]
        gone = {f.lower() for f, h in own.items() if h is None} if self.folds else set()
        written = {f.lower() for f, h in own.items() if h} if self.folds else set()
        for f in files:
            p = self.target / f
            if f in own:
                ok = own[f] is None and f.lower() in written or self._hash(f) == own[f]
            else:
                ok = self._hash(f) == (None if f.lower() in gone else self.expected(s, f)) and (f not in s.modes or not p.is_file() or p.stat().st_mode & 0o777 == s.modes[f])
            if not ok and f not in moved:
                moved.append(f)
        if moved:
            raise Conflict(f"changed while documentor was running: {', '.join(moved[:5])}. Nothing of this run was kept, and those changes were left alone. Run the same command again; finished answers are stored")

    def _inside(self, f: str) -> None:
        """A destination must be a real path below the repository."""
        p = self.target / f
        if Path(f).is_absolute() or ".." in Path(f).parts or any(q.is_symlink() for q in (p, *p.parents) if q != self.target and self.target in q.parents):
            raise Conflict(f"{f} leads outside the repository or through a link; nothing was written")

    def back_up(self, s: Snapshot, files: list[str], dest: Path) -> None:
        for f in files:
            if (self.target / f).is_file():
                (dest / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(self.target / f, dest / f)
                if sha((dest / f).read_bytes()) != s.before.get(f):
                    raise Conflict(f"{f} changed while documentor was running. Nothing was written. Run the same command again")

    def publish(self, s: Snapshot, writes: dict[str, bytes | None]) -> None:
        """Replace files one by one, the manifest last. Each must still be what the run saw at its start.

        Originals go to a journal outside the repository first, so an interruption is undone at once or at the next start. Each
        replacement is atomic, the set is not; a program that writes between the last look and the replacement can still lose that write.
        """
        if not writes:
            return
        last = f"{self.out}/manifest.json"
        order = sorted(writes, key=lambda x: (x == last, x))
        for f in order:
            self._inside(f)
        shutil.rmtree(self.journal, ignore_errors=True)
        (self.journal / "files").mkdir(parents=True)
        entries = {}
        for f in order:
            old, p = self.expected(s, f), self.target / f
            data = p.read_bytes() if p.is_file() else None
            if (None if data is None else sha(data)) != old:
                shutil.rmtree(self.journal)
                raise Conflict(f"changed while documentor was running: {f}. Nothing was written. Run the same command again; finished answers are stored")
            if data is not None:
                (self.journal / "files" / f).parent.mkdir(parents=True, exist_ok=True)
                (self.journal / "files" / f).write_bytes(data)
            entries[f] = {"old": old, "new": None if writes[f] is None else sha(writes[f]), "mode": s.modes.get(f)}
        (self.journal / "tmp").write_text(json.dumps(entries))
        os.replace(self.journal / "tmp", self.journal / "journal.json")
        done: dict[str, bytes | None] = {}
        try:
            self.still_current(s, order)
            with (self.journal / "applied").open("a") as log:
                for f in order:
                    if f == last:  # the manifest vouches for all the others, so look at everything once more
                        self.still_current(s, order, done)
                    else:
                        self._unmoved(s, f, done)
                    log.write(json.dumps(f) + "\n")  # before the write: a planned file that was never touched must not be "restored"
                    log.flush()
                    self._put(f, writes[f])
                    done[f] = writes[f]
        except BaseException:  # Ctrl-C too
            self.recover()
            raise
        shutil.rmtree(self.journal)

    def _unmoved(self, s: Snapshot, f: str, done: dict) -> None:
        renamed = self.folds and any(g.lower() == f.lower() and d is None for g, d in done.items())
        if self._hash(f) != (None if renamed else self.expected(s, f)):
            raise Conflict(f"{f} changed while documentor was writing. That change was left alone and the files written so far were put back. Run the same command again; finished answers are stored")

    def recover(self) -> str:
        """Undo a publication that did not finish. Only files it wrote and nobody changed since are put back. Returns what was done."""
        try:
            entries = json.loads((self.journal / "journal.json").read_text())
            log = self.journal / "applied"
            applied = {json.loads(x) for x in log.read_text().splitlines()} if log.exists() else set()
        except (OSError, ValueError):
            shutil.rmtree(self.journal, ignore_errors=True)  # it stopped before the first write
            return ""
        left, back = [], 0
        for f, e in reversed(entries.items()):
            if f not in applied:
                continue
            self._tmp(f).unlink(missing_ok=True)
            now = self._hash(f)
            if now == e["old"]:
                continue
            if now != e["new"]:  # edited or deleted by somebody else
                left.append(f)
                continue
            self._put(f, (self.journal / "files" / f).read_bytes() if e["old"] else None)
            if e["mode"] is not None:
                (self.target / f).chmod(e["mode"])
            back += 1
        if left:
            kept = self.c.state / "backups" / f"interrupted-{self.journal.name}-{sha(entries)[:8]}"
            shutil.rmtree(kept, ignore_errors=True)
            kept.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self.journal / "files", kept)
        shutil.rmtree(self.journal, ignore_errors=True)
        return f"{back} files were put back" + (f"; changed since then and left alone: {', '.join(left)} (older versions in {kept})" if left else "")

    def _tmp(self, f: str) -> Path:
        p = self.target / f
        return p.with_name(f".{p.name}.documentor-tmp")

    def _put(self, f: str, data: bytes | None) -> None:
        p = self.target / f
        if data is None:
            p.unlink(missing_ok=True)
            while p.parent != self.target and p.parent.is_dir() and not any(p.parent.iterdir()):
                p = p.parent
                p.rmdir()
            return
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._tmp(f)
        tmp.write_bytes(data)
        if p.exists():
            tmp.chmod(p.stat().st_mode & 0o777)
        os.replace(tmp, p)

    def exclude_runs(self) -> None:
        """Run telemetry stays out of the service diff through the local Git exclude file."""
        d = git(self.target, "rev-parse", "--git-path", "info/exclude", check=False).strip()
        if d:
            f = (self.target / d).resolve()
            line = f"{self.out}/runs/"
            cur = f.read_text() if f.exists() else ""
            if line not in cur.splitlines():
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(cur + ("" if not cur or cur.endswith("\n") else "\n") + line + "\n")
