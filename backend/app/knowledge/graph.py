"""The project as a typed graph: what exists and how it is connected. Built from the syntax trees, never by a model.

Nodes   Directory, SourceFile, Module, Class, Function, Field, Library, DataFile, Stream (stdin/stdout)
Edges   CONTAINS, DEFINES, HAS_METHOD, HAS_FIELD, IMPORTS, DEPENDS_ON, INHERITS, CALLS, USES, READS, WRITES, USES_LIBRARY

An edge carries `inferred: true` when the target was matched by a unique name instead of an explicit reference
(`shape.area()` when only one class has `area`). Everything later (impact, order of work, enrichment, the check that no
unit was skipped) is a query on this graph."""

import json
import posixpath
import re
from collections import defaultdict, deque

from tree_sitter import Node

from app.analysis.project import Project
from app.analysis.symbols import _ident, _py_owner, parse_tree, text, walk
from app.knowledge.cfg import build_cfg

SCHEMA_VERSION = 1
CODE_KINDS = ("Class", "Function")
IMPACT_EDGES = {"CALLS", "USES", "INHERITS", "READS", "WRITES", "DEPENDS_ON"}


class KnowledgeGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self._seen: set[tuple[str, str, str]] = set()

    # ---- building
    def add(self, nid: str, kind: str, name: str, **props) -> str:
        if nid not in self.nodes:
            self.nodes[nid] = {"id": nid, "kind": kind, "name": name, **{k: v for k, v in props.items() if v is not None}}
        return nid

    def link(self, src: str, rel: str, dst: str, **props) -> None:
        if src in self.nodes and dst in self.nodes and (src, rel, dst) not in self._seen:
            self._seen.add((src, rel, dst))
            self.edges.append({"from": src, "rel": rel, "to": dst, **props})

    # ---- queries
    def out(self, nid: str, *rels: str) -> list[str]:
        return [e["to"] for e in self.edges if e["from"] == nid and (not rels or e["rel"] in rels)]

    def into(self, nid: str, *rels: str) -> list[str]:
        return [e["from"] for e in self.edges if e["to"] == nid and (not rels or e["rel"] in rels)]

    def neighbours(self, nid: str) -> set[str]:
        return {e["to"] for e in self.edges if e["from"] == nid} | {e["from"] for e in self.edges if e["to"] == nid}

    def impact(self, nid: str) -> list[str]:
        """Everything that can be affected when this node changes: whatever reaches it through calls and uses. A class
        is affected through its methods and fields as well."""
        back: dict[str, set[str]] = defaultdict(set)
        for e in self.edges:
            if e["rel"] in IMPACT_EDGES:
                back[e["to"]].add(e["from"])
        start = {nid, *self.out(nid, "HAS_METHOD", "HAS_FIELD")}
        seen, queue = set(start), deque(start)
        while queue:
            for p in back[queue.popleft()]:
                if p not in seen:
                    seen.add(p)
                    queue.append(p)
        return sorted(seen - start)

    def code_nodes(self, module: str | None = None) -> list[dict]:
        return [n for n in self.nodes.values() if n["kind"] in CODE_KINDS and (module is None or n["module"] == module)]

    # ---- output
    def to_dict(self) -> dict:
        return {"version": SCHEMA_VERSION, "nodes": list(self.nodes.values()), "edges": self.edges}

    @classmethod
    def from_dict(cls, d: dict) -> "KnowledgeGraph":
        g = cls()
        g.nodes = {n["id"]: n for n in d["nodes"]}
        g.edges = list(d["edges"])
        g._seen = {(e["from"], e["rel"], e["to"]) for e in g.edges}
        return g

    def to_cypher(self) -> str:
        """A script that loads the graph into Neo4j (`cypher-shell < graph.cypher`)."""

        def lit(v) -> str:
            return json.dumps(v if isinstance(v, (str, int, float, bool)) else json.dumps(v), ensure_ascii=True)

        out = ["CREATE CONSTRAINT migration_node IF NOT EXISTS FOR (n:MigrationNode) REQUIRE n.id IS UNIQUE;"]
        for n in self.nodes.values():
            props = ", ".join(f"{k}: {lit(v)}" for k, v in n.items() if k != "kind")
            out.append(f"MERGE (n:MigrationNode {{id: {lit(n['id'])}}}) SET n:{n['kind']}, n += {{{props}}};")
        for e in self.edges:
            inferred = " SET r.inferred = true" if e.get("inferred") else ""
            out.append(f"MATCH (a:MigrationNode {{id: {lit(e['from'])}}}), (b:MigrationNode {{id: {lit(e['to'])}}}) MERGE (a)-[r:{e['rel']}]->(b){inferred};")
        return "\n".join(out) + "\n"


