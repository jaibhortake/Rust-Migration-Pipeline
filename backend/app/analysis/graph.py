"""Module units, dependency edges between them, strongly connected components and a leaves-first order.

A unit is what becomes one Rust module: a Python file, or a C++ header/source pair with the same stem.
"""

import posixpath
import sys
from dataclasses import asdict, dataclass, field

from app.analysis.project import Project, is_cpp_header, is_cpp_source
from app.analysis.symbols import FileSymbols


@dataclass
class Unit:
    id: str  # also the Rust module name for non-entry units
    files: list[str]
    is_entry: bool = False
    deps: list[str] = field(default_factory=list)
    external: list[str] = field(default_factory=list)  # libraries / system headers it uses


@dataclass
class Graph:
    units: dict[str, Unit]
    order: list[list[str]]  # groups of unit ids, leaves first; a group with >1 id is a dependency cycle
    entry: str | None

    @property
    def cycles(self) -> list[list[str]]:
        return [g for g in self.order if len(g) > 1]

    def to_dict(self) -> dict:
        return {"units": {k: asdict(u) for k, u in self.units.items()}, "order": self.order, "entry": self.entry, "cycles": self.cycles}


RUST_KEYWORDS = {
    "as",
    "break",
    "const",
    "continue",
    "crate",
    "else",
    "enum",
    "extern",
    "false",
    "fn",
    "for",
    "if",
    "impl",
    "in",
    "let",
    "loop",
    "match",
    "mod",
    "move",
    "mut",
    "pub",
    "ref",
    "return",
    "self",
    "Self",
    "static",
    "struct",
    "super",
    "trait",
    "true",
    "type",
    "unsafe",
    "use",
    "where",
    "while",
    "async",
    "await",
    "dyn",
    "main",
    "std",
    "core",
    "test",
    "tests",
    "lib",
    "alloc",
    "abstract",
    "become",
    "box",
    "do",
    "final",
    "gen",
    "macro",
    "override",
    "priv",
    "try",
    "typeof",
    "unsized",
    "virtual",
    "yield",
    # modules the pipeline adds to a crate, and crates a module name would shadow
    "harness",
    "ffi",
    "itertools",
    "num_bigint",
    "num_integer",
    "num_traits",
    "pyo3",
    "regex",
    "serde",
    "serde_json",
}


def module_name(path: str) -> str:
    stem = posixpath.splitext(path)[0]
    stem = stem.removesuffix("/__init__")
    name = "".join(c if c.isascii() and c.isalnum() else "_" for c in stem.replace("/", "_")).lower().strip("_") or "module"
    if name[0].isdigit() or name in RUST_KEYWORDS:
        name = "m_" + name
    return name


def unit_names(stems: list[str]) -> dict[str, str]:
    """Rust module name for every path stem. Different files never share a name: `a/b.py` and `a_b.py` both read as
    `a_b`, and the second one would silently replace the first."""
    out: dict[str, str] = {}
    used: set[str] = set()
    for stem in sorted(stems):
        base = name = module_name(stem + ".x")
        n = 2
        while name in used:
            name, n = f"{base}_{n}", n + 1
        used.add(name)
        out[stem] = name
    return out


def _stem(path: str) -> str:
    return posixpath.splitext(path)[0]


def _mark_entry(units: dict[str, Unit], symbols: dict[str, FileSymbols]) -> None:
    """Pick the file the program starts from. Helper modules often have their own `__main__` block or read stdin, so
    the strongest evidence wins, and a module other modules import is a helper."""
    kind_of = {u.id: {symbols[f].entry_kind for f in u.files} - {""} for u in units.values()}
    for kind in ("main", "stdin", "script"):
        found = [u for u in units if kind in kind_of[u]]
        if not found:
            continue
        if len(found) > 1:
            imported = {d for u in units.values() for d in u.deps}
            found = [u for u in found if u not in imported] or found
        if len(found) > 1:
            named = [u for u in found if posixpath.basename(_stem(units[u].files[0])) in ("main", "__main__")]
            found = named if len(named) == 1 else found
        for u in found:
            units[u].is_entry = True
        return


def build_graph(project: Project, symbols: dict[str, FileSymbols]) -> Graph:
    units = _python_units(project, symbols) if project.language == "python" else _cpp_units(project, symbols)
    _mark_entry(units, symbols)
    entries = [u.id for u in units.values() if u.is_entry]
    order = _scc_order(units)
    return Graph(units, order, entries[0] if len(entries) == 1 else None)


