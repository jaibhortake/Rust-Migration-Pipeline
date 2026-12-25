# Rust Migrator

An **analysis-first** pipeline that migrates C++ and Python codebases (single files or multi-file projects) to Rust,
and backs every result with **measured evidence** instead of "the LLM said so".

Any LLM can turn a file of C++ into something that looks like Rust. Real migrations fail on other problems:
- inconsistent decisions across files;
- semantic traps such as Python's `//` floor division, dict insertion order, unbounded ints, or inheritance hierarchies;
- not knowing whether the result *behaves* the same.

This project is built around those problems.

## What it does

| Stage | What happens | LLM? |
|---|---|---|
| **1. Assess** | tree-sitter symbol tables, module dependency graph (leaves first, cycles grouped), complexity, ~35 semantic hazards with a Rust strategy for each, effort estimate, readiness verdict. What cannot be migrated is listed, not skipped. | no (instant, free) |
| **2. Understand** | The project as a **typed graph**: classes, functions, fields, libraries, data files, streams, and who calls, uses, reads and writes what. Then **enrichment**: for each unit, what it does today, what it becomes in Rust, the target control flow, tasks and open design decisions. Every claim is checked against the graph; unsupported relationships are removed. You can correct any entry, and your edits are never overwritten. | yes |
| **3. Map** | The migration contract: class map (struct / trait / enum / composition / error), library map (std, allowed crate, manual, unsupported) and type map, on top of an **ontology** that says what each kind of source element becomes. All editable; every module gets the same contract. | no |
| **4. Plan** | Epics, stories and tasks in dependency order, with acceptance criteria, impact and hazards; Markdown and CSV export. After a migration it shows what is done and which follow-ups remain. | no |
| **5. Migrate** | Reference tests are recorded from the *real original* (LLM seeds, mutation fuzzing, prompts aimed at lines not reached yet; coverage by gcov / coverage.py). Modules are translated leaves first, guided by the contract, the enrichment and the **skill files** that match the module's hazards. Each group must pass `cargo check`. Functions the translation left out are asked for again. | yes |
| **6. Verify** | The crate runs on every recorded input; failing inputs are **shrunk** before the repair prompt; the best crate so far is kept. Then clippy and rustfmt (kept only if every test still passes), direct calls to single functions, migration bridges, and a **structural mapping review**: does every class and function have a counterpart? | yes (repairs) |
| **7. Review** | Status, confidence, coverage, minimised failures, side-by-side code, and a **sign-off** by a person. The download has the crate, the report, the recorded tests as a `cargo test` suite, and the graph, enrichment and plan as living documentation. | no |

The six phases of the migration methodology this follows, and where each lives in the code, are listed in [PLAN.md](PLAN.md).

### Your own rules: ontology and skills
`backend/app/knowledge/ontology.toml` says what each source concept becomes; `backend/app/knowledge/skills/*.md` are short, reusable
patterns with tested Rust (floor division, Python float output, `cout` formatting, linked structures, errors as values, ...). A skill's
header says when it applies (`risk:floor-div`, `lib:collections`, `strategy:trait`, `channel:files`). Set `KNOWLEDGE_DIR` to a folder
with your own `ontology.toml` and `skills/` to add to or replace them without touching the code.

### What makes it different from "ask an LLM to convert it"
- **Per-function translation.** A compilable skeleton of the whole module is written first (types, signatures, `todo!()` bodies);
  then one function or class at a time is filled in, with `cargo check` after each and a repair scoped to that item. Large files no
  longer hit the model's output limit, and every repair is small.
- **Compiler first, model second.** rustc's own machine-applicable suggestions and known import fixes are applied before any LLM repair.
- **Undefined behaviour in the original is detected.** C++ originals are also built with AddressSanitizer and UBSan; test inputs on which
  the original itself misbehaves are set aside and reported, so a mismatch is never blamed on the translation when the reference is garbage.
- **Analysis feeds testing.** Every hazard the static analysis finds (floor division, overflow, ordering, `round`, ...) steers both the test
  prompts and the mutation fuzzer toward the inputs that expose it (negative operands, 2^63 values, repeated keys, halfway floats).
