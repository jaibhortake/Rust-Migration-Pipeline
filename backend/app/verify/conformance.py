"""Structural mapping review: every class and function of the source graph must have a counterpart in the Rust.

Behaviour tests cannot see a function that was silently left out when no test reaches it; this check can."""

import re

from app.knowledge.graph import KnowledgeGraph
from app.pipeline.translate import _code_only

_DEF = re.compile(r"\b(fn|struct|enum|trait|type|union)\s+(?:r#)?(\w+)|\bimpl(?:\s*<[^{]*?>)?\s+([^{;]+?)\s*(?:where\b[^{]*)?\{|#\[derive\(([^)]*)\)\]")

# special method / operator -> what may stand for it in Rust (fn name, trait or derive)
SPECIAL = {
    "__init__": {"new", "default"},
    "__post_init__": {"new"},
    "__str__": {"display", "tostring"},
    "__repr__": {"debug", "display", "repr"},
    "__eq__": {"partialeq", "eq"},
    "__ne__": {"partialeq"},
    "__hash__": {"hash"},
    "__lt__": {"partialord", "ord", "lt"},
    "__le__": {"partialord", "ord", "le"},
    "__gt__": {"partialord", "ord", "gt"},
    "__ge__": {"partialord", "ord", "ge"},
    "__len__": {"len"},
    "__iter__": {"iter", "intoiterator", "iterator", "intoiter"},
    "__next__": {"next", "iterator"},
    "__getitem__": {"index", "get"},
    "__setitem__": {"indexmut", "set", "insert"},
    "__contains__": {"contains", "containskey"},
    "__call__": {"call", "fn"},
    "__enter__": {"enter", "drop", "new"},
    "__exit__": {"exit", "drop"},
    "__del__": {"drop"},
    "__bool__": {"istruthy", "isempty"},
    "__add__": {"add"},
    "__sub__": {"sub"},
    "__mul__": {"mul"},
    "__truediv__": {"div"},
    "__neg__": {"neg"},
    "operator==": {"partialeq", "eq"},
    "operator!=": {"partialeq"},
    "operator<": {"partialord", "ord", "lt"},
    "operator>": {"partialord", "ord", "gt"},
    "operator<=": {"partialord", "ord", "le"},
    "operator>=": {"partialord", "ord", "ge"},
    "operator<=>": {"partialord", "ord", "cmp"},
    "operator+": {"add"},
    "operator-": {"sub", "neg"},
    "operator*": {"mul", "deref"},
    "operator/": {"div"},
    "operator%": {"rem"},
    "operator+=": {"addassign"},
    "operator-=": {"subassign"},
    "operator*=": {"mulassign"},
    "operator[]": {"index", "get"},
    "operator()": {"call", "eval", "apply"},
    "operator<<": {"display", "shl", "print", "write"},
    "operator>>": {"shr", "fromstr", "read", "parse"},
    "operator=": {"clone", "clonefrom", "assign"},
    "operator++": {"next", "inc", "increment"},
    "operator--": {"dec", "decrement"},
    "operator->": {"deref"},
}


def fold(name: str) -> str:
    """`readLine`, `read_line` and `ReadLine` are the same name."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def rust_names(rust: dict[str, str]) -> dict[str, tuple[set[str], set[str]]]:
    """file -> (type names, fn/trait/derive names), folded."""
    out = {}
    for path, code in rust.items():
        types: set[str] = set()
        behaviours: set[str] = set()
        for m in _DEF.finditer(_code_only(code)):
            kind, name, impl, derive = m.groups()
            if kind == "fn":
                behaviours.add(fold(name))
            elif kind:
                types.add(fold(name))
            elif impl and " for " in impl:
                behaviours.add(fold(re.sub(r"<.*", "", impl.split(" for ")[0]).split("::")[-1]))
            elif derive:
                behaviours |= {fold(d.split("::")[-1]) for d in derive.split(",")}
        out[path] = (types, behaviours)
    return out


def _found(node: dict, types: set[str], behaviours: set[str]) -> bool:
    name = node["name"]
    if node["kind"] == "Class":
        return fold(name) in types
    if name in SPECIAL:
        return bool(SPECIAL[name] & behaviours)
    if name.startswith("operator"):
        return True  # conversions and rarities: nothing reliable to compare with
    if node.get("owner") and name == node["owner"]:  # C++ constructor
        return bool({"new", "default"} & behaviours) or any(b.startswith(("new", "from", "with")) for b in behaviours)
    return fold(name) in behaviours or fold(name).removeprefix("get") in behaviours or f"get{fold(name)}" in behaviours


def review(graph: KnowledgeGraph, rust: dict[str, str], modules: dict[str, str]) -> dict:
    """modules: module id -> Rust file; only these modules are reviewed. Returns {"mapped", "total", "missing": [...], "moved": [...]}."""
    names = rust_names(rust)
    all_types = set().union(*(t for t, _ in names.values())) if names else set()
    all_beh = set().union(*(b for _, b in names.values())) if names else set()
    missing, moved, mapped, total = [], [], 0, 0
    for n in graph.code_nodes():
        if n["module"] not in modules:
            continue
        # a destructor is Drop or nothing; the entry point is `main` by construction
        if n["name"].startswith("~") or (n["name"] == "main" and not n.get("owner")) or n["name"].startswith("__") and n["name"] not in SPECIAL:
            continue
        total += 1
        home = names.get(modules.get(n["module"], ""), (set(), set()))
        info = {
            "id": n["id"],
            "kind": n["kind"],
            "name": f"{n['owner']}.{n['name']}" if n.get("owner") else n["name"],
            "file": n.get("file"),
            "line": n.get("line"),
        }
        if _found(n, *home):
            mapped += 1
        elif _found(n, all_types, all_beh):
            mapped += 1
            moved.append(info)
        else:
            missing.append(info)
    return {"mapped": mapped, "total": total, "missing": missing, "moved": moved}
