# Rust Migrator

Turns C++ and Python programs into Rust, **and then checks whether the Rust really does the same thing**.

An AI model can turn a file into something that looks like Rust in half a minute. The hard question is whether it behaves like the original.
This tool answers it by running both programs on the same inputs and comparing what they print, which files they write and how they end.
You get the Rust project, a test suite recorded from your original, and a report that says what was checked and what was not.

**In one picture**

```
 your C++ / Python
        │
   1 Assess      read the code with a parser: structure, dependencies, known traps          no AI
   2 Understand  describe each part and what it should become in Rust                       AI, checked against 1
   3 Map         decide classes, types and libraries; you can change every decision         no AI
   4 Plan        work packages in the right order                                           no AI
   5 Migrate     run the ORIGINAL to record tests, then translate, then compile             AI + compiler
   6 Verify      run the RUST on the same tests; shrink failures; repair; plant bugs        AI + measurement
   7 Review      report, side-by-side code, download, sign-off by a person                  no AI
        │
 Rust crate + recorded tests + report
```

## How it differs from other ways to get Rust

| | Asking an AI chat | Rule-based transpiler (c2rust, py2many) | This tool |
|---|---|---|---|
| Input | anything | C only (c2rust), Python (py2many) | C++ and Python, single files, projects, libraries |
| Who says it is correct? | the AI, or you | the rules are assumed to be right | the original program, run side by side |
| Result | readable, unchecked | often unsafe or not idiomatic | readable, compiled, tested |
| Known traps (`//` on negatives, `cin >>`, float printing) | hit or miss | per rule | found by analysis, handed to the translator and aimed at by the tests |
| Wrong error exits | not noticed | not noticed | compared: exit status and message |
| How good are the tests? | no tests | no tests | measured, by planting bugs in the Rust |
| Tells you what is unverified | no | no | yes: lines never run, inputs dropped, confidence |

The ideas behind it, in short:

- **The original is the judge.** Expected results are never written by the AI. They are recorded by running your program.
- **Facts first, model second.** Structure, types and dependencies come from a parser. Claims by the model that contradict them are removed.
- **Traps steer the tests.** Around 40 known differences between the languages are searched for. Each one found adds instructions for the
  translator and, for many of them, inputs that would expose a mistake (negative numbers, `é`, equal values, values above a million, `3.5` for an integer).
- **Failures are shrunk** to the smallest failing input before the model is asked to repair, and the best version so far is always kept.
- **The tests are tested.** Small bugs are planted in the finished Rust, for example `chars().count()` becomes `len()`. If no test notices one,
  tests are written for it, and the report shows how many were caught. A low catch rate lowers the confidence.
- **Error exits count.** If your program ends with status 2 and "bad input", so must the Rust. Where the original crashes with an
  unhandled error, the Rust has to fail too; its message may differ (and after a C++ abort the output is not compared either).

## Does it work? The benchmark

30 unmodified open-source programs, 914 **held-out tests** recorded from the originals beforehand and never shown to any method. A program counts
as correct only when every test matches, including spaces, line breaks and error exits. Model: gpt-5-mini.

| Method | Correct programs | Compiles | Held-out tests passed | Time per program |
|---|---|---|---|---|
| AI, one request (2 repeats) | 22 of 60 runs (37%) | 51 of 60 | 72% | 35 s |
| AI + compiler errors fed back (2 repeats) | 22 of 60 runs (37%) | 60 of 60 | 80% | 36 s |
| py2many, rule-based, Python only | 0 of 17 | 0 of 17 | 0% | 1 s |
| **This tool** (1 run, 28 of the 30 programs) | **22 of 28 (79%)** | 28 of 28 | 99% | 7 min |

On those same 28 programs the AI methods got 9 to 11 right per repeat. The difference is statistically significant (exact McNemar test, p < 0.01).

**What it does not show**

- **"Equivalent" is not a guarantee.** 6 of 25 such verdicts were wrong on the held-out tests, mostly by one to three tests out of about 30. Of the
  11 with *high* confidence, 2 were wrong. In 3 other cases the tool reported "partial" although every held-out test passed.
- **Some tuning.** The first version got 3 of 8 programs right, because it accepted code the model had guessed. That was found on 24 of these programs
  and fixed, so they are no longer unseen. On the six programs added afterwards the tool got 5 right; the AI methods got 9 of 24 runs.
- **Its tests have gaps.** They caught 67% of the planted bugs. The planted bugs did expose a real translation error 8 times.
- **It is slow**: about twelve times as long as one request, and seven model calls instead of one.
- **Not measured**: the two library programs (the run was stopped before them), repeats of this tool, other models, and what each single part
  contributes. The script supports all of these.

