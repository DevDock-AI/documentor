"""Typed settings. Order: defaults, the orchestrator's private .env, process environment, command line."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[2]
ROLES = ("TRIAGE", "GUIDE", "RULES", "REPAIR", "REVIEW", "DEEP")
EFFORTS = ("none", "low", "medium", "high", "xhigh", "max")
PROVIDERS = ("claude_cli", "codex_cli", "gpt_cli", "openai_responses", "openai_chat", "anthropic")
MODELS = {"TRIAGE": "haiku", "GUIDE": "sonnet", "RULES": "opus", "REPAIR": "sonnet", "REVIEW": "opus", "DEEP": "fable"}


class ConfigError(Exception):
    """Something the user has to fix; shown without a stack trace."""


@dataclass(frozen=True)
class Route:
    provider: str
    model: str
    effort: str = ""  # reasoning level; empty means the provider's own default


@dataclass
class Config:
    env: dict[str, str] = field(default_factory=dict)

    def s(self, key: str, default: str = "") -> str:
        return (self.env.get("DOC_" + key) or "").strip() or default

    def b(self, key: str, default: bool) -> bool:
        v = self.s(key).lower()
        if v and v not in ("1", "true", "yes", "on", "0", "false", "no", "off"):
            raise ConfigError(f"DOC_{key} must be true or false, not {v!r}")
        return v in ("1", "true", "yes", "on") if v else default

    def n(self, key: str, default: float) -> float:
        try:
            return float(self.s(key, str(default)))
        except ValueError:
            raise ConfigError(f"DOC_{key} must be a number") from None

    @property
    def max_cost(self) -> float | None:
        """USD per run. Not set at all: 1. Set but blank: no limit."""
        return self.n("MAX_COST_USD", 1.5) if self.env.get("DOC_MAX_COST_USD", "1.5").strip() else None

    @property
    def strict(self) -> bool:
        """strict: a call starts only if its worst case fits. estimate: typical answers are assumed, so a run can end slightly above a limit."""
        mode = self.s("BUDGET_MODE", "estimate")
        if mode not in ("estimate", "strict"):
            raise ConfigError(f"DOC_BUDGET_MODE must be estimate or strict, not {mode!r}")
        return mode == "strict"

    @property
    def low_usage(self) -> bool:
        return self.b("LOW_USAGE", False)

    @property
    def profile(self) -> str:
        return self.s("PROFILE", "full")

    @property
    def output(self) -> str:
        return self.s("OUTPUT_DIR", "documentor").strip("/")

    @property
    def state(self) -> Path:
        p = Path(self.s("STATE_DIR", ".documentor-state")).expanduser()
        return p if p.is_absolute() else ROOT / p

    @property
    def single_model(self) -> bool:
        """One model plays every role, so a DEEP second opinion would add cost and no new view."""
        return self.low_usage or bool(self.s("OVERRIDE_ALL_MODELS"))

    def route(self, role: str) -> Route:
        """DOC_OVERRIDE_ALL_MODELS wins, then DOC_LOW_USAGE (the TRIAGE route for everyone), then the role's own settings."""
        common, one = self.s("PROVIDER", "claude_cli"), self.s("OVERRIDE_ALL_MODELS")
        src = "TRIAGE" if self.low_usage else role
        provider, model = (common, one) if one else (self.s(f"{src}_PROVIDER", common), self.s(f"{src}_MODEL", MODELS[src]))
        effort = self.s(f"{role}_EFFORT") or (self.s("HAIKU_EFFORT", "medium") if "haiku" in model.lower() else self.s("EFFORT", "low"))
        if effort not in EFFORTS:
            raise ConfigError(f"reasoning effort for {role} must be one of {', '.join(EFFORTS)}, not {effort!r}")
        return Route(provider, model, "" if effort == "none" else effort)

    def feature(self, name: str) -> bool:
        """Optional outputs. The submission profile keeps the service diff small."""
        return self.b(name, True) and not (self.profile == "submission" and name in ("MEMORY", "SWAGGER_UI", "POSTMAN"))

    def validate(self) -> None:
        if self.profile not in ("full", "submission"):
            raise ConfigError("DOC_PROFILE must be full or submission")
        if self.s("WRITE_MODE", "apply") not in ("apply", "patch"):
            raise ConfigError("DOC_WRITE_MODE must be apply or patch")
        if self.s("DEEP_POLICY", "on_conflict") not in ("on_conflict", "off"):
            raise ConfigError("DOC_DEEP_POLICY must be on_conflict or off")
        if self.s("RECHECK", "delivery") not in ("delivery", "quick"):
            raise ConfigError("DOC_RECHECK must be delivery or quick")
        if self.s("LANGUAGE", "en") != "en":
            raise ConfigError("only DOC_LANGUAGE=en is supported")
        if not self.output or ".." in Path(self.output).parts or Path(self.output).is_absolute():
            raise ConfigError("DOC_OUTPUT_DIR must be a folder inside the analyzed repository")
        for role in ROLES:
            r = self.route(role)
            if r.provider not in PROVIDERS:
                raise ConfigError(f"unknown provider {r.provider!r} for {role}; use one of {', '.join(PROVIDERS)}")
            if r.provider == "anthropic" and not self.s("ANTHROPIC_API_KEY"):
                raise ConfigError(f"{role} uses anthropic but DOC_ANTHROPIC_API_KEY is empty")
            if r.provider.startswith("openai") and not self.s("OPENAI_API_KEY") and "api.openai.com" in self.s("OPENAI_BASE_URL", "https://api.openai.com/v1"):
                raise ConfigError(f"{role} uses {r.provider} but DOC_OPENAI_API_KEY is empty")
            if not r.provider.startswith("claude") and r.provider != "anthropic" and r.model in MODELS.values():
                raise ConfigError(f"{role}: model {r.model!r} is a Claude alias; set DOC_{role}_MODEL to a model served by {r.provider}")
            if r.provider == "anthropic" and r.model in MODELS.values():
                raise ConfigError(f"{role}: the Anthropic API needs a full model id, {r.model!r} is a Claude Code alias")

    def public(self) -> dict:
        """Effective settings that are safe to print and to store in a trace."""
        return {"profile": self.profile, "low_usage": self.low_usage, "routes": {r: f"{self.route(r).provider}/{self.route(r).model}" for r in ROLES}, "effort": {r: self.route(r).effort or "provider default" for r in ROLES},
                "features": {f: self.feature(f) for f in ("GRAPHIFY", "MEMORY", "SWAGGER_UI", "POSTMAN", "HTML_REPORT")},
                "limits": {"run_seconds": self.n("MAX_RUN_SECONDS", 900), "total_tokens": self.n("MAX_TOTAL_TOKENS", 400000), "cost_usd": self.max_cost, "corrections": self.n("MAX_CORRECTION_ROUNDS", 3)}}


def load(overrides: dict[str, str] | None = None, env_file: Path = ROOT / ".env") -> Config:
    env = {k: v or "" for k, v in dotenv_values(env_file, interpolate=False).items()} if env_file.exists() else {}
    env |= {k: v for k, v in os.environ.items() if k.startswith("DOC_")}
    env |= {f"DOC_{k}": v for k, v in (overrides or {}).items() if v is not None}
    c = Config(env)
    c.validate()
    return c
