"""Go: go/packages based scanner, swaggo/swag annotations, go build/vet/test."""
from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..config import ROOT, ConfigError
from .base import Adapter, Check, Insertion, Service, clean, with_codes

TOOL = ROOT / "tools" / "go"
SWAG_VERSION = "v1.16.6"
SWAG = f"github.com/swaggo/swag/cmd/swag@{SWAG_VERSION}"
SWAG_TYPES = {"string": "string", "integer": "int", "number": "number", "boolean": "bool", "array": "[]string"}


def _plain(f: dict) -> str:
    """A field of a Go struct as a swag primitive."""
    t = f.get("type", "").lstrip("*")
    kind = "string" if t in ("string", "time.Time") else "bool" if t == "bool" else "int" if re.fullmatch(r"u?int\d*", t) else "number" if t.startswith("float") else "object"
    return "[]" + kind if f.get("list") else kind


class GoAdapter(Adapter):
    name, extensions, fence, spec_version = "go", (".go",), "go", "2.0"

    @staticmethod
    def detect(files: list[str]) -> int:
        return sum(f.endswith(".go") for f in files) if any(Path(f).name == "go.mod" for f in files) else 0

    def __init__(self, ex):
        super().__init__(ex)
        self.unusable: set[str] = set()  # types swag could not resolve; rendered as plain objects
        if not shutil.which("go"):
            raise ConfigError("Go is not installed; see https://go.dev/dl/")
        self.bin = TOOL / "goscan"
        src = max(p.stat().st_mtime for p in TOOL.glob("*.go"))
        if not self.bin.exists() or self.bin.stat().st_mtime < src:
            r = self.ex.run(["go", "build", "-o", str(self.bin), "."], TOOL, label="build goscan")
            if r.returncode:
                raise ConfigError("cannot build the Go scanner: " + r.stderr[-400:])

    def is_test(self, f: str) -> bool:
        return f.endswith("_test.go") or "testdata" in Path(f).parts

    def modules(self, files):
        out = defaultdict(list)
        for f in files:
            out[str(Path(f).parent)].append(f)
        return dict(out)

    def mod_root(self, root: Path) -> Path:
        if (root / "go.mod").exists():
            return root
        mods = sorted(root.rglob("go.mod"), key=lambda p: (-sum(1 for _ in p.parent.rglob("*.go")), len(p.parts)))
        return mods[0].parent

    def prepare(self, root: Path) -> None:
        r = self.ex.run(["go", "mod", "download"], self.mod_root(root), label="go mod download", GOFLAGS="-mod=mod")
        if r.returncode:
            raise ConfigError("go mod download failed: " + r.stderr[-400:])

    def scan(self, root: Path, files: list[str]) -> dict[str, Any]:
        mod = self.mod_root(root)
        r = self.ex.run([str(self.bin), "scan", str(mod)], mod, label="goscan scan")
        if r.returncode:
            raise ConfigError("goscan failed: " + r.stderr[-600:])
        d = json.loads(r.stdout)
        for x in d["routes"]:
            x.setdefault("literal", False)
        pre = str(mod.relative_to(root))
        if pre != ".":  # the module lives in a subdirectory: make all paths and ids repository-relative
            def fix(i: str) -> str:
                return f"{pre}/{i}" if i and not i.startswith(".#") else i and f"{pre}{i[1:]}"
            for x in d["decls"]:
                x.update(id=fix(x["id"]), pkg=f"{pre}/{x['pkg']}".removesuffix("/."), file=f"{pre}/{x['file']}", refs=[fix(i) for i in x["refs"]])
            for x in d["routes"]:
                x.update(handler=fix(x["handler"]), file=f"{pre}/{x['file']}", in_func=fix(x["in_func"]))
            for t in d["types"].values():
                t["id"] = fix(t["id"])
                for f in t["fields"]:
                    if f.get("type_id"):
                        f["type_id"] = fix(f["type_id"])
                    f["variants"] = [fix(v) for v in f.get("variants") or []]
            d["types"] = {fix(k): v for k, v in d["types"].items()}
            for h in d["handlers"].values():
                h["reach"] = [fix(i) for i in h["reach"]]
                h["body_type"] = fix(h.get("body_type", ""))
                for x in h["params"] + h["responses"]:
                    x["source"] = fix(x["source"])
                    if x.get("type_id"):
                        x["type_id"] = fix(x["type_id"])
            d["handlers"] = {fix(k): v for k, v in d["handlers"].items()}
            for s in d["suspects"]:
                s.update(file=f"{pre}/{s['file']}", in_func=fix(s["in_func"]), candidates=[fix(i) for i in s.get("candidates") or []])
            d["mains"] = [f"{pre}/{m}".removesuffix("/.") for m in d["mains"]]
            for e in d["env"]:
                e["source"] = fix(e["source"])
        return d

    def fingerprints(self, root, files):
        out = {}
        for i in range(0, len(files), 400):
            r = self.ex.run([str(self.bin), "fp", *files[i:i + 400]], root, label=f"goscan fp ({len(files)} files)")
            if r.returncode:
                raise ConfigError("goscan fp failed: " + r.stderr[-300:])
            out.update(json.loads(r.stdout))
        return out

    def checks(self, root, only=""):
        mod = self.mod_root(root)
        out = []
        for name, cmd in (("go build", ["go", "build", "./..."]), ("go vet", ["go", "vet", "./..."]), ("go test", ["go", "test", "./..."])):
            if only and name != only:
                continue
            if name == "go test" and not self.verify:
                out.append(Check(name, True, "tests switched off", skipped=True))
                continue
            r = self.ex.run(cmd, mod, target_code=True, timeout=900, label=" ".join(cmd))
            fails = re.findall(r"^\s*--- FAIL: (\S+)", r.stdout, re.M) or re.findall(r"^FAIL\s+(\S+)", r.stdout, re.M)
            out.append(Check(name, r.returncode == 0, ", ".join(fails[:8]) or (r.stderr or r.stdout)[-700:] if r.returncode else "",
                             warnings="\n".join(sorted(re.sub(r":\d+:\d+", "", x) for x in (r.stderr + r.stdout).splitlines() if x.strip())) if r.returncode and name == "go vet" else ""))
        return out

    def forbidden_comment(self, text):
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            if not line.startswith("//"):
                return f"not a line comment: {line[:60]}"
            if re.match(r"//(go:|line |export |extern |\+build|nolint|[a-z0-9]+:[a-z0-9])", line) or re.match(r"// ?(\+build|Output:|Unordered output:)", line):
                return f"directive comment: {line[:60]}"
        return ""

    # Annotations -----------------------------------------------------------
    def _type(self, r: dict, types: dict) -> tuple[str, str]:
        """swag {kind} and type expression for a response."""
        if r.get("swag_id") and r["swag_id"] not in self.unusable:
            expr = r["swag_id"]
            free = [f["json"] for f in types.get(r.get("type_id"), {}).get("fields", []) if f.get("any") and f.get("variants")]
            if free:
                expr += "{" + ",".join(f"{f}=object" for f in free) + "}"
            return ("array" if r.get("list") else "object"), expr
        names = {"string": "string", "integer": "int", "number": "number", "boolean": "bool", "object": "object", "array": "[]object"}
        own = types.get(r.get("type_id"), {}).get("fields", []) if r.get("swag_id") in self.unusable else []
        if own:
            return ("array" if r.get("list") else "object"), "object{" + ",".join(f"{f['json']}={_plain(f)}" for f in own if re.fullmatch(r"[A-Za-z_][\w-]*", f["json"])) + "}"
        names["array"] = "[]string" if all(f.get("items") == "string" for f in r.get("fields") or [] if f.get("type") == "array") else "[]object"
        fs = [f"{f['name']}={names.get(f.get('type'), 'object')}" for f in r.get("fields") or [] if re.fullmatch(r"[A-Za-z_][\w-]*", f["name"])]
        return "object", "object" + ("{" + ",".join(fs) + "}" if fs else "")



    def annotate(self, endpoints, scan, root, title):
        decls, by_anchor, first = {d["id"]: d for d in scan["decls"]}, defaultdict(list), {}
        for e in endpoints:
            # One block on a function describes one set of path parameters. A route with another set gets its own block where it is registered.
            names = frozenset(re.findall(r"\{(\w+)\}", e["path"]))
            here = e["literal"] or first.setdefault(e["handler"], names) != names
            by_anchor[(e["handler"], here, e["file"] if here else "", e["stmt_start"] if here else 0, names if here else "")].append(e)
        out, at = [], {}
        for (hid, literal, file, pos, _), group in by_anchor.items():
            lines = self._block(group, scan["types"])
            if literal:
                data = (root / file).read_bytes()
                start = data.rfind(b"\n", 0, pos) + 1
                indent = re.match(rb"[ \t]*", data[start:]).group().decode()
                text = "".join(f"{indent}//{l}".rstrip() + "\n" for l in ["", *lines])
                if (file, start) in at:  # a loop registers several handlers with one statement; an empty line keeps their blocks apart
                    at[file, start].text += "\n" + text
                    continue
                at[file, start] = Insertion(file, start, text)
                out.append(at[file, start])
                continue
            d = decls[hid]
            if "@Router" in d.get("doc", ""):
                continue  # the project maintains its own annotation
            head = [] if d["doc_start"] >= 0 else [f" {d['name']} {clean(group[0]['summary'][:1].lower() + group[0]['summary'][1:], 160)}"]
            out.append(Insertion(d["file"], d["start"], "".join(f"//{l}".rstrip() + "\n" for l in [*head, "", *lines])))
        if out and not any("@title" in d.get("doc", "") for d in scan["decls"] if d["name"] == "main"):
            m = self._main(scan)
            if m:
                head = [] if m["doc_start"] >= 0 else [f" main starts {clean(title, 80)}."]
                info = [f"\t@title\t\t{clean(title, 80)}", "\t@version\t1.0", "\t@BasePath\t/"]
                out.append(Insertion(m["file"], m["start"], "".join(f"//{l}".rstrip() + "\n" for l in [*head, "", *info])))
        return out

    @staticmethod
    def _main(scan: dict) -> dict | None:
        files = {r["file"] for r in scan["routes"]}
        mains = [d for d in scan["decls"] if d["name"] == "main" and d["pkg_name"] == "main" and d["kind"] == "func"]
        serverish = re.compile(r"serv|api|http|web|app|d$", re.I)
        return next(iter(sorted(mains, key=lambda d: (d["file"] not in files, not serverish.search(Path(d["pkg"]).name), len(d["pkg"]), d["pkg"]))), None)

    def _block(self, group: list[dict], types: dict) -> list[str]:
        e = group[0]
        out = [f"\t@Summary\t\t{clean(e['summary'], 120)}", f"\t@Description\t{clean(e['description'], 700)}"]
        if e.get("tag"):
            out.append(f"\t@Tags\t\t\t{clean(e['tag'], 40).replace(',', ' ')}")
        if e.get("body_swag"):
            out.append("\t@Accept\t\t\tjson")
        if any(not r.get("plain") and (r.get("swag_id") or r.get("fields")) for r in e["responses"]):
            out.append("\t@Produce\t\tjson")
        form = any(p["in"] == "form" for p in e["params"])
        for p in e["params"]:
            t = SWAG_TYPES.get(p["type"], "string")
            line = f"\t@Param\t\t\t{p['name']}\t{'formData' if p['in'] == 'form' else p['in']}\t{t}\t{str(p['in'] == 'path' or p['required']).lower()}\t\"{clean(p['description'], 300).replace(chr(34), chr(39))}\""
            if p["enum"] and all(re.fullmatch(r"[^,()\"]+", v) for v in p["enum"]):
                line += f"\tEnums({', '.join(p['enum'])})"
            for k, n in (("minimum", "minimum"), ("maximum", "maximum")):
                if p[k] is not None and p["type"] in ("integer", "number"):
                    line += f"\t{n}({p[k]:g})"
            if p["default"] not in (None, "") and p["in"] != "path" and not re.search(r"[()\"]", p["default"]):
                line += f"\tdefault({p['default']})"
            out.append(line)
        if e.get("body_swag") and not form and e["body_swag"] not in self.unusable:
            out.append(f"\t@Param\t\t\tbody\tbody\t{e['body_swag']}\ttrue\t\"Request body\"")
        for r in e["responses"]:
            kind, typ = self._type(r, types)
            desc = clean(with_codes(r), 500).replace('"', "'")
            tag = "@Success" if r["status"] < 400 else "@Failure"
            if r.get("plain"):
                out.append(f"\t{tag}\t\t{r['status']}\t{{string}}\tstring\t\"{desc}\"")
            elif r["status"] in (204, 304) or (300 <= r["status"] < 400) or (not r.get("swag_id") and not r.get("fields")):
                out.append(f"\t{tag}\t\t{r['status']}\t\"{desc}\"")
            else:
                out.append(f"\t{tag}\t\t{r['status']}\t{{{kind}}}\t{typ}\t\"{desc}\"")
        for name, variants in e.get("variants", {}).items():
            out.append(f"\t@x-variants-{re.sub(r'[^a-z0-9]+', '-', name.lower())}\t{json.dumps(variants, sort_keys=True)}")
        for x in group:
            m = "get" if x["method"] == "ANY" else x["method"].lower()
            out.append(f"\t@Router\t\t\t{x['path']} [{m}]")
        return out

    def avoid(self, error, scan):
        named = set(re.findall(r"type definition '([\w.]+)'", error)) | set(re.findall(r"cannot find type definition: ([\w.]+)", error))
        ids = {k for k, t in scan["types"].items() if t.get("swag_id") in named}
        while more := {k for k, t in scan["types"].items() if k not in ids and any(f.get("type_id") in ids for f in t["fields"])}:
            ids |= more  # a type that contains an unreadable one is unreadable too
        new = {scan["types"][k]["swag_id"] for k in ids} - self.unusable
        self.unusable |= new
        return sorted(new)

    swag_bin = "swag"

    def swag(self) -> list[str]:
        """An installed swag is used only in the pinned version; otherwise Go fetches exactly that version."""
        exe = shutil.which(self.swag_bin)
        if exe and SWAG_VERSION in self.ex.run([exe, "--version"], TOOL, label="swag --version").stdout:
            return [exe]
        return ["go", "run", SWAG]

    def generate_spec(self, root, out, scan):
        mod, m = self.mod_root(root), self._main(scan)
        cmd = [*self.swag(), "init", "--parseInternal", "--requiredByDefault", "--outputTypes", "json", "-o", str(out)]
        if m:
            cmd += ["-g", str((root / m["file"]).relative_to(mod))]
        if self._in_bodies(root, scan):
            cmd.append("--parseFuncBody")
        r = self.ex.run(cmd, mod, label="swag init", timeout=600)
        text = r.stdout + r.stderr
        if r.returncode or not (out / "swagger.json").exists():
            return text[-900:] or "swag produced no file"
        return ""

    @staticmethod
    def _in_bodies(root: Path, scan: dict) -> bool:
        """Blocks stand inside functions, at the registration of a route. Read from the files, so that a reused result gets the same answer."""
        return any(r["literal"] for r in scan["routes"]) or any(re.search(r"^[ \t]+//\s*@Router\b", (root / f).read_text(errors="replace"), re.M) for f in {r["file"] for r in scan["routes"]} if (root / f).is_file())

    def service(self, root, scan, build, port):
        m = self._main(scan)
        if not m:
            return None
        binary = build / "service"
        r = self.ex.run(["go", "build", "-o", str(binary), "./" + str((root / m["pkg"]).relative_to(self.mod_root(root)))], self.mod_root(root), target_code=True, label="go build service")
        if r.returncode:
            return None
        env = {}
        for e in scan["env"]:
            if re.search(r"(^|_)PORT$", e["name"]):
                env[e["name"]] = str(port)
            elif re.search(r"(LISTEN|HTTP|SERVER|BIND)?_?ADDR(ESS)?$", e["name"]):
                env[e["name"]] = f"127.0.0.1:{port}"
        return Service([str(binary)], root, env or {"PORT": str(port)})  # PORT may be read in a way the scanner does not see
