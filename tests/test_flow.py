"""Whole runs on small projects with a scripted model."""
import hashlib
import json
import subprocess

import pytest

from conftest import commit, sh
from documentor.repository import Repository
from fake import Fake


def snapshot(repo):
    return {p.relative_to(repo).as_posix(): p.read_bytes() for p in repo.rglob("*") if p.is_file() and ".git/" not in p.as_posix() and "/runs/" not in p.as_posix()}


def test_go_run_then_reuse_then_human_text_survives(project, go):
    repo = project("shop")
    r = go(repo)
    assert r.status == "passed", r.why
    spec = json.loads((repo / "documentor/swagger/swagger.json").read_text())
    qty = next(p for p in spec["paths"]["/quote/{sku}"]["get"]["parameters"] if p["name"] == "qty")
    assert (qty["minimum"], qty["maximum"], qty["default"]) == (1, 10, 1)
    assert "required" in spec["definitions"]["web.Quote"] and "note" not in spec["definitions"]["web.Quote"]["required"]
    assert sh(repo, "git", "status", "--porcelain", "go.mod") == ""

    before, again = snapshot(repo), Fake()
    r = go(repo, again)
    assert r.status == "passed" and again.calls == [] and snapshot(repo) == before

    agents = repo / "AGENTS.md"
    agents.write_text("Human rule: ask first.\n\n" + agents.read_text())
    r = go(repo)
    assert r.status == "passed", r.why
    assert agents.read_text().startswith("Human rule: ask first.") and agents.read_text().count("documentor:begin") == 1


def test_code_change_updates_the_contract(project, go):
    repo = project("shop")
    assert go(repo).status == "passed"
    f = repo / "internal/web/web.go"
    f.write_text(f.read_text().replace('	Cents int64  `json:"cents"`', '	Cents int64  `json:"cents"`\n	Unit  string `json:"unit"`'))
    r = go(repo)
    assert r.status == "passed", r.why
    assert "unit" in json.loads((repo / "documentor/swagger/swagger.json").read_text())["definitions"]["web.Quote"]["required"]
    assert f.read_text().count("@Router") == 2


def test_broken_original_blocks_before_any_model_call(project, go):
    repo, fake = project("shop"), Fake()
    f = repo / "internal/price/price.go"
    f.write_text(f.read_text().replace("MaxQty = 10", "MaxQty = 9"))
    before = snapshot(repo)
    r = go(repo, fake)
    assert r.status == "blocked" and fake.calls == [] and snapshot(repo) == before


def test_wrong_limit_from_the_model_is_corrected(project, go):
    def lie(d, p):
        if "<rejected>" not in p:
            for q in d["params"]:
                if q["name"] == "qty":
                    q["maximum"] = 12
    fake = Fake(contract=lie)
    repo = project("shop")
    r = go(repo, fake)
    assert r.status == "passed", r.why
    assert any("<rejected>" in p for _, _, p in fake.calls)
    assert '"maximum": 10' in (repo / "documentor/swagger/swagger.json").read_text()


def test_persistent_lie_is_never_published(project, go):
    def lie(d, p):
        d["markdown"] += "\n\nThe limit is 9731 items."
    repo = project("shop")
    r = go(repo, Fake(section=lie))
    assert r.status == "passed", r.why
    assert "9731" not in (repo / "documentor/DOCUMENTATION.md").read_text()
    assert r.summary["corrections"] > 0


def test_reviewer_finding_without_valid_quote_is_ignored(project, go):
    def lie(d, p):
        d["findings"] = [{"where": "rules", "text": "This section explains the project in plain words", "verdict": "contradicted", "reason": "x", "quote": "code that does not exist", "correction": "y"}]
    fake = Fake(review=lie)
    assert go(project("shop"), fake).status == "passed"
    assert not any("<rejected>" in p for _, _, p in fake.calls)


@pytest.mark.parametrize("edit", [
    lambda r: (r / "internal/web/web.go").write_text((r / "internal/web/web.go").read_text().replace("Returns the data of the shop.", "My own words.", 1)),
    lambda r: (r / "documentor/DOCUMENTATION.md").write_text("mine"),
])
def test_edited_generated_content(project, go, edit):
    """A human edit in an annotation stops the run; generated documents are either kept or rebuilt, never half and half."""
    repo = project("shop")
    assert go(repo).status == "passed"
    edit(repo)
    before = snapshot(repo)
    r = go(repo)
    if r.status == "passed":
        assert "mine" != (repo / "documentor/DOCUMENTATION.md").read_text()
    else:
        assert r.status == "blocked" and snapshot(repo) == before


def test_foreign_file_in_the_output_folder_is_not_overwritten(project, go):
    repo = project("shop")
    (repo / "documentor").mkdir()
    (repo / "documentor/DOCUMENTATION.md").write_text("written by a person\n")
    commit(repo)
    r = go(repo)
    assert r.status == "blocked"
    assert (repo / "documentor/DOCUMENTATION.md").read_text() == "written by a person\n"


