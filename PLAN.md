# Design

How the tool implements the migration methodology, and the decisions behind it. For use, see [README.md](README.md).

## Methodology

| Phase | What the methodology asks for | Where it is |
|---|---|---|
| 1. Parse | Deterministic parsing into a typed graph | `analysis/`, `knowledge/graph.py`, `knowledge/cfg.py` |
| 2. Enrich | Source and target descriptions, control flow, tasks; additive, grounded, reviewable, repeatable | `pipeline/enrich.py`, "Understand" page |
| 3. Ontology | What each source concept becomes; target skeleton | `knowledge/ontology.toml`, `mapping/`, "Map" page |
| 4. Plan | Epics, stories, tasks in dependency order | `pipeline/plan.py`, "Plan" page |
| 5. Generate | Deterministic scaffolding plus a model guided by skill files and the enriched context | `pipeline/runner.py`, `pipeline/translate.py`, `knowledge/skills/` |
| 6. Verify | Structural mapping review, lint, automatic fixes, compile, behaviour, human sign-off | `verify/`, `pipeline/unit.py`, `pipeline/bridge.py`, "Review" page |
| Deliver | The graph and its enrichment stay as living documentation | `pipeline/deliver.py` (`docs/` in the download) |

## Decisions

**The graph is embedded, not a Neo4j server.** It is rebuilt from the source in milliseconds, so there is no second copy to keep in step and
nothing else to install. `docs/graph.cypher` loads it into Neo4j for people who want to query it there.

**Facts first, model second.** Structure comes from syntax trees, reference outputs from running the original, compile errors from rustc.
The model describes and writes; it never decides whether something is correct. Relationships it claims that the graph does not have are dropped.

**Behaviour is judged on evidence that is reported.** Coverage, tolerated differences, dropped inputs, missing counterparts and unfinished
bodies all appear in the report. Anything unverified is named rather than omitted.

**The tests are tested.** A verdict is only as good as its tests, so bugs are planted in the finished Rust and the catch rate is part of the
confidence. Missed bugs lead to new tests; the original decides what those expect.

**A model may only write what it was shown.** Asked for one function, it sometimes returns the whole file and guesses the rest. Such extra
functions are discarded. Files under 400 lines are translated whole, because splitting them hides the context without any gain.

**Nothing is cut silently.** Source that does not fit a prompt is refused or named in it, and a reply may only change files the model was shown.

**Both programs are untrusted.** They run in a container that shares nothing with the host. Model replies are untrusted too: paths, crates and
decisions are checked against allowlists.

**Release builds keep overflow checks.** Without them a value that outgrows its type would wrap silently in release and panic in `cargo test`.
Set `overflow-checks = false` in the delivered `Cargo.toml` if you need the last bit of speed.

**One process, SQLite.** The tool serves one person. Jobs run in the server process with a concurrency limit, and checkpoints make them
resumable. Serving many people would need user accounts, a job queue with separate workers, and PostgreSQL; `db.py`, `sandbox.py` and the
`Migration` class are the seams.

## Not covered
- The message of an unhandled error (a Python traceback, a C++ abort): the Rust must fail too, but its text is not compared.
- Plain C and other languages: listed in the assessment, not migrated.
- Network, GUI, databases, time, randomness: not supported. Randomness and common network libraries are flagged, others need a manual decision.
