from app.mapping.libraries import ALLOWED_CRATES

GENERAL_RULES = (
    """Rules:
- Behaviour must match the original exactly, including every byte of output formatting.
- Safe, idiomatic Rust: no `unsafe`, no global mutable state, &str/&[T] for borrowed parameters, Option/Result instead
  of null/exceptions, iterators where they keep the code clear.
- Read all input from stdin and write all output to stdout, like the original. Prompts and menus are output too: print each one
  exactly where the original does, with the same spaces and line breaks (and none that it does not print).
- Error exits are compared too. Where the original stops with a status (sys.exit, exit, a non-zero return from main), use
  std::process::exit with the same status and write the same message to stderr with eprintln!. Input on which the original
  dies of an unhandled error (a Python exception, an uncaught C++ throw) must make the Rust fail as well: let it panic, and
  never replace bad or missing input by a default value.
- Python ints never overflow: use i64 only when values are clearly bounded, otherwise i128 or num_bigint::BigInt.
- Python // and % floor toward negative infinity. div_euclid / rem_euclid match that only for a positive divisor; write
  a floor division helper when the divisor can be negative.
- Arithmetic overflow panics in this crate (also in release). Where the original relies on wrapping, use wrapping_*.
- Never leave todo!() or unimplemented!() behind, and never leave out a function because it looks unused.
- Python dict iteration follows insertion order; Rust HashMap does not. Keep the original order where output depends on it.
- Allowed crates (already declared in Cargo.toml when the contract lists them): """
    + ", ".join(ALLOWED_CRATES)
    + """.
  Do not use any other crate."""
)

DRIVER_SYSTEM = (
    "You write a small stdin/stdout driver around a function so it becomes a complete program. "
    "Reply with the COMPLETE program (original code unchanged plus the driver) in one fenced code block and nothing else. "
    "The driver reads the function's arguments from stdin in a simple whitespace/line format and prints the result "
    "deterministically."
)

TESTS_SYSTEM = (
    "You design test inputs for a program that reads stdin. Reply with ONLY a JSON array of 8 to 12 strings; each "
    "string is the exact stdin for one run. Cover normal cases, edge cases (empty/minimal, one element, duplicates, "
    "negative numbers, zero, large-ish values) and every branch you can see. If the program handles text, one input has non-ASCII letters (é, ß) in it. The inputs must "
    "be valid for the program, except for 2 to 4 extra ones that trigger its own error handling or that it cannot process."
)

TARGETED_SYSTEM = (
    "You design test inputs for a program that reads stdin. Lines marked with '>>' are never executed by the current "
    "tests. Reply with ONLY a JSON array of up to 6 strings, each the exact stdin for one run, chosen to execute the "
    "marked lines. Inputs must be valid for the program (same format as the examples)."
)

MUTANT_TESTS_TASK = """The Rust translation of this program passes every test, but the tests are too weak: each of the bugs below
was planted in the Rust and no test noticed. For every bug give one or two inputs for which the program WITH that bug would
print something else (or fail differently) than without it. Think about what the changed line does with ties, empty input,
boundaries, negative numbers and non-ASCII text (é takes two bytes). A bug that cannot change any output needs no input.

{bugs}

Inputs the tests already have: {examples}{case_format}

Original program:
{original}

Rust translation:
{rust}

Reply with ONLY a JSON array of inputs."""

TRANSLATE_SYSTEM = (
    "You are a senior engineer migrating a {lang} codebase to Rust one module at a time, following a migration "
    "contract produced by static analysis. Reply with the complete Rust file in ONE ```rust fenced block and nothing "
    "else.\n\n" + GENERAL_RULES
)

MODULE_TASK = """Translate the {lang} module `{unit}` (files: {files}) into the Rust file `{target}`.
{role}

{contract}

Source:
{source}"""

