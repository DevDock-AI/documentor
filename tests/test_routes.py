"""How routes are found: what the scanners follow alone, what a model may add, and what is reported as a gap."""
import shutil

import pytest

from conftest import FIX, commit
from documentor.adapters import pick
from documentor.config import Config
from documentor.execute import Executor
from documentor.trace import Trace
from fake import Fake, part


@pytest.fixture
def scan(tmp_path):
    def call(lang, name):
        root = tmp_path / "x" / name
        shutil.copytree(FIX / name, root)
        files = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
        return pick(lang, files)(Executor(Trace(tmp_path / "t", "t", quiet=True), [tmp_path])).scan(root, files)
    return call


def ways(d):
    return {f"{r['method']} {r['path']}": r["handler"] for r in d["routes"]}


def test_go_follows_lists_helpers_prefixes_and_wiring(scan):
    d = scan("go", "goroutes")
    assert ways(d) == {
        "GET /table/a": "app#list", "POST /table/b": "app#show", "GET /table/c": "app#api.table$1", "GET /animals/cats": "app#list", "GET /animals/dogs": "app#list",
        "ANY /map/x": "app#list", "ANY /map/y": "app#show", "GET /base/fmt/{id}": "app#show", "GET /v1/helper": "app#list", "GET /v1/helper/{id}": "app#show",
        "GET /users": "app#SQLUsers.List", "ANY /hand/": "app#hand", "ANY /repo/": "app#repo", "GET /picked": "", "GET /lib/a": "app#list", "POST /lib/g/b": "app#show", "GET /v1/versioned": "app#list", "GET /v2/versioned": "app#list"}
    assert [(s["text"].split("(")[0], s["sure"]) for s in d["suspects"]] == [("mux.HandleFunc", True), ('path == "/hand/one"', False), ("strings.HasPrefix", False), ("mux.HandleFunc", True), ("m.Register", False),
                                                                           ("strings.SplitN", False), ("r.URL.Path = \"/\" + parts[3]", False), ("blobPath.FindStringSubmatch", False)]
    assert next(s for s in d["suspects"] if s.get("route"))["candidates"] == ["app#FakeUsers.List", "app#SQLUsers.List"]


def test_php_follows_lists_tables_and_a_router_of_the_project(scan):
    d = scan("php", "phproutes")
    assert ways(d) == {
        "GET /v1/list/a": "src#Items.index", "POST /v1/list/b": "src#Items.show", "GET /animals/cats": "src#Items.index", "GET /animals/dogs": "src#Items.index", "GET /items": "src#Items.index",
        "GET /users": "src#SqlUsers.all", "GET /orders": "", "GET /table/a": "src#Items.index", "POST /table/b": "src#Items.show", "DELETE /table/c": "src#Items.show"}
    assert [s["text"] for s in d["suspects"] if "/orders" not in s["text"]] == ["$web->on('GET', \\getenv('ADMIN_PATH'), [\\Shop\\Items::class, 'index'])", "$uri === '/hand'", "preg_match($this->pattern, $uri)"]


def routes(*found, dismiss=()):
    """A model that answers for the places whose text contains a word."""
    def answer(_, p):
        import json
        ids = {s["id"]: s["text"] for s in json.loads(part(p, "places"))}
        at = lambda w: next(i for i, t in ids.items() if w in t)  # noqa: E731
        return {"routes": [{"place": at(w), "method": m, "path": path, "handler": h, "file": f, "quotes": q} for w, m, path, h, f, q in found], "not_routes": [at(w) for w in dismiss]}
    return answer


def index(project, tmp_path, name, answer):
    """Only the steps up to the facts, with a scripted model."""
    from documentor.workflow import Run
    repo = project(name)
    seen = {}
    real = Run.choose_spec

    def stop(self):
        seen.update(run=self)
        real(self)
    mp = pytest.MonkeyPatch()
    mp.setattr(Run, "choose_spec", stop)
    mp.setattr(Run, "contracts", lambda self, _: (_ for _ in ()).throw(RuntimeError("far enough")))
    try:
        from documentor.cli import run
        run(str(repo), Config({"DOC_STATE_DIR": str(tmp_path / "state"), "DOC_GRAPHIFY": "false"}), transport=Fake(routes=answer), quiet=True)
    finally:
        mp.undo()
    return {f"{r['method']} {r['path']}": r for r in seen["run"].scan["routes"]}, "\n".join(seen["run"].gaps)


def test_a_model_settles_what_the_scanner_could_not(project, tmp_path):
    f = "app/app.go"
    found, gaps = index(project, tmp_path, "goroutes", routes(
        ("/hand/one", "ANY", "/hand/one", "hand", f, ['path == "/hand/one"']),
        ("/hand/two/", "ANY", "/hand/two/{name}", "hand", f, ['strings.HasPrefix(r.URL.Path, "/hand/two/")']),
        ("/picked", "GET", "/picked", "SQLUsers.List", f, ["Pick(SQLUsers{})"]),
        ("ADMIN_PATH", "GET", "/admin", "list", f, ['os.Getenv("ADMIN_PATH")']),
        dismiss=("m.Register", "ADMIN_PATH")))
    assert found["GET /picked"]["handler"] == "app#SQLUsers.List"
    assert found["ANY /hand/one"]["literal"] and found["ANY /hand/one"]["stmt_start"] != found["ANY /hand/two/{name}"]["stmt_start"]  # each gets its own annotation
    assert "GET /admin" not in found  # "admin" is in no quote
    assert "ADMIN_PATH" in gaps and "m.Register" not in gaps  # a registration on a known router cannot be dismissed


