"""Pre-migration assessment: runs without an LLM, so it is instant and free."""

import re

from app.analysis.graph import build_graph
from app.analysis.manifest import import_name
from app.analysis.project import Project, is_cpp_header
from app.analysis.risks import SEVERITY_WEIGHT, find_risks
from app.analysis.symbols import FileSymbols, extract
from app.config import settings
from app.mapping.classes import map_classes
from app.mapping.libraries import map_libraries
from app.mapping.types import _strip_comments, map_types

MANUAL_LOC_PER_HOUR = 30  # rough industry figure for careful manual porting incl. tests


def looks_like_source(language: str, code: str) -> bool:
    """Cheap sanity check that a file with syntax errors was at least meant to be code."""
    if language == "cpp":
        return ";" in code and "{" in code
    return bool(re.search(r"^\s*(def|class|import|from|for|while|if|print)\b|\w\s*=\s*\S", code, re.M))


INPUT_RE = {
    "cpp": {
        "stdin": re.compile(
            r"\b(cin|wcin|stdin)\b|\b(scanf|scanf_s|getline|gets|gets_s|getchar\w*|_?getch)\s*\(|/dev/stdin|\bSTDIN_FILENO\b|\bread\s*\(\s*0\b"
        ),
        "args": re.compile(r"\bargv\b|\bgetopt(_long)?\s*\("),
        "files": re.compile(r"\b[io]?fstream\b|\bf(re)?open\s*\(|\bfilesystem\b"),
    },
    "python": {
        "stdin": re.compile(r"\binput\s*\(|\bstdin\b|\bfileinput\b|\bopen\s*\(\s*0\b|/dev/stdin|\bos\.read\s*\(\s*0\b"),
        "args": re.compile(r"\bargv\b|\b(argparse|optparse|getopt|click|typer|fire)\b"),
        "files": re.compile(r"(?<![\w.])open\s*\((?!\s*0\b)|\bpathlib\b|\bPath\s*\(|\bos\.(listdir|scandir|walk|remove|rename|mkdir|makedirs|path\.exists)\b"),
    },
}
_MAIN_SIGNATURE = re.compile(r"\bmain\s*\([^)]*\)")


def input_channels(language: str, files: dict[str, str]) -> dict[str, bool]:
    """How the program receives input: stdin, command-line arguments, files. Comments are ignored."""
    code = "\n".join(_strip_comments(language, t) for t in files.values())
    if language == "cpp":
        code = _MAIN_SIGNATURE.sub("main()", code)  # declaring argv is not using it
    return {k: bool(rx.search(code)) for k, rx in INPUT_RE[language].items()}


def reads_stdin(language: str, files: dict[str, str]) -> bool:
    return input_channels(language, files)["stdin"]


def _manifest_summary(m: dict) -> dict:
    out: dict = {}
    if m.get("ignored_sources"):
        out["ignored_sources"] = m["ignored_sources"]
    if "requirements" in m:
        out["requirements"] = m["requirements"]
    if "cmake" in m:
        c = m["cmake"]
        out["cmake"] = {
            "std": c.get("std"),
            "selected_target": c.get("selected_target"),
            "targets": list(c.get("targets", {})),
            "include_dirs": c.get("include_dirs", []),
            "packages": c.get("packages", []),
        }
    return out


