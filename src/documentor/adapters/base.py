"""The contract between the language-neutral core and a language."""
from __future__ import annotations

import abc
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..execute import Executor


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    skipped: bool = False
    absent: bool = False  # the project has nothing of this kind
    warnings: str = ""  # set for a tool that only warns: its messages without line numbers, so that before and after can be compared


@dataclass
class Insertion:
    """Text added to a source file at a byte offset. Only comments are ever inserted."""
    file: str
    offset: int
    text: str


@dataclass
class Service:
    cmd: list[str]
    cwd: Path
    env: dict[str, str] = field(default_factory=dict)


class Adapter(abc.ABC):
    """`scan` returns the facts format defined by the structs at the top of tools/go/scan.go; everything else in the core is neutral."""

    name: str
    extensions: tuple[str, ...]
    fence: str
    spec_version: str
    verify = True  # True: project code may run (its tests, the service)

    def __init__(self, ex: Executor):
        self.ex = ex

    @staticmethod
    @abc.abstractmethod
    def detect(files: list[str]) -> int: ...

    @abc.abstractmethod
    def prepare(self, root: Path) -> None:
        """Fetch what the toolchain needs (may use the network, must not run project code)."""

    @abc.abstractmethod
    def scan(self, root: Path, files: list[str]) -> dict[str, Any]: ...

    @abc.abstractmethod
    def fingerprints(self, root: Path, files: list[str]) -> dict[str, str]:
        """Hash of each file's code tokens, ignoring comments."""

    @abc.abstractmethod
    def checks(self, root: Path, only: str = "") -> list[Check]:
        """Build, lint and, if `self.verify`, test. Only the tests run project code."""

    @abc.abstractmethod
    def annotate(self, endpoints: list[dict], scan: dict, root: Path, title: str) -> list[Insertion]: ...

    @abc.abstractmethod
    def generate_spec(self, root: Path, out: Path, scan: dict) -> str:
        """Write swagger.json and swagger.yaml from the annotations in `root`; return an error text or ''."""

    def avoid(self, error: str, scan: dict) -> list[str]:
        """Types the generator cannot read, according to its error. The next `annotate` describes them field by field."""
        return []

    @abc.abstractmethod
    def service(self, root: Path, scan: dict, build: Path, port: int) -> Service | None: ...

    # Shared classification helpers.
    def is_source(self, f: str) -> bool:
        return f.endswith(self.extensions)

    @abc.abstractmethod
    def is_test(self, f: str) -> bool: ...

    @abc.abstractmethod
    def modules(self, files: dict[str, int]) -> dict[str, list[str]]:
        """Group non-test source files (with sizes) into modules."""

    def forbidden_comment(self, text: str) -> str:
        """Why an inserted comment could change behaviour, or ''."""
        return ""


def clean(s: str, limit: int = 300) -> str:
    """Make model prose safe inside a source comment."""
    s = re.sub(r"\s+", " ", s or "").replace("*/", "* /").replace("/*", "/ *").replace("`", "'").strip()
    if len(s) <= limit:
        return s
    end = max(s.rfind(x, 0, limit) for x in (". ", "; "))
    return s[: end + 1].rstrip("; ") + ("." if s[end] == ";" else "") if end > limit // 3 else s[: limit - 3].rsplit(" ", 1)[0] + "..."


def with_codes(r: dict) -> str:
    """Response description that always names the machine-readable error codes."""
    missing = [c for c in r.get("codes", []) if c not in r["description"]]
    return r["description"].rstrip() + (f" Error codes: {', '.join(missing)}." if missing else "")
