"""MIGRATION_REPORT.md included in the download."""


def _pct(x) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


STATUS_TEXT = {
    "equivalent": "Behaviourally equivalent on all recorded tests",
    "partial": "Compiles; some recorded tests still differ",
    "compile_failed": "Did not compile",
    "failed": "Failed",
    "cancelled": "Stopped by the user",
}


def report_markdown(name: str, project: dict, res: dict, signoff: dict | None = None) -> str:
    ev = res.get("evidence", {})
    q = res.get("quality") or {}
    a = (project.get("assessment") or {}).get("summary", {})
    lines = [
        f"# Migration report: {name}",
        "",
        f"**Result:** {STATUS_TEXT.get(res.get('status'), res.get('status'))}  ",
        f"**Confidence:** {res.get('confidence', 'none')}  ",
        f"**Sandbox:** {res.get('sandbox', '?')}, **time:** {res.get('seconds', 0)} s",
        "",
        f"## {(res.get('explanation') or {}).get('title', 'Summary')}",
        (res.get("explanation") or {}).get("detail", ""),
        *[f"- {step}" for step in (res.get("explanation") or {}).get("next_steps", [])],
        "",
        '## What "equivalent" means here',
        "The Rust program produces the same standard output (and the same files, for a program that writes files) as the "
        "original on every recorded input. This run: "
        f"({ev.get('tests_passed', 0)}/{ev.get('tests_total', 0)} matching). This is test-based behavioural evidence, not a "
        "proof of equivalence: behaviour on inputs that were not tested, and on lines the tests never executed, is "
        "unverified. The coverage below says how much of the original those inputs exercised.",
        "",
        "## Evidence",
        f"- Line coverage of the original: {_pct(ev.get('line_coverage'))}",
        f"- Branch coverage of the original: {_pct(ev.get('branch_coverage'))}",
        f"- Inputs by origin: {ev.get('inputs_by_origin', {})}",
        f"- Matches that needed float tolerance (1e-9 relative): {ev.get('numeric_matches', 0)}",
        f"- Matches that differ only in trailing whitespace: {ev.get('whitespace_matches', 0)}",
        f"- Non-deterministic inputs dropped: {ev.get('flaky_dropped', 0)}",
        f"- Error exits compared (exit status and message; for an unhandled error, that the Rust fails too): {ev.get('error_exits', 0)}",
        f"- Inputs set aside because the original hung, was killed or printed too much: {ev.get('rejected', 0)}",
    ]
    if res.get("unfinished"):
        lines.append(f"- **{res['unfinished']} function bodies are unfinished** (`todo!()`); they panic when called.")
    if res.get("library"):
        lines.append(
            "- The original is a library. It was run through a generated driver (`original/migrator_driver.*`, `src/main.rs`) that calls "
            "its functions; `src/lib.rs` is the crate to use from other code."
        )
    if warnings := a.get("warnings"):
        lines += ["", "## Not covered by this migration", *[f"- {w}" for w in warnings]]
    if mu := res.get("mutation"):
        lines += [
            "",
            "## How good are the tests?",
            f"{mu['planted']} bugs were planted in the finished Rust, one at a time. The recorded tests caught {mu['caught_first']} of them; "
            f"after {mu['added_tests']} extra tests were written for the others, {mu['caught']}.",
        ]
        if mu["real_bugs"]:
            lines.append(f"These extra tests also exposed a real bug in the translation {mu['real_bugs']} time(s); it was sent back for repair.")
        if mu["missed"]:
            lines += ["Planted bugs that no test noticed (some cannot change any output; check the others by hand):", ""]
            lines += [f"- {m['path']}:{m['line']} {m['kind']}: `{m['was']}` → `{m['now']}`" for m in mu["missed"]]
    if cf := res.get("conformance"):
        lines += [
            "",
            "## Structural mapping review",
            f"{cf['mapped']} of {cf['total']} classes and functions of the original have a counterpart in the Rust.",
            *[f"- MISSING: {m['kind']} {m['name']} ({m['file']}:{m['line']})" for m in cf["missing"]],
        ]
        if cf["moved"]:
            lines.append(f"- In another file than expected: {', '.join(m['name'] for m in cf['moved'][:20])}")
    if ev.get("no_input"):
        lines.append("- The program reads no input, so its behaviour is a single deterministic run (compared once).")
    unc = ev.get("uncovered") or {}
    if unc:
        lines.append("- Never-executed lines (review by hand): " + "; ".join(f"{f}: {', '.join(map(str, ls[:20]))}" for f, ls in unc.items()))
    if q:
        lines += [
            "",
            "## Code quality",
            f"- Score: {q.get('score')}/100",
            f"- unsafe blocks: {q.get('unsafe')}, unwrap/expect: {q.get('unwraps')}, clone(): {q.get('clones')}",
            f"- Clippy warnings: {q.get('clippy_warnings')} {q.get('clippy_by_lint', {})}",
            f"- Clippy refinement accepted: {res.get('attempts', {}).get('refine_accepted')}",
        ]
    if a:
        lines += [
            "",
            "## Pre-migration assessment",
            f"- {a.get('files')} files, {a.get('loc')} lines, {a.get('classes')} classes, readiness: {a.get('readiness')}",
            f"- Risks: {a.get('risks')}",
            f"- Manual effort estimate: {a.get('manual_hours')} hours",
        ]
    ct = res.get("contract") or {}
    if ct.get("rows"):
        lines += [
            "",
            f"## Migration contract: followed {ct['followed']}/{ct['total']} decisions",
            "| kind | name | expected | followed | where |",
            "|---|---|---|---|---|",
        ]
        lines += [
            f"| {r['kind']} | {r['name']} | {r['expected']} | {'yes' if r['followed'] else 'NO'} | {r.get('where') or r.get('detail') or ''} |"
            for r in ct["rows"]
        ]
    ub = res.get("ub") or {}
    if ub.get("inputs"):
        lines += [
            "",
            "## Undefined behaviour in the ORIGINAL program",
            f"{ub['inputs']} generated input(s) made the original program (built with AddressSanitizer + UBSan) hit undefined "
            "behaviour. They were set aside: no translation can be judged against them, and the original code should be fixed.",
            *[f"- `{e['report']}`" for e in ub.get("examples", [])],
        ]
    if res.get("items"):
        lines += ["", "## Per-item translation (function / class level)", "| module | item | kind | status | repairs |", "|---|---|---|---|---|"]
        for unit, its in res["items"].items():
            lines += [f"| {unit} | {i['id']} | {i['kind']} | {i['status']} | {i['fixes']} |" for i in its]
    if res.get("attempts", {}).get("auto_fixes"):
        lines.append(f"- {res['attempts']['auto_fixes']} compile error(s) were fixed from rustc's own suggestions, without the LLM.")
    if res.get("bridges"):
        lines += [
            "",
            "## Incremental-migration bridges",
            "Modules that can be swapped into the ORIGINAL program one at a time (see `bridges/<module>/`):",
            "| module | verdict | tests through the bridge |",
            "|---|---|---|",
        ]
        lines += [f"| {b['unit']} | {b['status']} | {b.get('tests_passed', '-')}/{b.get('tests_total', '-')} |" for b in res["bridges"]]
    mods = res.get("modules") or []
    if mods:
        lines += ["", "## Modules (in migration order)", "| module | source | rust | status | compile fixes |", "|---|---|---|---|---|"]
        lines += [f"| {m['id']} | {', '.join(m['files'])} | {m['rust']} | {m['status']} | {m['fixes']} |" for m in mods]
    risks = (project.get("assessment") or {}).get("risks", [])
    if risks:
        lines += ["", "## Risks flagged before migration (check these in review)"]
        lines += [f"- [{r['severity']}] {r['file']}:{r['line']} {r['title']}: {r['strategy']}" for r in risks[:40]]
    if res.get("failures"):
        lines += ["", "## Remaining differences"]
        for f in res["failures"]:
            lines += ["```", "input:", f.get("minimized") or f["stdin"], "expected:", f["expected"], "actual:", f["actual"], "```"]
    lines += [
        "",
        "## Regression tests",
        "`tests/cases/` holds the recorded inputs and the original's outputs; `cargo test` replays them.",
        "",
        "## Sign-off",
        f"{signoff['decision'].capitalize()} by {signoff['reviewer']} on {signoff['date']}. {signoff['note']}".strip() if signoff else "Not signed off yet.",
    ]
    return "\n".join(lines) + "\n"