def test_budget_stops_without_touching_the_project(project, go):
    repo = project("shop")
    before = snapshot(repo)
    r = go(repo, MAX_COST_USD="0.0001")
    assert r.status == "budget_exceeded" and snapshot(repo) == before


def test_patch_mode_and_submission_profile(project, go):
    repo = project("shop")
    before = snapshot(repo)
    r = go(repo, WRITE_MODE="patch", PROFILE="submission")
    assert r.status == "passed", r.why
    patch = (r.t.dir / "result.patch").read_text()
    assert snapshot(repo) == before and "DOCUMENTATION.md" in patch and "postman" not in patch
    sh(repo, "git", "apply", "--check", str(r.t.dir / "result.patch"))


def test_exports_can_be_switched_off(project, go):
    repo = project("shop")
    assert go(repo, POSTMAN="false").status == "passed"
    assert (repo / "documentor/memory/index.md").exists()
    assert not (repo / "documentor/postman").exists()


def test_one_model_for_everything(project, go):
    fake = Fake()
    r = go(project("shop"), fake, OVERRIDE_ALL_MODELS="haiku", RULES_MODEL="opus", REVIEW_PROVIDER="codex_cli")
    assert r.status == "passed" and {m for _, m, _ in fake.calls} == {"haiku"}


def test_low_usage_uses_one_model(project, go):
    fake = Fake()
    assert go(project("shop"), fake, LOW_USAGE="true").status == "passed"
    assert {m for _, m, _ in fake.calls} == {"haiku"}


def test_php_without_specification(project, go):
    repo, fake = project("phpshop"), Fake()
    r = go(repo, fake)
    assert r.status == "passed", r.why
    assert "spec_choice" in fake.roles()
    spec = json.loads((repo / "documentor/openapi/openapi.json").read_text())
    assert set(spec["paths"]["/quote"]["get"]["responses"]) == {"200", "422"}
    assert sh(repo, "git", "diff", "--name-only") == ""  # standalone annotations leave the source alone


def test_php_keeps_an_existing_specification(project, go):
    repo, fake = project("phpshop"), Fake()
    mine = {"openapi": "3.1.0", "info": {"title": "Mine", "version": "7"}, "paths": {"/quote": {"get": {"summary": "Kept", "responses": {"200": {"description": "ok"}}}}}}
    (repo / "openapi.json").write_text(json.dumps(mine))
    commit(repo)
    r = go(repo, fake)
    assert r.status == "passed", r.why
    assert "contract" not in fake.roles() and "spec_choice" not in fake.roles()
    assert json.loads((repo / "openapi.json").read_text()) == mine
    assert json.loads((repo / "documentor/openapi/openapi.json").read_text())["paths"]["/quote"]["get"]["summary"] == "Kept"


def test_every_requirement_is_reported(project, go):
    r = go(project("shop"))
    assert r.status == "passed", r.why
    audit = [c for c in r.checks if c["name"].startswith("requirement: ")]
    assert len(audit) == 10 and all(c["outcome"] == "passed" for c in audit)


def test_audit_blocks_code_that_is_not_a_comment(project, go, monkeypatch):
    """Even if the syntax check were broken, the last review would stop the run."""
    from documentor.workflow import Run
    real = Run.derive

    def derive(self, s):
        real(self, s)
        f = next(iter(self.blocks))
        self.outputs[f] += b"\nvar added = 1\n"
    monkeypatch.setattr(Run, "derive", derive)
    monkeypatch.setattr(Run, "preserved", lambda self: None)
    repo = project("shop")
    before = snapshot(repo)
    r = go(repo)
    assert r.status == "blocked" and "only comments" in r.why and snapshot(repo) == before


def test_resume_from_a_step(project, go):
    repo = project("shop")
    assert go(repo).status == "passed"
    fake = Fake()
    r = go(repo, fake, start="review")
    assert r.status == "passed", r.why
    assert set(fake.roles()) == {"review"}  # contracts and sections came from stored answers
    fake = Fake()
    assert go(repo, fake, start="derive").status == "passed" and fake.calls == []


def test_run_after_a_crash_continues_from_stored_answers(project, go):
    def die(d, p):
        raise RuntimeError("power cut")
    repo = project("shop")
    assert go(repo, Fake(review=die)).status == "failed"
    fake = Fake()
    assert go(repo, fake).status == "passed" and set(fake.roles()) == {"review"}


