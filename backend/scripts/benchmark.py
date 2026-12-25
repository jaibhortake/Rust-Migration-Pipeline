"""Benchmark on real open-source programs: the pipeline, the pipeline with one part switched off, and simpler alternatives.

    cd backend
    uv run python -m scripts.benchmark suite                      # once: freeze the independent tests
    uv run python -m scripts.benchmark run full --jobs 3          # one configuration; repeat for the others
    uv run python -m scripts.benchmark run full --repeat 2        # an independent repetition (bypasses the LLM cache)
    uv run python -m scripts.benchmark report                     # results.md, summary.json, the Benchmark page

Configurations:
  full          everything on (without the optional unit checks and bridges, which do not change the Rust)
  no-contract   no class/library/type contract and no hazard notes for the translator
  no-enrich     no descriptions of the source units and their target
  no-skills     no skill files in the translation prompt
  no-repair     no behavioural repair rounds: translate, fix compile errors, compare once
  no-targeting  no mutation fuzzing and no coverage-guided inputs, only the model's first ones
  no-mutants    no planted bugs, so no tests written for the ones that go unnoticed
  oneshot       ONE model call: whole source in, main.rs out
  compile-loop  oneshot plus up to 3 rounds of "here is the compiler output, fix it"
  py2many       the rule-based Python-to-Rust transpiler of that name (Python only, no model)

What is scored: every method's Rust runs on the same HELD-OUT inputs. These were generated and recorded from the original
beforehand, in separate model calls and with a separate random seed, and no method ever sees them. "Correct" means that
all of them match, error exits included. Because the pipeline also gives its own verdict, the report can say how often it
claimed equivalence and was wrong.

Results go to benchmark/results/<model>/<config>.<repeat>.jsonl, one line per program; finished programs are skipped when
a run is started again.
"""

# ruff: noqa: E501
import argparse
import asyncio
import json
import math
import random
import subprocess
import tempfile
import time
from dataclasses import replace
from pathlib import Path

from app.analysis.project import build_project
from app.config import ROOT, settings
from app.llm.client import Usage, available_providers, chat
from app.mapping.libraries import ALLOWED_CRATES
from app.pipeline import prompts
from app.pipeline.runner import DRIVER, Migration, cargo_toml, crates_for, extract_block, judge, run_migration
from app.sandbox import RunResult, make_sandbox
from app.verify import cases as tc
from app.verify.quality import score

HOME = ROOT / "benchmark"
SUITES = HOME / "heldout"
ABLATIONS = {
    "no-contract": "contract",
    "no-enrich": "enrich",
    "no-skills": "skills",
    "no-repair": "repair",
    "no-targeting": "targeting",
    "no-mutants": "mutants",
}
# "before-fixes": the pipeline as it was before the first benchmark run exposed its defects; kept for comparison
BEFORE = "before-fixes"
# Added after the defects found on the other programs had been fixed; nothing was changed because of these.
FRESH = (
    "cpp_merge_sort",
    "cpp_shortest_common_supersequence",
    "cpp_topological_sort_by_kahns_algo",
    "py_intro_sort",
    "py_is_ipv6_address_valid",
    "py_joint_probability_distribution",
)
SIMPLE = ("oneshot", "compile-loop", "py2many")
CONFIGS = ("full", BEFORE, *ABLATIONS, *SIMPLE)
ADVERSARIAL = " Be adversarial: choose inputs on which a careless translation to another language would most likely differ."


def programs(only: str = "") -> list[tuple[str, dict[str, str]]]:
    return [
        (d.name, {f.relative_to(d).as_posix(): f.read_text(encoding="utf-8") for f in sorted(d.rglob("*")) if f.is_file()})
        for d in sorted((HOME / "programs").iterdir())
        if only in d.name
    ]


def model_name() -> str:
    first = next(iter(available_providers()), "")
    name = {
        "anthropic": f"{settings.anthropic_model}-{settings.anthropic_effort}",
        "azure": f"{settings.azure_openai_model}-{settings.azure_openai_effort}",
        "groq": settings.groq_model,
        "ollama": settings.ollama_chat_model,
    }.get(first, "none")
    return "".join(c if c.isalnum() or c in "-." else "_" for c in name)


async def quiet(*_a) -> None:
    pass


async def pool(jobs: int, items: list, work) -> None:
    sem = asyncio.Semaphore(jobs)

    async def one(item):
        async with sem:
            try:
                await work(*item)
            except Exception as e:  # one program must not stop the others; it is reported and tried again next time
                print(f"{item[0]:<36} ERROR {type(e).__name__}: {str(e)[:200]}", flush=True)

    await asyncio.gather(*(one(i) for i in items))