# ------------------------------------------------------------------ construction


class _Def:
    """A function or method body found in a file."""

    def __init__(self, nid: str, node: Node, module: str, owner: str | None):
        self.nid, self.node, self.module, self.owner = nid, node, module, owner


def build_knowledge_graph(project: Project, assessment: dict) -> KnowledgeGraph:
    g = KnowledgeGraph()
    lang = project.language
    units = assessment["graph"]["units"]
    unit_of = {f: uid for uid, u in units.items() for f in u["files"]}
    risks: dict[tuple[str, int], list[str]] = defaultdict(list)
    for r in assessment.get("risks", []):
        risks[(r["file"], r["line"])].append(r["rule"])

    g.add("dir:.", "Directory", ".")
    for path in project.files:
        parent = "dir:."
        parts = posixpath.dirname(path).split("/") if posixpath.dirname(path) else []
        for i in range(len(parts)):
            d = "/".join(parts[: i + 1])
            g.add(f"dir:{d}", "Directory", parts[i], path=d)
            g.link(parent, "CONTAINS", f"dir:{d}")
            parent = f"dir:{d}"
        g.add(f"file:{path}", "SourceFile", posixpath.basename(path), path=path, loc=assessment["symbols"][path]["loc"])
        g.link(parent, "CONTAINS", f"file:{path}")
    for uid, u in units.items():
        g.add(f"module:{uid}", "Module", uid, module=uid, files=u["files"], is_entry=u["is_entry"])
        for f in u["files"]:
            g.link(f"file:{f}", "DEFINES", f"module:{uid}")
        for lib in u.get("external", []):
            g.add(f"lib:{lib}", "Library", lib)
            g.link(f"module:{uid}", "USES_LIBRARY", f"lib:{lib}")
    for uid, u in units.items():
        for d in u["deps"]:
            g.link(f"module:{uid}", "DEPENDS_ON", f"module:{d}")

    trees = {p: parse_tree(lang, t) for p, t in project.files.items()}
    classes: dict[str, list[str]] = defaultdict(list)  # class name -> node ids
    for path, sym in assessment["symbols"].items():
        uid = unit_of[path]
        for c in sym["classes"]:
            nid = g.add(f"class:{uid}.{c['name']}", "Class", c["name"], module=uid, file=path, line=c["line"], abstract=c["is_abstract"] or None)
            g.link(f"module:{uid}", "DEFINES", nid)
            if nid not in classes[c["name"]]:
                classes[c["name"]].append(nid)
            for f in c["fields"]:
                g.add(f"field:{uid}.{c['name']}.{f}", "Field", f, module=uid, owner=c["name"])
                g.link(nid, "HAS_FIELD", f"field:{uid}.{c['name']}.{f}")
    defs: list[_Def] = []
    for path, tree in trees.items():
        defs += _definitions(g, lang, path, tree.root_node, unit_of[path], classes, risks)
    for path, sym in assessment["symbols"].items():  # methods that are only declared (pure virtual, abstract)
        uid = unit_of[path]
        for c in sym["classes"]:
            for m in c["methods"]:
                nid = f"fn:{uid}.{c['name']}.{m['name']}"
                if nid not in g.nodes:
                    g.add(nid, "Function", m["name"], module=uid, owner=c["name"], file=path, line=m["line"], loc=1, declared_only=True)
                    g.link(f"class:{uid}.{c['name']}", "HAS_METHOD", nid)
            for b in c["bases"]:
                for target in _pick(classes.get(b.split(".")[-1].split("::")[-1], []), uid, units):
                    g.link(f"class:{uid}.{c['name']}", "INHERITS", target)
    if lang == "python":
        for path, tree in trees.items():  # top-level statements run when the module is loaded
            uid = unit_of[path]
            for n in tree.root_node.named_children:
                if n.type not in ("function_definition", "class_definition", "decorated_definition"):
                    defs.append(_Def(f"module:{uid}", n, uid, None))
    _connect(g, lang, defs, classes, units)
    return g


