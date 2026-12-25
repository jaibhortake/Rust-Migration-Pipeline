# The project in questions and answers

For explaining it to someone else: in an interview, a review or a demo. The measured figures are in the [README](../README.md) and in
[benchmark/RESULTS.md](../benchmark/RESULTS.md).

## In 30 seconds

> It migrates C++ and Python programs to Rust and then proves with tests how far the result can be trusted. An AI model writes the Rust, but it
> never judges it. The judge is the original program: we run both on the same inputs and compare output, files and exit status. We also plant
> bugs in the Rust to check that our tests would notice them, and we measured the whole tool on open-source programs with tests it had never seen.

## In 2 minutes

1. **Problem.** AI translates code quickly, but the result is often subtly wrong: `-7 // 2` is -4 in Python and -3 in Rust, `cin >> n` reads the 3 from
   `3.14`, Python counts characters where Rust counts bytes. It compiles and looks right.
2. **Approach.** Facts first, model second. A parser finds structure, dependencies and about 40 kinds of language traps. The model gets that as a
   contract, module by module, and the Rust compiler checks each step.
3. **Verification.** We record what the original does, then run the Rust on the same inputs. A failing input is shrunk to its smallest form and
   goes back to the model for repair.
4. **Testing the tests.** We plant bugs in the finished Rust. Those nobody notices show where tests are missing.
5. **Honest result.** The report lists coverage, confidence and what was not checked. The benchmark also counts how often the tool was wrong
   when it said "equivalent".

## What is different from ...

- **... asking ChatGPT or Claude?** There you get an answer without evidence. Here you get the answer, the tests, the coverage and a list of what is unverified.
- **... c2rust?** It translates C, not C++ or Python, by rule, and its output is mostly `unsafe` Rust that still looks like C.
- **... py2many?** It is a rule-based Python transpiler. In our benchmark none of its output compiled without manual work.
- **... unit tests written by an AI?** The AI only proposes inputs. The expected results come from running the original.

## Questions you may get

**How do you know the translation is correct?**
We do not prove it. We show that it behaves the same on recorded inputs, and we measure how strong those inputs are, by line coverage of the original
and by planted bugs. No program can decide for all cases whether two programs are equivalent, so any tool that promises it is overselling.

**What is a planted bug?**
Mutation testing. We change one spot in the Rust, for example `<` to `<=` or `chars().count()` to `len()`, and run the tests. If all still pass, they
are blind there. We ask for inputs that would expose the change and run the original on them. Sometimes such an input shows that the *real* translation was wrong.

**Why not let the model check its own work?**
It would make the same mistake twice. Everything that decides right or wrong is a program: the original, the compiler, the comparison.

**What did your benchmark teach you?**
The most useful result was a bad one. In the first run (3 of 8 programs right) our pipeline was no better than a simple "translate, then fix compiler errors" loop.
Reading the failures showed why. When asked for one function, the model returned the whole file and guessed parts it had not been shown, and we
accepted them. We now discard those, translate small files whole, and added the `cin` and float-output traps. The figures from before the fix are kept in the report.

**So how good is it now?**
22 of 28 programs were completely correct, against 9 to 11 of the same 28 for a plain AI request or a loop with compiler errors (gpt-5-mini). But 6 of 25
"equivalent" verdicts were wrong on tests the tool had not seen, usually in one rare input. So it is strong evidence plus a review, not a replacement for one.

**How did you keep the benchmark fair?**
The tests used for scoring were recorded beforehand and no method sees them. The simple methods got a prompt that asks for exact output, and the same
crates. We report a second score that ignores white space. Because we fixed defects after looking at 24 programs, six fresh programs were added
afterwards and are reported separately.

**What are the weaknesses?**
Small programs, one model, one run of the full tool, no measurement yet of what each part contributes. The scoring tests come from the same model family as the translations. Network, GUI,
threads, time and randomness are not supported.

**How do you run untrusted code safely?**
Only in Docker: no network, read-only system, no root, limits on memory, processors, processes and output, nothing shared with the host. Files go in and
out as tar streams.

**What happens with large projects?**
A dependency graph gives the order: modules that depend on no other module come first, independent ones run at the same time, cycles are
translated together. Files of 400 lines and more are split by function. For step-by-step use in production there are bridges (PyO3, C ABI).

**Why FastAPI, SQLite and React?**
It is a tool for one person on one computer. One process and one file database are enough and easy to install. For many users it would need accounts, a job
queue with workers and PostgreSQL.

**What would you do next?**
Larger programs, several models, tests from a second source (for example the projects' own test suites), property-based testing, and formal checks
for small pure functions.

## A demo in five minutes

1. Open an example with floor division or `cin`, and show the traps on the Assess page.
2. Start the migration and show the live steps: tests recorded from the original, then compile, verify, planted bugs.
3. On the Review page show the verdict, the coverage, the planted bugs and the list of unverified parts.
4. Download the zip and run `cargo test`: the recorded tests run without the tool.
5. Open the Benchmark page and show the wrong claims as well. That is what makes the rest believable.

## Terms

| Term | Meaning |
|---|---|
| Differential testing | run two programs on the same input and compare |
| Mutation testing | plant bugs to see whether the tests notice |
| Delta debugging | shrink a failing input to the smallest one that still fails |
| Held-out tests | tests used only for scoring, never shown to the method |
| Ablation | switch off one part and measure what it contributed |
| Migration contract | the decided mapping of classes, types and libraries that every module follows |
| Crate | a Rust package |
