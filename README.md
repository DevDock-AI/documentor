# documentor

An agentic workflow that documents a service from its source code: an onboarding guide, API annotations and the OpenAPI/Swagger file generated from them. Models write; code decides what is published. It handles Go and PHP.

## Run it

Needed: [uv](https://docs.astral.sh/uv/), Git, and

- for Go projects: Go 1.22+ (the scanner is built with Go 1.26, which an older Go fetches by itself);
- for PHP projects: PHP 8.2+ and Composer;
- a model: a logged-in [Claude Code](https://claude.com/claude-code) CLI, or another provider set in `.env`.

```bash
./setup.sh
```

This installs the Python packages, shows what the machine has and what is missing, and asks before it installs a program with Homebrew or npm. Without those it prints the page to open. It also fetches the pinned `swag` and the scanners, which a first run would otherwise do. `uv run documentor doctor` only looks and changes nothing; add `--repo FOLDER` to check one project's language. A run makes the same check and names what is missing before it starts. Obsidian, Postman and Docker are never needed. Graphify comes with the Python packages.

Without uv, use Python 3.12+ and `pip install -r requirements.txt` in a virtual environment, then `documentor` instead of `uv run documentor`. The file is generated from `uv.lock`.

```bash
uv run documentor run --repo https://github.com/mihai-iorga-emag/catalog-poc --ref 0538694
```

The service is cloned into `work/catalog-poc` and the result is left there as uncommitted changes. `--repo` also takes a local folder. No `.env` is needed for the defaults. A run takes 2 to 4 minutes and cost between $0.80 and $1.12 at list price so far (the latest: 162 seconds, $0.96); the limit is $1.50.

```bash
uv run documentor preview --repo work/catalog-poc
```

This serves the documents and Swagger UI on `http://127.0.0.1:8877/documentor/`. "Try it out" reaches the service on port 8080 (`--upstream` changes that), so start it first with `make run`.

## What you get

| Output | Content |
| --- | --- |
| `documentor/DOCUMENTATION.md` | Guide: setup, request flow, business rules with links to the code, API with recorded responses, errors, operations, change recipes, known gaps |
| Comments above the handlers | `swag` or `swagger-php` annotations |
| `documentor/swagger/swagger.json` (PHP: `openapi/openapi.json`) | Generated from the annotations, never written by a model |
| `AGENTS.md` | A marked block for coding agents; text outside the markers is kept |
| `documentor/memory/` | Linked notes for agents, one per topic, with one note per group; the folder also opens as an Obsidian vault, coloured by group ([example](examples/catalog-poc/obsidian-graph.png)) |
| `documentor/{graphify,postman}` | Code graph, Postman collection |
| `.documentor-state/runs/<id>/` | `index.html` (the path taken, with each step's prompts, answers and checks), `trace.json`, `events.jsonl`, `result.patch` |

**How routes are found.** The scanners read registrations on common routers, and on unknown ones that have the same shape. They follow loops over lists in the source, route tables, helper functions, prefixes and, where the wiring is clear, the class behind an interface. What they cannot follow goes to the TRIAGE model: a path built while the program runs, an uncertain handler, code that compares the request path itself. A proposed route counts only if its quotes contain the whole path and its handler exists. Whatever stays open is listed under Known gaps. A project whose routes are all clear costs no extra call.

A project that already has an OpenAPI file keeps it. The run compares it with the routes in the code and lists the differences as known gaps. A PHP project without one gets annotations, either in the source or in a separate file; a model picks, and a check can overrule it.

## See how it works

Open [the workflow page](https://devdock-ai.github.io/documentor/docs/workflow.html) ([docs/workflow.html](docs/workflow.html) in a clone). It lists the steps in order and explains what happens on failure and what a contract is. For each step it shows input, output, when it stops the run, retries, tools, where it goes next, the rules that code enforces, the exact prompts, and the model and effort. The graph that runs and this page come from one table, [steps.py](src/documentor/steps.py). After changing prompts or `.env`, rebuild the page with `uv run documentor explain`.

## Continue or repeat a run

Every answer is stored. After a crash, Ctrl-C or a reached limit, run the same command: finished work is not paid for again. To repeat part of a run, name the step:

```bash
uv run documentor run --repo work/catalog-poc --from review
```

The steps before it use their stored answers; that step and the ones after it ask the models again.

## Options

| Flag | Effect |
| --- | --- |
| `--profile submission` | Only the guide, annotations, specification and agent file |
| `--patch-only` | Write `result.patch`, leave the repository untouched |
| `--model NAME` | One model for every role, for example `--model haiku` |
| `--low-usage` | Every role uses the TRIAGE model |
| `--from STEP` | Repeat this step and the ones after it |
| `--overwrite` | Replace generated documents that were edited by hand; a copy is kept |
| `--fresh` | Ignore cached answers and the published result |
| `--skip-tests` | Do not run the project's tests (for example, they need a database); reported as unverified |

| Result | Exit code | Meaning |
| --- | --- | --- |
| `passed` | 0 | Every check was made and passed |
| `partial` | 4 | Written, but some checks could not be made, such as skipped tests or a route without a comparable HTTP answer. The output names them. With `--profile submission` this is `blocked` |
| `blocked` | 2 | A check failed, or files changed or were edited by hand. Nothing is written |
| `budget_exceeded` | 3 | A limit was reached. Nothing is written |
| `interrupted` | 130 | Ctrl-C. Files already replaced are put back |
| `failed` | 1 | Configuration, provider or environment error |

**Your edits are safe.** If a generated document was edited by hand, the run stops before any model call and names it. `--overwrite` replaces it and keeps a copy in `.documentor-state/backups`. If the project changes while a run is working, the run is blocked and your version stays, with or without that flag. Each file is compared once more right before it is replaced, and files already written are put back. Between that last comparison and the replacement there is still an instant, well under a second, that no check can close without a lock other programs respect. On a shared checkout use `--patch-only`.

## Configuration

Copy `.env.example` to `.env`. Every variable is listed there; these matter most:

| Variable | Default | Meaning |
| --- | --- | --- |
| `DOC_PROVIDER` | `claude_cli` | Also `codex_cli`, `openai_responses`, `openai_chat` (any compatible server), `anthropic` |
| `DOC_OPENAI_API_KEY`, `DOC_ANTHROPIC_API_KEY` | empty | Only for the API providers. Never commit them |
| `DOC_OPENAI_BASE_URL`, `DOC_ANTHROPIC_BASE_URL` | official | Address of a compatible server |
| `DOC_<ROLE>_MODEL`, `DOC_<ROLE>_PROVIDER` | see file | Roles: `TRIAGE`, `GUIDE`, `RULES`, `REPAIR`, `REVIEW`, `DEEP` |
| `DOC_OVERRIDE_ALL_MODELS` | empty | One model for every role; wins over the role settings |
| `DOC_EFFORT`, `DOC_HAIKU_EFFORT` | `low`, `medium` | Reasoning effort, and the one for haiku models |
| `DOC_<ROLE>_EFFORT` | empty | Effort for one role |
| `DOC_MEMORY`, `DOC_POSTMAN`, `DOC_GRAPHIFY` | `true` | Switch an export off |
| `DOC_MAX_COST_USD`, `DOC_MAX_TOTAL_TOKENS`, `DOC_MAX_RUN_SECONDS` | 1.5, 400000, 900 | Limits per run. API providers need `DOC_PRICE_TABLE` for the cost limit to work; without it the run says that the limit was not applied |
| `DOC_BUDGET_MODE` | `estimate` | `estimate` assumes typical answers, so a run can end slightly above a limit. `strict` starts a call only if its worst case fits; API providers only, and the price must be known |
| `DOC_RECHECK` | `delivery` | `quick` trusts an unchanged result without starting the service; the output says which checks were inherited. The submission profile always verifies |

With a provider other than `claude_cli`, set model names that it serves. For a large repository, raise the limits:

```bash
DOC_MAX_COST_USD=5 DOC_MAX_TOTAL_TOKENS=1200000 DOC_MAX_RUN_SECONDS=1800 DOC_MAX_MODULES=8 uv run documentor run --repo ../my-laravel-api --skip-tests
```

On macOS the project's build, tests and service run in a sandbox. On other systems, or with `DOC_SANDBOX=off`, they run with a reduced environment only, and the result says so. Use a container for code you do not trust.

Source code is sent to the configured provider. Files such as `.env` are not read, and values that look like secrets are masked in prompts and traces.

## Example run

[examples/catalog-poc](examples/catalog-poc) holds one run from scratch with the default models: the [trace viewer](https://devdock-ai.github.io/documentor/examples/catalog-poc/index.html), the raw trace and the patch on top of commit `0538694`. It passed in 162 seconds: 18 model calls (14 Sonnet, 4 Opus), 232,707 tokens, $0.96, 4 corrections, no failed calls and no known gaps. With `--model haiku` a run took 223 seconds and $0.06.

## Other projects

Three open-source services were documented with the self-hosted `qwen4` only. All ended as `partial`: written, with the missing checks named.

| Project | Operations | Not checked |
| --- | --- | --- |
| [golang-gin-realworld-example-app](https://github.com/gothinkster/golang-gin-realworld-example-app) `de2be2a` | 27 | Successful answers of six routes that need an account or data |
| [golang-echo-realworld-example-app](https://github.com/xesina/golang-echo-realworld-example-app) `e578590` | 20 routes, its own Swagger kept | HTTP behaviour, because port 8585 is fixed in the code; `go vet` has an old warning |
| [go-httpbin](https://github.com/mccutchen/go-httpbin) `8b1bc14` | 64 | Successful answers of routes that need credentials or special headers |

Each needed several attempts, because the first ones showed defects in documentor that are now fixed and tested. A service of the size of go-httpbin needs higher limits: one attempt used 1.6 million tokens.

## Evaluations

```bash
uv run python evals/bench.py --label my-model
```

```bash
uv run python evals/seeded.py --label my-model --rounds 3
```

```bash
uv run python evals/reviewer.py --label my-model --rounds 2
```

```bash
uv run python evals/recheck.py --label my-model --rounds 3
```

They use the models of `.env` and may cost money.

- `bench.py` runs typical situations: fresh, identical, clean clone, damaged cache, interrupted, resumed, new parameter, new field, field removed, broken source. It shows where the tokens went, why stored answers were not used, and whether an update gives the same specification as a run from nothing.
- `seeded.py` adds one false sentence to a whole run and reports who noticed.
- `reviewer.py` gives true and false sentences, some of them paraphrased, to the code check and the reviewer. The [answer key](evals/answer_key.py) was written by hand, shares nothing with documentor and is confirmed on the untouched service first.
- `recheck.py` adds true and false sentences to a corrected section and has it read again. With `--own-material` the reviewer gets only that section's code, as in earlier versions.

Results for a self-hosted 35B model (`qwen4`) are in [evals/results](evals/results); `history` holds those of earlier versions.

## Tests

```bash
uv run pytest
```

Whole runs on two small projects with a scripted model: no network, no cost, about ten minutes. The tests include lies from the model, human edits in generated text, edits made while files are written, and services whose answers cannot be compared.

## Use of AI

The plan was drafted with GPT. The code, tests and documents were written with Claude Code, partly by reusing an earlier version of this project. [DESIGN.md](DESIGN.md) explains the decisions and the known limits.