def _pick(ids: list[str], module: str, units: dict) -> list[str]:
    """Same module first, then a module it depends on, then a unique match anywhere."""
    for scope in ({module}, set(units[module]["deps"])):
        hit = [i for i in ids if i.split(":", 1)[1].split(".")[0] in scope]
        if hit:
            return hit[:1]
    return ids if len(ids) == 1 else []


def _definitions(g: KnowledgeGraph, lang: str, path: str, root: Node, uid: str, classes: dict, risks: dict) -> list[_Def]:
    out: list[_Def] = []
    for n in walk(root):
        if n.type != "function_definition":
            continue
        if lang == "python":
            name, owner = text(n.child_by_field_name("name")), _py_owner(n)
            p = n.parent
            while p is not None and p.type not in ("function_definition", "class_definition", "module"):
                p = p.parent
            if p is not None and p.type == "function_definition":
                continue  # a nested function is part of the one around it
        else:
            name = _ident(n.child_by_field_name("declarator"))
            owner = None
            if "::" in name:
                scope, name = name.rsplit("::", 1)
                last = scope.split("<")[0].split("::")[-1]
                owner = last if last in classes else None  # otherwise a namespace
            else:
                p = n.parent
                while p is not None and p.type not in ("class_specifier", "struct_specifier", "translation_unit"):
                    p = p.parent
                if p is not None and p.type != "translation_unit":
                    owner = text(p.child_by_field_name("name")) or None
        if not name:
            continue
        module = uid
        if owner and f"class:{uid}.{owner}" not in g.nodes and len(classes.get(owner, [])) == 1:
            module = classes[owner][0].split(":", 1)[1].split(".")[0]
        nid = f"fn:{module}.{owner}.{name}" if owner else f"fn:{module}.{name}"
        start, end = n.start_point[0] + 1, n.end_point[0] + 1
        found = sorted({r for ln in range(start, end + 1) for r in risks.get((path, ln), [])})
        if nid in g.nodes:  # an overload
            g.nodes[nid]["overloads"] = g.nodes[nid].get("overloads", 1) + 1
            g.nodes[nid]["risks"] = sorted({*g.nodes[nid].get("risks", []), *found})
        else:
            body = n.child_by_field_name("body")
            g.add(nid, "Function", name, module=module, owner=owner, file=path, line=start, end=end, loc=end - start + 1, risks=found, cfg=build_cfg(body))
            g.link(f"class:{module}.{owner}" if owner else f"module:{module}", "HAS_METHOD" if owner else "DEFINES", nid)
        out.append(_Def(nid, n, module, owner))
    return out


_OPEN_PY = re.compile(r"""^(?:io\.|codecs\.)?open\(\s*[rbuf]*(['"])(?P<name>[^'"]+)\1(?:\s*,\s*(?:mode\s*=\s*)?(['"])(?P<mode>[^'"]+)\3)?""")
_OPEN_CPP = re.compile(r"""\b(?P<fn>ifstream|ofstream|fstream|fopen)\b[^;"]*"(?P<name>[^"]+)"(?:\s*,\s*"(?P<mode>[^"]+)")?""")