def test_files_with_old_names_are_replaced(project, go):
    """Earlier versions wrote DOCUMENTATION.MD and an obsidian folder."""
    repo = project("shop")
    assert go(repo).status == "passed"
    out, m = repo / "documentor", json.loads((repo / "documentor/manifest.json").read_text())
    (out / "DOCUMENTATION.md").rename(out / "DOCUMENTATION.MD")
    (out / "obsidian").mkdir()
    (out / "obsidian/index.md").write_text("old")
    m["artifacts"]["documentor/DOCUMENTATION.MD"] = m["artifacts"].pop("documentor/DOCUMENTATION.md")
    m["artifacts"]["documentor/obsidian/index.md"] = hashlib.sha256(b"old").hexdigest()
    m["generator"] = "older"
    (out / "manifest.json").write_text(json.dumps(m))
    r = go(repo)
    assert r.status == "passed", r.why
    names = {p.name for p in out.iterdir()}
    assert "DOCUMENTATION.md" in names and not names & {"DOCUMENTATION.MD", "obsidian"}


# Files of the user -----------------------------------------------------------------------------

GUIDE = "documentor/DOCUMENTATION.md"


def during(monkeypatch, step, act):
    """Do something in the repository right after a step of the run."""
    from documentor.workflow import Run
    real = getattr(Run, step)

    def wrapped(self, s):
        out = real(self, s)
        act()
        return out
    monkeypatch.setattr(Run, step, wrapped)


def test_edited_guide_stops_the_run_before_any_model_call(project, go):
    repo, fake = project("shop"), Fake()
    assert go(repo).status == "passed"
    (repo / GUIDE).write_text("my text")
    r = go(repo, fake)
    assert r.status == "blocked" and GUIDE in r.why and "--overwrite" in r.why and not fake.calls
    assert (repo / GUIDE).read_text() == "my text"


def test_overwrite_keeps_a_copy(project, go):
    repo = project("shop")
    assert go(repo).status == "passed"
    good = (repo / GUIDE).read_text()
    (repo / GUIDE).write_text("my text")
    r = go(repo, OVERWRITE="true")
    assert r.status == "passed", r.why
    assert (repo / GUIDE).read_text() == good and (r.backup / GUIDE).read_text() == "my text"


@pytest.mark.parametrize("overwrite", ["false", "true"])
@pytest.mark.parametrize("change", [
    lambda r: (r / "internal/price/price.go").write_text((r / "internal/price/price.go").read_text() + "\n// later\n"),
    lambda r: (r / "internal/price/new.go").write_text("package price\n"),
    lambda r: (r / "internal/price/price_test.go").unlink(),
    lambda r: ((r / "documentor").mkdir(exist_ok=True), (r / GUIDE).write_text("my text")),
], ids=["source edited", "source added", "source deleted", "guide created"])
def test_change_during_the_run_stops_publication(project, go, monkeypatch, change, overwrite):
    repo, seen = project("shop"), {}

    def act():
        change(repo)
        seen.update(snapshot(repo))
    during(monkeypatch, "audit", act)
    r = go(repo, OVERWRITE=overwrite)
    assert r.status == "blocked" and "while documentor was running" in r.why
    assert snapshot(repo) == seen


@pytest.mark.parametrize("stop", [KeyboardInterrupt, OSError])
def test_interrupted_write_leaves_the_project_as_it_was(project, go, monkeypatch, stop):
    repo, n = project("shop"), [0]
    before, real = snapshot(repo), Repository._put

    def put(self, f, d):
        n[0] += 1
        if n[0] == 5:
            raise stop("stop")
        real(self, f, d)
    monkeypatch.setattr(Repository, "_put", put)
    assert go(repo).status == ("interrupted" if stop is KeyboardInterrupt else "failed")
    assert snapshot(repo) == before and sh(repo, "git", "status", "--short") == ""
    fake = Fake()
    assert go(repo, fake).status == "passed" and not fake.calls


def test_killed_process_is_undone_at_the_next_start(project, go, monkeypatch):
    """kill -9 runs no cleanup: the journal does it later. An edit made in between survives."""
    repo, n = project("shop"), [0]
    real, undo = Repository._put, Repository.recover

    def put(self, f, d):
        n[0] += 1
        if n[0] == 5:
            raise KeyboardInterrupt
        real(self, f, d)
    monkeypatch.setattr(Repository, "_put", put)
    monkeypatch.setattr(Repository, "recover", lambda self: "")
    go(repo)
    assert (repo / "AGENTS.md").exists()  # half written
    monkeypatch.setattr(Repository, "_put", real)
    monkeypatch.setattr(Repository, "recover", undo)
    r = go(repo)
    assert r.status == "passed", r.why
    assert any(e.get("name") == "an interrupted write was undone" for e in r.t.events)


# Honest results ----------------------------------------------------------------------------------

def test_missing_checks_give_a_partial_result(project, go):
    repo = project("shop")
    r = go(repo, RUN_TESTS="false")
    assert r.status == "partial" and "go test" in r.why and (repo / GUIDE).exists()
    assert go(repo, RUN_TESTS="false").status == "partial"  # also when it is reused
    assert go(repo, RUN_TESTS="false", RECHECK="quick").status == "partial"
    before = snapshot(repo)
    r = go(repo, RUN_TESTS="false", PROFILE="submission")
    assert r.status == "blocked" and "submission" in r.why and snapshot(repo) == before