- **Incremental migration bridges.** For the modules other code depends on, a bridge is generated and tested: a PyO3 extension module for
  Python, or a C ABI + generated header implementation for C++. The original program keeps running with just that module replaced by Rust,
  so a team can migrate module by module in production. The bridges ship in the zip under `bridges/`.
- **Multi-provider LLM chain.** Claude, Azure OpenAI, Groq and a local Ollama model, tried in order. Missing keys are skipped.
  Test-input generation prefers the local model. A per-job call limit stops a runaway migration.

### Also built in
- **Programs that read no input** are detected: test generation is skipped, the single deterministic run is compared once, and the UI says so.
- **Command-line arguments and files**: a test case can have arguments and input files; the files a program writes are compared like its output.
- **Libraries without a `main`**: a small driver that calls the public functions is generated in the original language, migrated with the library
  and used for verification. You get `src/lib.rs`.
- **Qwen for cheap steps**: seed test-input generation goes to a local Ollama model when available (about 15 tokens/s on a 4 GB laptop GPU), and falls back to the other providers if it is missing or slow. Set `CHEAP_LLM=groq` to turn it off.
- **Truncated model replies are continued** automatically (large modules exceed the output limit).
- **Parallel translation**: independent modules translate at the same time; each dependency wave must compile before the next.
- **Stop and resume**: a stopped, failed or interrupted migration keeps a checkpoint (recorded tests, driver, analysis, compiled modules).
- **requirements.txt / CMakeLists.txt** are read: declared Python packages are mapped (and unsupported ones flagged) up front; CMake selects the executable target, sources, include dirs and C++ standard.
- **Old-toolchain tolerance**: C++ that relies on headers newer standard libraries include implicitly (for example `<utility>`) is retried with common headers force-included.
- **Report extras**: plain-language explanation of every outcome, a check of which class/library decisions the translator actually followed, and a report-only download (`/api/jobs/<id>/report`).

### What "equivalent" means (and does not mean)
The status is **"behaviourally equivalent on N tests"**: the Rust program produced the same standard output (and the same files) as the
original for every recorded input, and no function body is left as `todo!()`. This is **test-based behavioural verification, not a proof of
equivalence**. Behaviour on untested inputs, and on lines the tests never executed, is unverified. That is why every report shows the
original's line and branch coverage and lists the never-executed lines for manual review. Confidence:
- *high*: all tests pass, ≥ 90% line coverage with ≥ 8 inputs, nothing missing in the structural review, direct function calls agree
- *medium*: ≥ 70% line coverage, or one of the last two does not hold
- *low*: less coverage than that

**Error exits are not compared.** Inputs on which the original stops with an error are counted in the report, but the Rust program's error
messages and exit codes are not checked.

Floats are compared with a 1e-9 relative tolerance and trailing whitespace is ignored; both kinds of match are counted separately.

### Security: the sandbox
Uploaded code and generated Rust are compiled and run **only inside Docker containers** built from `sandbox/Dockerfile`:
- `--network none`, read-only root filesystem, no directory shared with the host: files go in and out as tar streams parsed in memory
- memory, CPU and pids limits
- `--cap-drop ALL`, `no-new-privileges`
- non-root user, tmpfs scratch space
- a per-command `timeout` plus a host-side kill, and an output limit
- one container per job, removed afterwards; leftovers of this installation are removed when the server starts

Crates allowed in generated code (`num-bigint`, `regex`, `serde_json`, `itertools`, …) are fetched when the image is built, and jobs build with `--offline`.
Docker is the only execution environment: there is deliberately no mode that runs uploaded code on the host.

Being on localhost does not protect a tool by itself: any web page you visit can send requests to it. So the server
- answers only to known host names (`ALLOWED_HOSTS`), which stops DNS rebinding
- refuses state-changing requests and WebSockets that come from another site
- limits request size, sends a strict Content-Security-Policy, and loads nothing from a CDN