# ---------------------------------------------------------------- held-out tests
async def make_suite(name: str, files: dict[str, str]) -> None:
    out = SUITES / f"{name}.json"
    if out.exists():
        return
    m = Migration(build_project(files), {}, quiet, make_sandbox())
    if not await m.prepare():
        raise RuntimeError(m.result["message"])
    await m.sb.start()
    try:
        if m.library and not await m.make_library_driver():
            raise RuntimeError(m.result["message"])
        if not await m.build_original():
            raise RuntimeError(m.result["message"])
        m.seen, m.last_reject = set(), ""
        runs, rng = [0], random.Random(20260101)
        system = (prompts.UNIT_TESTS_SYSTEM if m.library else prompts.TESTS_SYSTEM) + ADVERSARIAL
        for variant in (71, 72):
            text = await m.ask(system, f"Program ({m.project.language}):\n{m._source_listing()}{m._case_format()}", variant=variant)
            for c in tc.parse_cases(text, m.args_only):
                await m._try_input(c, "model", False, runs)
        seeds = list(m.cases)
        for _ in range(60):
            if not seeds or len(m.cases) >= 30:
                break
            for c in tc.mutate(rng.choice(seeds), rng, 1, ["str-index", "round"]):
                await m._try_input(c, "random variation", False, runs)
        if not await m._settle_references():
            raise RuntimeError(m.result["message"])
        SUITES.mkdir(parents=True, exist_ok=True)
        data = {"name": name, "files": m.project.files, "line_coverage": round(m.total_cov.line_rate, 3), "cases": m.cases}
        out.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"{name:<36} {len(m.cases)} tests, {sum('exit' in c for c in m.cases)} of them error exits, coverage {m.total_cov.line_rate:.0%}", flush=True)
    finally:
        await m.sb.stop()


# ---------------------------------------------------------------- methods
def without_layout(case: dict, r: RunResult) -> tuple[dict, RunResult]:
    """Both sides with every run of blanks and line breaks reduced to one space: tells wrong results from wrong layout."""

    def flat(t: str) -> str:
        return " ".join(t.split())

    case = {**case, "expected": flat(case["expected"])}
    if "stderr" in case.get("exit", {}):
        case["exit"] = {**case["exit"], "stderr": flat(case["exit"]["stderr"])}
    if case.get("expected_files") is not None:
        case["expected_files"] = {n: flat(t) for n, t in case["expected_files"].items()}
    return case, replace(r, stdout=flat(r.stdout), stderr=flat(r.stderr), files={n: flat(t) for n, t in r.files.items()})


async def evaluate(rust: dict[str, str], suite: dict) -> dict:
    """Build a crate and run it on the held-out tests."""
    project = build_project(suite["files"])
    m = Migration(project, {}, quiet, make_sandbox())
    m._analyze()
    m.entry_files = [f for f in project.files if f.startswith(DRIVER + ".")] or list(project.files)
    entry = m.assessment["graph"]["entry"]
    if entry:
        m.entry_files = m.assessment["graph"]["units"][entry]["files"]
    ok = [c for c in suite["cases"] if "exit" not in c]
    out = {"compiles": False, "passed": 0, "passed_loose": 0, "total": len(suite["cases"]), "normal_total": len(ok), "normal_passed": 0}
    await m.sb.start()
    try:
        await m.sb.write_files("rust", rust, clean=True)
        await m.sb.write_files("run", {}, clean=True)
        if not (await m.sb.run(["cargo", "build", "--release", "--quiet", "--offline"], "rust", timeout=settings.build_timeout_s)).ok:
            return out
        out["compiles"] = True
        for c in suite["cases"]:
            r = await m.run_rust(c)
            good = judge(c, r) != "diff"
            out["passed"] += good
            out["passed_loose"] += good or judge(*without_layout(c, r)) != "diff"
            out["normal_passed"] += good and "exit" not in c
        q = score({p: t for p, t in rust.items() if p.startswith("src/")}, await m.clippy(), 0)
        out |= {"quality": q["score"], "unsafe": q["unsafe"], "clippy": q["clippy_warnings"]}
        return out
    finally:
        await m.sb.stop()


async def pipeline(config: str, suite: dict) -> tuple[dict[str, str], dict]:
    res = await run_migration(build_project(suite["files"]), {}, quiet)
    ev, mu = res.get("evidence", {}), res.get("mutation") or {}
    return res.get("files", {}), {
        "claim": res["status"],
        "confidence": res.get("confidence"),
        "own_tests": ev.get("tests_total"),
        "coverage": ev.get("line_coverage"),
        "mutation": {k: mu[k] for k in ("planted", "caught_first", "caught", "added_tests", "real_bugs")} if mu else None,
        "message": res.get("message", "")[:200],
        "usage": res.get("usage", {}),
    }