def _connect(g: KnowledgeGraph, lang: str, defs: list[_Def], classes: dict, units: dict) -> None:
    funcs: dict[str, list[str]] = defaultdict(list)
    methods: dict[str, list[str]] = defaultdict(list)
    for n in g.nodes.values():
        if n["kind"] == "Function":
            (methods if n.get("owner") else funcs)[n["name"]].append(n["id"])

    def stream(src: str, rel: str, name: str) -> None:
        g.add(f"io:{name}", "Stream", name)
        g.link(src, rel, f"io:{name}")

    def data(src: str, rel: str, name: str) -> None:
        g.add(f"data:{name}", "DataFile", name)
        g.link(src, rel, f"data:{name}")

    def member(d: _Def, name: str) -> str | None:
        """A method or field of the class around `d`, or of one of its bases."""
        todo, seen = ([f"class:{d.module}.{d.owner}"] if d.owner else []), set()
        while todo:
            c = todo.pop(0)
            if c in seen:
                continue
            seen.add(c)
            for kind in ("fn", "field"):
                if (nid := f"{kind}:{c.split(':', 1)[1]}.{name}") in g.nodes:
                    return nid
            todo += g.out(c, "INHERITS")
        return None

    for d in defs:
        body = text(d.node)
        for n in walk(d.node):
            if n.type in ("call", "call_expression"):
                f = n.child_by_field_name("function")
                full = text(f)
                name = re.split(r"\.|->|::", full.split("<")[0])[-1].strip()
                receiver = re.split(r"\.|->", full)[0].strip() if re.search(r"\.|->", full) else ""
                if lang == "python":
                    if (m := _OPEN_PY.match(text(n))) is not None:
                        writes = any(c in (m["mode"] or "r") for c in "wax+")
                        data(d.nid, "WRITES" if writes else "READS", m["name"])
                    if full in ("input", "sys.stdin.read", "sys.stdin.readline", "sys.stdin.readlines"):
                        stream(d.nid, "READS", "stdin")
                    elif full in ("print", "sys.stdout.write"):
                        stream(d.nid, "WRITES", "stdout")
                target, inferred = None, False
                if receiver in ("self", "this", "cls") or (not receiver and d.owner and lang == "cpp"):
                    target = member(d, name)
                if target is None and not receiver:
                    target = next(iter(_pick(funcs.get(name, []), d.module, units)), None)
                if target is None and receiver and receiver not in ("self", "this", "cls"):
                    in_module = [i for i in funcs.get(name, []) if i.split(":", 1)[1].split(".")[0] == receiver]
                    if in_module:
                        target = in_module[0]
                    elif receiver not in ("super()", "std") and len(methods.get(name, [])) == 1:
                        target, inferred = methods[name][0], True
                    elif base := _common_base(g, methods.get(name, [])):
                        target, inferred = base, True
                if target is not None and target != d.nid:
                    g.link(d.nid, "CALLS", target, **({"inferred": True} if inferred else {}))
            elif n.type in ("identifier", "type_identifier") and text(n) in classes:
                for c in _pick(classes[text(n)], d.module, units):
                    if not d.owner or c != f"class:{d.module}.{d.owner}":
                        g.link(d.nid, "USES", c)
            elif n.type in ("attribute", "field_expression") or (lang == "cpp" and n.type == "identifier" and d.owner):
                obj = text(n.child_by_field_name("object") or n.child_by_field_name("argument")) if n.type != "identifier" else "this"
                if obj in ("self", "this"):
                    nid = member(d, text(n.child_by_field_name("attribute") or n.child_by_field_name("field")) if n.type != "identifier" else text(n))
                    if nid and nid.startswith("field:"):
                        g.link(d.nid, "WRITES" if _is_written(n) else "READS", nid)
        if lang == "cpp":
            for m in _OPEN_CPP.finditer(body):
                writes = m["fn"] == "ofstream" or any(c in (m["mode"] or "r") for c in "wa+")
                data(d.nid, "WRITES" if writes else "READS", m["name"])
            if re.search(r"\bcin\b|\bscanf\s*\(|\bgetchar\s*\(", body):
                stream(d.nid, "READS", "stdin")
            if re.search(r"\bcout\b|\bprintf\s*\(|\bputs\s*\(", body):
                stream(d.nid, "WRITES", "stdout")


def _common_base(g: KnowledgeGraph, ids: list[str]) -> str | None:
    """Virtual dispatch: the declaration in the class all the other candidates derive from."""
    cls = {i: "class:" + i.split(":", 1)[1].rsplit(".", 1)[0] for i in ids}
    for i in ids:
        if len(ids) > 1 and all(j == i or cls[i] in g.out(cls[j], "INHERITS") for j in ids):
            return i
    return None


def _is_written(n: Node) -> bool:
    p = n.parent
    while p is not None and p.type in ("subscript", "subscript_expression") and p.child(0) is not None and p.child(0).id == n.id:
        n, p = p, p.parent  # `self.items[k] = v` changes items
    if p is None:
        return False
    if p.type in ("assignment", "augmented_assignment", "assignment_expression"):
        left = p.child_by_field_name("left")
        return left is not None and left.id == n.id
    return p.type == "update_expression"