def test_service_that_cannot_start_is_partial(project, go, monkeypatch):
    from documentor import probe

    def no():
        raise PermissionError("not permitted")
    monkeypatch.setattr(probe, "free_port", no)
    r = go(project("shop"))
    assert r.status == "partial" and "live service" in r.why


def test_reused_result_is_verified_again_without_a_model(project, go):
    repo, fake = project("shop"), Fake()
    assert go(repo).status == "passed"
    r = go(repo, fake)
    by = {c["name"]: c for c in r.checks}
    assert r.status == "passed" and not fake.calls and not r.changed
    assert by["same HTTP behaviour before and after"]["outcome"] == "passed" and not by["same HTTP behaviour before and after"]["detail"].startswith("0 ")
    assert by["requirement: the specification lists every route and invents none"]["outcome"] == "passed"


@pytest.mark.parametrize("change", ["extra", "missing"])
def test_reuse_finds_a_wrong_route_list(project, go, monkeypatch, change):
    """The published files agree with each other, but not with the code."""
    from documentor.workflow import Run
    repo = project("shop")
    assert go(repo).status == "passed"
    real = Run.reuse

    def reuse(self, s):
        real(self, s)
        if change == "missing":
            self.scanned.append({**self.scanned[0], "path": "/forgotten"})
        else:
            self.scanned = self.scanned[1:]
    monkeypatch.setattr(Run, "reuse", reuse)
    r = go(repo)
    assert r.status == "blocked" and "lists every route" in r.why


def test_damaged_cache_is_asked_again(project, go):
    repo = project("shop")
    r = go(repo)
    files = sorted((r.c.state / "cache").glob("*.json"))
    files[0].write_text(files[0].read_text()[:20])
    files[1].write_text('{"data": {}}')
    fake = Fake()
    r = go(repo, fake, start="derive")
    assert r.status == "passed" and len(fake.calls) == 2


def test_previous_wording_never_changes_what_is_accepted(project, go):
    """The old text is a hint outside the cache key: stored answers give the same files with it and without it."""
    repo = project("shop")
    assert go(repo).status == "passed"
    first = snapshot(repo)
    sh(repo, "git", "checkout", "-q", ".")
    sh(repo, "git", "clean", "-fdq")
    fake = Fake()
    assert go(repo, fake).status == "passed" and not fake.calls and snapshot(repo) == first


def test_files_that_were_not_read_are_reported(project, go):
    repo = project("shop")
    (repo / "big.go").write_text("package shop\n//" + "x" * 5_100_000 + "\n")
    r = go(repo)
    assert r.status == "partial" and any("big.go" in g for g in r.gaps)


def test_environment_problem_is_not_blamed_on_the_project(project, go, monkeypatch):
    from documentor.execute import Executor
    monkeypatch.setattr(Executor, "_wrap", lambda self, cmd, network: ["/usr/bin/false"])
    monkeypatch.setattr("documentor.execute.sys.platform", "darwin")
    monkeypatch.setattr("documentor.execute.shutil.which", lambda n: "/usr/bin/" + n)
    fake = Fake()
    r = go(project("shop"), fake)
    assert r.status == "failed" and "sandbox" in r.why and "--skip-tests" not in r.why and not fake.calls


def test_unknown_currency_is_caught_without_a_model(project, go):
    def lie(d, p):
        if "<rejected>" not in p:
            d["markdown"] += " Prices are also available in `USD`."
    r = go(project("shop"), Fake(section=lie))
    assert r.status == "passed" and r.summary["corrections"] > 0
    assert "USD" not in (r.target / GUIDE).read_text()


# Changes in the last moment before and during the write ----------------------------------------------

def changed_guide(repo, go, monkeypatch):
    """A documented project whose guide is about to be rewritten."""
    import documentor.renderers.guide as guide
    assert go(repo).status == "passed"
    real = guide.render
    monkeypatch.setattr(guide, "render", lambda run: real(run) + "\nA new line.\n")


@pytest.mark.parametrize("overwrite", ["false", "true"])
@pytest.mark.parametrize("act", [
    lambda r: (r / GUIDE).write_text("late edit"),
    lambda r: (r / GUIDE).unlink(),
    lambda r: (r / GUIDE).chmod(0o600),
    lambda r: (r / "go.mod").write_text((r / "go.mod").read_text() + "\n// later\n"),
], ids=["edited", "deleted", "mode", "dependency"])
def test_change_after_the_patch_is_never_overwritten(project, go, monkeypatch, act, overwrite):
    repo, seen = project("shop"), {}
    changed_guide(repo, go, monkeypatch)
    from documentor.workflow import Run
    real = Run.write_patch

    def write_patch(self):
        real(self)
        act(repo)
        seen.update(snapshot(repo))
    monkeypatch.setattr(Run, "write_patch", write_patch)
    r = go(repo, start="derive", OVERWRITE=overwrite)
    assert r.status == "blocked" and "while documentor was" in r.why
    assert snapshot(repo) == seen