Details: [benchmark/RESULTS.md](benchmark/RESULTS.md), method and limits: [benchmark/README.md](benchmark/README.md). To complete the run:
`uv run python -m scripts.benchmark run full --jobs 3`, then `... report` (finished programs are skipped).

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

Development with hot reload: run `uv run uvicorn app.main:app --port 8280` in `backend/`, then `npm run dev` in `frontend/`
(http://localhost:5280, which proxies `/api` to the backend).

If your antivirus or proxy inspects encrypted connections with its own certificate (for example Norton Web Shield), export its root CA to `sandbox/certs/extra-ca.crt`
before building the image.

`scripts/cleanup.sh` (Windows: `scripts\cleanup-tools.ps1`) removes the virtualenv, node_modules, builds, job data and the sandbox image.


### Use it
1. **New**: paste code, upload files or a zip, or take one of the examples.
2. **Assess, Understand, Map, Plan**: look through what was found and correct decisions if you like. All of it is optional.
3. **Migrate**: follow it live. Expect minutes, not seconds, depending on the model.
4. **Review**: read the verdict and the unverified parts, compare the code, download the zip.

## What the verdict means

**"Behaviourally equivalent on N tests"** means: same output, same files and same way of ending on every recorded input. It is evidence from tests,
**not a proof**. Read it together with the confidence:

- *high*: all tests pass, at least 90% of the original's lines were run, at least 8 tests end normally, no part is missing, at least 70% of the planted bugs were
  caught (counted from 5 planted bugs on) and direct calls to single functions agree
- *medium*: at least 70% of the lines, or one of the other points does not hold
- *low*: less than that, or fewer than 40% of the planted bugs were caught

The benchmark shows how often this verdict was wrong, so have a person review the result before you rely on it.
Floating-point output may differ by a relative 1e-9 and trailing white space is ignored; both are counted separately in the report.

## More features

- **Command-line arguments and files** are part of the tests. **Libraries** without a main program get a small driver that calls them.
- **Multi-file projects**: modules are translated in dependency order, independent ones at the same time.
- **Large files** (400 lines and more) are translated function by function, with a compile check after each.
- **Migration bridges**: a Rust module can replace its original inside the old program (for up to two modules per run; through PyO3, a library for calling Rust from Python, or C functions for C++), so a team can move step by step.
- **Undefined behaviour** in the C++ original (invalid memory use, overflow) is detected with compiler checks, and such inputs are not used as tests.
- **Stop and resume**, a limit on model calls per job, and a cache of model replies.
- **Several model providers**: Claude, Azure OpenAI, Groq, local Ollama; tried in the order you set.
- **Your own rules**: `KNOWLEDGE_DIR` can hold your own `ontology.toml` (what becomes what) and `skills/*.md` (short patterns with tested Rust).

## Security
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
- answers only to known host names (`ALLOWED_HOSTS`), which stops web pages that pretend to be on your computer (DNS rebinding)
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

## Tests

```bash
cd backend
uv run pytest -q          # the tests that need Docker run when the sandbox image exists
uv run ruff check app tests scripts
```

The integration tests use the real sandbox and a scripted model that makes deliberate mistakes; the pipeline has to notice and repair them.
The Rust patterns in the skill files are compiled and compared with real Python and C++.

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
benchmark/    30 open-source programs, held-out tests, results
docs/         INTERVIEW.md: the project explained in questions and answers
samples/      single-file programs and multi-file projects
```

## Limits
- Programs must be deterministic, and are observed through their output, the files they write, their exit status and error message. Network, GUI, databases,
  time and randomness are not supported: randomness and common network libraries are flagged, others are listed as needing a decision by you.
- Plain C, and other languages, are not supported; such files are listed in the assessment. One language per project.
- The Rust output is one crate: one module per Python file, or per C++ header/source pair.
- A module larger than 160,000 characters is refused, because it would not fit a prompt whole. Split it first.
- Templates, macros, and pointer-heavy data structures get a strategy, but expect review.
- Tests are generated by a model plus random variation. Behaviour that no test reaches is not checked.
- The effort estimate is a heuristic (about 30 LOC per hour, scaled by risk), not a measured figure.

More: [docs/INTERVIEW.md](docs/INTERVIEW.md) explains the project in questions and answers, [PLAN.md](PLAN.md) has the design decisions,
[benchmark/README.md](benchmark/README.md) the measuring method.
