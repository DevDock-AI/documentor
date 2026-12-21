# Design

**Principle: models propose, code decides.** A model never writes a file, runs a command or picks the next step. It returns JSON, and that JSON must survive checks against the source, the compiler and the running service.

## Flow

```
snapshot ─┬─ unchanged ─► reuse ──────────────────────────────────────────┐
          └─► baseline ─► index ─► contracts ─► render ─► draft ─► review ─► derive ─► verify ─► audit ─► publish
              build,vet,           per route    swag,     guide    second    exports   all       strict   atomic
              test                              replay    sections model               checks    rules
                                  ▲──────── correct ◄─── a failed check
```

[The workflow page](https://devdock-ai.github.io/documentor/docs/workflow.html) has every step with its rules and prompts. Both come from one table, [steps.py](src/documentor/steps.py). `correct` sends each failure to the step that owns it: a contract or one section. After three rounds, or when the same failures repeat, unproven sentences are removed; if that is not possible the run is blocked and the repository stays as it was.

| Role | Default model | Job |
| --- | --- | --- |
| TRIAGE | haiku | Choose what to read in a large repository; settle routes the scanner cannot follow |
| GUIDE | sonnet | Simple endpoints, most guide sections |
| RULES | opus | Endpoints with several inputs or variants, business rules |
| REVIEW | opus | Reads the texts against the code; must quote the code that contradicts a sentence |
| REPAIR | sonnet | Fixes exactly the reported points, rechecks corrections |
| DEEP | fable | One call at most, if writer and reviewer still disagree |

Reasoning effort is low, and medium for haiku. Model and effort can be set per role, or one model for all.

Tools are called by the workflow, not by models: a Go scanner (`go/packages`), a PHP scanner (PHP-Parser), Graphify, `swag`, `swagger-php`, the project's own build and tests, and an HTTP probe. A model can ask once for more symbols or a GET response.

A language is one class in `adapters`, a provider one function, an export one file in `renderers`.

## Context strategy

- The scanner extracts declarations and references into a SQLite graph. Each task gets a breadth-first walk from its own symbols, so a contract sees its handler, the functions it calls and the types it returns, not the repository. Known facts are added: routes, statuses, environment variables, real responses.
- Answers are cached by model, prompt and schema. A change pays for every part that sees it, and an interrupted run continues from the cache. `--from STEP` repeats a run from that step on.
- Above 110,000 characters of source, triage picks the modules that get sections; the others are listed as known gaps.

## What is checked, and by whom

| Deterministic | Model |
| --- | --- |
| Original builds and passes its tests before any model call | Does a sentence say what the code does? |
| Only comments changed (syntax fingerprints); build, vet and tests pass again | Order of calculation, rounding, limits |
| Specification matches the routes, parameters, statuses and types found in the code | |
| Real responses fit the specification; original and annotated service answer the same requests the same way. Only stable, successful comparisons count | |
| Every name, number, URL and quote in a text exists in its source material; links resolve | |
| Generating the specification again gives the same content | |
| `audit` repeats the assignment's requirements by other means: a line diff instead of the parser, a new route scan, required files and topics, credentials, a simulated second run | |

The reviewer earns its cost: in the example run it proved sentences wrong that no deterministic check would have found, such as "Only `handlers.product` produces application errors" (the panic middleware does too). A finding without a valid quote is discarded.

**Re-runs.** The manifest stores hashes of every generated file and the exact text of each comment block. An unchanged source means no model calls and no diff. If a person edited generated text, or the project changed during the run, the run stops and names the place. Each file is compared again right before it is replaced, and originals go to a journal first, so Ctrl-C or a killed process is undone without touching newer edits. A reused result is verified again, including the HTTP comparison, without a model call. Missing checks mean `partial`, not `passed`.

**Is the text true?** [evals/reviewer.py](evals/reviewer.py) feeds true and false sentences to the checks; the answer key was written by hand and confirmed on the untouched service. With qwen4, two rounds: 17 of 18 false sentences caught (2 by code, 15 by the reviewer), none of 16 true ones rejected. Listing each sentence that names a status for the reviewer caught 8 of 8, against 6 of 8 without the list. A corrected text is judged on the code its first reviewer saw: 0 of 24 wrong verdicts, against 10 with only its own code. Small samples.

## Results

| Project | Result |
| --- | --- |
| catalog-poc, default models | Passed: 162 s, 18 calls, $0.96, four corrections. This is the run in `examples/` |
| Same, other models for every role | haiku: 223 s, $0.06. qwen4 (35B, self-hosted): 194 s, 13 calls |
| catalog-poc, second run | Passed: 8 s, no calls, no changes |
| Small changes, qwen4 | New response field: 43% of the tokens of a fresh run. New query parameter: 106%. Same specification as a fresh run |
| A Laravel API, 659 PHP files | Passed: $4.94, existing OpenAPI kept, nine gaps. Tests skipped (MySQL) |
| Three open-source Go services, 20 to 64 operations, qwen4 | Written as `partial`; details in the README. In Echo's own Swagger, five wrong status lists were marked |

## Limits

- **Wrong prose can survive.** Checks prove that names and numbers exist, not that each sentence is true. That part rests on one reviewer, and it can miss one: the go-httpbin guide says once that `/drip` reads `jitter`, which it does not.
- **Not every service can be compared.** A port fixed in the code, or routes that need an account, leave the run `partial`.
- **Large repositories are sampled.** The Laravel run explains 8 of 120 modules. They were not checked against a running service.
- **Partly exercised.** The OpenAI and Anthropic protocols were tested on one compatible server, not on the official APIs; `codex_cli` with one small call. Linux was not tried, and the command sandbox exists on macOS only.
- **Cost varies** between runs, because corrections do. An update can cost as much as a fresh run, because the review rereads whole groups of texts. Cost limits are estimates unless `DOC_BUDGET_MODE=strict`, which the CLI providers cannot offer.

**With one more week:** a larger set of false sentences for every model; a review that reads only changed paragraphs; a container sandbox for Linux and CI; live checks for Laravel with a throwaway database.
