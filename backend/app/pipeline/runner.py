"""Migration pipeline.

prepare -> build original (plain + coverage-instrumented) -> coverage-guided differential test generation
-> knowledge graph + enrichment (what each unit does and becomes) -> module-by-module translation in dependency order
(each module compile-gated) -> whole-crate build/verify/fix loop with delta-debugged failing inputs -> clippy-driven
refinement gated by the tests -> structural mapping review -> report.

"Equivalent" in the result means: the same stdout (and the same files, for programs that write files) on every recorded
test input, with no function body left unwritten. That is test-based behavioural evidence, quantified by the line/branch
coverage those inputs reach in the original program. It is not a proof.
"""

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict

from app.analysis.assess import analyze
from app.analysis.graph import module_name
from app.analysis.project import Project, is_cpp_header, is_cpp_source
from app.config import settings
from app.knowledge.graph import KnowledgeGraph, build_knowledge_graph
from app.knowledge.ontology import facts_for, ontology_prompt, select_skills
from app.llm.client import LLMError, Usage, chat
from app.mapping.libraries import crates_for
from app.pipeline import prompts
from app.pipeline.bridge import BridgeBuilder
from app.pipeline.enrich import enrich, notes_for_module
from app.pipeline.explain import contract_adherence, explain
from app.pipeline.translate import (
    ItemLog,
    item_prompt,
    marked_code,
    markers_for_item,
    plan_items,
    replace_marked,
    strip_markers,
    todo_count,
    use_items,
)
from app.pipeline.unit import UnitVerifier, harness_problem
from app.sandbox import RunResult, Sandbox, SandboxError, make_sandbox
from app.verify import cases as tc
from app.verify.conformance import review
from app.verify.coverage import Coverage, parse_coveragepy_json, parse_gcov_json
from app.verify.exits import describe, exit_of, signature, without_names
from app.verify.fuzz import hazard_hints
from app.verify.mutants import Mutant, plant
from app.verify.quality import parse_clippy, score
from app.verify.rustfix import apply_compiler_suggestions, apply_known_rewrites, parse_messages

log = logging.getLogger(__name__)
SANITIZER_RE = re.compile(r"runtime error:|ERROR: AddressSanitizer|ERROR: LeakSanitizer|UndefinedBehaviorSanitizer")

Emit = Callable[[str, str, dict], Awaitable[None]]
MAX_LISTING_CHARS = 120_000  # source shown when asking for test inputs; anything left out is named in the prompt
MAX_CRATE_CHARS = 160_000  # Rust shown when asking for a repair; whole files only
DRIVER = "migrator_driver"  # program added around a library so that it can be run
FORCE_INCLUDES = [
    flag
    for h in ("cstdint", "cstddef", "utility", "algorithm", "limits", "numeric", "memory", "functional", "string", "vector", "stdexcept")
    for flag in ("-include", h)
]


def cargo_toml(deps: list[str]) -> str:
    return (
        '[package]\nname = "migrated"\nversion = "0.1.0"\nedition = "2021"\n\n[dependencies]\n'
        + "".join(d + "\n" for d in deps)
        # Verification runs the release build. Without overflow-checks a value that outgrows its type would wrap silently
        # there and panic in `cargo test`; this way both profiles behave the same and the error is loud.
        + "\n[profile.release]\nopt-level = 2\noverflow-checks = true\n"
    )


# ------------------------------------------------------------------ helpers (pure, unit-tested)


def extract_block(text: str, lang: str = "rust") -> str:
    m = re.search(rf"```(?:{lang})?[ \t]*\n(.*?)```", text, re.DOTALL)
    if m:
        return m.group(1).strip() + "\n"
    # unclosed fence (reply cut off): drop the opening fence line and keep the rest
    m = re.match(rf"\s*```(?:{lang})?[ \t]*\n", text)
    return (text[m.end() :] if m else text).strip() + "\n"


def extract_files(text: str, default: str | None = None) -> dict[str, str]:
    """```rust blocks whose first line is `// file: src/x.rs`. A single unlabeled block goes to `default`."""
    out: dict[str, str] = {}
    blocks = re.findall(r"```(?:rust|rs)?[ \t]*\n(.*?)```", text, re.DOTALL)
    for b in blocks:
        m = re.match(r"\s*//\s*file:\s*(\S+)\s*\n", b)
        if m:
            path = m.group(1).removeprefix("./")
            if re.fullmatch(r"src/\w+\.rs", path) and path != "src/lib.rs":  # modules are flat; lib.rs is generated
                out[path] = b[m.end() :].strip() + "\n"
        elif len(blocks) == 1 and default:
            out[default] = b.strip() + "\n"
    return out


def norm(s: str) -> str:
    """Ignore trailing whitespace on lines and at the end. Leading whitespace is content (right-aligned columns)."""
    return "\n".join(line.rstrip() for line in s.replace("\r\n", "\n").rstrip().split("\n"))


_FLOAT = re.compile(r"-?\d+\.\d+(?:[eE][-+]?\d+)?|-?\d+[eE][-+]?\d+")
FLOAT_TOLERANCE = 1e-9


def compare(expected: str, actual: str) -> str:
    """'exact' (byte for byte), 'whitespace' (only trailing whitespace differs), 'numeric' (same text except floats within
    1e-9 relative), or 'diff'."""
    if expected == actual:
        return "exact"
    e, a = norm(expected), norm(actual)
    if e == a:
        return "whitespace"
    if _FLOAT.sub("#", e) != _FLOAT.sub("#", a):
        return "diff"
    for x, y in zip(_FLOAT.findall(e), _FLOAT.findall(a), strict=True):
        fx, fy = float(x), float(y)
        if fx != fy and not abs(fx - fy) <= FLOAT_TOLERANCE * max(abs(fx), abs(fy)):
            return "diff"
    return "numeric"


MAX_ERROR_CASES = 8
MAX_ADDED_CASES = 12  # tests added for planted bugs
MUTANT_TIMEOUT_S = 5  # a planted bug often loops for ever
_VERDICTS = ["exact", "whitespace", "numeric", "diff"]


def judge(case: dict, r: RunResult) -> str:
    """Verdict of one run against the recorded behaviour: how it ended, stdout and, for programs that write files, every file."""
    if r.timed_out or r.truncated:
        return "diff"
    end = case.get("exit")
    if (end is None) != (r.returncode == 0):
        return "diff"
    if end and end.get("no_output"):  # abort() discards buffered output, so what was printed before is not known
        return "exact"
    verdicts = [compare(case["expected"], r.stdout)]
    if end and "stderr" in end:
        if end["code"] != r.returncode:
            return "diff"
        verdicts.append(compare(end["stderr"], r.stderr))
    want = case.get("expected_files")
    if want is not None:
        if set(want) != set(r.files):
            return "diff"
        verdicts += [compare(t, r.files[n]) for n, t in want.items()]
    return max(verdicts, key=_VERDICTS.index)


def first_difference(expected: str, actual: str) -> str:
    """Where two outputs part, with the invisible characters visible."""
    if expected == actual:
        return "The standard output is the same; the exit status, the error message or a file differs."
    i = next((i for i, (a, b) in enumerate(zip(expected, actual, strict=False)) if a != b), min(len(expected), len(actual)))
    line, start = expected.count("\n", 0, i) + 1, max(0, i - 40)
    return f"First difference in line {line}: expected {expected[start : i + 60]!r}, got {actual[start : i + 60]!r}"


def public_api(rust: str, limit: int = 60) -> str:
    keep = []
    for line in rust.splitlines():
        s = line.strip()
        if re.match(r"(pub(\(crate\))?\s+(fn|struct|enum|trait|type|const|static)\b|impl\b|#\[derive)", s):
            keep.append(re.sub(r"\s*\{\s*$", "", s).rstrip(";"))
        if len(keep) >= limit:
            break
    return "\n".join(keep)


def with_mods(main_rs: str, mods: list[str]) -> str:
    body = "\n".join(ln for ln in main_rs.splitlines() if not re.match(rf"\s*(pub\s+)?mod\s+({'|'.join(map(re.escape, mods))})\s*;", ln)) if mods else main_rs
    lines = body.splitlines()
    i = 0
    while i < len(lines) and (lines[i].startswith("#![") or not lines[i].strip() or lines[i].startswith("//!")):
        i += 1
    header = [f"mod {m};" for m in mods]
    return "\n".join(lines[:i] + header + lines[i:]) + "\n"


def parse_json_list(text: str) -> list[str] | None:
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list):
        return None
    return [x if isinstance(x, str) else json.dumps(x) if not isinstance(x, (int, float)) else str(x) for x in data]


def contract_hash(mappings: dict) -> str:
    return hashlib.sha256(json.dumps(mappings, sort_keys=True).encode()).hexdigest()[:16]


async def gather(coros) -> list:
    """asyncio.gather that stops the other tasks when one fails, so they do not keep calling the model."""
    tasks = [asyncio.ensure_future(c) for c in coros]
    try:
        return await asyncio.gather(*tasks)
    except BaseException:
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise


# ------------------------------------------------------------------ pipeline