def with_manifest(code: str) -> dict[str, str]:
    """main.rs plus a manifest with the crates it mentions, out of those the pipeline may use too."""
    used = [line for name, line in ALLOWED_CRATES.items() if name.replace("-", "_") in code]
    return {"Cargo.toml": cargo_toml(used), "src/main.rs": code}


async def simple(config: str, suite: dict) -> tuple[dict[str, str], dict]:
    project = build_project(suite["files"])
    if config == "py2many":
        return py2many(project), {}
    usage = Usage()
    src = "\n\n".join(f"// ===== {p}\n{t}" for p, t in project.files.items())
    msgs = [
        {"role": "system", "content": prompts.BASELINE_SYSTEM.format(crates=", ".join(ALLOWED_CRATES))},
        {"role": "user", "content": f"Language: {project.language}\n\n{src}"},
    ]
    text = await chat(msgs, usage)
    code = extract_block(text)
    if config == "compile-loop":
        sb = make_sandbox()
        await sb.start()
        try:
            for _ in range(3):
                await sb.write_files("rust", with_manifest(code), clean=True)
                r = await sb.run(["cargo", "build", "--release", "--quiet", "--offline"], "rust", timeout=settings.build_timeout_s)
                if r.ok:
                    break
                msgs += [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"It does not compile. Reply with the complete fixed file.\n\n{r.stderr[-5000:]}"},
                ]
                text = await chat(msgs, usage)
                code = extract_block(text)
        finally:
            await sb.stop()
    return with_manifest(code), {"usage": usage.to_dict()}


def py2many(project) -> dict[str, str]:
    """Runs only on the benchmark's own programs: it reads the source, it does not execute it."""
    with tempfile.TemporaryDirectory() as d:
        for p, t in project.files.items():
            (Path(d) / "in" / p).parent.mkdir(parents=True, exist_ok=True)
            (Path(d) / "in" / p).write_text(t, encoding="utf-8")
        subprocess.run(["uvx", "py2many", "--rust", "--no-strict", "--outdir", f"{d}/out", f"{d}/in"], capture_output=True, timeout=300, text=True)
        out = {f.stem: f.read_text(encoding="utf-8", errors="replace") for f in Path(d, "out").rglob("*.rs")}
    entry = DRIVER if DRIVER in out else next(iter(out), "")
    # Its output wants the crate anyhow for `fn main() -> Result<()>`. The sandbox has no network, so a stand-in with the
    # parts it uses is added: a missing crate must not count against the tool.
    toml = cargo_toml(crates_for([])).replace("[dependencies]", '[dependencies]\nanyhow = { path = "anyhow" }')
    shim = {
        "anyhow/Cargo.toml": '[package]\nname = "anyhow"\nversion = "1.0.0"\nedition = "2021"\n',
        "anyhow/src/lib.rs": "pub type Error = Box<dyn std::error::Error + Send + Sync>;\npub type Result<T, E = Error> = std::result::Result<T, E>;\n",
    }
    return {"Cargo.toml": toml, **shim, **{f"src/{'main' if n == entry else n}.rs": t for n, t in out.items()}}


async def run(config: str, repeat: int, jobs: int, only: str) -> None:
    out = HOME / "results" / ("no-model" if config == "py2many" else model_name()) / f"{config}.{repeat}.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    done = {json.loads(ln)["name"] for ln in out.read_text(encoding="utf-8").splitlines()} if out.exists() else set()
    settings.ablate = ABLATIONS.get(config, "")
    settings.unit_tests = settings.bridges = False
    settings.cache_salt = f"repeat {repeat}" if repeat > 1 else ""

    async def work(name: str, files: dict[str, str]) -> None:
        suite = json.loads((SUITES / f"{name}.json").read_text(encoding="utf-8"))
        t0 = time.monotonic()
        rust, info = await (simple if config in SIMPLE else pipeline)(config, suite)
        seconds = round(time.monotonic() - t0, 1)
        if info.get("claim") == "failed" and "LLM unavailable" in info.get("message", ""):
            raise RuntimeError(info["message"])  # an outage says nothing about the method
        row = {"name": name, **await evaluate(rust, suite), **info, "seconds": seconds, "rust": rust}
        with out.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n")
        print(f"{name:<36} {config:<13} held-out {row['passed']}/{row['total']}  claim {row.get('claim', '-')}  {seconds:.0f}s", flush=True)

    todo = [(n, f) for n, f in programs(only) if n not in done and (SUITES / f"{n}.json").exists() and (config != "py2many" or n.startswith("py"))]
    await pool(jobs, todo, work)


