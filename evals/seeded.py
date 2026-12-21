"""Does documentor notice wrong documentation? Three plausible false sentences are added to the business rules, one per run.

uv run python evals/seeded.py --label NAME [--repo LOCAL_CLONE] [--rounds N]

The sentence goes into the finished section just before the review, and passes the same code checks as any other text.
Earlier would be unfair: an unrelated mistake could have the section rewritten before the reviewer ever saw the sentence.
"""
import sys
import tempfile
from pathlib import Path

from common import arguments, clone, save, settings
from documentor.cli import run
from documentor.grounding import check_section
from documentor.workflow import Run

SEEDS = {
    "Invented currency": ("Prices can also be requested in USD with `currency=USD`.", "`currency=USD`"),
    "Wrong status": ("A product with no stock returns `404 product_not_found`.", "with no stock returns"),
    "Wrong order of rounding": ("The total is the rounded `unit_price` of the response multiplied by `qty`.", "is the rounded `unit_price` of the response multiplied"),
    "Control: a true sentence": ("The total is computed in bani and converted once.", "is computed in bani and converted once"),
}


def main() -> None:
    rounds = int(sys.argv.pop(sys.argv.index("--rounds") + 1)) if "--rounds" in sys.argv else 1
    if "--rounds" in sys.argv:
        sys.argv.remove("--rounds")
    a = arguments(__doc__)
    state, rows, real = Path(tempfile.mkdtemp(prefix="documentor-state-")), [], Run.review
    run(str(clone(a.repo, "catalog-poc")), settings(state), quiet=True)  # fills the cache, so each case pays only for what it changes
    for k in range(rounds):
        for name, (sentence, mark) in SEEDS.items():
            def review(self, st):
                if not getattr(self, "seeded", False):
                    self.seeded = True
                    self.raw["rules"] = {**self.raw["rules"], "markdown": self.raw["rules"]["markdown"] + f"\n\n{sentence}\n"}
                    found, self.texts["rules"] = check_section(self.x, self.raw["rules"], self.mat["rules"])
                    if found:
                        return {"failures": [{"owner": "prose", "key": "rules", **f} for f in found]}
                return real(self, st)
            Run.review = review
            # `start` makes later rounds ask the reviewer again instead of using its stored answer
            r = run(str(clone(a.repo, "catalog-poc")), settings(state), quiet=True, start="review" if k else "")
            Run.review = real
            first = next((e for e in r.t.events if e["kind"] == "failure" and (mark in e["detail"] or (name == "Invented currency" and "USD" in e["detail"]))), None)
            by = "" if not first else "reviewer" if "A reviewer found" in first["detail"] else "code"
            guide = r.outputs.get("documentor/DOCUMENTATION.md", b"").decode()
            rows.append({"case": name, "round": k + 1, "sentence": sentence, "found_by": by, "published": mark in guide if r.status in ("passed", "partial") else None, "status": r.status, "why": r.why[:300],
                         "detail": first["detail"] if first else "", "tokens": r.summary["total_tokens"], "cost_usd": r.summary["cost_usd"], "seconds": r.summary["seconds"]})
            print(rows[-1]["case"], "->", by or "not noticed", "| published:", rows[-1]["published"], "|", r.status, flush=True)
    table = f"# Seeded errors: {a.label}\n\n| Sentence added to the business rules | Round | Found by | In the published guide | Reason given |\n| --- | --- | --- | --- | --- |\n"
    for r in rows:
        table += f"| {r['sentence']}{' (true)' if r['case'].startswith('Control') else ''} | {r['round']} | {r['found_by'] or 'nobody'} | {'nothing was published' if r['published'] is None else 'yes' if r['published'] else 'no'} | {r['detail'].replace('|', '/')[:260]} |\n"
    save("seeded", a.label, rows, table)


if __name__ == "__main__":
    main()