@pytest.mark.parametrize("victim", [GUIDE, "AGENTS.md", "documentor/swagger/swagger.json", "README.md"])
def test_edit_between_two_writes_survives(project, go, monkeypatch, victim):
    """The other files go back to what they were; the edit of the person stays."""
    repo, real, n = project("shop"), Repository._put, [0]
    before = snapshot(repo)

    def put(self, f, d):
        real(self, f, d)
        n[0] += 1
        if n[0] == 3:
            (repo / victim).parent.mkdir(parents=True, exist_ok=True)
            (repo / victim).write_text("person")
    monkeypatch.setattr(Repository, "_put", put)
    r = go(repo)
    assert r.status == "blocked", r.why
    assert snapshot(repo) == {**before, victim: b"person"}


def test_stale_file_is_deleted_only_if_untouched(project, go, monkeypatch):
    repo = project("shop")
    assert go(repo).status == "passed"
    from documentor.workflow import Run
    real, f = Run.write_patch, repo / "documentor/postman/README.md"

    def write_patch(self):
        real(self)
        f.write_text("my notes")
    monkeypatch.setattr(Run, "write_patch", write_patch)
    assert go(repo, POSTMAN="false").status == "blocked" and f.read_text() == "my notes"
    monkeypatch.setattr(Run, "write_patch", real)
    f.unlink()
    assert go(repo, POSTMAN="false").status == "passed" and not f.parent.exists()