def test_a_handler_needs_proof_that_it_is_used(project, tmp_path):
    found, gaps = index(project, tmp_path, "goroutes", routes(("/picked", "GET", "/picked", "FakeUsers.List", "app/app.go", ['mux.HandleFunc("GET /picked", u.List)'])))
    assert "GET /picked" not in found and "GET /picked" in gaps and "m.Register" in gaps and "/hand/one" in gaps


def test_an_unclear_route_next_to_known_ones_is_not_lost_in_php(project, tmp_path):
    f = "public/index.php"
    found, gaps = index(project, tmp_path, "phproutes", routes(("/hand", "ANY", "/hand", "Items::show", f, ["$uri === '/hand'"]), ("/orders", "GET", "/orders", "SqlOrders::all", f, ["[Orders::class, 'all']"])))
    assert found["ANY /hand"]["handler"] == "src#Items.show" and "GET /items" in found
    assert "GET /orders" in gaps and "ADMIN_PATH" in gaps


def test_a_project_with_clear_routes_costs_no_extra_call(project, go):
    fake = Fake()
    assert go(project("shop"), fake).status == "passed"
    assert "routes" not in fake.roles()


def test_routes_from_loops_and_comparisons_reach_the_specification(project, go):
    import json
    f = "app/app.go"
    repo = project("goroutes")
    r = go(repo, Fake(routes=routes(("/hand/one", "GET", "/hand/one", "hand", f, ['path == "/hand/one"']), dismiss=("m.Register", "/hand/two/"))))
    assert r.status in ("passed", "partial"), r.why
    paths = json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"]
    assert {"/table/a", "/table/b", "/table/c", "/animals/cats", "/animals/dogs", "/v1/helper", "/hand/one", "/users"} <= set(paths)
    assert "GET /picked" in (repo / "documentor/DOCUMENTATION.md").read_text()
    commit(repo)
    assert go(repo).status == r.status  # the published result still passes every check


def test_php_handlers_without_room_for_a_docblock_get_a_separate_file(project, go):
    """SqlUsers is written on one line. The scripted model asks for annotations in the source; the code overrules it."""
    import json
    repo = project("phproutes")
    r = go(repo, Fake(routes=routes(("/hand", "ANY", "/hand", "Items::show", "public/index.php", ["$uri === '/hand'"])), spec_choice=lambda *_: {"choice": "in_source", "reason": "plain classes"}))
    assert r.status in ("passed", "partial"), r.why
    assert {"/users", "/hand", "/table/c", "/v1/list/a", "/animals/dogs"} <= set(json.loads((repo / "documentor/openapi/openapi.json").read_text())["paths"])


def test_go_route_on_a_shared_line_is_annotated(project, go):
    import json
    repo = project("shop")
    f = repo / "internal/web/web.go"
    f.write_text(f.read_text().replace('	mux.HandleFunc("GET /health", func', '	if mux != nil { mux.HandleFunc("GET /health", func').replace('"ok"})\n	})', '"ok"})\n	}) }'))
    commit(repo)
    r = go(repo)
    assert r.status == "passed", r.why
    assert "/health" in json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"]


def test_routes_behind_a_pattern_and_a_cut_prefix(project, tmp_path):
    """The path is split in one function, changed in a second and matched in a third; HEAD is a method of its own."""
    f = "app/app.go"
    found, gaps = index(project, tmp_path, "goroutes", routes(
        ("blobPath", "GET", "/repo/{repo}/{kind}/{name}", "blobs", f, ['mux.HandleFunc("/repo/", repo)']),
        ("blobPath", "HEAD", "/repo/{repo}/{kind}/{name}", "blobs", f, ["blobPath.FindStringSubmatch(p)"]),  # "repo" was quoted with the route above
        ("blobPath", "DELETE", "/repo/{name}/data/{name}", "blobs", f, ["(data|keys)"]),
        ("blobPath", "GET", "/backup/{name}", "blobs", f, ["(data|keys)"])))
    assert "DELETE /repo/{name1}/data/{name2}" in found and "GET /backup/{name}" not in found
    assert {"GET /repo/{repo}/{kind}/{name}", "HEAD /repo/{repo}/{kind}/{name}"} <= set(found)
    assert "blobPath" not in gaps and "parts[3]" in gaps and "may be missing" in gaps


def test_one_handler_behind_several_paths_gets_an_annotation_for_each(project, go):
    import json
    f, q = "app/app.go", ['mux.HandleFunc("/repo/", repo)', "(data|keys)"]
    repo = project("goroutes")
    r = go(repo, Fake(routes=routes(*[("blobPath", m, p, "blobs", f, q) for m in ("GET", "HEAD") for p in ("/repo/{repo}", "/repo/{repo}/{kind}", "/repo/{repo}/{kind}/{name}")])))
    assert r.status in ("passed", "partial"), r.why
    paths = json.loads((repo / "documentor/swagger/swagger.json").read_text())["paths"]
    assert [p["name"] for p in paths["/repo/{repo}/{kind}/{name}"]["head"]["parameters"]] == ["repo", "kind", "name"]
    assert set(paths["/repo/{repo}"]) == set(paths["/repo/{repo}/{kind}"]) == set(paths["/repo/{repo}/{kind}/{name}"]) == {"get", "head"}
