"""PHP: php-parser based scanner, swagger-php docblock annotations, php -l and the project's PHPUnit."""
from __future__ import annotations

import json
import re
import shutil
from collections import defaultdict
from pathlib import Path

from ..config import ROOT, ConfigError
from .base import Adapter, Check, Insertion, Service, clean, with_codes

TOOL = ROOT / "tools" / "php"


class PhpAdapter(Adapter):
    name, extensions, fence, spec_version = "php", (".php",), "php", "3.0.3"

    standalone = ""  # path of the annotation file when the source must stay untouched

    @staticmethod
    def detect(files):
        return sum(f.endswith(".php") for f in files)

    def __init__(self, ex):
        super().__init__(ex)
        for t in ("php", "composer"):
            if not shutil.which(t):
                raise ConfigError(f"{t} is not installed")
        if not (TOOL / "vendor" / "autoload.php").exists():
            r = self.ex.run(["composer", "install", "--no-interaction", "--quiet"], TOOL, label="composer install (documentor tools)")
            if r.returncode:
                raise ConfigError("cannot install the PHP scanner: " + r.stderr[-400:])

    def is_test(self, f):
        return bool(re.search(r"(^|/)(tests?|spec|Tests?)/|(Test|Spec|Cest)\.php$", f))

    def modules(self, files):
        """A directory subtree becomes one module when it is small enough to read at once."""
        size: dict[str, int] = defaultdict(int)
        for f, n in files.items():
            for p in Path(f).parents:
                size[str(p)] += n
        out = defaultdict(list)
        for f in files:
            chain = [str(p) for p in Path(f).parents if str(p) != "."]
            pick = chain[0] if chain else "."
            for p in chain:  # climb while the subtree stays small, but keep at least two levels of structure
                if size[p] <= 22000 and len(Path(p).parts) >= min(2, len(chain)):
                    pick = p
            out[pick].append(f)
        return dict(out)

    def prepare(self, root):
        # Dependencies are needed to run the project, not to read it.
        if not self.verify or not (root / "composer.json").exists() or (root / "vendor").exists():
            return
        # No scripts and no plugins: installing must not execute project code.
        r = self.ex.run(["composer", "install", "--no-interaction", "--no-scripts", "--no-plugins", "--quiet", "--ignore-platform-reqs", "--no-security-blocking"], root, label="composer install", timeout=900)
        if r.returncode:
            shutil.rmtree(root / "vendor", ignore_errors=True)
        elif (root / "vendor" / "symfony" / "runtime").exists():
            # Symfony's front controller needs a file that this plugin generates; project code, so sandboxed.
            self.ex.run(["composer", "dump-autoload", "--no-scripts", "--no-interaction", "--quiet"], root, target_code=True, label="composer dump-autoload", COMPOSER_HOME=str(root.parent / "composer"), COMPOSER_CACHE_DIR=str(root.parent / "composer"))

    def scan(self, root, files):
        lst = root.parent / "php-files.txt"
        lst.write_text("\n".join(f for f in files if f.endswith(".php") and not f.endswith(".blade.php")))
        r = self.ex.run(["php", str(TOOL / "phpscan.php"), "scan", str(root), str(lst)], root, label="phpscan scan")
        if r.returncode:
            raise ConfigError("phpscan failed: " + (r.stderr or r.stdout)[-600:])
        d = json.loads(r.stdout)
        d["routes"] = [x for x in d["routes"] if not self.is_test(x["file"])]
        d["suspects"] = [x for x in d["suspects"] if not self.is_test(x["file"])]
        rules = r"\.(required\w*|accepted\w*|email|regex|string|integer|numeric|max|min|in|unique|exists|array|boolean|date|url|uuid|present|confirmed|size|between)$"
        for h in (d["handlers"] or {}).values():  # Laravel's validation messages ("email.required") are not inputs
            names = {p["name"] for p in h["params"]}
            h["params"] = [p for p in h["params"] if not (re.search(rules, p["name"]) and re.sub(rules, "", p["name"]) in names)]
        return d

    def fingerprints(self, root, files):
        out = {}
        for i in range(0, len(files), 400):
            r = self.ex.run(["php", str(TOOL / "phpscan.php"), "fp", *files[i:i + 400]], root, label=f"phpscan fp ({len(files)} files)")
            if r.returncode:
                raise ConfigError("phpscan fp failed: " + r.stderr[-300:])
            out.update(json.loads(r.stdout))
        return out

    def checks(self, root, only=""):
        files = [str(p.relative_to(root)) for p in root.rglob("*.php") if "vendor" not in p.relative_to(root).parts]
        bad = ""
        for i in range(0, len(files), 200):  # php -l never executes the file
            r = self.ex.run(["php", "-d", "error_reporting=0", "-l", *files[i:i + 200]], root, label=f"php -l ({len(files)} files)")
            if r.returncode:
                bad += r.stdout[-400:]
        out = [Check("php -l", not bad, bad)]
        # Pest installs PHPUnit too, but its test files refuse to run under the phpunit command.
        name = next((n for n in ("pest", "phpunit") if (root / "vendor" / "bin" / n).exists()), "")
        if not self.verify and name:
            out.append(Check(name or "phpunit", True, "tests switched off", skipped=True))
        elif name:
            r = self.ex.run(["php", "-d", "memory_limit=1G", str(root / "vendor" / "bin" / name), "--no-coverage", "--colors=never"], root, target_code=True, timeout=600, label=name)
            text = r.stdout.strip() or r.stderr.strip()
            m = re.findall(r"^\d+\) (\S+)", text, re.M) or re.findall(r"^\s*FAILED\s+(\S.*?)(?:\s{2,}|$)", text, re.M)
            crash = text[:500] if "error occurred inside PHPUnit" in text else text[-500:]  # a crash names its reason first
            out.append(Check(name, r.returncode == 0, (", ".join(sorted(m)[:20]) or crash) if r.returncode else ""))
        else:
            tests = any(p.name.endswith("Test.php") or "tests" in p.relative_to(root).parts[:1] for p in root.rglob("*.php") if "vendor" not in p.relative_to(root).parts)
            out.append(Check("phpunit", True, "no installed PHPUnit" if tests else "the project has no tests", skipped=tests, absent=not tests))
        return out

    def forbidden_comment(self, text):
        for tag in re.findall(r"@([A-Za-z\\]+)", re.sub(r'"(?:[^"]|"")*"', '""', text)):
            if not tag.startswith("OA\\"):
                return f"docblock tag @{tag} could be read by a framework"
        return "opening or closing tag" if "?>" in text or "<?" in text else ""

    def annotations_unsafe(self, root: Path) -> str:
        """doctrine/annotations in the app would parse our @OA tags at runtime and fail on them."""
        lock = root / "composer.lock"
        if lock.exists():
            names = {p["name"] for p in json.loads(lock.read_text()).get("packages", [])}
            if "doctrine/annotations" in names and "zircote/swagger-php" not in names:
                return "the project reads docblocks at runtime through doctrine/annotations, so inserted @OA tags could break it"
        return ""

    def no_room(self, scan: dict, root: Path) -> str:
        """Why annotations cannot stand in the source: a docblock needs a line of its own, and one statement can carry only one."""
        decls, seen = {d["id"]: d for d in scan["decls"]}, {}
        for r in scan["routes"]:
            d = decls.get(r["handler"])
            if not r["literal"] and not d:
                continue
            file, pos = (r["file"], r["stmt_start"]) if r["literal"] else (d["file"], d["start"])
            data = (root / file).read_bytes()
            if data[data.rfind(b"\n", 0, pos) + 1:pos].strip():
                return f"{r['method']} {r['path']}: its handler does not start on a line of its own"
            if r["literal"] and seen.setdefault((file, pos), r["handler"]) != r["handler"]:
                return f"{r['method']} {r['path']}: one statement registers several handlers"
        return ""

    def annotate(self, endpoints, scan, root, title):
        if self.standalone or self.annotations_unsafe(root):
            body = [f'@OA\\Info(title="{self._q(clean(title, 80))}", version="1.0")']
            blocks = ["/**\n" + "".join(f" * {l}".rstrip() + "\n" for l in [*(body if i == 0 else []), *self._operation(e, scan["types"])]) + " */\n" for i, e in enumerate(endpoints)]
            return [Insertion(self.standalone or "documentor/openapi/annotations.php", -1, "<?php\n// API annotations read by swagger-php. Never loaded by the application.\n\n" + "\n".join(blocks))]
        decls, by_anchor = {d["id"]: d for d in scan["decls"]}, defaultdict(list)
        for e in endpoints:
            by_anchor[(e["handler"], e["literal"], e["file"] if e["literal"] else "", e["stmt_start"] if e["literal"] else 0)].append(e)
        out, info = [], f'@OA\\Info(title="{self._q(clean(title, 80))}", version="1.0")'
        for (hid, literal, file, pos), group in by_anchor.items():
            d = None if literal else decls[hid]
            if d and "@OA\\" in d.get("doc", ""):
                continue
            file, pos = (file, pos) if literal else (d["file"], d["start"])
            data = (root / file).read_bytes()
            start = data.rfind(b"\n", 0, pos) + 1
            if data[start:pos].strip():
                continue
            ind = data[start:pos].decode()
            body: list[str] = []
            if info:
                body += [info, ""]
            for e in group:
                body += self._operation(e, scan["types"]) + [""]
            body.pop()
            if d and d["doc_start"] >= 0:
                doc = data[d["doc_start"]:d["doc_end"]].decode(errors="replace")
                tail = re.search(r"\s*\*/$", doc)
                at = d["doc_start"] + len(doc[: tail.start()].encode())
                text = f"\n{ind} *" + "".join(f"\n{ind} * {l}".rstrip() for l in body)
                if "\n" not in tail.group():
                    text += f"\n{ind}"
                out.append(Insertion(file, at, text))
            else:
                out.append(Insertion(file, start, f"{ind}/**\n" + f"{ind} * {clean(group[0]['summary'], 160)}\n{ind} *\n" + "".join(f"{ind} * {l}".rstrip() + "\n" for l in body) + f"{ind} */\n"))
            info = ""
        return out

    @staticmethod
    def _q(s: str) -> str:
        return s.replace('"', '""').replace("@", "(at)")

    def _schema(self, f: dict, types: dict, depth: int = 0) -> str:
        t = {"int": "integer", "float": "number", "bool": "boolean", "string": "string", "array": "array", "integer": "integer", "number": "number", "boolean": "boolean", "object": "object"}.get(f.get("type") or "", "")
        sub = types.get(f.get("type_id") or "")
        if sub and depth < 3:
            return 'type="object"' + "".join(", " + self._prop(x, types, depth + 1) for x in sub["fields"])
        if t == "array":
            return 'type="array", @OA\\Items()'
        return (f'type="{t}"' if t else "") + (", nullable=true" if f.get("nullable") else "")

    def _prop(self, f: dict, types: dict, depth: int = 0) -> str:
        return f'@OA\\Property(property="{self._q(f.get("json") or f["name"])}", {self._schema(f, types, depth)})'.replace(", )", ")")

    def _operation(self, e: dict, types: dict) -> list[str]:
        m = "Get" if e["method"] == "ANY" else e["method"].capitalize()
        out = [f"@OA\\{m}(", f'    path="{e["path"]}",', f'    summary="{self._q(clean(e["summary"], 120))}",', f'    description="{self._q(clean(e["description"], 700))}",']
        if e.get("tag"):
            out.append(f'    tags={{"{self._q(clean(e["tag"], 40))}"}},')
        num = {"integer", "number"}
        for p in [p for p in e["params"] if p["in"] != "form"]:
            s = [f'type="{p["type"]}"'] + (["@OA\\Items(type=\"string\")"] if p["type"] == "array" else [])
            if p["enum"]:
                s.append("enum={" + ",".join(v if p["type"] in num else f'"{self._q(v)}"' for v in p["enum"]) + "}")
            for k in ("minimum", "maximum"):
                if p[k] is not None and p["type"] in num:
                    s.append(f"{k}={p[k]:g}")
            if p["default"] not in (None, ""):
                s.append("default=" + (p["default"] if p["type"] in num and re.fullmatch(r"-?\d+(\.\d+)?", p["default"]) else f'"{self._q(p["default"])}"'))
            out.append(f'    @OA\\Parameter(name="{self._q(p["name"])}", in="{p["in"]}", required={str(p["in"] == "path" or p["required"]).lower()}, description="{self._q(clean(p["description"], 300))}", @OA\\Schema({", ".join(s)})),')
        form = [p for p in e["params"] if p["in"] == "form"]
        if form and e["method"] not in ("GET", "HEAD", "ANY"):
            req = [p["name"] for p in form if p["required"]]
            out.append("    @OA\\RequestBody(@OA\\JsonContent(" + (f"required={{{','.join(chr(34) + self._q(r) + chr(34) for r in req)}}}, " if req else "") + ", ".join(
                f'@OA\\Property(property="{self._q(p["name"])}", type="{p["type"]}", description="{self._q(clean(p["description"], 200))}"' + (", @OA\\Items()" if p["type"] == "array" else "") + ")" for p in form) + ")),")
        elif e.get("body_type") in types:
            out.append("    @OA\\RequestBody(@OA\\JsonContent(" + ", ".join(self._prop(f, types) for f in types[e["body_type"]]["fields"]) + ")),")
        for r in e["responses"]:
            fields = types.get(r.get("type_id") or "", {}).get("fields") or r.get("fields") or []
            desc = self._q(clean(with_codes(r), 500))
            content = ""
            if fields and r["status"] not in (204, 304):
                inner = ", ".join(self._prop(f, types) for f in fields)
                content = f', @OA\\JsonContent(type="array", @OA\\Items({inner}))' if r.get("list") else f", @OA\\JsonContent({inner})"
            out.append(f'    @OA\\Response(response={r["status"]}, description="{desc}"{content}),')
        out[-1] = out[-1].rstrip(",")
        return [*out, ")"]

    def generate_spec(self, root, out, scan):
        """swagger-php reads docblocks by reflection, which would mean loading project classes.

        Instead each annotated docblock is copied verbatim onto an empty stub method, so the
        standard tool generates the spec from the annotations without executing project code.
        """
        stubs, n = out / "_stubs", 0
        stubs.mkdir(parents=True, exist_ok=True)
        methods = []
        for f in sorted(p for p in root.rglob("*.php") if "vendor" not in p.relative_to(root).parts):
            for doc in re.findall(r"/\*\*.*?\*/", f.read_text(encoding="utf-8", errors="replace"), re.S):
                if "@OA\\" in doc:
                    n += 1
                    methods.append(f"    {doc}\n    public function op{n}() {{}}\n")
        (stubs / "Spec.php").write_text("<?php\nnamespace DocumentorSpec;\nclass Spec\n{\n" + "\n".join(methods) + "}\n")
        (stubs.parent / "_boot.php").write_text(f"<?php require {json.dumps(str(stubs / 'Spec.php'))};\n")
        err = ""
        for fmt in ("json",):
            r = self.ex.run(["php", "-d", "error_reporting=0", "-d", "display_errors=0", str(TOOL / "vendor" / "bin" / "openapi"), "-m", "classic", "-b", str(out / "_boot.php"), str(stubs), "-f", fmt, "--version", self.spec_version, "-o", str(out / f"swagger.{fmt}")], root, label=f"swagger-php {fmt}")
            if r.returncode or "[error]" in r.stderr + r.stdout or not (out / f"swagger.{fmt}").exists():
                err = (r.stderr + r.stdout)[-900:] or "swagger-php produced no file"
        shutil.rmtree(stubs)
        (out / "_boot.php").unlink()
        return err

    @staticmethod
    def _example_env(root) -> dict[str, str]:
        """Settings from the example file, as a developer would copy it; a real .env is never read."""
        f = next((root / n for n in (".env.example", ".env.dist") if (root / n).exists()), None)
        if f is None:
            return {}
        env = {m[1]: m[2].strip().strip("\"'") for m in re.finditer(r"^([A-Z][A-Z0-9_]*)=(.*)$", f.read_text(errors="replace"), re.M)}
        if env.get("APP_KEY") == "":
            env["APP_KEY"] = "base64:" + "A" * 43 + "="  # throwaway key for the probe
        return {k: v for k, v in env.items() if "${" not in v}

    def service(self, root, scan, build, port):
        for front in ("public/index.php", "web/index.php", "index.php"):
            if (root / front).exists() and ((root / "vendor").exists() or not (root / "composer.json").exists()):
                doc = str((root / front).parent)
                # Errors go to the log: notices of a newer PHP printed into a body would hide the real answer.
                ini = ["-d", "display_errors=0", "-d", "display_startup_errors=0", "-d", "log_errors=1", "-d", "html_errors=0"]
                return Service(["php", *ini, "-S", f"127.0.0.1:{port}", "-t", doc, str(root / front)], root, {"APP_ENV": "dev", **self._example_env(root)})
        return None