class Migration:
    def __init__(
        self,
        project: Project,
        mappings: dict,
        emit: Emit,
        sandbox: Sandbox,
        resume: dict | None = None,
        on_checkpoint: Callable[[dict], Awaitable[None]] | None = None,
        enrichment: dict | None = None,
    ):
        self.project, self.mappings, self.emit = project, mappings, emit
        self.resume = resume or {}
        self.on_checkpoint = on_checkpoint
        self.sb = sandbox
        self.usage = Usage()
        self.assessment: dict = {}
        self.kg = KnowledgeGraph()
        self.enrichment = enrichment or {}
        self.library = False  # no entry point: a generated driver calls the public functions
        self.uses_files = False
        self.cases: list[dict] = []  # see app/verify/cases.py
        self.total_cov = Coverage()
        self.flaky = 0
        self.rejected = 0  # inputs on which the original hangs, is killed or floods its output; they are not compared
        self.error_cases: list[dict] = []  # collected while generating tests, then part of `cases`
        self.mutation: dict | None = None  # see plant_bugs
        self.no_input = False
        self.rust: dict[str, str] = {}  # "src/x.rs" -> code
        self.cargo_lock_file = ""
        self.modules: list[dict] = []
        self.failures: list[dict] = []
        self.counters = {"module_fixes": 0, "verify_rounds": 0, "refine_accepted": False, "auto_fixes": 0, "item_fixes": 0}
        self.items: dict[str, list[dict]] = {}  # unit -> per-item log
        self.ub_bin = False
        self.cargo_lock = asyncio.Lock()
        self.item_lock = asyncio.Lock()
        self.ub_cases: list[dict] = []
        self.result: dict = {"status": "failed", "message": ""}
        self.orig_seconds = 0.0
        self.passed = self.numeric = self.whitespace = 0
        self.rust_seconds = 0.0
        self.skills_used: set[str] = set()
        if self.resume.get("cases"):  # restore what an interrupted run already established
            r = self.resume
            self.cases = list(r["cases"])
            self.total_cov = Coverage.from_dict(r.get("coverage", {}))
            self.no_input = bool(r.get("no_input"))
            self.flaky = int(r.get("flaky", 0))
            self.rejected = int(r.get("rejected", 0))
            self.ub_cases = list(r.get("ub_cases", []))
            self.orig_seconds = float(r.get("orig_seconds", 0.0))
            self.enrichment = self.enrichment or r.get("enrichment") or {}
            if r.get("project_files"):  # includes a generated driver: the recorded outputs belong to exactly this one
                self.project = Project(project.language, dict(r["project_files"]), project.manifest)

    async def save_checkpoint(self) -> None:
        if self.on_checkpoint and self.cases:
            await self.on_checkpoint(
                {
                    "cases": self.cases,
                    "coverage": self.total_cov.to_dict(),
                    "no_input": self.no_input,
                    "flaky": self.flaky,
                    "rejected": self.rejected,
                    "ub_cases": self.ub_cases,
                    "orig_seconds": self.orig_seconds,
                    "project_files": self.project.files,
                    "library": self.library,
                    "enrichment": self.enrichment,
                    "contract": contract_hash(self.mappings),
                    "mappings": self.mappings,
                    "rust": {p: t for p, t in self.rust.items() if p != "src/main.rs"},
                    "modules": self.modules,
                }
            )

    def _analyze(self) -> dict:
        self.assessment, suggested = analyze(self.project)
        s = self.assessment["summary"]
        self.uses_files = bool(s.get("uses_files"))
        self.library = self.library or bool(s.get("library")) or bool(self.resume.get("library"))
        return suggested

    @property
    def measured(self) -> set[str]:
        """Files whose coverage counts: the user's own, not a driver written by the tool."""
        return {f for f in self.project.files if not f.startswith(DRIVER + ".")}

    def original_cmd(self) -> list[str]:
        if self.project.language == "cpp":
            return [f"{self.sb.root}/orig/plain_bin"]
        return ["python3", f"{self.sb.root}/orig/{self.entry_files[0]}"]

    @property
    def program_names(self) -> list[str]:
        root = f"{self.sb.root}/orig"
        script = [self.entry_files[0]] if self.project.language == "python" else []
        paths = [f"{root}/{n}" for n in (*script, "plain_bin", "cov_bin", "ub_bin")] + [self.sb.rust_exe()]
        return [*paths, *{p.split("/")[-1] for p in paths}]

    async def run_case(self, cmd: list[str], case: dict, timeout: float | None = None) -> RunResult:
        """Run a program on a case in a directory of its own. For programs that use files the directory holds the case's
        input files, and what is in it afterwards is part of the result."""
        argv = [*cmd, *case.get("args", [])]
        if not self.uses_files and not case.get("files"):
            r = await self.sb.run(argv, "run", case["stdin"], timeout=timeout)
            r.stderr = without_names(r.stderr, self.program_names) if r.returncode else r.stderr
            return r
        await self.sb.write_files("run", case.get("files", {}), clean=True)
        r = await self.sb.run(argv, "run", case["stdin"], timeout=timeout)
        r.stderr = without_names(r.stderr, self.program_names) if r.returncode else r.stderr
        r.files, complete = await self.sb.read_tree("run")
        r.truncated = r.truncated or not complete
        return r

    # ---- LLM
    async def ask(self, system: str, user: str, history: list[dict] | None = None, variant: int = 0, cheap: bool = False) -> str:
        msgs = [{"role": "system", "content": system}, *(history or []), {"role": "user", "content": user}]
        return await chat(msgs, self.usage, variant=variant, cheap=cheap)

    # ---- stage 0: function-only input gets a driver
    async def prepare(self) -> bool:
        await self.emit("prepare", "running", {})
        suggested = self._analyze()
        s = self.assessment["summary"]
        if s["blockers"]:
            await self.emit("prepare", "failed", {"errors": "\n".join(s["blockers"])})
            self.result["message"] = "; ".join(s["blockers"])
            return False
        if s["single_function"]:
            path, code = next(iter(self.project.files.items()))
            original_names = {f["name"] for f in self.assessment["symbols"][path]["functions"]} | {
                c["name"] for c in self.assessment["symbols"][path]["classes"]
            }
            for attempt in range(3):
                text = await self.ask(prompts.DRIVER_SYSTEM, f"Language: {self.project.language}\n\n{code}", variant=attempt)
                program = extract_block(text, r"python|py|cpp|c\+\+")
                trial = Project(self.project.language, {path: program})
                a, _ = analyze(trial)
                kept = {f["name"] for f in a["symbols"][path]["functions"]} | {c["name"] for c in a["symbols"][path]["classes"]}
                if not a["summary"]["blockers"] and not a["summary"]["single_function"] and original_names <= kept:
                    self.project = trial
                    self._analyze()
                    break
            else:
                await self.emit("prepare", "failed", {"errors": ["could not build a runnable driver for the function"]})
                self.result["message"] = "could not build a runnable driver for the function"
                return False
            await self.emit("prepare", "ok", {"note": "function-only input: generated a stdin/stdout driver"})
        elif self.library:
            await self.emit("prepare", "ok", {"note": "library without an entry point: its functions will be called through a generated driver"})
        else:
            await self.emit("prepare", "ok", {"units": len(self.assessment["units"])})
        if not self.mappings:
            self.mappings = self.resume.get("mappings") or suggested
        # Resumed: only modules that compiled, and only under the same contract; a broken one would break every later check.
        if self.resume.get("contract") == contract_hash(self.mappings):
            good = {m["rust"] for m in self.resume.get("modules", []) if m.get("status") == "compiles"}
            self.rust = {p: t for p, t in self.resume.get("rust", {}).items() if p in good}
        return True

    async def make_library_driver(self) -> bool:
        """A library has nothing to run, so a small program in the original language is added that calls its functions from
        "call lines" on stdin. From there on it is migrated and verified like any program; the driver becomes main.rs."""
        await self.emit("prepare", "running", {"phase": "writing a driver that calls the library"})
        lang, original = self.project.language, dict(self.project.files)
        names = [f"{n['owner']}.{n['name']}" if n.get("owner") else n["name"] for n in build_knowledge_graph(self.project, self.assessment).code_nodes()]
        names = [n for n in names if not re.search(r"(^|\.)(_|~|operator)", n)][:60]
        if lang == "cpp":
            ext = ".cpp"
            rules = prompts.LIBRARY_CPP_RULES.format(headers=", ".join(f for f in original if is_cpp_header(f)) or "(none)")
        else:
            ext = ".py"
            rules = prompts.LIBRARY_PY_RULES.format(modules=", ".join(f[:-3].replace("/", ".").removesuffix(".__init__") for f in original))
        user = f"Language: {lang}\nCallables found: {', '.join(names)}\n{rules}\n\nLibrary:\n{self._source_listing()}"
        err = ""
        for attempt in range(3):
            retry = f"\n\nYour previous harness failed:\n{err[-2000:]}" if err else ""
            code = extract_block(await self.ask(prompts.HARNESS_SYSTEM, user + retry, variant=attempt), r"python|py|cpp|c\+\+")
            err = harness_problem(code)
            if err and attempt < 2:  # a dynamic driver is still better than none
                continue
            self.project = Project(lang, {**original, DRIVER + ext: code}, self.project.manifest)
            self._analyze()
            s = self.assessment["summary"]
            if s["blockers"] or self.assessment["graph"]["entry"] != DRIVER:
                err = "; ".join(s["blockers"]) or "the harness has no main program that runs on start"
                continue
            r = await self._build()
            if r is None:
                r = await self.run_case(self.original_cmd(), {"stdin": ""})
                if r.ok:
                    await self.emit("prepare", "ok", {"note": f"library: {len(names)} functions and methods are called through a generated driver"})
                    return True
            err = r.stderr or f"exit code {r.returncode}"
        self.project = Project(lang, original, self.project.manifest)
        self.result["message"] = "could not build a runnable driver for the library"
        await self.emit("prepare", "failed", {"errors": f"{self.result['message']}\n{err[-1500:]}"})
        return False

    # ---- stage 1: original program
    async def build_original(self) -> bool:
        await self.emit("build_original", "running", {})
        r = await self._build()
        if r is not None:
            await self.emit("build_original", "failed", {"errors": r.stderr[-2000:]})
            self.result["message"] = "the original C++ does not compile"
            return False
        await self.emit("build_original", "ok", {"note": self.build_note} if self.build_note else {})
        return True

    async def _build(self) -> RunResult | None:
        """Write and build the original. Returns the failing compiler run, or None."""
        self.build_note = ""
        entry = self.assessment["graph"]["entry"]
        units = self.assessment["graph"]["units"]
        self.entry_files = units[entry]["files"] if entry else list(self.project.files)
        await self.sb.write_files("orig", self.project.files, clean=True)
        await self.sb.write_files("run", {}, clean=True)
        if self.project.language != "cpp":
            return None
        err = await self._build_cpp([])
        if err is not None:
            # Code written against a newer standard library often omits headers that older ones pull in
            # indirectly (e.g. <utility> for std::exchange). Retry with the common ones force-included.
            if await self._build_cpp(FORCE_INCLUDES) is not None:
                return err
            self.build_note = "compiled after force-including common standard headers the source does not include itself"
        return None

    async def _build_cpp(self, extra: list[str]) -> RunResult | None:
        """Builds cov_bin (instrumented) and plain_bin. Returns the failing RunResult, or None on success."""
        await self.sb.write_files("orig/obj", {}, clean=True)
        sources = [p for p in self.project.files if is_cpp_source(p)]
        cm = self.project.manifest.get("cmake") or {}
        std = cm.get("std") if cm.get("std") in (11, 14, 17, 20, 23) else 20
        dirs = [x for d in cm.get("include_dirs", []) for x in ("-I", d)]
        # the usual include/ + src/ layout works without a CMakeLists.txt
        dirs += [x for d in sorted({p.rsplit("/", 1)[0] for p in self.project.files if is_cpp_header(p) and "/" in p}) if d not in dirs for x in ("-I", d)]
        base = ["g++", f"-std=c++{std}", "-I", ".", *dirs, *extra]
        self.cpp_base = base
        self.obj_of = {s: f"obj/{i}_{re.sub(r'[^A-Za-z0-9_]', '_', s)}.o" for i, s in enumerate(sources)}
        self.objs = list(self.obj_of.values())
        results = await gather(
            self.sb.run([*base, "-O0", "--coverage", "-c", s, "-o", obj], "orig", timeout=settings.build_timeout_s) for s, obj in self.obj_of.items()
        )
        for r in results:
            if not r.ok:
                return r
        r = await self.sb.run(["g++", "--coverage", *self.objs, "-pthread", "-o", "cov_bin"], "orig", timeout=settings.build_timeout_s)
        if not r.ok:
            return r
        r = await self.sb.run([*base, "-O2", *sources, "-pthread", "-o", "plain_bin"], "orig", timeout=settings.build_timeout_s)
        if not r.ok:
            return r
        # A third build with AddressSanitizer + UBSan: a test on which the ORIGINAL has undefined behaviour cannot
        # be used to judge the translation (any output is "correct"), so those inputs are set aside and reported.
        if not settings.off("ub"):
            u = await self.sb.run(
                [*base, "-O1", "-g", "-fsanitize=address,undefined", "-fno-omit-frame-pointer", *sources, "-pthread", "-o", "ub_bin"],
                "orig",
                timeout=settings.build_timeout_s,
            )
            self.ub_bin = u.ok
        return None

    async def check_ub(self, case: dict) -> str:
        """First sanitizer report line if the original has undefined behaviour on this input, else ''."""
        if not self.ub_bin:
            return ""
        r = await self.run_case([f"{self.sb.root}/orig/ub_bin"], case)
        m = SANITIZER_RE.search(r.stderr)
        if not m:
            return ""
        line = r.stderr[max(0, r.stderr.rfind("\n", 0, m.start()) + 1) :].splitlines()[0]
        return re.sub(rf"^{self.sb.root}/orig/", "", line.strip())[:300]

    async def gcov(self, objs: list[str]) -> Coverage:
        names = [o.split("/")[-1] for o in objs]
        r = await self.sb.run(["gcov", "-b", "--json-format", "--stdout", *names], "orig/obj", timeout=60, cap=64_000_000)
        return parse_gcov_json(r.stdout, self.measured)

    async def clear_gcda(self) -> None:
        await self.sb.run(["find", ".", "-name", "*.gcda", "-delete"], "orig/obj")

    async def coverage_py(self, data_file: str) -> Coverage:
        out = f"{self.sb.scratch}/cov.json"
        await self.sb.run(["python3", "-m", "coverage", "json", f"--data-file={data_file}", "-o", out, "-q"], "orig", timeout=60)
        r = await self.sb.run(["cat", out], "orig", cap=64_000_000)
        return parse_coveragepy_json(r.stdout, self.measured)

    async def run_original(self, case: dict, coverage: bool = False, hash_seed: int = 1) -> tuple[RunResult, Coverage | None]:
        if self.project.language == "cpp":
            if not coverage:
                return await self.run_case(self.original_cmd(), case), None
            await self.clear_gcda()
            r = await self.run_case([f"{self.sb.root}/orig/cov_bin"], case)
            return (r, await self.gcov(self.objs)) if not r.timed_out and r.returncode < 124 else (r, None)
        if not coverage:
            # Different string hashes per run expose output that depends on set order.
            return await self.run_case(["env", f"PYTHONHASHSEED={hash_seed}", *self.original_cmd()], case), None
        data = f"{self.sb.scratch}/covdata"
        # --source counts files that were never imported, too; without it they would vanish from the coverage figure
        cmd = ["python3", "-m", "coverage", "run", "--branch", f"--source={self.sb.root}/orig", f"--data-file={data}", *self.original_cmd()[1:]]
        r = await self.run_case(["env", "PYTHONHASHSEED=0", *cmd], case)
        return (r, await self.coverage_py(data)) if not r.timed_out and r.returncode < 124 else (r, None)

    # ---- stage 2: coverage-guided differential test generation
    def _source_listing(self, mark: dict[str, list[int]] | None = None) -> str:
        """The original source for prompts that ask for inputs. Whole files; what does not fit is named, never cut silently."""
        parts, omitted, size = [], [], 0
        for p, t in sorted(self.project.files.items(), key=lambda kv: kv[0] not in getattr(self, "entry_files", [])):
            marked = set((mark or {}).get(p, []))
            body = "\n".join((">> " if i in marked else "   ") + ln for i, ln in enumerate(t.splitlines(), 1)) if mark is not None else t
            if parts and size + len(body) > MAX_LISTING_CHARS:
                omitted.append(p)
                continue
            parts.append(f"// ===== {p}\n{body}")
            size += len(body)
        if omitted:
            parts.append(f"// (not shown for length: {', '.join(omitted)})")
        return "\n\n".join(parts)

    async def _try_input(self, case: dict, origin: str, require_new: bool, runs: list[int]) -> bool:
        if len(self.cases) >= settings.max_tests or tc.key(case) in self.seen:
            return False
        self.seen.add(tc.key(case))
        runs[0] += 1
        r, cov = await self.run_original(case, coverage=True)
        end = exit_of(self.project.language, r)
        if end:
            self.last_reject = r.stderr.strip()[-600:]
            self._keep_error_case(case, r, end, cov)
            return False
        if end is None:
            self.rejected += 1
            self.last_reject = "timed out" if r.timed_out else "printed too much" if r.truncated else r.stderr.strip()[-600:]
            return False
        if cov is not None and require_new and not cov.adds_to(self.total_cov):
            return False
        if cov is not None:
            self.total_cov.merge(cov)
        self.cases.append({**tc.inputs(case), **self._observed(r, None), "origin": origin})
        return True

    def _keep_error_case(self, case: dict, r: RunResult, end: dict, cov: Coverage | None) -> None:
        """One input per way of failing is enough, plus any that reaches code no other test reached."""
        known = {signature(c["exit"]) for c in self.error_cases}
        if len(self.error_cases) >= MAX_ERROR_CASES or (signature(end) in known and not (cov and cov.adds_to(self.total_cov))):
            return
        if cov is not None:
            self.total_cov.merge(cov)
        self.error_cases.append({**tc.inputs(case), **self._observed(r, end), "origin": "error exit"})

    def _observed(self, r: RunResult, end: dict | None) -> dict:
        """What a run showed, in the form a case stores it."""
        seen: dict = {"expected": r.stdout}
        if end and "crash" in end and self.project.language == "cpp":
            return {"expected": "", "exit": {**end, "no_output": True}}
        if end:
            seen["exit"] = end
        if self.uses_files:
            seen["expected_files"] = r.files
        return seen

    async def _tests_failed(self, message: str, detail: str = "") -> bool:
        await self.emit("tests", "failed", {"errors": detail or message})
        self.result["message"] = message
        return False

    async def _single_run(self) -> bool:
        """The program reads no input: its behaviour is one deterministic run, so test generation is pointless."""
        self.no_input = True
        await self.emit("tests", "running", {"phase": "program reads no input: recording its single run"})
        if not await self._try_input({"stdin": ""}, "no-input", False, [0]):
            return await self._tests_failed("the original program failed or timed out when run", self.last_reject)
        return await self._settle_references()

    @property
    def args_only(self) -> bool:
        s = self.assessment["summary"]
        return bool(s.get("reads_args")) and not s.get("reads_stdin", True)

    def _case_format(self) -> str:
        s = self.assessment["summary"]
        if not s.get("reads_args") and not self.uses_files:
            return ""
        return prompts.CASE_FORMAT.format(
            args="The program reads command-line arguments: vary them. " if s.get("reads_args") else "",
            files="The program reads or writes files: provide every input file it opens, with relative names. " if self.uses_files else "",
        )

    async def generate_tests(self) -> bool:
        s = self.assessment["summary"]
        self.seen: set[str] = set()
        self.last_reject = ""
        if not (s.get("reads_stdin", True) or s.get("reads_args") or self.uses_files):
            return await self._single_run()
        await self.emit("tests", "running", {"phase": "seed inputs"})
        runs = [0]
        listing = self._source_listing()
        hazards = [r["rule"] for r in self.assessment.get("risks", [])]
        hints = hazard_hints(hazards)
        focus = ("\nStatic analysis found these hazards; include inputs that exercise them:\n- " + "\n- ".join(hints)) if hints else ""
        system = prompts.UNIT_TESTS_SYSTEM if self.library else prompts.TESTS_SYSTEM
        for attempt in range(3):
            again = f"\n\nThe program rejected every input of the previous attempt. Its last error:\n{self.last_reject}" if self.last_reject else ""
            text = await self.ask(system, f"Program ({self.project.language}):\n{listing}{focus}{self._case_format()}{again}", variant=attempt, cheap=True)
            for c in tc.parse_cases(text, self.args_only)[:14]:
                await self._try_input(c, "llm", False, runs)
            if self.cases:
                break
        if not self.cases:
            return await self._tests_failed(
                "no usable test inputs (the original failed on all generated inputs)",
                f"the original program rejected every generated input\n{self.last_reject}",
            )
        await self.emit("tests", "running", {"phase": "mutation", "line_coverage": round(self.total_cov.line_rate, 3)})

        rng = random.Random(1234)
        seeds = list(self.cases)
        i = 0
        while runs[0] < settings.exploration_runs and len(self.cases) < settings.max_tests and not settings.off("targeting"):
            if self.total_cov.line_rate >= 0.999 and (self.total_cov.branch_rate or 1) >= 0.999:
                break
            seed = seeds[i % len(seeds)]
            i += 1
            for m in tc.mutate(seed, rng, 3, hazards):
                if await self._try_input(m, "mutation", True, runs):
                    seeds.append(m)
            if i > len(seeds) * 3:
                break

        for rnd in range(0 if settings.off("targeting") else settings.targeted_rounds):
            if self.total_cov.line_rate >= settings.coverage_target or len(self.cases) >= settings.max_tests:
                break
            await self.emit(
                "tests",
                "running",
                {"phase": f"targeting uncovered code (round {rnd + 1})", "line_coverage": round(self.total_cov.line_rate, 3)},
            )
            examples = json.dumps([tc.example(c) for c in self.cases[:4]])
            text = await self.ask(
                prompts.TARGETED_SYSTEM,
                f"Example valid inputs: {examples}{self._case_format()}\n\nProgram:\n" + self._source_listing(self.total_cov.uncovered()),
                variant=rnd,
            )
            for c in tc.parse_cases(text, self.args_only)[:8]:
                await self._try_input(c, "targeted", True, runs)
        return await self._settle_references()

    async def _settle_references(self) -> bool:
        """Determinism check and reference outputs from the uninstrumented (optimised) original."""
        kept = []
        self.orig_seconds = 0.0
        self.cases += [c for c in self.error_cases if c not in self.cases]
        for c in self.cases:
            r, _ = await self.run_original(c, hash_seed=1)
            stable = judge(c, r) in ("exact", "whitespace")
            if stable and self.project.language == "python":
                again, _ = await self.run_original(c, hash_seed=2)
                stable = judge(c, again) in ("exact", "whitespace")
            if not stable:
                self.flaky += 1
                continue
            self.orig_seconds += r.seconds
            if ub := await self.check_ub(c):  # the original's behaviour is undefined here: no translation can be judged against it
                self.ub_cases.append({"stdin": tc.show(c, 1000), "report": ub})
                continue
            kept.append(c)
        self.cases = kept
        if self.ub_cases and all(c.get("exit") for c in kept):
            return await self._tests_failed(
                "the original program has undefined behaviour on every test input",
                f"the original has undefined behaviour on every input: {self.ub_cases[0]['report']}",
            )
        if kept and all(c.get("exit") for c in kept):
            return await self._tests_failed(
                "no usable test inputs (the original failed on all generated inputs)",
                f"the original program ended with an error on every input: {self.last_reject}",
            )
        if not kept:
            return await self._tests_failed("the original program's output is not deterministic")
        if not any(norm(c["expected"]) or c.get("expected_files", {}) != c.get("files", {}) for c in kept):
            return await self._tests_failed(
                "the original program prints nothing on every input, so there is nothing to compare: equivalence cannot be checked",
                "the original program prints nothing on any input",
            )
        await self.emit("tests", "ok", self._tests_summary())
        return True

    def _tests_summary(self) -> dict:
        return {
            "count": len(self.cases),
            "error_exits": sum("exit" in c for c in self.cases),
            "line_coverage": round(self.total_cov.line_rate, 3),
            "branch_coverage": None if self.total_cov.branch_rate is None else round(self.total_cov.branch_rate, 3),
            "flaky_dropped": self.flaky,
            "rejected": self.rejected,
            "no_input": self.no_input,
            "ub_inputs": len(self.ub_cases),
        }

    # ---- understanding: graph and enrichment
    async def understand(self) -> None:
        self.kg = build_knowledge_graph(self.project, self.assessment)
        if not settings.enrichment or settings.off("enrich"):
            return
        order = [u for g in self.assessment["graph"]["order"] for u in g if u != DRIVER]

        async def ask(system: str, user: str) -> str:
            return await self.ask(system, user)

        async def progress(done: int, total: int) -> None:
            await self.emit("enrich", "running", {"phase": "describing units and their Rust target", "done": done, "total": total})

        await self.emit("enrich", "running", {"phase": "reading the graph"})
        self.enrichment = await enrich(self.project, self.kg, order, ask, progress, self.enrichment)
        await self.emit("enrich", "ok", self.enrichment["stats"])

    # ---- stage 3: module-by-module translation
    def _contract(self, unit: dict, done: list[str]) -> str:
        if settings.off("contract"):
            return ""
        files = set(unit["files"])
        m = self.mappings
        lines = ["Migration contract (follow it):", ontology_prompt()]
        types = m.get("types", [])
        if types:
            lines.append("Type mapping:")
            lines += [f"- {t['source']} -> {t['target']}" + (f" ({t['note']})" if t.get("note") else "") for t in types]
        libs = [x for x in m.get("libraries", []) if not x.get("used_in") or files & set(x["used_in"])]
        if libs:
            lines.append("Library mapping:")
            lines += [f"- {x['source']} -> {x['target']} [{x['kind']}]" + (f" ({x['note']})" if x.get("note") else "") for x in libs]
        classes = [c for c in m.get("classes", []) if c["file"] in files]
        if classes:
            lines.append("Class mapping (Rust has no inheritance):")
            for c in classes:
                s = f"- {c['name']}: {c['target']}. {c['rationale']}"
                if c.get("trait_impls"):
                    s += f" Implement: {', '.join(c['trait_impls'])}."
                if c.get("notes"):
                    s += f" Reviewer note: {c['notes']}"
                lines.append(s)
        others = [c for c in m.get("classes", []) if c["file"] not in files]
        if others:
            lines.append("Types defined in other modules: " + "; ".join(f"{c['name']} = {c['target']}" for c in others))
        risks = [r for r in self.assessment.get("risks", []) if r["file"] in files]
        if risks:
            lines.append("Known semantic hazards in this module (apply the strategy):")
            lines += [f"- line {r['line']}: {r['title']}: {r['strategy']}" for r in risks]
        if done:
            lines.append("Already migrated modules (public API you must use, do not redefine):")
            for uid in done:
                path = f"src/{uid}.rs"
                if path in self.rust:
                    lines.append(f"mod {uid}:\n{public_api(self.rust[path])}")
        if notes := notes_for_module(self.enrichment, self.kg, unit["id"]):
            lines.append(notes)
        facts = facts_for(self.assessment, m, unit["files"], [x["source"] for x in libs])
        for skill in select_skills(self.project.language, facts):
            self.skills_used.add(skill.name)
            lines.append(f"Skill `{skill.name}` (use this pattern where it applies; put helpers in the module that needs them):\n{skill.text}")
        return "\n".join(lines)

    def _crate_context(self, first: set[str]) -> tuple[str, set[str]]:
        """The crate for a repair prompt: whole files, `first` ones before the rest. Files that do not fit are shown by
        their public API and may not be edited, because a reply would replace text the model never saw."""
        parts, shown, size = [], set(), 0
        for p in sorted(self.rust, key=lambda p: (p not in first, p)):
            t = self.rust[p]
            if shown and size + len(t) > MAX_CRATE_CHARS:
                parts.append(f"{p} is not shown for length and must not be changed. Its public API:\n{public_api(t)}")
                continue
            parts.append(f"```rust\n// file: {p}\n{t}```")
            shown.add(p)
            size += len(t)
        return "\n\n".join(parts), shown

    async def _cargo(self, sub: str, cwd: str = "rust") -> RunResult:
        cmd = ["cargo", sub, "--release", "--quiet", "--color", "never", "--offline"]
        return await self.sb.run(cmd, cwd, timeout=settings.build_timeout_s)

    async def _autofix(self, check: bool) -> bool:
        """Compiler-first repair: apply rustc's machine-applicable suggestions and known import fixes. True if edited."""
        cmd = ["cargo", "check" if check else "build", "--release", "--message-format=json", "--color", "never", "--offline"]
        r = await self.sb.run(cmd, "rust", timeout=settings.build_timeout_s)
        msgs = parse_messages(r.stdout)
        files = dict(self.rust)
        n = len(apply_compiler_suggestions(files, msgs).applied) + len(apply_known_rewrites(files, msgs).applied)
        if not n:
            return False
        self.rust.update({k: v for k, v in files.items() if v != self.rust.get(k)})
        self.counters["auto_fixes"] += n
        await self.emit("translate", "running", {"module": "autofix", "note": f"{n} compiler suggestion(s) applied without the LLM"})
        await self._write_rust()
        return True

    async def _check_unit(self, target: str) -> tuple[bool, str]:
        """cargo check; only errors located in `target` count (other modules may still be mid-translation)."""
        async with self.cargo_lock:
            self._assemble(partial=target != "src/main.rs")
            await self._write_rust()
            cmd = ["cargo", "check", "--release", "--message-format=json", "--color", "never", "--offline"]
            r = await self.sb.run(cmd, "rust", timeout=settings.build_timeout_s)
        mine = []
        for m in parse_messages(r.stdout):
            if m.get("level") != "error":
                continue
            spans = [s for s in m.get("spans", []) if s.get("is_primary")]
            if any(s.get("file_name") == target for s in spans) or not spans:
                mine.append(m.get("rendered") or m.get("message", ""))
        if r.ok or (not mine and parse_messages(r.stdout)):
            return True, ""
        if not mine:  # cargo itself failed or timed out: that is not a pass
            return False, r.stderr[-2000:] or "cargo check did not finish"
        return False, chr(10).join(mine)[-5000:]

    def lib_rs(self) -> str | None:
        """For a migrated library: the crate root other Rust code depends on."""
        mods = sorted(p[4:-3] for p in self.rust if p != "src/main.rs")
        if not self.library or not mods:
            return None
        return "//! Migrated library. `src/main.rs` is only the driver used for verification.\n" + "".join(f"pub mod {m};\n" for m in mods)

    async def _write_rust(self) -> None:
        files = {p.removeprefix("src/"): t for p, t in self.rust.items()}
        if (lib := self.lib_rs()) and "fn main() {}" not in self.rust.get("src/main.rs", ""):
            files["lib.rs"] = lib
        await self.sb.write_files("rust/src", files, clean=True)

    def _assemble(self, partial: bool) -> None:
        mods = sorted(p[4:-3] for p in self.rust if p != "src/main.rs")
        if partial or "src/main.rs" not in self.rust:
            self.rust["src/main.rs"] = "#![allow(dead_code, unused_imports)]\nfn main() {}\n"
        self.rust["src/main.rs"] = with_mods(self.rust["src/main.rs"], mods)

    async def _compile_fix(self, label: str, default_path: str, attempts: int, check: bool, paths: list[str] | None = None) -> tuple[bool, RunResult]:
        r = RunResult(1, "", "")
        history: list[dict] = []
        for attempt in range(attempts + 1):
            await self._write_rust()
            r = await self._cargo("check" if check else "build")
            if r.ok:
                return True, r
            if re.search(r"linker|ld returned|cannot find -l|failed to select a version|no matching package", r.stderr):
                return False, r  # environment problem: asking the model to "fix" it wastes calls
            fixed = False
            for _ in range(2):
                if not await self._autofix(check):
                    break
                r = await self._cargo("check" if check else "build")
                if r.ok:
                    fixed = True
                    break
            if fixed:
                return True, r
            if attempt == attempts:
                break
            self.counters["module_fixes"] += 1
            await self.emit(
                "compile" if label == "crate" else "translate",
                "running",
                {"module": label, "fix_attempt": attempt + 1, "errors": r.stderr[-1200:]},
            )
            user = prompts.FIX_COMPILE.format(errors=r.stderr[-5000:])
            # rustc names the files with errors; the crate-level repair needs them, not only main.rs
            broken = {p for p in self.rust if p in r.stderr} | {default_path, *(paths or ())}
            ctx, shown = self._crate_context(broken)
            text = await self.ask(prompts.TRANSLATE_SYSTEM.format(lang=self._lang), ctx + "\n\n" + user, history)
            history = (history + [{"role": "user", "content": user}, {"role": "assistant", "content": text}])[-4:]
            for p, t in extract_files(text, default_path).items():
                if p == "src/main.rs" and default_path != "src/main.rs" and "fn main() {}" in self.rust.get(p, ""):
                    continue  # the placeholder main is ours
                if p in self.rust and p not in shown:
                    continue
                self.rust[p] = t
            self._assemble(partial=default_path != "src/main.rs")
        return False, r

    @property
    def _lang(self) -> str:
        return "C++" if self.project.language == "cpp" else "Python"

    def _waves(self, order: list[list[str]], units: dict, entry: str) -> list[list[list[str]]]:
        """Groups of mutually independent dependency groups: every group depends only on earlier waves, so the
        modules inside one wave can be translated at the same time. The entry module is always the last wave."""
        gid = {u: i for i, grp in enumerate(order) for u in grp}
        level: dict[int, int] = {}
        for i, grp in enumerate(order):
            deps = {gid[d] for u in grp for d in units[u]["deps"] if d in gid and gid[d] != i}
            level[i] = 1 + max((level[j] for j in deps if j in level), default=-1)
        waves: dict[int, list[list[str]]] = {}
        last = [entry]  # the whole group: modules in an import cycle with the entry are translated with it
        for i, grp in enumerate(order):
            if entry in grp:
                last = grp
                continue
            waves.setdefault(level[i], []).append(grp)
        out = [waves[k] for k in sorted(waves)]
        out.append([last])
        return out

    async def _translate_items(self, uid: str, u: dict, target: str, is_entry: bool, done: list[str], system: str) -> dict | None:
        """Skeleton first, then one function/class at a time with a compile check after each. None = fall back to
        translating the whole file in one call."""
        files_src = {f: self.project.files[f] for f in u["files"]}
        source = (chr(10) * 2).join(f"// ===== {f}{chr(10)}{t}" for f, t in files_src.items())
        contract = self._contract(u, done)
        task = prompts.SKELETON_TASK.format(
            lang=self._lang,
            unit=uid,
            files=", ".join(u["files"]),
            target=target,
            role=prompts.ROLE_ENTRY if is_entry else prompts.ROLE_MODULE,
            contract=contract,
            source=source,
        )
        await self.emit("translate", "running", {"module": uid, "target": target, "phase": "skeleton"})
        skeleton = extract_block(await self.ask(system, task))
        self.rust[target] = skeleton
        ok, err = await self._check_unit(target)
        for _ in range(settings.max_item_fix_attempts):
            if ok:
                break
            self.counters["item_fixes"] += 1
            fix = await self.ask(
                system,
                f"```rust{chr(10)}// file: {target}{chr(10)}{self.rust[target]}```{chr(10)}{chr(10)}" + prompts.FIX_COMPILE.format(errors=err),
            )
            self.rust[target] = extract_files(fix, target).get(target) or self.rust[target]
            ok, err = await self._check_unit(target)
        if not ok:
            return None
        logs: list[ItemLog] = []
        implemented: list[str] = []
        for it in plan_items(self.project.language, files_src, is_entry):
            if it.kind == "globals":
                continue
            marks = markers_for_item(self.rust[target], it)
            if not marks or todo_count(self.rust[target]) == 0:
                logs.append(ItemLog(it.id, it.kind, "skipped", note="no function bodies to write"))
                continue
            await self.emit("translate", "running", {"module": uid, "target": target, "item": it.id})
            prompt = item_prompt(self._lang, uid, it, self.rust[target], implemented, contract)
            new_text, replaced, _ = replace_marked(self.rust[target], extract_block(await self.ask(system, prompt)), marks)
            log = ItemLog(it.id, it.kind, marked=replaced)
            if not replaced:
                log.status, log.note = "failed", "the reply contained no recognisable functions"
                logs.append(log)
                continue
            previous, self.rust[target] = self.rust[target], new_text
            ok, err = await self._check_unit(target)
            while not ok and log.fixes < settings.max_item_fix_attempts:
                log.fixes += 1
                self.counters["item_fixes"] += 1
                code = marked_code(self.rust[target], replaced)
                fix = await self.ask(
                    system,
                    f"Current functions of item {it.id}:{chr(10)}```rust{chr(10)}{code}{chr(10)}```{chr(10)}{chr(10)}"
                    + prompts.FIX_ITEM.format(item=it.id, errors=err),
                )
                new_text, again, _ = replace_marked(self.rust[target], extract_block(fix), marks)
                if again:
                    self.rust[target] = new_text
                ok, err = await self._check_unit(target)
            if ok:
                log.status = "fixed" if log.fixes else "done"
                implemented.append(it.id)
            else:
                self.rust[target] = previous  # keep the compiling skeleton; the crate-level repair handles it
                log.status, log.note = "failed", err.strip().splitlines()[0][:160] if err.strip() else "does not compile"
            logs.append(log)
        if left := todo_count(self.rust[target]):  # e.g. a function the skeleton did not mark
            await self.emit("translate", "running", {"module": uid, "target": target, "item": f"{left} unfinished bodies"})
            await self._finish_stubs(target, source, system)
        self.items[uid] = [asdict(x) for x in logs]
        return {
            "id": uid,
            "files": u["files"],
            "rust": target,
            "status": "translated",
            "fixes": sum(x.fixes for x in logs),
            "items": len(logs),
        }

    async def _finish_stubs(self, target: str, source: str, system: str) -> None:
        """Ask for the bodies that are still todo!(); kept only if there are fewer of them and the file compiles."""
        for _ in range(2):
            left = todo_count(self.rust[target])
            if not left:
                return
            user = f"```rust\n// file: {target}\n{self.rust[target]}```\n\nOriginal source:\n{source}\n\n" + prompts.FIX_STUBS.format(count=left)
            new = extract_files(await self.ask(system, user), target).get(target)
            if not new or todo_count(new) >= left:
                continue
            previous, self.rust[target] = self.rust[target], new
            ok, _ = await self._check_unit(target)
            if not ok:
                self.rust[target] = previous

    async def _translate_unit(self, uid: str, units: dict, entry: str, done: list[str], sem: asyncio.Semaphore) -> dict:
        u = units[uid]
        is_entry = uid == entry
        target = "src/main.rs" if is_entry else f"src/{uid}.rs"
        system = prompts.TRANSLATE_SYSTEM.format(lang=self._lang)
        async with sem:
            if use_items(self.project.language, {f: self.project.files[f] for f in u["files"]}):
                async with self.item_lock:  # item translation checks the whole crate: one big unit at a time
                    mod = await self._translate_items(uid, u, target, is_entry, done, system)
                if mod is not None:
                    return mod
            await self.emit("translate", "running", {"module": uid, "target": target})
            source = chr(10).join(f"// ===== {f}{chr(10)}{self.project.files[f]}" for f in u["files"])
            task = prompts.MODULE_TASK.format(
                lang=self._lang,
                unit=uid,
                files=", ".join(u["files"]),
                target=target,
                role=prompts.ROLE_ENTRY if is_entry else prompts.ROLE_MODULE,
                contract=self._contract(u, done),
                source=source,
            )
            code = ""
            for attempt in range(2):
                code = extract_block(await self.ask(system, task, variant=attempt))
                if code.strip() and (not is_entry or "fn main" in code) and not todo_count(code):
                    break
        self.rust[target] = code
        return {"id": uid, "files": u["files"], "rust": target, "status": "translated", "fixes": 0}

    async def _add_missing(self, uid: str, u: dict, target: str) -> bool:
        """Structural mapping review of one module right after it compiles: functions the translation left out are asked for
        once, while the module is still small and in focus."""
        found = review(self.kg, {target: self.rust[target]}, {uid: target})
        missing = found["missing"]
        if not missing or settings.off("contract"):
            return False
        await self.emit("translate", "running", {"module": uid, "note": f"adding {len(missing)} skipped: {', '.join(m['name'] for m in missing[:6])}"})
        source = "\n".join(f"// ===== {f}\n{self.project.files[f]}" for f in u["files"])
        user = f"```rust\n// file: {target}\n{self.rust[target]}```\n\nOriginal source:\n{source}\n\n"
        user += prompts.ADD_MISSING.format(names="\n".join(f"- {m['kind']} {m['name']} ({m['file']}:{m['line']})" for m in missing))
        new = extract_files(await self.ask(prompts.TRANSLATE_SYSTEM.format(lang=self._lang), user), target).get(target)
        if not new or todo_count(new) > todo_count(self.rust[target]) or (target == "src/main.rs" and "fn main" not in new):
            return False
        previous, self.rust[target] = self.rust[target], new
        ok, _ = await self._check_unit(target)
        if not ok:
            self.rust[target] = previous
        return ok

    async def translate(self) -> bool:
        g = self.assessment["graph"]
        units = {u["id"]: u for u in self.assessment["units"]}
        entry = g["entry"] or next(iter(units))
        await self.sb.write_files("rust", {"Cargo.toml": cargo_toml(crates_for(self.mappings.get("libraries", [])))}, clean=True)
        sem = asyncio.Semaphore(max(1, settings.parallel_translate))
        done: list[str] = []
        resumed = {m["id"]: m for m in self.resume.get("modules", []) if m.get("status") == "compiles" and m["rust"] in self.rust}
        for wave in self._waves(g["order"], units, entry):
            uids = [u for grp in wave for u in grp]
            if entry not in uids and all(u in resumed for u in uids):
                self.modules += [resumed[u] for u in uids]
                done += uids
                await self.emit("translate", "ok", {"module": ",".join(uids), "note": "resumed from checkpoint"})
                await self.save_checkpoint()
                continue
            self.modules += await gather(self._translate_unit(u, units, entry, done, sem) for u in uids)
            if entry in uids:
                continue  # the entry module is compiled together with the whole crate in the next stage
            before = self.counters["module_fixes"]
            self._assemble(partial=True)
            label = ",".join(uids)
            ok, r = await self._compile_fix(label, f"src/{uids[-1]}.rs", settings.max_module_fix_attempts, check=True, paths=[f"src/{u}.rs" for u in uids])
            for m in self.modules:
                if m["id"] in uids:
                    m["status"] = "compiles" if ok else "failed"
                    m["fixes"] += self.counters["module_fixes"] - before
            if not ok:
                await self.emit("translate", "failed", {"module": label, "errors": r.stderr[-2000:]})
                self.result.update(status="compile_failed", message=f"module {label} does not compile")
                await self.save_checkpoint()
                return False
            for u in uids:
                await self._add_missing(u, units[u], f"src/{u}.rs")
            await self.emit("translate", "ok", {"module": label})
            done += uids
            await self.save_checkpoint()
        self._assemble(partial=False)
        await self.emit("translate", "ok", {"module": entry})
        return True

    # ---- stage 4: whole crate build + differential verification
    async def run_rust(self, case: dict) -> RunResult:
        return await self.run_case([self.sb.rust_exe()], case)

    @property
    def unfinished(self) -> int:
        return sum(todo_count(t) for t in self.rust.values())

    async def _score_crate(self) -> dict | None:
        """Run every case. Sets passed/numeric/whitespace/failures and returns the first failing case."""
        self.passed = self.numeric = self.whitespace = 0
        self.rust_seconds = 0.0
        self.failures = []
        first_fail = None
        for c in self.cases:
            rr = await self.run_rust(c)
            self.rust_seconds += rr.seconds
            verdict = judge(c, rr)
            if verdict != "diff":
                self.passed += 1
                self.numeric += verdict == "numeric"
                self.whitespace += verdict == "whitespace"
                continue
            first_fail = first_fail or c
            if len(self.failures) < 3:
                self.failures.append(
                    {
                        "stdin": tc.show(c),
                        "expected": tc.show_output(c["expected"], c.get("expected_files"), rr.files if "expected_files" in c else None)
                        + describe(c.get("exit")),
                        "actual": self._actual(rr, c),
                    }
                )
        return first_fail

    @staticmethod
    def _actual(rr: RunResult, c: dict) -> str:
        if rr.timed_out:
            return "(timed out)"
        if rr.truncated:
            return "(more output than the limit)"
        exit_note = f"\n[exit {rr.returncode}] {rr.stderr[-300:]}" if rr.returncode else "\n[exit status 0]" if c.get("exit") else ""
        return tc.show_output(rr.stdout, rr.files or None, c.get("expected_files")) + exit_note

    async def verify(self) -> bool:
        history: list[dict] = []
        system = prompts.TRANSLATE_SYSTEM.format(lang=self._lang)
        rounds = 0 if settings.off("repair") else settings.max_verify_attempts
        # A repair can make things worse. The best crate so far is what gets delivered.
        best: tuple[tuple[int, int], dict[str, str], dict] | None = None  # ((passed, -stubs), crate, figures)

        async def finish(message: str = "") -> bool:
            if best is not None and best[1] != self.rust:
                self.rust = dict(best[1])
                await self._write_rust()
                await self._cargo("build")
            if best is not None:
                for k, v in best[2].items():
                    setattr(self, k, v)
            if message:
                self.result["message"] = message
            return False

        last = rounds  # the round after which there is no further repair; moves on while repairs help
        for rnd in range(2 * rounds + 1):
            self.counters["verify_rounds"] = rnd + 1
            await self.emit("compile", "running", {"round": rnd + 1})
            ok, r = await self._compile_fix("crate", "src/main.rs", settings.max_module_fix_attempts, check=False)
            if not ok:
                await self.emit("compile", "failed", {"errors": r.stderr[-2000:]})
                if best is not None:
                    return await finish(f"{best[0][0]}/{len(self.cases)} tests match after all repair rounds (a repair that did not compile was discarded)")
                self.result.update(status="compile_failed", message="the crate does not compile")
                return False
            if rnd == 0:  # the entry module is only checkable now: add what its translation left out
                units = {u["id"]: u for u in self.assessment["units"]}
                late = [m for m in self.modules if m["status"] == "translated" and m["id"] != DRIVER]
                if any([await self._add_missing(m["id"], units[m["id"]], m["rust"]) for m in late]):
                    await self._write_rust()
                    await self._cargo("build")
            await self.emit("compile", "ok", {"round": rnd + 1})
            await self.emit("verify", "running", {"round": rnd + 1})
            first_fail = await self._score_crate()
            stubs = self.unfinished
            summary = {"passed": self.passed, "total": len(self.cases), "round": rnd + 1, "unfinished": stubs}
            await self.emit("verify", "ok" if first_fail is None and not stubs else "failed", summary)
            if best is None or (self.passed, -stubs) > best[0]:
                last = min(rnd + rounds, 2 * rounds)
                kept = {k: getattr(self, k) for k in ("passed", "numeric", "whitespace", "failures", "rust_seconds")}
                best = ((self.passed, -stubs), dict(self.rust), kept)
            if first_fail is None:
                if not stubs:
                    return True
                if rnd == last:
                    break
                ctx, shown = self._crate_context({p for p, t in self.rust.items() if todo_count(t)})
                user = prompts.FIX_STUBS.format(count=stubs)
            else:
                if rnd == last:
                    break
                user = await self._mismatch_prompt(first_fail)
                ctx, shown = self._crate_context({"src/main.rs"})
            try:
                text = await self.ask(system, f"Current crate:\n{ctx}\n\nOriginal program:\n{self._source_listing()}\n\n{user}", history)
            except LLMError as e:  # keep the compiled crate and the evidence
                return await finish(f"repair stopped, LLM unavailable: {e}")
            history = (history + [{"role": "user", "content": user}, {"role": "assistant", "content": text}])[-4:]
            for p, t in extract_files(text, "src/main.rs").items():
                if (p == "src/main.rs" and "fn main" not in t) or (p in self.rust and p not in shown):
                    continue
                self.rust[p] = t
            self._assemble(partial=False)
        return await finish()

    async def _mismatch_prompt(self, failing: dict) -> str:
        """Shrink the failing input so the model sees the essence of the bug."""
        await self.emit("verify", "running", {"phase": "minimising failing input"})

        async def still_fails(c: dict) -> bool:
            o, _ = await self.run_original(c)
            end = exit_of(self.project.language, o)
            if end is None or bool(end) != bool(failing.get("exit")) or await self.check_ub(c):  # never shrink into undefined behaviour
                return False
            return judge(self._observed(o, end), await self.run_rust(c)) == "diff"

        small = tc.inputs(failing) if settings.off("minimize") else await tc.minimize_case(failing, still_fails, budget=30)
        o, _ = await self.run_original(small)
        rr = await self.run_rust(small)
        ref = self._observed(o, exit_of(self.project.language, o))
        self.failures[0]["minimized"] = tc.show(small)
        hints = "\n".join(f"Hint: {r['title']}: {r['strategy']}" for r in self.assessment.get("risks", []) if r["severity"] != "low")[:2000]
        where = first_difference(o.stdout, rr.stdout)
        if len(self.failures) > 1:
            where += f"\n{len(self.cases) - self.passed} of {len(self.cases)} tests fail. Others, shortened (fix their causes too):"
            where += "".join(f"\n--- stdin:\n{f['stdin'][:300]}\n{first_difference(f['expected'], f['actual'])}" for f in self.failures[1:])
        return prompts.FIX_MISMATCH.format(
            difference=where,
            stdin=tc.show(small),
            expected=tc.show_output(o.stdout, ref.get("expected_files"), rr.files if self.uses_files else None) + describe(ref.get("exit")),
            actual=self._actual(rr, ref),
            hints=hints,
        )

    # ---- stage 5: quality, refinement gated by the tests
    async def clippy(self) -> list[dict]:
        cmd = ["cargo", "clippy", "--release", "--message-format=json", "--color", "never", "--offline"]
        r = await self.sb.run(cmd, "rust", timeout=settings.build_timeout_s)
        return parse_clippy(r.stdout)

    async def quality(self, equivalent: bool) -> dict:
        await self.emit("quality", "running", {})
        warnings = await self.clippy()
        try:
            if equivalent and warnings:
                saved = dict(self.rust)
                listing = "\n".join(f"{w['file']}:{w['line']} {w['lint']}: {w['message']}" for w in warnings[:25])
                ctx, shown = self._crate_context({w["file"] for w in warnings})
                text = await self.ask(prompts.TRANSLATE_SYSTEM.format(lang=self._lang), ctx + "\n\n" + prompts.REFINE_CLIPPY.format(warnings=listing))
                changed = {p: t for p, t in extract_files(text).items() if p in shown}
                if changed:
                    self.rust.update(changed)
                    self._assemble(partial=False)
                    await self._write_rust()
                    before = score(saved, [], 0)["unsafe"]
                    ok = (await self._cargo("build")).ok and not self.unfinished and score(self.rust, [], 0)["unsafe"] <= before
                    if ok:
                        for c in self.cases:
                            if judge(c, await self.run_rust(c)) == "diff":
                                ok = False
                                break
                    new_warnings = await self.clippy() if ok else warnings
                    if ok and len(new_warnings) < len(warnings):
                        warnings = new_warnings
                        self.counters["refine_accepted"] = True
                    else:
                        self.rust = saved
                        await self._write_rust()
        except LLMError:
            pass  # refinement is optional
        plain = {p: strip_markers(t) for p, t in self.rust.items()}
        if plain != self.rust:
            self.rust = plain
            await self._write_rust()
        fmt = await self.sb.run(["cargo", "fmt", "--", "--check"], "rust")
        changed_lines = len([ln for ln in fmt.stdout.splitlines() if ln[:1] in "+-" and ln[:3] not in ("+++", "---")])
        await self.sb.run(["cargo", "fmt"], "rust")  # formatting cannot change behaviour
        formatted, complete = await self.sb.read_tree("rust/src")
        if complete:
            self.rust = {p: formatted.get(p.removeprefix("src/"), t) for p, t in self.rust.items()}
        q = score(self.rust, warnings, changed_lines)
        q["rustfmt_applied"] = True
        await self.emit("quality", "ok", {"score": q["score"], "clippy": q["clippy_warnings"]})
        return q

    # ---- stage 6: planted bugs measure the tests and point at what they miss
    async def _reference_case(self, case: dict, origin: str) -> dict | None:
        """The case with what the original does on it, or None when it cannot serve as a reference."""
        o, _ = await self.run_original(case, hash_seed=1)
        end = exit_of(self.project.language, o)
        if end is None:
            return None
        recorded = {**tc.inputs(case), **self._observed(o, end), "origin": origin}
        again, _ = await self.run_original(case, hash_seed=2)
        return None if judge(recorded, again) not in ("exact", "whitespace") or await self.check_ub(case) else recorded

    async def plant_bugs(self) -> bool:
        """Returns False when a new test exposed a real bug in the translation; the test is then part of `cases`."""
        await self.emit("mutants", "running", {"phase": "planting bugs"})
        found_before = (self.mutation or {}).get("real_bugs", 0)
        kept_dir, original = f"{self.sb.target_dir}/planted", dict(self.rust)
        await self.sb.run(["mkdir", "-p", kept_dir])
        planted = caught = 0
        alive: list[tuple[str, Mutant]] = []
        cases = sorted(self.cases, key=lambda c: len(c["stdin"]))
        found = True
        try:
            for i, m in enumerate(plant(self.rust)[: settings.max_mutants * 2]):
                if planted >= settings.max_mutants:
                    break
                self.rust = {**original, m.path: m.apply(original[m.path])}
                await self._write_rust()
                if not (await self._cargo("build")).ok:
                    continue  # the compiler catches this one
                planted += 1
                if await self._first_difference(self.sb.rust_exe(), cases):
                    caught += 1
                    continue
                exe = f"{kept_dir}/m{i}"
                await self.sb.run(["cp", self.sb.rust_exe(), exe])
                alive.append((exe, m))
                if planted % 5 == 0:
                    await self.emit("mutants", "running", {"planted": planted, "caught": caught})
            self.rust = original
            await self._write_rust()
            await self._cargo("build")
            first, added = caught, 0
            if alive:
                await self.emit("mutants", "running", {"phase": "writing tests for the bugs nobody noticed", "planted": planted, "caught": caught})
                for case in await self._inputs_for(alive):
                    if not alive or added >= MAX_ADDED_CASES:
                        break
                    ref = None if tc.key(case) in {tc.key(c) for c in self.cases} else await self._reference_case(case, "planted bug")
                    if ref is None:
                        continue
                    if judge(ref, await self.run_rust(case)) == "diff":
                        found = False  # not a planted bug: the translation itself is wrong here
                        self.cases.append(ref)
                        added += 1
                        if added >= 3 and not found:
                            break
                        continue
                    still = [(exe, m) for exe, m in alive if not await self._first_difference(exe, [ref])]
                    if len(still) < len(alive):
                        caught += len(alive) - len(still)
                        alive = still
                        self.cases.append(ref)
                        added += 1
        finally:
            self.rust = original
            await self._write_rust()
        self.mutation = {
            "planted": planted,
            "caught_first": first,
            "caught": caught,
            "added_tests": added + (self.mutation or {}).get("added_tests", 0),
            "real_bugs": found_before + (not found),
            "missed": [m.public() for _, m in alive][:12],
        }
        await self.emit("mutants", "ok" if found else "failed", {k: v for k, v in self.mutation.items() if k != "missed"})
        return found

    async def _first_difference(self, exe: str, cases: list[dict]) -> bool:
        for c in cases:
            r = await self.run_case([exe], c, timeout=MUTANT_TIMEOUT_S)
            r.stderr = without_names(r.stderr, [exe])
            if judge(c, r) == "diff":
                return True
        return False

    async def _inputs_for(self, alive: list) -> list[dict]:
        """Inputs that might expose the missed bugs: the model's first, then random variations of the tests."""
        out: list[dict] = []
        try:
            bugs = "\n".join(f"{n}. {m.path}:{m.line} ({m.kind})\n   without: {m.was}\n   with:    {m.now}" for n, (_, m) in enumerate(alive, 1))
            ctx, _ = self._crate_context({m.path for _, m in alive})
            task = prompts.MUTANT_TESTS_TASK.format(
                bugs=bugs,
                examples=json.dumps([tc.example(c) for c in self.cases[:4]])[:3000],
                case_format=self._case_format(),
                original=self._source_listing(),
                rust=ctx,
            )
            out = tc.parse_cases(await self.ask(prompts.TARGETED_SYSTEM.split(" Lines marked")[0], task), self.args_only)[:24]
        except LLMError:
            pass  # the random variations still work
        rng = random.Random(4321)
        seeds = [c for c in self.cases if "exit" not in c] or self.cases
        for _ in range(8):
            out += tc.mutate(rng.choice(seeds), rng, 2, ["str-index", "str-index", "round"])
        return out

    # ---- orchestrate
    async def run(self) -> dict:
        t0 = time.monotonic()
        quality = None
        equivalent = False
        try:
            if not await self.prepare():
                return self._finish(t0, quality)
            await self.sb.start()
            if self.library and not any(f.startswith(DRIVER + ".") for f in self.project.files) and not await self.make_library_driver():
                return self._finish(t0, quality)
            if not await self.build_original():
                return self._finish(t0, quality)
            if self.resume.get("cases"):
                await self.emit("tests", "ok", {**self._tests_summary(), "note": "resumed from checkpoint"})
            elif not await self.generate_tests():
                return self._finish(t0, quality)
            await self.understand()
            await self.save_checkpoint()
            if not await self.translate():
                return self._finish(t0, quality)
            equivalent = await self.verify()
            if self.result.get("status") != "compile_failed":
                for m in self.modules:
                    m["status"] = "compiles"
                self.result["status"] = "equivalent" if equivalent else "partial"
                if not equivalent and not self.result.get("message"):
                    stubs = f"; {self.unfinished} function bodies are unfinished" if self.unfinished else ""
                    self.result["message"] = f"{self.passed}/{len(self.cases)} tests match after all repair rounds{stubs}"
                quality = await self.quality(equivalent)
                self.cargo_lock_file = await self.sb.read_file("rust/Cargo.lock") or ""
            for _ in range(3):  # planted bugs can lead to a test that exposes a real one: repair it, then look again
                if not equivalent or self.no_input or not settings.mutation_tests or settings.off("mutants"):
                    break
                if await self.plant_bugs():
                    break
                equivalent = await self.verify()
                self.result["status"] = "equivalent" if equivalent else "partial"
                if not equivalent:
                    self.result["message"] = f"{self.passed}/{len(self.cases)} tests match: a test written for a planted bug exposed a real one"
                quality = await self.quality(equivalent)
            if equivalent and self.mutation:  # the figures must include the added tests
                await self._cargo("build")
                equivalent = await self._score_crate() is None
                self.result["status"] = "equivalent" if equivalent else "partial"
            # After the clean-up, so that these checks judge the code that is delivered.
            if equivalent and self.library:
                self.result["unit"] = None  # the driver already calls the functions one by one
            elif equivalent and settings.unit_tests and not settings.off("unit"):
                self.result["unit"] = await UnitVerifier(self).run()
            if equivalent and settings.bridges and not settings.off("bridge"):
                self.result["bridges"] = await BridgeBuilder(self).run()
        except LLMError as e:
            self._stopped(equivalent, f"LLM unavailable: {e}")
        except SandboxError as e:
            self._stopped(equivalent, str(e))
        except Exception as e:  # keep the job record for the UI
            log.exception("migration failed")
            self._stopped(equivalent, f"internal error: {type(e).__name__}: {e}")
        finally:
            await asyncio.shield(self.sb.stop())  # also when the job is cancelled
        return self._finish(t0, quality)

    def _stopped(self, equivalent: bool, message: str) -> None:
        """An error after the tests passed does not undo that result."""
        if not equivalent:
            self.result["status"] = "failed"
        self.result["message"] = message

    def _confidence(self, line_rate: float | None, conformance: dict | None) -> str:
        if self.result["status"] != "equivalent":
            return "none"
        cov = line_rate or 0
        enough = sum("exit" not in c for c in self.cases) >= 8 or self.no_input  # a program with no input has exactly one behaviour to check
        level = "high" if cov >= 0.9 and enough else "medium" if cov >= 0.7 else "low"
        # direct calls to some functions disagree, or parts of the source have no counterpart
        doubts = (self.result.get("unit") or {}).get("status") == "partial" or (conformance or {}).get("missing")
        level = "medium" if level == "high" and doubts else level
        # tests that miss many planted bugs would miss real ones too; a few always remain that no input can reveal
        if self.mutation and self.mutation["planted"] >= 5:
            share = self.mutation["caught"] / self.mutation["planted"]
            level = "low" if share < 0.4 else "medium" if share < 0.7 and level == "high" else level
        return level

    def _finish(self, t0: float, quality: dict | None) -> dict:
        lc = self.total_cov.line_rate if self.total_cov.all_lines else None
        bc = self.total_cov.branch_rate
        conformance = None
        if self.modules and self.kg.nodes:
            rust_of = {m["id"]: m["rust"] for m in self.modules}
            conformance = review(self.kg, self.rust, {u: rust_of.get(u, "") for u in self.assessment["graph"]["units"] if u != DRIVER})
        confidence = self._confidence(lc, conformance)
        origins: dict[str, int] = {}
        for c in self.cases:
            origins[c["origin"]] = origins.get(c["origin"], 0) + 1
        uncovered = self.total_cov.uncovered() if self.total_cov.all_lines else {}
        speed = (self.orig_seconds / self.rust_seconds) if self.rust_seconds and self.passed else None
        self.result.update(
            {
                "confidence": confidence,
                "files": {
                    "Cargo.toml": cargo_toml(crates_for(self.mappings.get("libraries", []))),
                    **({"Cargo.lock": self.cargo_lock_file} if self.cargo_lock_file else {}),
                    **self.rust,
                    **({"src/lib.rs": lib} if (lib := self.lib_rs()) else {}),
                }
                if self.rust
                else {},
                "library": self.library,
                "unfinished": self.unfinished,
                "conformance": conformance,
                "enrichment": self.enrichment or None,
                "skills": sorted(self.skills_used),
                "mutation": self.mutation,
                "original_files": self.project.files,
                "modules": self.modules,
                "evidence": {
                    "tests_total": len(self.cases),
                    "tests_passed": self.passed,
                    "numeric_matches": self.numeric,
                    "whitespace_matches": self.whitespace,
                    "no_input": self.no_input,
                    "rejected": self.rejected,
                    "error_exits": sum("exit" in c for c in self.cases),
                    "line_coverage": None if lc is None else round(lc, 3),
                    "branch_coverage": None if bc is None else round(bc, 3),
                    "inputs_by_origin": origins,
                    "flaky_dropped": self.flaky,
                    "uncovered": {f: ls[:50] for f, ls in uncovered.items()},
                },
                "failures": self.failures,
                "quality": quality,
                "performance": {
                    "original_s": round(self.orig_seconds, 3),
                    "rust_s": round(self.rust_seconds, 3),
                    "ratio": round(speed, 2) if speed else None,
                    "note": "Wall time per run includes the sandbox's process start-up, which is the same for both; small programs are dominated by it.",
                },
                "attempts": self.counters,
                "usage": self.usage.to_dict(),
                "tests": self.cases[: settings.max_tests + MAX_ERROR_CASES + MAX_ADDED_CASES],
                "contract": contract_adherence(self.mappings, self.rust),
                "items": self.items,
                "ub": {"inputs": len(self.ub_cases), "examples": self.ub_cases[:3], "checked": self.ub_bin},
                "sandbox": self.sb.name,
                "seconds": round(time.monotonic() - t0, 1),
            }
        )
        self.result["explanation"] = explain(self.result)
        return self.result


_slots = asyncio.Semaphore(settings.max_concurrent_jobs)


async def run_migration(
    project: Project,
    mappings: dict,
    emit: Emit,
    resume: dict | None = None,
    on_checkpoint: Callable[[dict], Awaitable[None]] | None = None,
    enrichment: dict | None = None,
) -> dict:
    async with _slots:
        await emit("queue", "ok", {})
        result = await Migration(project, mappings, emit, make_sandbox(), resume, on_checkpoint, enrichment).run()
    await emit("done", result["status"], {"message": result.get("message", "")})
    return result


__all__ = ["module_name", "run_migration"]