def _python_units(project: Project, symbols: dict[str, FileSymbols]) -> dict[str, Unit]:
    by_module: dict[str, str] = {}  # dotted module -> unit id
    units: dict[str, Unit] = {}
    names = unit_names([_stem(p) for p in project.files])
    for path in project.files:
        uid = names[_stem(path)]
        units[uid] = Unit(uid, [path])
        dotted = _stem(path).replace("/", ".")
        dotted = dotted.removesuffix(".__init__")
        by_module[dotted] = uid
    flat: dict[str, str] = {}  # last name -> unit, for projects that put a sub-directory on sys.path
    for dotted, uid in sorted(by_module.items(), key=lambda kv: kv[0].count(".")):
        if dotted.split(".")[-1] not in sys.stdlib_module_names:
            flat.setdefault(dotted.split(".")[-1], uid)

    for path in project.files:
        uid = names[_stem(path)]
        pkg = posixpath.dirname(path).replace("/", ".")
        for imp in symbols[path].imports:
            mod = imp.module
            if mod.startswith("."):
                level = len(mod) - len(mod.lstrip("."))
                base = pkg.split(".") if pkg else []
                base = base[: len(base) - (level - 1)] if level > 1 else base
                rest = mod.lstrip(".")
                candidates = [".".join([*base, rest]).strip(".")] if rest else [".".join([*base, n]).strip(".") for n in imp.names]
            else:
                candidates = [mod, *(f"{mod}.{n}" for n in imp.names)]
            hit = [by_module[c] for c in candidates if c in by_module and by_module[c] != uid]
            if not hit and mod and not mod.startswith("."):  # a sibling file, then a module found by its last name
                near = by_module.get(f"{pkg}.{mod}") if pkg else None
                near = near or flat.get(mod)
                hit = [near] if near and near != uid else []
            if hit:
                for h in hit:
                    if h not in units[uid].deps:
                        units[uid].deps.append(h)
            elif mod and not mod.startswith("."):
                top = mod.split(".")[0]
                if top not in units[uid].external:
                    units[uid].external.append(top)
    return units


def _pair_headers(project: Project, symbols: dict[str, FileSymbols]) -> dict[str, str]:
    """header path -> stem of the source that implements it, for the usual `include/x.h` + `src/x.cpp` layout. The two
    must be one unit: a header alone only declares, so translating it alone would invent the implementation."""
    out: dict[str, str] = {}
    sources = [p for p in project.files if is_cpp_source(p)]
    headers = [p for p in project.files if is_cpp_header(p)]
    for h in headers:
        base = posixpath.basename(_stem(h))
        if any(_stem(s) == _stem(h) for s in sources):
            continue
        same = [s for s in sources if posixpath.basename(_stem(s)) == base]
        if len(same) != 1 or sum(posixpath.basename(_stem(x)) == base for x in headers) != 1:
            continue
        if any(posixpath.basename(i.module) == posixpath.basename(h) for i in symbols[same[0]].imports):
            out[h] = _stem(same[0])
    return out


def _cpp_units(project: Project, symbols: dict[str, FileSymbols]) -> dict[str, Unit]:
    stems: dict[str, list[str]] = {}
    home = _pair_headers(project, symbols)
    for path in project.files:
        stems.setdefault(home.get(path, _stem(path)), []).append(path)
    units: dict[str, Unit] = {}
    file_unit: dict[str, str] = {}
    names = unit_names(list(stems))
    for stem, files in stems.items():
        uid = names[stem]
        files.sort(key=lambda p: (not is_cpp_header(p), p))  # header first
        units[uid] = Unit(uid, files)
        for f in files:
            file_unit[f] = uid
    basenames: dict[str, list[str]] = {}
    for path in project.files:
        basenames.setdefault(posixpath.basename(path), []).append(path)

    for path in project.files:
        uid = file_unit[path]
        for imp in symbols[path].imports:
            target = None
            if not imp.system:
                rel = posixpath.normpath(posixpath.join(posixpath.dirname(path), imp.module))
                if rel in project.files:
                    target = rel
                elif imp.module in project.files:
                    target = imp.module
                elif len(basenames.get(posixpath.basename(imp.module), [])) == 1:
                    target = basenames[posixpath.basename(imp.module)][0]
            if target is not None:
                t = file_unit[target]
                if t != uid and t not in units[uid].deps:
                    units[uid].deps.append(t)
            elif imp.module not in units[uid].external:
                units[uid].external.append(imp.module)
    return units


def _scc_order(units: dict[str, Unit]) -> list[list[str]]:
    """Tarjan's algorithm. Emits components in reverse topological order = dependencies first."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on_stack: set[str] = set()
    stack: list[str] = []
    out: list[list[str]] = []
    counter = [0]

    def visit(v: str) -> None:
        # iterative to avoid recursion limits on large graphs
        work = [(v, iter(units[v].deps))]
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        while work:
            node, it = work[-1]
            advanced = False
            for w in it:
                if w not in units:
                    continue
                if w not in index:
                    index[w] = low[w] = counter[0]
                    counter[0] += 1
                    stack.append(w)
                    on_stack.add(w)
                    work.append((w, iter(units[w].deps)))
                    advanced = True
                    break
                if w in on_stack:
                    low[node] = min(low[node], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                comp = []
                while True:
                    w = stack.pop()
                    on_stack.discard(w)
                    comp.append(w)
                    if w == node:
                        break
                out.append(sorted(comp))

    for v in sorted(units):
        if v not in index:
            visit(v)
    # entry unit always last
    return sorted(out, key=lambda g: any(units[u].is_entry for u in g))
