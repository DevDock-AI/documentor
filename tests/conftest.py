import shutil
import subprocess
from pathlib import Path

import pytest

from documentor.cli import run
from documentor.config import Config
from fake import Fake

FIX = Path(__file__).parent / "fixtures"


def sh(cwd, *a):
    return subprocess.run(a, cwd=cwd, check=True, capture_output=True, text=True).stdout


def commit(repo):
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "-c", "user.name=t", "-c", "user.email=t@example.test", "commit", "-qm", "x")


@pytest.fixture
def project(tmp_path):
    def make(name):
        p = tmp_path / name
        shutil.copytree(FIX / name, p)
        sh(p, "git", "init", "-q")
        commit(p)
        return p
    return make


@pytest.fixture
def go(tmp_path):
    """Run documentor with the scripted model: go(repo, fake, KEY=value)."""
    def call(repo, fake=None, fresh=False, start="", **env):
        cfg = Config({"DOC_STATE_DIR": str(tmp_path / "state"), "DOC_GRAPHIFY": "false", **{f"DOC_{k}": v for k, v in env.items()}})
        return run(str(repo), cfg, fresh=fresh, transport=fake or Fake(), quiet=True, start=start)
    return call