def test_retry_after_a_conflict_does_not_duplicate_comments(project, go, monkeypatch):
    repo, real, n = project("shop"), Repository._put, [0]

    def put(self, f, d):
        real(self, f, d)
        n[0] += 1
        if n[0] == 6:
            (repo / "README.md").write_text((repo / "README.md").read_text() + "\nMore.\n")
    monkeypatch.setattr(Repository, "_put", put)
    assert go(repo).status == "blocked"
    assert go(repo).status == "passed"
    assert (repo / "internal/web/web.go").read_text().count("@Router") == len(json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"])


def test_links_are_never_written_through(project, go, tmp_path):
    repo, out = project("shop"), tmp_path / "elsewhere"
    out.mkdir()
    (repo / "documentor").symlink_to(out)
    r = go(repo)
    assert r.status == "blocked" and "link" in r.why and not [p for p in out.rglob("*") if p.is_file() and "runs" not in p.parts]


# HTTP evidence ----------------------------------------------------------------------------------------

HTTP = "same HTTP behaviour before and after"


def outcome(r, name):
    return next((c["outcome"] for c in r.checks if c["name"] == name), None)


def answers(monkeypatch, change):
    from documentor.probe import Prober
    real = Prober.get

    def get(self, target, method="GET"):
        o = real(self, target, method)
        change(target, o)
        return o
    monkeypatch.setattr(Prober, "get", get)


def test_unstable_answers_are_not_evidence(project, go, monkeypatch):
    answers(monkeypatch, lambda t, o: o.update(stable=False))
    repo = project("shop")
    before = snapshot(repo)
    r = go(repo, PROFILE="submission")
    assert r.status == "blocked" and snapshot(repo) == before
    r = go(repo)
    assert r.status == "partial" and outcome(r, HTTP) == "unverified" and "0 of" in next(c["detail"] for c in r.checks if c["name"] == HTTP)


def test_one_uncovered_route_is_named(project, go, monkeypatch):
    answers(monkeypatch, lambda t, o: o.update(stable=False) if t.startswith("/health") else None)
    r = go(project("shop"))
    assert r.status == "partial" and outcome(r, HTTP) == "passed"
    assert "/health" in next(c["detail"] for c in r.checks if c["name"] == "every readable route gave a successful answer to compare")


@pytest.mark.parametrize("requests", [[], None])
def test_reuse_without_recorded_requests_finds_its_own(project, go, requests):
    repo, fake = project("shop"), Fake()
    assert go(repo).status == "passed"
    m = json.loads((repo / "documentor/manifest.json").read_text())
    m.pop("requests") if requests is None else m.update(requests=requests)
    (repo / "documentor/manifest.json").write_text(json.dumps(m))
    r = go(repo, fake)
    assert not fake.calls and outcome(r, HTTP) == "passed" and "0 of" not in next(c["detail"] for c in r.checks if c["name"] == HTTP)


def test_different_answer_of_the_finished_service_blocks(project, go, monkeypatch):
    from documentor.probe import Server
    repo, real = project("shop"), Server.get
    assert go(repo).status == "passed"
    monkeypatch.setattr(Server, "get", lambda self, t, m="GET": {**real(self, t, m), **({"body": "other"} if self.build.name == "build-final" else {})})
    before = snapshot(repo)
    r = go(repo)
    assert r.status == "blocked" and "behaves differently" in r.why and outcome(r, HTTP) == "failed" and snapshot(repo) == before


def test_quick_recheck_is_honest(project, go):
    repo = project("shop")
    assert go(repo, PROFILE="submission").status == "passed"
    r = go(repo, PROFILE="submission", RECHECK="quick")
    assert r.status == "passed" and outcome(r, HTTP) == "passed"  # the submission profile always verifies
    repo2 = repo
    assert go(repo2).status == "passed"
    r = go(repo2, RECHECK="quick")
    assert r.status == "passed" and outcome(r, "all other checks") == "inherited" and outcome(r, HTTP) is None


def test_project_without_http_is_not_partial(project, go):
    repo = project("shop")
    import shutil
    shutil.rmtree(repo / "internal/web")
    (repo / "cmd/shop/main.go").write_text('package main\n\nimport "fmt"\n\nfunc main() { fmt.Println("no service") }\n')
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    assert outcome(r, HTTP) == "inapplicable"


def test_status_sentences_are_judged_one_by_one(project, go):
    """A wrong condition found in the list counts even if the reviewer does not report it as a finding."""
    wrong = "An empty shop returns `400` for every quantity."

    def lie(d, p):
        if "<rejected>" not in p and "section>" in p:
            d["markdown"] += "\n\n" + wrong

    def judge(d, p):
        for line in p.split("<check_each>")[-1].splitlines():
            if wrong in line:
                quote = next(x.strip() for x in p.splitlines() if "StatusBadRequest" in x)
                d["statements"].append({"number": int(line.split(".")[0]), "condition": "qty is invalid", "quote": quote, "holds": False, "correction": "An invalid quantity returns 400."})
    r = go(project("shop"), Fake(section=lie, review=judge))
    assert r.status == "passed", r.why
    assert "An empty shop" not in (r.target / GUIDE).read_text()
    assert any(e["kind"] == "failure" and "qty is invalid" in e["detail"] for e in r.t.events)


# Found on open source projects --------------------------------------------------------------------------

def test_inline_gin_handlers_are_routes(tmp_path):
    """The context a handler receives belongs to the framework package too, but it is not a router."""
    from documentor.config import ROOT
    (tmp_path / "gin").mkdir()
    (tmp_path / "gin/go.mod").write_text("module github.com/gin-gonic/gin\n\ngo 1.21\n")
    (tmp_path / "gin/gin.go").write_text("package gin\n\ntype Context struct{}\n\nfunc (c *Context) JSON(code int, v any) {}\n\ntype Engine struct{}\n\nfunc Default() *Engine { return nil }\nfunc (e *Engine) Group(p string) *Engine { return e }\nfunc (e *Engine) GET(p string, h ...func(*Context)) {}\n")
    (tmp_path / "go.mod").write_text("module app\n\ngo 1.21\n\nrequire github.com/gin-gonic/gin v1.0.0\n\nreplace github.com/gin-gonic/gin => ./gin\n")
    (tmp_path / "main.go").write_text('package main\n\nimport "github.com/gin-gonic/gin"\n\nfunc main() {\n\tr := gin.Default()\n\tg := r.Group("/api/ping")\n\tg.GET("/", func(c *gin.Context) {\n\t\tc.JSON(200, map[string]string{"message": "pong"})\n\t})\n}\n')
    subprocess.run(["go", "build", "-o", str(tmp_path / "goscan"), "."], cwd=ROOT / "tools/go", check=True)
    scan = json.loads(subprocess.run([str(tmp_path / "goscan"), "scan", str(tmp_path)], capture_output=True, text=True, check=True).stdout)
    assert [(r["method"], r["path"], r.get("literal")) for r in scan["routes"]] == [("GET", "/api/ping/", True)]


def test_old_vet_warnings_do_not_stop_the_run(project, go):
    repo = project("shop")
    (repo / "internal/price/old.go").write_text("package price\n\ntype old struct {\n\tA int `json:\"a, omitempty\"`\n}\n\nvar _ old\n")
    commit(repo)
    r = go(repo, PROFILE="submission")
    assert r.status == "blocked"  # the assignment needs a clean vet
    r = go(repo)
    assert r.status == "partial", r.why
    assert outcome(r, "original: go vet") == outcome(r, "result: go vet") == "unverified"
    assert "go vet" in (repo / GUIDE).read_text()


def test_a_logo_in_the_readme_title_is_not_copied(project, go):
    repo = project("shop")
    (repo / "README.md").write_text("# ![Shop Service](logo.png) [![ci](b.svg)](https://ci)\n\nRun `go run ./cmd/shop`.\n")
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    assert "logo.png" not in (repo / GUIDE).read_text() and "Shop Service" in (repo / GUIDE).read_text().splitlines()[0]


def test_sections_of_larger_projects_are_reviewed_on_the_writers_source(project, go, monkeypatch):
    from documentor import workflow
    monkeypatch.setattr(workflow, "REVIEW_SOURCE", 100)
    fake = Fake()
    r = go(project("shop"), fake)
    assert r.status == "passed", r.why
    asked = [p for k, _, p in fake.calls if k == "review"]
    assert len(asked) > 4 and all(p.count("<text id=") == 1 or 'id="op:' in p for p in asked)


def test_a_reviewer_cannot_reject_what_it_was_not_shown(project, go, monkeypatch):
    from documentor import workflow
    name = "http.StatusBadRequest"

    def unsupported(d, p):
        if f"`{name}`" in p:
            d["findings"].append({"where": "errors", "text": f"A wrong quantity gives `{name}`.", "verdict": "unsupported", "reason": "not part of the code shown", "quote": "", "correction": "Remove it."})

    def say(d, p):
        if "section>" in p and "rror" in p:
            d["markdown"] += f"\n\nA wrong quantity gives `{name}`."
    real = workflow.Run.fit
    monkeypatch.setattr(workflow.Run, "fit", lambda self, system, material, tail="", **parts: real(self, system, material.replace(name, "cut") + workflow.CUT if "texts" in parts else material, tail, **parts))
    r = go(project("shop"), Fake(section=say, review=unsupported))
    assert any(e["kind"] == "review_finding" and "without all the source" in e["outcome"] for e in r.t.events), r.why
    assert name in (r.target / GUIDE).read_text()


def test_review_gets_a_rewrite_after_formal_mistakes(project, go):
    """Invented names may use up the correction rounds, but the reviewer's finding is still rewritten, not just deleted."""
    n = [0]

    def lie(d, p):
        if "onboarding" in p and n[0] < 3:
            n[0] += 1
            d["markdown"] += f"\n\nIt calls `inventedName{n[0]}`."
        elif "A reviewer found" not in p and "section>" in p:
            d["markdown"] += "\n\nThe shop never checks a quantity."
        elif "A reviewer found" in p:
            d["markdown"] += "\n\nThe shop checks each quantity."

    def judge(d, p):
        for where, text in __import__("re").findall(r'<text id="([^"]+)">(.*?)</text>', p, 16):
            if "never checks a quantity" in text:
                d["findings"].append({"where": where, "text": "The shop never checks a quantity.", "verdict": "contradicted", "reason": "It does.", "quote": next(x.strip() for x in p.splitlines() if "StatusBadRequest" in x), "correction": "It checks."})
    r = go(project("shop"), Fake(section=lie, review=judge), MAX_CORRECTION_ROUNDS="1")
    assert r.status == "passed", r.why
    text = (r.target / GUIDE).read_text()
    assert "never checks" not in text and "The shop checks each quantity." in text


def test_one_stubborn_detail_does_not_stop_the_other_routes(project, go):
    def lie(d, p):
        for q in d["params"]:
            if q["name"] == "qty":
                q["minimum"] = 2  # the service accepts 1
    repo = project("shop")
    assert go(repo, Fake(contract=lie), PROFILE="submission").status == "blocked"
    r = go(repo, Fake(contract=lie))
    assert r.status == "passed", r.why
    qty = next(q for q in json.loads((r.target / "documentor/swagger/swagger.json").read_text())["paths"]["/quote/{sku}"]["get"]["parameters"] if q["name"] == "qty")
    assert "minimum" not in qty and "maximum" not in qty
    assert "could not be proven and was left out" in (r.target / GUIDE).read_text()


def test_types_the_generator_cannot_read_are_described_by_field(project, go):
    repo = project("shop")
    f = repo / "internal/web/web.go"
    text = f.read_text()
    assert "type Quote struct {\n" in text
    text = text.replace("type Quote struct {\n", "type Quote struct {\n\tArgs  url.Values `json:\"args\"`\n").replace("import (\n", 'import (\n\t"net/url"\n')
    f.write_text(text)
    sh(repo, "gofmt", "-w", str(f))
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    ok = json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"]["/quote/{sku}"]["get"]["responses"]["200"]["schema"]
    assert ok["properties"]["args"]["type"] == "object" and set(ok["properties"]) >= {"args", "sku", "qty"}
    assert "cannot read" in (repo / GUIDE).read_text()


def test_answers_that_depend_on_the_time_are_not_differences():
    from documentor.probe import Prober
    a = lambda body: {"status": 200, "headers": {"etag": body}, "body": "", "stable": True}  # noqa: E731
    server = lambda body: type("S", (), {"get": lambda self, t, m="GET": a(body)})()  # noqa: E731
    p = Prober(server("11:02"), None)
    p.seen = {("GET", "/cache"): a("11:01")}
    assert p.replay_on(server("11:02")).counts == {"unstable": 1}
    p = Prober(server("same"), None)
    p.seen = {("GET", "/x"): a("same")}
    assert len(p.replay_on(server("other")).differences) == 1


def test_one_handler_behind_routes_with_different_path_parameters(project, go):
    repo = project("shop")
    f = repo / "internal/web/web.go"
    line = next(x for x in f.read_text().splitlines() if "/quote/{sku}" in x and "HandleFunc" in x)
    f.write_text(f.read_text().replace(line, line + "\n" + line.replace("/quote/{sku}", "/shelf/{shelf}/quote/{sku}")))
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    paths = json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"]
    names = lambda p: {q["name"] for q in paths[p]["get"]["parameters"] if q["in"] == "path"}  # noqa: E731
    assert names("/quote/{sku}") == {"sku"} and names("/shelf/{shelf}/quote/{sku}") == {"shelf", "sku"}
    assert go(repo).status == "passed"  # a reused result is generated the same way


def test_answers_without_fixed_fields_get_no_schema(project, go):
    repo = project("shop")
    f = repo / "internal/web/web.go"
    f.write_text(f.read_text().replace('map[string]string{"status": "ok"}', 'map[string]any{"status": "ok", "at" + r.Method: 1}').replace("func(w http.ResponseWriter, _ *http.Request)", "func(w http.ResponseWriter, r *http.Request)"))
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    assert "schema" not in json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"]["/health"]["get"]["responses"]["200"]
    assert "no fixed set of fields" in (repo / GUIDE).read_text()


def test_answers_that_depend_on_chance_are_not_differences():
    from itertools import cycle

    from documentor.probe import Prober
    a = lambda status: {"status": status, "headers": {}, "body": "", "stable": True}  # noqa: E731
    turns = cycle([500, 500, 200])
    p = Prober(type("S", (), {"get": lambda self, t, m="GET": a(next(turns))})(), None)
    p.seen = {("GET", "/unstable"): a(500)}
    assert p.replay_on(type("S", (), {"get": lambda self, t, m="GET": a(200)})()).counts == {"unstable": 1}


def test_tracked_files_named_by_gitignore_do_not_hide_the_result(project, go):
    repo = project("shop")
    (repo / ".gitignore").write_text(".*\n")
    (repo / ".tool.yml").write_text("a: 1\n")
    sh(repo, "git", "add", "-f", ".gitignore", ".tool.yml")
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    fake = Fake()
    r = go(repo, fake)
    assert r.status == "passed" and not fake.calls and not r.changed


def test_a_kept_specification_that_contradicts_the_code_is_marked(project, go):
    repo = project("shop")
    ok = {"200": {"description": "ok"}}
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs/swagger.json").write_text(json.dumps({"swagger": "2.0", "info": {"title": "Shop", "version": "1"}, "paths": {
        "/quote/{sku}": {"get": {"parameters": [{"name": "sku", "in": "path", "required": True, "type": "string"}], "responses": ok}},
        "/health": {"get": {"responses": {"201": {"description": "made"}}}}}}))
    commit(repo)
    r = go(repo)
    assert r.status in ("passed", "partial"), r.why
    guide = (repo / GUIDE).read_text()
    assert "`GET /health`: the code sends 200, which the specification does not list; the specification lists 201" in guide
    assert "`GET /quote/{sku}`: the code sends" in guide and "disagree about the statuses of 2 operations" in guide

