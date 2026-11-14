"""Translation items: the functions, classes and top-level statements of a unit, with their source text and the
references between them. The translator fills one item at a time, in dependency order, so each LLM call is small
and each piece is compiled on its own."""

import re
from dataclasses import asdict, dataclass, field

from tree_sitter import Node

from app.analysis.symbols import parse_tree, text

_WORD = re.compile(r"[A-Za-z_]\w*")


@dataclass
class Item:
    id: str  # unique within the unit: function name, Class, or "globals"
    kind: str  # function | class | globals | type
    file: str
    start: int  # 1-based line
    end: int
    source: str
    deps: list[str] = field(default_factory=list)  # ids of items this one references
    methods: list[str] = field(default_factory=list)  # for classes: method names

    def to_dict(self) -> dict:
        return asdict(self)


def _node_src(code: str, n: Node) -> str:
    return code.encode()[n.start_byte : n.end_byte].decode(errors="replace")


def _py_items(file: str, code: str) -> list[Item]:
    tree = parse_tree("python", code)
    items: list[Item] = []
    globals_src: list[tuple[int, int, str]] = []
    for n in tree.root_node.named_children:
        node = n
        if n.type == "decorated_definition":
            node = n.child_by_field_name("definition") or n
        if node.type == "function_definition":
            name = text(node.child_by_field_name("name"))
            items.append(Item(name, "function", file, n.start_point[0] + 1, n.end_point[0] + 1, _node_src(code, n)))
        elif node.type == "class_definition":
            name = text(node.child_by_field_name("name"))
            body = node.child_by_field_name("body")
            methods = []
            for c in body.named_children if body is not None else []:
                fn = c.child_by_field_name("definition") if c.type == "decorated_definition" else c
                if fn is not None and fn.type == "function_definition":
                    methods.append(text(fn.child_by_field_name("name")))
            items.append(Item(name, "class", file, n.start_point[0] + 1, n.end_point[0] + 1, _node_src(code, n), methods=methods))
        elif n.type in ("import_statement", "import_from_statement", "future_import_statement"):
            continue
        else:
            globals_src.append((n.start_point[0] + 1, n.end_point[0] + 1, _node_src(code, n)))
    if globals_src:
        items.append(Item("globals", "globals", file, globals_src[0][0], globals_src[-1][1], "\n\n".join(s for _, _, s in globals_src)))
    return items


def _cpp_name(n: Node) -> str:
    from app.analysis.symbols import _ident

    return _ident(n.child_by_field_name("declarator")) if n.type == "function_definition" else text(n.child_by_field_name("name"))


def _cpp_collect(code: str, file: str, root: Node, items: list[Item], misc: list[str]) -> None:
    for n in root.named_children:
        inner = n
        if n.type == "template_declaration":
            inner = next((c for c in n.named_children if c.type in ("function_definition", "class_specifier", "struct_specifier", "declaration")), n)
        if n.type == "namespace_definition":
            body = n.child_by_field_name("body")
            if body is not None:
                _cpp_collect(code, file, body, items, misc)
            continue
        if n.type in ("preproc_include", "using_declaration", "comment", "preproc_call"):
            continue
        if inner.type == "function_definition":
            name = _cpp_name(inner)
            owner = name.rsplit("::", 1)[0].split("<")[0] if "::" in name else None
            src = _node_src(code, n)
            if owner:
                existing = next((it for it in items if it.id == owner and it.kind == "class"), None)
                if existing is not None:  # out-of-class method definition: part of the class item
                    existing.source += "\n\n" + src
                    existing.end = max(existing.end, n.end_point[0] + 1)
                    existing.methods.append(name.rsplit("::", 1)[1])
                    continue
            items.append(Item(name if not owner else name.replace("::", "."), "function", file, n.start_point[0] + 1, n.end_point[0] + 1, src))
        elif inner.type in ("class_specifier", "struct_specifier") and inner.child_by_field_name("body") is not None:
            name = text(inner.child_by_field_name("name"))
            body = inner.child_by_field_name("body")
            methods = []
            for c in body.named_children if body is not None else []:
                cc = c
                if c.type == "template_declaration":
                    cc = next((x for x in c.named_children if x.type in ("function_definition", "field_declaration", "declaration")), c)
                if cc.type == "function_definition":
                    methods.append(_cpp_name(cc))
                elif cc.type in ("field_declaration", "declaration"):
                    d = cc.child_by_field_name("declarator")
                    if d is not None and "function_declarator" in {x.type for x in _descend(d)}:
                        from app.analysis.symbols import _ident

                        methods.append(_ident(d))
            items.append(Item(name, "class", file, n.start_point[0] + 1, n.end_point[0] + 1, _node_src(code, n), methods=methods))
        elif inner.type == "declaration" and n.type == "template_declaration":
            misc.append(_node_src(code, n))
        else:
            misc.append(_node_src(code, n))


def _descend(n: Node):
    stack = [n]
    while stack:
        x = stack.pop()
        yield x
        stack.extend(x.children)


def _cpp_items(file: str, code: str) -> list[Item]:
    tree = parse_tree("cpp", code)
    items: list[Item] = []
    misc: list[str] = []
    _cpp_collect(code, file, tree.root_node, items, misc)
    if misc:
        items.append(Item("globals", "globals", file, 1, 1, "\n\n".join(misc)))
    return items


def extract_items(language: str, files: dict[str, str]) -> list[Item]:
    """Items of all files of a unit, deduplicated by id (headers and sources of one C++ unit merge)."""
    out: list[Item] = []
    for path, code in files.items():
        for it in _py_items(path, code) if language == "python" else _cpp_items(path, code):
            dup = next((o for o in out if o.id == it.id), None)
            if dup is not None:  # e.g. class declared in the header, methods defined in the .cpp
                dup.source += "\n\n" + it.source
                dup.methods += [m for m in it.methods if m not in dup.methods]
                dup.file += ", " + path if path not in dup.file else ""
            else:
                out.append(it)
    ids = {it.id for it in out}
    for it in out:
        words = set(_WORD.findall(it.source))
        it.deps = [i for i in ids if i != it.id and i != "globals" and i in words]
    return out


def order_items(items: list[Item]) -> list[Item]:
    """Dependencies first (globals and types before functions); cycles broken by source order."""
    by_id = {it.id for it in items}
    done: set[str] = set()
    out: list[Item] = []
    rank = {"globals": 0, "type": 1, "class": 2, "function": 3}
    remaining = sorted(items, key=lambda it: (rank.get(it.kind, 9), it.start))
    while remaining:
        progress = False
        for it in list(remaining):
            if all(d in done or d not in by_id for d in it.deps):
                out.append(it)
                done.add(it.id)
                remaining.remove(it)
                progress = True
        if not progress:  # cycle: take the earliest
            it = remaining.pop(0)
            out.append(it)
            done.add(it.id)
    return out