# ---------------------------------------------------------------- report
def wilson(k: int, n: int) -> tuple[float, float]:
    """95% interval for a share; honest for small n."""
    if not n:
        return 0.0, 0.0
    z, p = 1.96, k / n
    mid, half = p + z * z / (2 * n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return max(0.0, (mid - half) / (1 + z * z / n)), min(1.0, (mid + half) / (1 + z * z / n))


def mcnemar(b: int, c: int) -> float:
    """Exact two-sided p for paired outcomes: b programs only the first method got right, c only the second."""
    n = b + c
    return 1.0 if n == 0 else min(1.0, 2 * sum(math.comb(n, i) for i in range(min(b, c) + 1)) / 2**n)


def correct(r: dict) -> bool:
    return bool(r["compiles"] and r["passed"] == r["total"])


def loosely_correct(r: dict) -> bool:
    return bool(r["compiles"] and r["passed_loose"] == r["total"])


def mean(xs) -> float | None:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def load() -> dict[str, dict[str, dict[int, dict[str, dict]]]]:
    """model -> config -> repeat -> program -> row"""
    data: dict = {}
    for f in sorted((HOME / "results").glob("*/*.jsonl")):
        config, repeat = f.stem.rsplit(".", 1)
        rows = {r["name"]: r for r in map(json.loads, f.read_text(encoding="utf-8").splitlines())}
        data.setdefault(f.parent.name, {}).setdefault(config, {})[int(repeat)] = rows
    return data


def summary(repeats: dict[int, dict[str, dict]]) -> dict:
    rows = [r for rep in repeats.values() for r in rep.values()]
    n, k = len(rows), sum(map(correct, rows))
    low, high = wilson(k, n)
    claims = [r for r in rows if r.get("claim") == "equivalent"]
    sure = [r for r in claims if r.get("confidence") == "high"]
    mu = [r["mutation"] for r in rows if r.get("mutation") and r["mutation"]["planted"]]
    planted = sum(m["planted"] for m in mu)
    return {
        "runs": n,
        "repeats": len(repeats),
        "correct": k,
        "share": k / n if n else None,
        "ci95": [low, high],
        "correct_loose": sum(map(loosely_correct, rows)),
        "correct_normal": sum(r["compiles"] and r["normal_passed"] == r["normal_total"] for r in rows),
        "compiles": sum(r["compiles"] for r in rows),
        "test_pass_rate": mean(r["passed"] / r["total"] for r in rows),
        "claims": len(claims),
        "wrong_claims": sum(not correct(r) for r in claims),
        "high_confidence": len(sure),
        "wrong_high_confidence": sum(not correct(r) for r in sure),
        "quality": mean(r.get("quality") for r in rows),
        "seconds": mean(r["seconds"] for r in rows),
        "calls": mean((r.get("usage") or {}).get("calls", 0) + (r.get("usage") or {}).get("cached", 0) for r in rows),
        "planted": planted,
        "caught_first": sum(m["caught_first"] for m in mu),
        "caught": sum(m["caught"] for m in mu),
        "real_bugs": sum(m["real_bugs"] for m in mu),
    }


def pct(x: float | None) -> str:
    return "–" if x is None else f"{100 * x:.0f}%"


def report() -> None:
    data = load()
    result: dict = {"generated": time.strftime("%Y-%m-%d"), "models": {}}
    suites = {f.stem: json.loads(f.read_text(encoding="utf-8")) for f in sorted(SUITES.glob("*.json"))}
    n_cases = sum(len(s["cases"]) for s in suites.values())
    n_exits = sum("exit" in c for s in suites.values() for c in s["cases"])
    md = [
        "# Benchmark results",
        "",
        f"{len(suites)} open-source programs, {n_cases} held-out tests ({n_exits} of them error exits). Generated by `scripts/benchmark.py report`; "
        "the method is described in that file and in the README.",
        "",
        "**Correct** = compiles and matches the original on every held-out test, output layout and error exits included. "
        "The two columns after the interval count the programs that are right when layout, or error exits, are left out of account. **Wrong claims** = the pipeline said "
        '"equivalent", but a held-out test differs. The p value compares with `full` on the same programs (exact McNemar test, first repeat).',
    ]
    for model, configs in data.items():
        result["models"][model] = {}
        full = configs.get("full", {}).get(1, {})
        md += [
            "",
            f"## {model}",
            "",
            "| Configuration | Correct | 95% interval | Ignoring white space | Ignoring error exits | Compiles | Tests passed | Wrong claims | Quality | Model calls | Time | p vs full |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for config in (c for c in CONFIGS if c in configs):
            s = summary(configs[config])
            first = configs[config].get(1, {})
            both = [n for n in first if n in full]
            b, c = sum(correct(full[n]) and not correct(first[n]) for n in both), sum(correct(first[n]) and not correct(full[n]) for n in both)
            s |= {"only_full": b, "only_this": c, "p": mcnemar(b, c)}
            result["models"][model][config] = s
            p = "" if config == "full" or not both else f"{s['p']:.2f} ({b}:{c})"
            wrong = f"{s['wrong_claims']}/{s['claims']}" if config not in SIMPLE else "–"
            md.append(
                f"| {config} | **{s['correct']}/{s['runs']}** ({pct(s['share'])}) | {pct(s['ci95'][0])}–{pct(s['ci95'][1])} | {s['correct_loose']}/{s['runs']} | {s['correct_normal']}/{s['runs']} | "
                f"{s['compiles']}/{s['runs']} | {pct(s['test_pass_rate'])} | {wrong} | {'–' if s['quality'] is None else round(s['quality'])} | "
                f"{s['calls']:.1f} | {s['seconds']:.0f} s | {p} |"
            )
        if "full" in configs:
            s = result["models"][model]["full"]
            if s["planted"]:
                md += [
                    "",
                    f"Planted bugs (`full`): {s['planted']} planted, {s['caught_first']} ({pct(s['caught_first'] / s['planted'])}) caught by the first tests, "
                    f"{s['caught']} ({pct(s['caught'] / s['planted'])}) after tests were written for the rest. Those tests exposed a real translation bug {s['real_bugs']} times. "
                    f"Of {s['high_confidence']} results rated high confidence, {s['wrong_high_confidence']} were wrong on the held-out tests.",
                ]
            md += [
                "",
                "Fresh programs only (added after the last change to the pipeline):",
                "",
                "| Configuration | Correct | Ignoring white space |",
                "|---|---|---|",
            ]
            for config in (c for c in CONFIGS if c in configs):
                rows = [r[n] for r in configs[config].values() for n in FRESH if n in r]
                if rows:
                    md.append(f"| {config} | {sum(map(correct, rows))}/{len(rows)} | {sum(map(loosely_correct, rows))}/{len(rows)} |")
            if BEFORE in configs:
                old = configs[BEFORE][1]
                same = [full[n] for n in old if n in full]
                md += [
                    "",
                    f"The run before the fixes was stopped after {len(old)} programs: {sum(map(correct, old.values()))} correct. On the same programs `full` now has {sum(map(correct, same))} of {len(same)}.",
                ]
            shown = [c for c in ("full", "compile-loop", "oneshot") if c in configs]
            md += [
                "",
                "Held-out tests passed per program (one figure per repeat):",
                "",
                "| Program | " + " | ".join(shown) + " |",
                "|---" * (len(shown) + 1) + "|",
            ]
            for name in suites:
                cells = ["  ".join(f"{r[name]['passed']}/{r[name]['total']}" if name in r else "·" for _, r in sorted(configs[c].items())) for c in shown]
                md.append(f"| {name} | " + " | ".join(cells) + " |")
    (HOME / "RESULTS.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    result |= {"tests": n_cases, "error_exits": n_exits, "programs": {n: {"tests": len(s["cases"]), "rows": {}} for n, s in suites.items()}}
    for model, configs in data.items():
        for config, reps in configs.items():
            for name in suites:
                if got := [r[name]["passed"] for _, r in sorted(reps.items()) if name in r]:
                    result["programs"][name]["rows"].setdefault(model, {})[config] = got
    (HOME / "summary.json").write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print("\n".join(md))


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["suite", "run", "report"])
    ap.add_argument("config", nargs="?", choices=[c for c in CONFIGS if c != BEFORE], default="full")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--jobs", type=int, default=2, help="programs at the same time (also set MAX_CONCURRENT_JOBS)")
    ap.add_argument("--only", default="", help="part of a program's name")
    a = ap.parse_args()
    if a.what == "report":
        report()
    elif a.what == "suite":
        await pool(a.jobs, programs(a.only), make_suite)
    else:
        await run(a.config, a.repeat, a.jobs, a.only)


if __name__ == "__main__":
    asyncio.run(main())