ROLE_MODULE = (
    "This is a library module of the crate. Make every item other modules use `pub`. Refer to other modules "
    "with `use crate::<module>::<Item>;`. Do not write `mod` declarations and no `fn main`."
)
ROLE_ENTRY = (
    "This is the program entry, src/main.rs. It must contain `fn main`. `mod` declarations for the other "
    "modules are added automatically: do not write them; import with `use crate::<module>::<Item>;`."
)

FIX_COMPILE = """The crate failed to compile. Fix it.
Reply with every file you change, each in its own ```rust block whose FIRST line is `// file: src/<name>.rs`, complete
(not a diff). Do not add `mod` declarations to main.rs.

Compiler output:
{errors}"""

FIX_MISMATCH = """The crate compiles but its behaviour differs from the original program on this (minimised) input.
stdin:
{stdin}
expected stdout (from running the original):
{expected}
actual stdout of the Rust program:
{actual}
{difference}
{hints}
Find the behavioural difference and fix it. Compare the whole program with the original once more: other inputs may fail for other reasons. Reply with every file you change, each in its own ```rust block whose
FIRST line is `// file: src/<name>.rs`, complete (not a diff)."""

REFINE_CLIPPY = """All tests pass. Now remove these clippy warnings WITHOUT changing behaviour (the tests will be re-run
and the change is rejected if any output changes). Reply with every file you change, each in its own ```rust block whose
FIRST line is `// file: src/<name>.rs`, complete.

Warnings:
{warnings}"""

BASELINE_SYSTEM = (
    "Translate this program to Rust. The Rust program must behave exactly like the original for every input: the same standard "
    "output, byte for byte, the same exit status, and the same message on stderr when the program itself reports an error. Where "
    "the original stops with an unhandled error, the Rust must also end with a non-zero status. Reply with the complete src/main.rs "
    "in one ```rust fenced block. You may use the standard library and these crates: {crates}."
)


# ---------------------------------------------------------------- function-level verification

HARNESS_SYSTEM = (
    "You write a test harness that calls individual functions and class methods of an existing program directly. "
    "The harness reads calls from stdin, one per line: `<function-or-Class.method> <args...>` with whitespace-separated "
    "arguments (use a leading count for lists, e.g. `sum_list 3 1 2 3`). For each line it parses the arguments, makes the "
    "call (for a method: create a fresh object from the constructor arguments given on the same line, then call the "
    "method) and prints ONE line with the result, or `error` if the call raises/throws. Floats print with fixed 6 decimals; "
    "booleans as true/false; lists space-separated. Unknown names print `?`. Cover at most 15 callables, preferring "
    "pure functions and simple methods. Never modify the program's own code. "
    "The harness will be translated to Rust, so keep it plain: one explicit branch per callable, and each argument parsed "
    "with ONE fixed type that suits how the callable uses it (int, float or text). Never guess a type from how a token "
    "looks, never try several ways to make a call, and use no reflection (getattr, inspect, globals, eval, isinstance), "
    "no lookup table of callables and no shell-style quoting. Split lines on whitespace only. Text that may contain spaces is the LAST argument and takes the "
    "rest of the line, so that calls with several words can be tested. A line whose arguments are "
    "missing or malformed prints `error`. Reply with ONLY the harness in one fenced "
    "code block."
)

HARNESS_CPP_RULES = (
    "The program's source file `{entry}` is ALREADY #included above your code (with its main renamed), so every type and "
    "function in it is visible. Do NOT include it again; include any standard or project headers you need. Write your own "
    "`int main()`."
)
HARNESS_PY_RULES = (
    "Import what you need from these project modules: {modules}. The entry module is `{entry_module}`; it is safe to "
    'import (its main code is guarded by `if __name__ == "__main__"`).'
)

UNIT_TESTS_SYSTEM = (
    "You design stdin inputs for a test harness. Reply with ONLY a JSON array of 6 to 10 strings; each string is the full "
    "stdin of one harness run, containing 3 to 12 call lines in the harness's format. Cover every callable, normal values, "
    "edge cases (empty lists, zero, negatives, repeated values, boundaries, equally long words, non-ASCII letters such as é in text) and error cases."
)

