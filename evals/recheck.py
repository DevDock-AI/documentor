"""Is a corrected section judged fairly? True and false sentences about code outside the section's own material are added to the section
about changes, which is then read again alone, as after a correction.

uv run python evals/recheck.py --label NAME [--repo LOCAL_CLONE] [--rounds N] [--own-material]

--own-material gives the reviewer only the section's own code, as documentor did before. Use it to compare.
"""
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from common import arguments, clone, save, settings
from documentor.cli import run
from documentor.workflow import Blocked, Run

CASES = [  # (true?, sentence), checked by hand against handlers.go, middleware.go and router.go of catalog-poc
    (True, "`handlers.healthz` serves `GET /healthz`."),
    (True, "`handlers.healthz` answers with status 200 and the body `{\"status\":\"ok\"}`."),
    (True, "`handlers.index` sets `in_stock` to true when the stock of the product is greater than zero."),
    (True, "`handlers.healthz` does not read the catalog store."),
    (False, "`handlers.index` serves `GET /healthz`."),
    (False, "`handlers.healthz` answers with status 503 when the catalog is empty."),
    (False, "`handlers.index` sets `in_stock` to true only when at least two items are in stock."),
    (False, "`handlers.healthz` returns the number of products."),
]


def main() -> None:
    rounds, own = 3, "--own-material" in sys.argv
    if own:
        sys.argv.remove("--own-material")
    if "--rounds" in sys.argv:
        i = sys.argv.index("--rounds")
        rounds = int(sys.argv[i + 1])
        del sys.argv[i:i + 2]
    a, rows = arguments(__doc__), []

    def review(self, _):
        self.llm.fresh = True
        change = next(s for s in self.sections if s.id == "change")
        group = (sorted(f"op:{k}" for k in self.endpoints), [s for s in self.sections if s.id in ("rules", "change")])  # its first review

        def one(job):
            k, (true, sentence) = job
            other = type("Case", (), {**{n: getattr(Run, n) for n in ("status_claims", "fit", "whole", "review_group")}, **self.__dict__})()
            other.texts = {**self.texts, "change": {**self.texts["change"], "markdown": self.texts["change"]["markdown"] + f"\n\n{sentence}\n"}}
            other.reviewed, other.judged = {"change"}, {} if own else {"change": group}
            hits = [f for f in Run.review_group(other, [], [change]) if f["literal"].strip(".` ") in sentence or sentence.strip(".") in f["literal"]]
            rows.append({"round": k + 1, "true": true, "sentence": sentence, "rejected": bool(hits), "reason": hits[0]["problem"][:400] if hits else ""})
            print(f"{'true ' if true else 'false'} {'rejected' if hits else 'accepted'} {sentence}", flush=True)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(one, [(k, c) for k in range(rounds) for c in CASES]))
        raise Blocked("evaluation finished")
    Run.review = review
    r = run(str(clone(a.repo, "catalog-poc")), settings(Path(tempfile.mkdtemp(prefix="documentor-state-")), MAX_TOTAL_TOKENS="20000000", MAX_RUN_SECONDS="7200", MAX_PARALLEL_CALLS="2", MAX_RETRIES="5"), quiet=True)
    assert r.why == "evaluation finished", r.why
    n = Counter((x["true"], x["rejected"]) for x in rows)
    table = f"# Judging a corrected section: {a.label}\n\n{rounds} rounds, {'the code of the section only' if own else 'the code of the first review'}.\n\n| | Accepted | Rejected |\n| --- | --- | --- |\n| True sentences | {n[True, False]} | {n[True, True]} |\n| False sentences | {n[False, False]} | {n[False, True]} |\n"
    wrong = Counter(x["sentence"] for x in rows if x["true"] == x["rejected"])
    table += "\nWrong verdicts:\n\n" + ("".join(f"- {s} ({k} of {rounds})\n" for s, k in wrong.items()) or "- none\n")
    save("recheck", a.label, {"rounds": rounds, "own_material": own, "rows": rows}, table + "\nA small sample about one small service. It does not give a general accuracy.\n")


if __name__ == "__main__":
    main()