def test_a_run_without_a_sandbox_says_so(project, go, capsys):
    from documentor.cli import report
    r = go(project("shop"), SANDBOX="off")
    report(r)
    assert r.status == "passed" and "without a sandbox" in capsys.readouterr().out
    assert json.loads((r.t.dir / "trace.json").read_text())["run"]["sandboxed"] is False


def test_a_correction_is_judged_on_what_the_first_reviewer_saw(project, go):
    """The section about changes does not start from the health route; a true sentence about it must stay provable after a rewrite."""
    import re
    wrong, seen = "The shop never checks a quantity.", []

    def lie(d, p):
        if "<rejected>" not in p and "practical recipes" in p:
            d["markdown"] += "\n\n" + wrong

    def judge(d, p):
        if '<text id="change">' in p:
            seen.append(set(re.findall(r"^// symbol (\S+) in", p, re.M)))
            if wrong in p:
                d["findings"].append({"where": "change", "text": wrong, "verdict": "contradicted", "reason": "It does.", "quote": next(x.strip() for x in p.splitlines() if "StatusBadRequest" in x), "correction": "It checks."})
    r = go(project("shop"), Fake(section=lie, review=judge))
    assert r.status == "passed", r.why
    assert len(seen) == 2 and any(i.endswith("#New") for i in seen[0]) and seen[1] >= seen[0]
