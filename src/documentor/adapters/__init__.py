"""Language adapters. A new language is one class here; the workflow does not change."""
from __future__ import annotations

from ..config import ConfigError
from .go import GoAdapter
from .php import PhpAdapter

ADAPTERS = {a.name: a for a in (GoAdapter, PhpAdapter)}


def pick(want: str, files: list[str]):
    if want != "auto":
        if want not in ADAPTERS:
            raise ConfigError(f"DOC_LANGUAGE_ADAPTER must be auto or one of {', '.join(ADAPTERS)}")
        return ADAPTERS[want]
    score = {n: a.detect(files) for n, a in ADAPTERS.items()}
    best = max(score, key=score.get)
    if not score[best]:
        raise ConfigError("no supported language found (Go with a go.mod, or PHP)")
    return ADAPTERS[best]
