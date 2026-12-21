"""The workflow as data: steps, rules and transitions. LangGraph is built from this table and the diagram is drawn from it."""
from __future__ import annotations

from dataclasses import dataclass

from . import prompts as P


@dataclass(frozen=True)
class Ask:
    """One kind of model call: who is asked, when, what it reads and the prompt."""
    name: str
    roles: tuple[str, ...]
    when: str
    sees: str
    system: str
    schema: dict
    task: str                          # how the task name of such a call starts in the trace


@dataclass(frozen=True)
class Step:
    title: str
    does: str
    rules: tuple[str, ...] = ()        # what code checks or enforces here
    tools: tuple[str, ...] = ()
    stops: str = ""                    # when the run ends here without writing anything
    asks: tuple[Ask, ...] = ()
    gets: str = ""                     # input, in plain words
    gives: str = ""                    # output, in plain words


STEPS: dict[str, Step] = {
    "snapshot": Step("Copy the source", "Copies the repository into a private work folder and removes everything that documentor generated earlier, so the rest of the run sees only the project's own source.", (
        "Files such as .env, keys and dependencies are never copied.",
        "The published result is reused only if the source, the generated files and the generator version all have the stored hashes."),
        ("git",), "A person edited a generated document, annotation or the managed block of AGENTS.md. The message names the place; --overwrite replaces documents and keeps a copy. Also if the sandbox cannot start here.", gets='The repository path and your settings (.env)', gives='A private copy of the source, without anything documentor generated before'),
    "reuse": Step("Reuse the result", "Takes the published files as they are. No model is called.", ("They still pass every check of verify and audit, and the recorded requests are sent again.", "Known gaps and missing checks of the first run stay visible."), gets='The files published by the last run', gives='The same files, checked again; nothing is rewritten'),
    "baseline": Step("Test the original", "Builds and tests the project before anything is generated, so that a later failure can be blamed correctly.", (
        "Build, vet or syntax check and the project's own tests must pass.", "With --skip-tests the tests are reported as unverified, never as passed."),
        ("go build, go vet, go test", "php -l, PHPUnit or Pest"), "The original project fails its own checks.", gets='The private copy', gives='Proof that the original project builds and passes its own tests'),
    "index": Step("Extract facts", "Reads declarations, routes, parameters, statuses and environment variables into a graph. Decides what each later step gets to read.", (
        "An existing OpenAPI file is kept and compared with the routes in the code.", "A route proposed by a model counts only if its quotes contain the whole path and its handler exists in the source.", "A place that looks like a route and stays unclear is listed under Known gaps.", "Whatever is left out is listed as a known gap."),
        ("Go scanner", "PHP scanner", "Graphify", "SQLite"), "Graphify fails while it is switched on.", (
            Ask("Choose what to read", ("TRIAGE",), "Only above 110,000 characters of source", "Map of modules, routes, README", P.TRIAGE, P.TRIAGE_SCHEMA, "choose what to read"),
            Ask("Find unclear routes", ("TRIAGE",), "Only if something looks like a route and the scanner cannot follow it, or if code that answers requests has no route at all", "The unclear places, the code around them and the known routes", P.ROUTES, P.ROUTES_SCHEMA, "find routes"),
            Ask("Choose where annotations live", ("TRIAGE",), "PHP without an OpenAPI file", "Routes, composer.json, route files", P.SPEC_CHOICE, P.SPEC_CHOICE_SCHEMA, "choose where")), gets='The private copy', gives='A graph of facts (routes, parameters, statuses, settings) and the part of the code each later step may read'),
    "contracts": Step("Describe each endpoint", "Starts the original service and describes every route: parameters, defaults, limits, statuses and error codes.", (
        "Each parameter and status found by the scanner must appear; extra ones need a quote from the code.", "Defaults and limits must occur in the source.", "The running service is asked with valid, invalid and limit values, and its answers must agree."),
        ("The project's service on a local port", "HTTP probe"), "", (
            Ask("Describe an endpoint", ("GUIDE", "RULES"), "Once per route. RULES takes routes with several inputs, more than two statuses or variant fields", "Handler and what it calls, types, parameters and statuses found by the scanner", P.CONTRACT, P.CONTRACT_SCHEMA, "contract "),
            Ask("Correct an endpoint", ("REPAIR",), "A check or the reviewer rejected it", "The same, plus its last answer and the exact failures", P.CONTRACT, P.CONTRACT_SCHEMA, "correct ")), gets='For each route: its handler, the code it calls, and the facts found by the scanner', gives='One checked contract per route: a JSON description of the endpoint'),
    "render": Step("Write annotations", "Code turns the checked descriptions into comments above the handlers, and the standard tool generates the specification from them.", (
        "The parsed code must be identical apart from comments.", "The specification must agree with the routes, parameters, statuses and types in the code.", "Real responses must fit it.", "The original and the annotated service must answer the same requests in the same way."),
        ("swag 1.16.6 or swagger-php", "gofmt", "JSON Schema"), "The source would change in more than comments.", gets='The checked contracts', gives='Swagger comments above the handlers, and swagger.json and swagger.yaml generated from them'),
    "draft": Step("Write the guide", "Writes each section of the guide from its own material.", (
        "Every name, number, URL and command must occur in the material.", "Every rule needs an existing symbol and a verbatim quote.", "A section may ask once for more source or for a GET response; code fetches it."),
        ("Code graph lookup", "GET on the local service"), "", (
            Ask("Write a section", ("GUIDE", "RULES"), "Once per section. RULES writes the business rules", "Source reached from the section's own symbols, known facts, recorded responses", P.SECTION, P.SECTION_SCHEMA, "section "),
            Ask("Correct a section", ("REPAIR",), "A check or the reviewer rejected it", "The same, plus its last answer and the exact failures", P.SECTION, P.SECTION_SCHEMA, "correct section ")), gets='For each section of the guide: its own code, facts and recorded responses', gives='The sections of the guide in Markdown, each sentence tied to the code'),
    "review": Step("Review the texts", "A second model reads the texts against the code and looks for wrong statements.", (
        "A finding counts only if the sentence exists in the text and the quoted code exists in the source.", "Only new or corrected texts are read again.", "Code lists the sentences that name a status or error code; the reviewer must judge each one."), (), "", (
            Ask("Find wrong statements", ("REVIEW", "REPAIR"), "REVIEW reads contracts and main sections once. REPAIR reads modules and rechecks corrections", "The texts, the code they describe, recorded responses", P.REVIEW, P.REVIEW_SCHEMA, "review "),), gets='The new texts and the code they describe', gives='A list of sentences proven wrong, each with a quote from the code'),
    "derive": Step("Build the other files", "Code assembles the guide and derives the memory notes, Postman collection, Swagger UI, code graph and AGENTS.md block from the checked data.", (
        "No model takes part.", "Credentials and local paths are removed."), gets='The checked texts and contracts', gives='Guide, memory notes, Postman collection, Swagger UI, code graph, AGENTS.md block'),
    "verify": Step("Check the whole result", "Puts all files together and repeats the checks on the complete project.", (
        "Only comments differ in the source.", "Build, vet and tests pass.", "The specification regenerates identically.", "The original and the finished project answer the same requests in the same way. Only stable, successful comparisons count; a route without one makes the result partial.", "Links in the documents resolve."),
        ("go build, go vet, go test", "php -l, PHPUnit or Pest", "swag or swagger-php"), "The documented project fails a check.", gets='All files put together on the copy', gives='Pass or fail for every check'),
    "audit": Step("Review the strict requirements", "Goes through the assignment's requirements one by one, with other means than the steps that produced the files.", (
        "Line by line, source files gained comments only.", "No file was created outside the documentation folder, except AGENTS.md.", "Every required file exists, and Markdown files end in .md.", "The guide covers every required topic.",
        "The service has the same routes as before.", "The specification lists every route and invents none.", "No credentials are in the files.", "The project still passes its own checks.", "A second run recognises the result and changes nothing."),
        ("difflib", "Go or PHP scanner"), "Any requirement is not met.", gets='The finished copy and the original', gives='Yes or no for every requirement of the assignment'),
    "publish": Step("Write to the repository", "Writes the files together, or puts the old ones back. Also saves result.patch.", (
        "Every file is compared with the start of the run again right before it is replaced; a newer edit is kept and the run is blocked.", "Originals are kept in a journal, so an interrupted write is undone at once or at the next start. Undoing also leaves newer edits alone.", "The patch is applied to a copy to prove that it gives the same files.", "If a check could not be made, the result is partial, not passed.",), ("git diff",), "Somebody changed the repository during the run.", gets='The checked files', gives='The files in your repository, result.patch, and the trace of the run'),
    "correct": Step("Send failures back", "Sorts the failures and sends each one to the step that owns it, with the exact reason.", (
        "At most three rounds (DOC_MAX_CORRECTION_ROUNDS).", "If the same failures come back, rewriting stops early.", "Then unproven sentences are removed."), (),
        "A failure cannot be corrected or removed, for example a status that the service really returns but the contract denies.", (
            Ask("Decide a dispute", ("DEEP",), "Rounds are used up and the reviewer still objects. One call at most; skipped when one model plays every role", "The disputed sentences and their source", P.DEEP, P.DEEP_SCHEMA, "decide "),), gets='The failures of a check, with their exact reasons', gives='Each failure sent to the step that must fix it'),
}