Other hardening:
- signed session cookies that expire (`httponly`, `samesite=strict`, optional `secure`)
- rate-limited login with constant-time password comparison
- optional login (set ADMIN_PASSWORD); the server refuses to start with a password but a weak secret
- upload size and file-count limits, zip-slip and zip-bomb checks
- allowlists for crates and for the file paths a model reply may write
- no shell interpolation anywhere

The tool is built for **one person on one computer**. To share it, set a password, put it behind HTTPS and add the host name to
`ALLOWED_HOSTS`. There are no separate user accounts.

**What leaves your computer:** your source code is sent to the model provider you configure. Use only a local Ollama model if it must not.

## Quick start

Requires [uv](https://docs.astral.sh/uv/), Node.js 20+, and Docker (running).

Linux and macOS:

```bash
scripts/setup.sh     # .env, Python deps, frontend build, sandbox image (~1.7 GB)
# edit .env: add the key of at least one provider (or run Ollama)
scripts/start.sh     # http://127.0.0.1:8280
```

Windows:

```powershell
powershell -File scripts\setup.ps1
powershell -File scripts\start.ps1
```

Development with hot reload: run `uvicorn app.main:app --port 8280` in `backend/`, then `npm run dev` in `frontend/`
(http://localhost:5280, which proxies `/api` to the backend).

If your antivirus or proxy re-signs TLS (for example Norton Web Shield), export its root CA to `sandbox/certs/extra-ca.crt`
before building the image.

`scripts/cleanup.sh` (Windows: `scripts\cleanup-tools.ps1`) removes the virtualenv, node_modules, builds, job data and the sandbox image.

## Tests and benchmark

```powershell
cd backend
uv run pytest -q                 # unit + API tests; Docker integration tests run when the sandbox image exists
uv run ruff check app tests scripts
uv run python -m scripts.benchmark   # full pipeline vs one-shot LLM baseline on samples/ (calls the LLM)
```

The integration tests drive the real sandbox with a scripted fake LLM: a deliberately wrong translation must be
caught, minimised and repaired. The Rust in the skill files is compiled and compared with real Python and C++ output. CI (`.github/workflows/ci.yml`) runs lint, all tests and the frontend build.

The benchmark covers 30 programs (single files and multi-file projects, including a C++20 stress test). It scores the full
pipeline and a one-shot "just ask the LLM" baseline on **the same recorded inputs**, and can switch one feature off at a time:

```powershell
uv run python -m scripts.benchmark --configs full,baseline,no-contract,no-targeting,no-minimize,no-repair,no-unit
```

Results (pass rate, coverage, quality, LLM calls, per-feature contribution) appear on the Benchmark page. A full run with all
configurations is hours of LLM time on a free Groq tier; start with `--limit 5`.

## Layout

```
backend/app/
  analysis/   project loading, tree-sitter symbols, dependency graph, risk rules, assessment
  knowledge/  typed graph, control flow, ontology.toml, skills/*.md
  mapping/    class, library and type mapping (the migration contract)
  verify/     test cases, coverage, mutation + delta debugging, structural review, clippy/quality scoring
  pipeline/   runner.py (orchestration), enrich.py, plan.py, prompts, report, deliver.py (the download)
  llm/        provider chain, cache, call budget
  sandbox.py  Docker execution     security.py  sessions, origin checks     db.py  SQLite
frontend/src/ pages: New → Assess → Understand → Map → Plan → Migrate (live) → Review; Benchmark
sandbox/      Dockerfile for the execution sandbox (+ prefetched crates)
samples/      single-file programs and multi-file projects
```

## Limits
- Programs must be deterministic, and are observed through stdout and the files they write. Network, GUI, database, time and randomness are
  flagged as unsupported.
- Plain C, and other languages, are not supported; such files are listed in the assessment. One language per project.
- The Rust output is one crate: one module per Python file, or per C++ header/source pair.
- A module larger than 160,000 characters is refused, because it would not fit a prompt whole. Split it first.
- Templates, macros, and pointer-heavy data structures get a strategy, but expect review.
- The effort estimate is a heuristic (about 30 LOC per hour, scaled by risk), not a measured figure.