def analyze(project: Project) -> tuple[dict, dict]:
    """Returns (assessment, suggested mappings)."""
    symbols: dict[str, FileSymbols] = {p: extract(project.language, p, t) for p, t in project.files.items()}
    graph = build_graph(project, symbols)
    risks = {p: find_risks(project.language, p, t, symbols[p]) for p, t in project.files.items()}
    all_risks = [r for rs in risks.values() for r in rs]
    classes = [c for s in symbols.values() for c in s.classes]

    units = []
    for uid, u in graph.units.items():
        loc = sum(symbols[f].loc for f in u.files)
        cx = sum(symbols[f].complexity for f in u.files)
        rscore = sum(SEVERITY_WEIGHT[r.severity] for f in u.files for r in risks[f])
        ncls = sum(len(symbols[f].classes) for f in u.files)
        difficulty = min(100, round(loc / 4 + cx * 1.2 + rscore * 2.5 + ncls * 4))
        hours = loc / MANUAL_LOC_PER_HOUR * (1 + rscore / 25)
        units.append(
            {
                "id": uid,
                "files": u.files,
                "is_entry": u.is_entry,
                "deps": u.deps,
                "external": u.external,
                "loc": loc,
                "complexity": cx,
                "classes": ncls,
                "functions": sum(len(symbols[f].functions) for f in u.files),
                "risk_score": rscore,
                "difficulty": difficulty,
                "manual_hours": round(hours, 1),
            }
        )

    used: dict[str, list[str]] = {}  # external library -> files importing it
    for u in graph.units.values():
        for ext in u.external:
            files = used.setdefault(ext, [])
            for f in u.files:
                if f not in files and any(i.module == ext or i.module.split(".")[0] == ext for i in symbols[f].imports):
                    files.append(f)
    declared: list[str] = []
    if project.language == "python":
        for pkg in project.manifest.get("requirements", []):
            imp = import_name(pkg)
            if any(imp.lower() == k.split(".")[0].lower() for k in used):
                continue  # already mapped from an actual import
            used[imp] = []
            declared.append(pkg)
    big_ints = any(r.rule == "big-int" for r in all_risks)
    libs = map_libraries(project.language, used, big_ints)
    for lib in libs:
        if lib.source in declared or any(import_name(d) == lib.source for d in declared):
            lib.note = ("declared in requirements.txt but not imported by the code. " + lib.note).strip()
    types = [t.to_dict() for t in map_types(project.language, project.files)]
    if any(r.rule == "dict-order" for r in all_risks):
        for t in types:
            if t["source"] == "dict":
                t["target"] = "insertion-ordered map: Vec<(K, V)> plus HashMap<K, usize> index"
                t["note"] = "Iteration order reaches the output (dict-order risk); a plain HashMap would reorder it."
    mappings = {
        "types": types,
        "libraries": [m.to_dict() for m in libs],
        "classes": [c.to_dict() for c in map_classes(project.language, classes)],
    }

    syntax = {p: s.syntax_errors for p, s in symbols.items() if s.syntax_errors}
    # The C++ grammar does not know every valid declaration (`T **a = x, **b = y;`). The compiler has the last word there.
    doubtful = {p: ls for p, ls in syntax.items() if project.language == "cpp" and looks_like_source("cpp", project.files[p])}
    syntax = {p: ls for p, ls in syntax.items() if p not in doubtful}
    blockers = []
    if syntax:
        blockers.append("Syntax errors: " + ", ".join(f"{p} line {ls[0]}" for p, ls in syntax.items()))
        text_like = [p for p in syntax if not looks_like_source(project.language, project.files[p])]
        if text_like:
            blockers.append(
                f"{', '.join(text_like)} does not look like {'C++' if project.language == 'cpp' else 'Python'} source code. "
                "It may be a program's output or plain text: upload the source file instead."
            )
    elif not any(s.functions or s.classes or s.has_calls for s in symbols.values()):
        blockers.append("No functions or classes found: there is no code to migrate.")
    entries = [u for u in graph.units.values() if u.is_entry]
    if len(entries) > 1:
        blockers.append("More than one entry point: " + ", ".join(u.id for u in entries))
    for u in graph.units.values():
        size = sum(len(project.files[f]) for f in u.files)
        if size > settings.max_unit_chars:
            blockers.append(
                f"Module {u.id} is too large to translate in one piece ({size} > {settings.max_unit_chars} characters): split it into smaller files"
            )
    # A single file with one function or class gets a main program written around it. Anything bigger without an entry point
    # is a library: it stays as it is and a separate driver calls it. (A lone .cpp has no header a driver could include.)
    definitions = sum(len(s.functions) + len(s.classes) for s in symbols.values())
    callable_from_outside = project.language == "python" or any(is_cpp_header(f) for f in project.files)
    library = not entries and not blockers and (len(project.files) > 1 or (definitions > 2 and callable_from_outside))
    warnings = []
    if doubtful:
        where = ", ".join(f"{p} line {ls[0]}" for p, ls in doubtful.items())
        warnings.append(
            f"Part of the code could not be analysed ({where}). If it does not compile, the migration stops there; otherwise it is translated as usual."
        )
    ignored = project.manifest.get("ignored_sources") or []
    if ignored:
        more = f" and {len(ignored) - 8} more" if len(ignored) > 8 else ""
        warnings.append(f"Not migrated, because only C++ and Python are supported: {', '.join(ignored[:8])}{more}. The rest of the project may depend on them.")
    channels = input_channels(project.language, project.files)
    unsupported = [m.source for m in libs if m.kind == "unsupported"]

    sev = {s: sum(1 for r in all_risks if r.severity == s) for s in ("high", "medium", "low")}
    total_loc = project.loc
    hours = round(sum(u["manual_hours"] for u in units), 1)
    mapped = sum(1 for m in libs if m.kind in ("std", "crate"))
    if blockers:
        readiness, verdict = "blocked", "Fix the blockers before migrating."
    elif unsupported or sev["high"] >= 3:
        readiness, verdict = "hard", "Migratable, but expect manual work on the flagged constructs."
    elif sev["high"] or sev["medium"] >= 4:
        readiness, verdict = "moderate", "Good candidate; review the flagged constructs in the report."
    else:
        readiness, verdict = "easy", "Straightforward migration."

    assessment = {
        "language": project.language,
        "summary": {
            "files": len(project.files),
            "loc": total_loc,
            "units": len(units),
            "classes": len(classes),
            "functions": sum(len(s.functions) for s in symbols.values()),
            "risks": sev,
            "manual_hours": hours,
            "library_coverage": round(mapped / len(libs), 2) if libs else 1.0,
            "readiness": readiness,
            "verdict": verdict,
            "blockers": blockers,
            "unsupported": unsupported,
            "single_function": len(project.files) == 1 and not entries and not blockers and not library,
            "library": library,
            "warnings": warnings,
            "reads_stdin": channels["stdin"],
            "reads_args": channels["args"],
            "uses_files": channels["files"],
            "manifest": _manifest_summary(project.manifest),
        },
        "graph": graph.to_dict(),
        "units": units,
        "risks": sorted((r.to_dict() for r in all_risks), key=lambda r: (-SEVERITY_WEIGHT[r["severity"]], r["file"], r["line"])),
        "symbols": {p: s.to_dict() for p, s in symbols.items()},
    }
    return assessment, mappings
