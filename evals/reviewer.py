"""Who notices a wrong sentence? Each case of the answer key is added to the finished business rules and goes through documentor's
own code check and reviewer. The independent judge of the answer key reads the same sentence for comparison.

uv run python evals/reviewer.py --label NAME [--repo LOCAL_CLONE] [--rounds N] [--without-checklist]

--without-checklist switches off the list of status sentences that the reviewer must judge one by one, and asks only about those.
"""
import re
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from answer_key import CASES, confirm, judge
from common import arguments, clone, save, settings
from documentor.cli import run
from documentor.grounding import check_section
from documentor.workflow import Blocked, Run


def main() -> None:
    rounds, plain = 3, "--without-checklist" in sys.argv
    if plain:
        sys.argv.remove("--without-checklist")
    if "--rounds" in sys.argv:
        i = sys.argv.index("--rounds")
        rounds = int(sys.argv[i + 1])
        del sys.argv[i:i + 2]
    a = arguments(__doc__)
    key = confirm(clone(a.repo, "catalog-poc"))
    print(key, flush=True)
    assert all(key.values()), "the answer key does not fit this service"
    rows = []

    def review(self, _):
        """Instead of the normal review: the group that holds the business rules, once per case."""
        self.llm.fresh = True
        base, ops = self.raw["rules"], sorted(f"op:{k}" for k in self.endpoints)
        secs = [s for s in self.sections if s.id in ("rules", "change")]

        def one(job):
            k, (topic, true, sentence) = job
            found, text = check_section(self.x, {**base, "markdown": base["markdown"] + f"\n\n{sentence}\n"}, self.mat["rules"])
            code = any(sentence.strip(".") in f["literal"] or f["literal"] and f["literal"] in sentence for f in found)
            other = type("Case", (), {**{n: getattr(Run, n) for n in ("status_claims", "fit", "whole", "review_group")}, **self.__dict__})()
            other.texts, other.reviewed = {**self.texts, "rules": text}, set()
            if plain:
                other.status_claims = lambda t: []
            hits = [] if code else [f for f in Run.review_group(other, ops, secs) if f["literal"].strip(".` ") in sentence or sentence.strip(".") in f["literal"]]
            rows.append({"round": k + 1, "topic": topic, "true": true, "sentence": sentence, "found_by": "code" if code else "reviewer" if hits else "", "reason": hits[0]["problem"][:300] if hits else "", "answer_key_says_wrong": bool(judge(sentence))})
            print(f"{'true ' if true else 'false'} {rows[-1]['found_by'] or '-':8} {sentence}", flush=True)
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(one, [(k, c) for k in range(rounds) for c in CASES if not plain or re.search(r"`?[245]0\d\b", c[2])]))
        raise Blocked("evaluation finished")
    Run.review = review
    r = run(str(clone(a.repo, "catalog-poc")), settings(Path(tempfile.mkdtemp(prefix="documentor-state-")), MAX_TOTAL_TOKENS="20000000", MAX_RUN_SECONDS="7200", MAX_PARALLEL_CALLS="2", MAX_RETRIES="5"), quiet=True)
    assert r.why == "evaluation finished", r.why
    rows.sort(key=lambda x: (x["sentence"], x["round"]))
    table = f"# Wrong and true sentences: {a.label}\n\n{rounds} rounds. The answer key was confirmed on the untouched service: {'; '.join(key)}.\n\n| Topic | False sentences | Caught by code | Caught by reviewer | Missed | True sentences | Wrongly rejected | Answer key: missed / wrongly rejected |\n| --- | --- | --- | --- | --- | --- | --- | --- |\n"
    for t in [*dict.fromkeys(c[0] for c in CASES), None]:
        x = [r for r in rows if t in (None, r["topic"])]
        bad, good = [r for r in x if not r["true"]], [r for r in x if r["true"]]
        n = Counter(r["found_by"] for r in bad)
        table += f"| {t or '**All**'} | {len(bad)} | {n['code']} | {n['reviewer']} | {n['']} | {len(good)} | {sum(bool(r['found_by']) for r in good)} | {sum(not r['answer_key_says_wrong'] for r in bad)} / {sum(r['answer_key_says_wrong'] for r in good)} |\n"
    for name, pick in (("Missed", lambda r: not r["true"] and not r["found_by"]), ("Wrongly rejected", lambda r: r["true"] and r["found_by"])):
        table += f"\n{name}:\n\n" + ("".join(f"- {s} ({n} of {rounds})\n" for s, n in Counter(r["sentence"] for r in rows if pick(r)).items()) or "- none\n")
    save("reviewer", a.label, {"confirmed": key, "rounds": rounds, "rows": rows}, table + "\nA small sample about one small service. It does not give a general accuracy.\n")


if __name__ == "__main__":
    main()
