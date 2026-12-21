"""Shared by the two evaluations. They use the models of `.env`, on fresh clones in a temporary folder."""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from documentor.config import load

HERE, BASE = Path(__file__).parent, "05386947ec4ee977d5bb9ae93349731e021406f2"


def arguments(text: str):
    p = argparse.ArgumentParser(description=text)
    p.add_argument("--repo", default="https://github.com/mihai-iorga-emag/catalog-poc", help="Git URL or local clone of catalog-poc")
    p.add_argument("--label", required=True, help="name of the result files, for example the model")
    return p.parse_args()


def clone(repo: str, name: str) -> Path:
    d = Path(tempfile.mkdtemp(prefix="documentor-eval-")) / name
    subprocess.run(["git", "clone", "-q", repo, str(d)], check=True)
    subprocess.run(["git", "checkout", "-q", "--detach", BASE], cwd=d, check=True)
    return d


def settings(state: Path, **more):
    return load({"STATE_DIR": str(state), **more})


def save(name: str, label: str, data, table: str) -> None:
    out = HERE / "results"
    out.mkdir(exist_ok=True)
    (out / f"{name}-{label}.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    (out / f"{name}-{label}.md").write_text(table)
    print(table)