RUST_HARNESS_TASK = """Translate this {lang} test harness into Rust as `src/harness.rs`.
It must expose `pub fn run()` that reads ALL of stdin and handles each call line exactly like the original harness
(same parsing, same output text and formatting, `error` where the original catches an exception).
The crate's items are available through `use crate::...`: modules are declared at the crate root; items defined in
`main.rs` are `crate::Name`; private items of modules are not reachable, so use only what the listing below shows.

Crate API:
{api}

Original harness:
```
{harness}
```"""

FIX_HARNESS = """The Rust harness did not compile. Fix `src/harness.rs` only. Reply with ONE ```rust block whose FIRST line is
`// file: src/harness.rs` containing the complete corrected file.

Compiler output:
{errors}"""

FIX_HARNESS_MISMATCH = """The Rust harness and the original harness print different results for these calls. First check the
Rust HARNESS against the original harness (argument parsing, output format); fix `src/harness.rs` if that is where the
difference comes from. Reply with ONE ```rust block whose FIRST line is `// file: src/harness.rs` containing the complete file.

stdin:
{stdin}
original harness output:
{expected}
Rust harness output:
{actual}"""


# ---------------------------------------------------------------- per-item translation (skeleton first, then bodies)

SKELETON_TASK = """Translate the {lang} module `{unit}` (files: {files}) into a Rust SKELETON for `{target}`.
{role}

{contract}

Write the complete file with:
- every type fully defined (structs with all fields, enums, traits with method signatures, type aliases, constants);
- every function and method present with its final Rust signature but the body replaced by `todo!()`;
- directly before EVERY fn (free function, method or trait default method) a marker comment on its own line:
  `// @fn <name>` where <name> is the ORIGINAL name: `function_name` for free functions, `Class.method` for methods
  (constructors: `Class.new`, Python `Class.__init__` -> `Class.new`, C++ operators `Class.operator+` -> keep that name);
- `use` lines for everything the bodies will need.
The skeleton must compile on its own (apart from the `todo!()` bodies). Reply with ONE ```rust block.

Source:
{source}"""

ITEM_TASK = """Implement the Rust for the {lang} item `{item}` of module `{unit}`: replace the `todo!()` bodies of the
functions that belong to it. Keep the skeleton's signatures EXACTLY (callers already depend on them); you may add private
helper fns if a body needs them (give each a `// @fn <item>.<helper>` marker too).

Reply with ONLY the fn/impl code for this item: every function complete, each preceded by its `// @fn <name>` marker line,
in one ```rust block. Do not repeat type definitions, `use` lines or other items.

{contract}

Current skeleton (for reference, signatures are fixed):
```rust
{skeleton}
```

Already implemented items you may call:
{done}

Original source of this item:
```
{source}
```"""

FIX_ITEM = """The crate failed `cargo check` after implementing item `{item}`. Fix ONLY the functions of this item (same
signatures). Reply with the corrected functions, each preceded by its `// @fn <name>` marker, in one ```rust block.

Compiler output:
{errors}"""

# ---------------------------------------------------------------- incremental-migration bridges