# (from, to, condition). `end` is the end of the run.
EDGES: tuple[tuple[str, str, str], ...] = (
    ("snapshot", "baseline", "something changed, or --fresh / --from"),
    ("snapshot", "reuse", "nothing changed"),
    ("snapshot", "end", "nothing changed and DOC_RECHECK=quick"),
    ("reuse", "verify", "always"),
    ("baseline", "index", "original passes its checks"),
    ("index", "contracts", "routes without a specification"),
    ("index", "draft", "no HTTP routes, or the existing specification is kept"),
    ("contracts", "render", "contracts agree with the code"),
    ("contracts", "correct", "contract contradicts the code"),
    ("render", "draft", "specification is correct"),
    ("render", "correct", "specification or response differs"),
    ("draft", "review", "every literal is proven"),
    ("draft", "correct", "text states something unproven"),
    ("review", "derive", "no valid finding"),
    ("review", "correct", "reviewer proves a sentence wrong"),
    ("derive", "verify", "always"),
    ("verify", "audit", "all checks pass"),
    ("verify", "correct", "a link is broken"),
    ("audit", "publish", "every requirement is met"),
    ("publish", "end", "always"),
    ("correct", "contracts", "endpoint to rewrite"),
    ("correct", "render", "endpoint sentence removed"),
    ("correct", "draft", "section to rewrite"),
    ("correct", "review", "some text is not reviewed yet"),
    ("correct", "derive", "unproven text removed"),
)


def targets(step: str) -> list[str]:
    return [b for a, b, _ in EDGES if a == step]
