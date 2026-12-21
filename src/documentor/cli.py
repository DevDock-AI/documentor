"""documentor run | doctor | preview | explain"""
from __future__ import annotations

import argparse
import fcntl
import shutil
import sys
from pathlib import Path

from . import doctor
from .adapters import pick
from .config import ROOT, Config, ConfigError, load
from .renderers import viewer
from .repository import Repository, checkout
from .steps import STEPS
from .trace import Trace, sha
from .workflow import Run, new_run_id


def run(repo: str, cfg, ref: str = "", fresh: bool = False, transport=None, quiet: bool = False, start: str = "") -> Run:
    """One locked run; the trace is written whatever happens."""
    cfg.state.mkdir(parents=True, exist_ok=True)
    ready([doctor.git()], cfg, transport)
    target = checkout(repo, ref, ROOT / "work")
    ready(doctor.LANGUAGES[language(target, cfg)](), cfg, transport)
    with (cfg.state / f"lock-{sha(str(target))[:16]}").open("w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ConfigError("another documentor run is working on this repository") from None
        t = Trace(cfg.state / "runs" / new_run_id(), "", quiet)
        t.run_id = t.dir.name
        undone = Repository(target, cfg).recover()
        if undone:
            t.event("decision", name="an interrupted write was undone", detail=undone)
        r = Run(target, cfg, t, transport, fresh, start)
        t.event("configuration", name="effective", **cfg.public())
        status = r.execute()
        snap = getattr(r, "snap", None)
        doc = t.finish(status, project=target.name, reason=r.why, head=snap.head if snap else "", dirty=snap.dirty if snap else False, sandboxed=r.ex.sandbox, source_digest=snap.digest if snap else "", checks=r.checks, gaps=r.gaps,
                       changed=r.changed, artifacts={f: sha(d)[:16] for f, d in sorted(r.outputs.items())} if status in ("passed", "partial") else {}, settings=cfg.public())
        r.summary = doc["summary"]
        if cfg.b("HTML_REPORT", True):
            (t.dir / "index.html").write_text(viewer.render(doc, cfg))
        if cfg.s("WRITE_MODE", "apply") == "apply":
            try:  # local copy next to the documentation, kept out of Git
                Repository(target, cfg).exclude_runs()
                shutil.copytree(t.dir, target / cfg.output / "runs" / t.run_id, ignore=shutil.ignore_patterns("events.jsonl", "result.patch"))
            except OSError as e:
                print(f"trace not copied into the repository: {e}", file=sys.stderr)
        shutil.rmtree(r.work, ignore_errors=True)
        r.target = target
        return r


def language(target: Path, cfg) -> str:
    return pick(cfg.s("LANGUAGE_ADAPTER", "auto"), Repository(target, cfg).listing()).name


def ready(needs: list, cfg, transport=None) -> None:
    """Stop before any work, and name all that is missing at once. A missing model alone stops the run later, because an unchanged project needs none."""
    if doctor.missing(needs):
        raise ConfigError(doctor.missing(needs + ([] if transport else doctor.models(cfg))))


def report(r: Run) -> None:
    s = r.summary
    print(f"\n{r.status.upper()}  {r.target}")
    if r.status == "budget_exceeded":
        print("  Nothing was written. Finished answers are cached: raise the limit and run the same command to continue.")
    if r.why:
        print(f"  {r.why}")
    for c in r.checks:
        print(f"  {c['outcome']:<10} {c['name']}" + (f": {c['detail'][:160]}" if c["outcome"] != "passed" and c["detail"] else ""))
    cost = f"${s['cost_usd']:.4f}" + (" (partial)" if s["calls_without_cost"] else "") if s["model_calls"] != s["calls_without_cost"] or not s["model_calls"] else "cost unknown"
    print(f"  {s['seconds']}s, {s['model_calls']} model calls ({s['cached_calls']} cached), {s['total_tokens']} tokens, {cost}, {s['corrections']} corrections")
    if r.llm.unpriced:
        print("  the price of this model is unknown, so DOC_MAX_COST_USD was not applied")
    if not r.ex.sandbox:
        print("  the project's code ran without a sandbox (not macOS, or DOC_SANDBOX=off)")
    if r.backup:
        print(f"  your edited files were replaced; copies: {r.backup}")
    print(f"  {len(r.changed)} files changed, {len(r.gaps)} known gaps\n  trace: {r.t.dir / 'index.html'}")


def diagnose(repo: str | None, install: bool = False, yes: bool = False) -> int:
    folder = Path(repo).expanduser().resolve() if repo else None
    if folder and not folder.is_dir():
        raise ConfigError(f"{repo} is not a local folder; doctor --repo does not clone")
    try:
        cfg, wrong = load(), []
    except ConfigError as e:
        cfg, wrong = Config({}), [doctor.Need("Settings", False, str(e), "correct it in .env")]

    def look() -> tuple[list, list | None]:
        names = [language(folder, cfg)] if folder and doctor.git().ok else None
        return wrong + [n for n in doctor.everything(cfg, names) if not (wrong and n.name == "Claude Code")], names
    needs, names = look()
    print(doctor.table(needs, names is not None))
    if install:
        cmds = doctor.commands(needs)
        if cmds:
            print("\nTo install:\n" + "\n".join(f"  {c}" for c in cmds))
            if not yes and (not sys.stdin.isatty() or input("Run these commands? [y/N] ").strip().lower() not in ("y", "yes")):
                print("Nothing was installed." + ("" if sys.stdin.isatty() else " Add --yes to run without a question."))
                return 1
            if not doctor.install(cmds):
                return 1
            needs, names = look()
        print("\nFetching what a first run needs:")
        fetched = doctor.fetch([n for n in names or doctor.LANGUAGES if all(x.ok for x in doctor.LANGUAGES[n]())])
        if cmds:
            print("\n" + doctor.table(needs, names is not None))
        if not fetched:
            print("\nSomething could not be fetched; see the messages above.")
        return 1 if doctor.missing(needs) or not fetched else 0
    return 1 if doctor.missing(needs) else 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="documentor", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("run", help="document a repository")
    a.add_argument("--repo", required=True, help="local folder or Git URL")
    a.add_argument("--ref", default="", help="revision to check out when --repo is a URL")
    a.add_argument("--profile", choices=("full", "submission"))
    a.add_argument("--low-usage", action="store_const", const="true", help="use only the cheapest configured model")
    a.add_argument("--model", help="use this model for every role, for example haiku")
    a.add_argument("--from", dest="start", choices=tuple(STEPS), metavar="STEP", help="repeat this step and the ones after it; earlier steps use their stored answers. Steps: " + ", ".join(STEPS))
    a.add_argument("--fresh", action="store_true", help="ignore the model cache and the published result")
    a.add_argument("--overwrite", action="store_const", const="true", help="replace generated documents that were edited by hand; a copy is kept in .documentor-state/backups")
    a.add_argument("--patch-only", action="store_const", const="patch", help="write result.patch, leave the repository untouched")
    a.add_argument("--skip-tests", action="store_const", const="false", help="do not run the project's tests, for example when they need a database; reported as unverified")
    b = sub.add_parser("preview", help="serve the documentation and Swagger UI locally")
    b.add_argument("--repo", required=True)
    b.add_argument("--upstream", help="address of the running service")
    d = sub.add_parser("doctor", help="show what this machine has, what is missing and how to get it")
    d.add_argument("--repo", help="local folder of the project; only its language is checked")
    d.add_argument("--install", action="store_true", help="install what is missing with Homebrew or npm, after a question, and fetch the scanners and swag")
    d.add_argument("--yes", action="store_true", help="with --install: do not ask")
    c = sub.add_parser("explain", help="write a page with the workflow diagram, the rules and every prompt")
    c.add_argument("--out", default=str(ROOT / "docs" / "workflow.html"))
    o = p.parse_args(argv)
    try:
        if o.cmd == "explain":
            Path(o.out).parent.mkdir(parents=True, exist_ok=True)
            Path(o.out).write_text(viewer.explain(load()))
            print(o.out)
            return 0
        if o.cmd == "doctor":
            return diagnose(o.repo, o.install, o.yes)
        if o.cmd == "preview":
            from .preview import serve
            serve(Path(o.repo).expanduser().resolve(), load({"PREVIEW_UPSTREAM": o.upstream}))
            return 0
        r = run(o.repo, load({"PROFILE": o.profile, "LOW_USAGE": o.low_usage, "WRITE_MODE": o.patch_only, "RUN_TESTS": o.skip_tests, "OVERRIDE_ALL_MODELS": o.model, "OVERWRITE": o.overwrite}), o.ref, o.fresh, start=o.start or "")
        if o.start and o.start not in r.visited:
            print(f"documentor: this run never reached the step {o.start!r}", file=sys.stderr)
        report(r)
        return {"passed": 0, "blocked": 2, "budget_exceeded": 3, "partial": 4, "interrupted": 130}.get(r.status, 1)
    except ConfigError as e:
        print(f"documentor: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