PY_BRIDGE_TASK = """Write `src/lib.rs` for a PyO3 extension module named `{modname}` that exposes the Rust module `{unit}`
(already translated; its code is in the crate as `crate::{unit}`) to the remaining Python code, so the Python program keeps
running with this one module replaced by Rust.

Python callers use these names from the module: {names}.
Expose each as a `#[pyfunction]` (free functions) or `#[pyclass]` with `#[pymethods]` (classes: constructor via `#[new]`,
every public method, fields the Python code reads as `#[pyo3(get, set)]`). Map Python ints to i64, floats to f64, str to
String, list to Vec, dict to HashMap, None to Option. Exceptions the original raised become `PyErr` (use PyValueError /
PyRuntimeError with the same message). Module init: `#[pymodule(name = "{modname}")] fn bridge_init(m: &Bound<'_, PyModule>) -> PyResult<()>`. The Rust function MUST be named `bridge_init` (a function named like a crate module would clash with it); `name = ` gives the Python module its name.
Use the pyo3 0.23 API (Bound<'_, T>, `m.add_function(wrap_pyfunction!(f, m)?)`, `m.add_class::<C>()`).
Reply with ONE ```rust block containing the complete lib.rs (the `pub mod` lines for the crate's modules are added
automatically, do not write them).

Rust module API:
{api}

Original Python module:
```python
{source}
```"""

CPP_BRIDGE_TASK = """The C++ unit `{unit}` (header `{header}`) has been translated to the Rust module `crate::{unit}`.
Write the pieces that let the ORIGINAL C++ program use the Rust version while the rest stays C++ (strangler migration):

1. `src/ffi.rs`: `#[no_mangle] pub extern "C"` functions wrapping the Rust module. Objects cross the boundary as opaque
   pointers (`Box::into_raw` / `Box::from_raw`, with a `_free` function per type); strings as `*const c_char` (copy in,
   return via a `_free_string` function); numbers as i64/f64/i32/u8; booleans as i32.
   No panics may cross the boundary: wrap bodies in `std::panic::catch_unwind`.
2. `bridge/{unit}_bridge.h`: the C declarations of those functions (`extern "C"`, include guards, `<stdint.h>`).
3. `bridge/{unit}_bridge.cpp`: implements EVERY declaration of the original header `{header}` (same class/function
   signatures, so other translation units compile unchanged) by calling the C functions; class instances hold the
   opaque pointer and free it in the destructor.

Reply with THREE fenced blocks, each starting with a `// file: <path>` line: `// file: src/ffi.rs`,
`// file: bridge/{unit}_bridge.h`, `// file: bridge/{unit}_bridge.cpp`.

Rust module API:
{api}

Original header:
```cpp
{header_src}
```"""

FIX_BRIDGE = """The bridge did not build or link. Fix it. Reply with every file you change, each in its own fenced block whose
FIRST line is `// file: <path>` (complete files).

Output:
{errors}"""


# ---------------------------------------------------------------- inputs beyond stdin, libraries, completeness

CASE_FORMAT = """

{args}{files}This program does not get everything from stdin, so write the array elements as JSON objects, not as strings:
{{"stdin": "<text>", "args": ["<argument>", "..."], "files": {{"<relative name>": "<content before the run>"}}}}
Leave out the keys that are not needed. `args` does not include the program name."""

LIBRARY_PY_RULES = (
    "This is a library without a main program. Write the harness as a separate script in the project's root directory. Import "
    'what you need from these modules: {modules}. Put the program under `if __name__ == "__main__":` and read the calls from '
    "sys.stdin. With no input it must exit normally."
)
LIBRARY_CPP_RULES = (
    "This is a library without a main program. Write the harness as a separate .cpp file in the project's root directory. "
    "#include these project headers as needed, with exactly these paths: {headers}. Declare functions that no header declares yourself. Write `int main()` that reads the calls "
    "from std::cin. With no input it must return 0."
)

FIX_STUBS = """{count} function bodies are still `todo!()` or `unimplemented!()`. They compile but panic when called, so the
migration is not finished. Implement every one of them from the original source. Reply with every file you change, each in
its own ```rust block whose FIRST line is `// file: src/<name>.rs`, complete (not a diff)."""

ADD_MISSING = """These parts of the original have no counterpart in the Rust file. Add them, with the same behaviour, even if nothing
calls them yet; keep the original names (functions in snake_case) and leave the rest of the file as it is.
{names}

Reply with ONE ```rust block whose FIRST line is `// file: <path>` as shown above, containing the complete file."""
