"""What documentor says and does when the machine lacks something. No program is installed here."""
import re
import subprocess

import pytest

from conftest import commit  # noqa: F401  (fixtures)
from documentor import cli, doctor
from documentor.config import ROOT, Config, ConfigError
from fake import Fake


@pytest.fixture
def lacks(monkeypatch):
    real = doctor.shutil.which

    def without(*names):
        monkeypatch.setattr(doctor.shutil, "which", lambda n, *a, **k: None if n in names else real(n, *a, **k))
    return without


def test_a_run_names_everything_that_is_missing_before_it_starts(project, tmp_path, lacks):
    lacks("go", "claude", "brew")
    with pytest.raises(ConfigError) as e:
        cli.run(str(project("shop")), Config({"DOC_STATE_DIR": str(tmp_path / "s")}), quiet=True)
    assert "https://go.dev/dl/" in str(e.value) and "Claude Code" in str(e.value) and "PHP" not in str(e.value)


def test_missing_git_is_explained(project, tmp_path, lacks):
    repo = project("shop")
    lacks("git")
    with pytest.raises(ConfigError, match="Git: not installed"):
        cli.run(str(repo), Config({"DOC_STATE_DIR": str(tmp_path / "s")}), transport=Fake(), quiet=True)


def test_a_missing_model_stops_before_the_projects_tests_but_not_a_reused_result(project, go, tmp_path, lacks):
    repo = project("shop")
    assert go(repo).status == "passed"
    lacks("claude")
    cfg = Config({"DOC_STATE_DIR": str(tmp_path / "state"), "DOC_GRAPHIFY": "false"})
    assert cli.run(str(repo), cfg, quiet=True).status == "passed"  # nothing changed: no model needed
    r = cli.run(str(repo), cfg, fresh=True, quiet=True)
    assert r.status == "failed" and "claude.com" in r.why and not r.checks


@pytest.mark.parametrize("tool,answer,ok", [("go", "go1.21.3", False), ("go", "go1.22.0", True), ("php", "8.1.9", False), ("php", "8.2.0", True)])
def test_versions(monkeypatch, tool, answer, ok):
    monkeypatch.setattr(doctor, "_out", lambda *cmd: "auto" if cmd[-1] == "GOTOOLCHAIN" else answer)
    monkeypatch.setattr(doctor.shutil, "which", lambda n: "/bin/" + n)
    assert doctor.LANGUAGES[tool]()[0].ok is ok


def test_install_asks_first_and_runs_only_what_it_showed(monkeypatch, capsys, lacks):
    lacks("composer", "php")
    monkeypatch.setattr(doctor, "LANGUAGES", {"php": doctor.php})
    monkeypatch.setattr(doctor, "_get", lambda brew, page: f"brew install {brew}")
    monkeypatch.setattr(doctor, "models", lambda c, deep=False: [doctor.Need("Claude Code", False, "no login found", "claude auth login")])
    ran = []
    monkeypatch.setattr(doctor, "install", lambda cmds: ran.append(cmds) or False)
    monkeypatch.setattr("sys.stdin", open("/dev/null"))
    assert cli.main(["doctor", "--install"]) == 1 and ran == [] and "Nothing was installed" in capsys.readouterr().out
    cli.main(["doctor", "--install", "--yes"])
    assert ran == [["brew install php", "brew install composer"]]  # never a login


def test_requirements_txt_matches_the_lock_file():
    want = subprocess.run(["uv", "export", "--quiet", "--frozen", "--no-dev", "--no-hashes", "--format", "requirements-txt"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    plain = lambda t: [x for x in t.splitlines() if x and not re.match(r"\s*#", x)]  # noqa: E731
    assert plain((ROOT / "requirements.txt").read_text()) == plain(want), "run: uv export --no-dev --no-hashes --format requirements-txt -o requirements.txt"
