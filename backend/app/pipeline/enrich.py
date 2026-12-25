"""Phase 2 of the methodology: attach meaning to the graph before any code is written.

For every class and function: what it does today, what it becomes in Rust, the target control flow, and the tasks to build
it. The model gets the node's source and its neighbours from the graph, dependencies first, so each description can build
on the ones below it. The result is checked against the graph: unknown nodes and relationships the graph does not support
are removed. Enrichment only adds; the structural facts stay as parsed.

Re-running is safe: a node whose source, neighbours, ontology and language are unchanged keeps its entry, and an entry a
person edited is never overwritten."""

import hashlib
import json
import re
from collections.abc import Awaitable, Callable

from app.analysis.project import Project
from app.knowledge.graph import KnowledgeGraph
from app.knowledge.ontology import ontology_prompt
from app.llm.client import BudgetError, LLMError

BATCH_NODES = 10
BATCH_CHARS = 24_000
VERSION = 1

SYSTEM = (
    "You analyse legacy code before it is migrated to Rust. You are given units of a program with facts from a dependency graph. "
    "Describe only what the source and the facts show; if something is not visible, do not state it. Reply with ONLY a JSON array, "
    "one object per unit:\n"
    '{"id": "<the unit id, unchanged>",\n'
    ' "source": "<what it does, in business and technical terms, incl. edge cases and error paths; 1-4 sentences>",\n'
    ' "target": "<what it becomes in Rust: signature idea, types, ownership, errors; 1-3 sentences>",\n'
    ' "uses": ["<ids of units it depends on, only ids that appear in the facts>"],\n'
    ' "flow": [{"source_node": "<step>", "target_node": "<step>", "relationship": "<condition>"}],\n'
    ' "tasks": ["<concrete implementation step>", "..."],\n'
    ' "decision": {"question": "<a real design choice>", "options": ["...", "..."], "default": "<one of the options>"} }\n'
    "`flow` is the control flow of the Rust version, at most 12 edges, [] for straight-line code. Give 1 to 5 tasks. Include "
    "`decision` only when two target designs are both reasonable and the choice changes the code; otherwise leave it out."
)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode()).hexdigest()[:16]


def _source_of(project: Project, node: dict) -> str:
    if not node.get("file") or not node.get("line"):
        return ""
    lines = project.files[node["file"]].splitlines()
    if node["kind"] == "Class":  # its methods are units of their own: the head of the class is enough
        return "\n".join(lines[node["line"] - 1 : node["line"] + 24])
    return "\n".join(lines[node["line"] - 1 : node.get("end", node["line"])])


def _facts(g: KnowledgeGraph, node: dict) -> dict:
    nid = node["id"]
    out = {"id": nid, "kind": node["kind"], "file": f"{node.get('file')}:{node.get('line')}"}
    for label, ids in (
        ("calls", g.out(nid, "CALLS")),
        ("called_by", g.into(nid, "CALLS")),
        ("uses", g.out(nid, "USES", "INHERITS")),
        ("reads", g.out(nid, "READS")),
        ("writes", g.out(nid, "WRITES")),
        ("methods", g.out(nid, "HAS_METHOD")),
        ("fields", g.out(nid, "HAS_FIELD")),
    ):
        if ids:
            out[label] = ids[:25]
    if node.get("risks"):
        out["hazards"] = node["risks"]
    return out


def order_nodes(g: KnowledgeGraph, module_order: list[str]) -> list[dict]:
    """Dependencies first: modules in migration order, callees before callers inside a module."""
    out: list[dict] = []
    for uid in module_order:
        todo = {n["id"]: n for n in g.code_nodes(uid)}
        deps = {i: {d for d in g.out(i, "CALLS", "USES", "INHERITS", "HAS_METHOD") if d in todo and d != i} for i in todo}
        while todo:
            ready = [i for i in todo if not deps[i] & set(todo)] or [next(iter(todo))]  # a cycle: take the first
            for i in ready:
                out.append(todo.pop(i))
    return out


def fallback(g: KnowledgeGraph, node: dict, reason: str) -> dict:
    """Description from structural facts alone, used when the model gave none. Marked so nobody takes it for analysis."""
    f = _facts(g, node)
    bits = [f"{node['kind']} in {f['file']}"]
    bits += [f"{k.replace('_', ' ')} {', '.join(i.split(':', 1)[1] for i in f[k][:6])}" for k in ("calls", "called_by", "reads", "writes") if k in f]
    return {
        "source": "; ".join(bits) + ".",
        "target": "",
        "uses": g.out(node["id"], "CALLS", "USES", "INHERITS"),
        "flow": [],
        "tasks": [f"Translate {node['name']}"],
        "origin": "structure",
        "note": reason,
    }


def _text(v: object, limit: int) -> str:
    return re.sub(r"\s+", " ", v).strip()[:limit] if isinstance(v, str) else ""


def check_entry(g: KnowledgeGraph, node: dict, raw: dict) -> tuple[dict | None, list[str]]:
    """Validate one reply object against the graph. Returns (entry or None, what was removed)."""
    source, target = _text(raw.get("source"), 1500), _text(raw.get("target"), 1200)
    if not source or not target:
        return None, ["no description"]
    dropped = []
    near = g.neighbours(node["id"])
    uses = []
    for u in raw.get("uses") if isinstance(raw.get("uses"), list) else []:
        if u in near:
            uses.append(u)
        else:
            dropped.append(f"relationship to {u!s:.80} is not in the graph")
    flow = []
    for e in raw.get("flow") if isinstance(raw.get("flow"), list) else []:
        if isinstance(e, dict) and _text(e.get("source_node"), 120) and _text(e.get("target_node"), 120):
            flow.append({k: _text(e.get(k), 120) for k in ("source_node", "target_node", "relationship")})
    tasks = [t for t in (_text(x, 300) for x in raw.get("tasks") or [] if isinstance(raw.get("tasks"), list)) if t][:8]
    entry = {"source": source, "target": target, "uses": uses, "flow": flow[:20], "tasks": tasks or [f"Translate {node['name']}"], "origin": "model"}
    d = raw.get("decision")
    if isinstance(d, dict) and _text(d.get("question"), 300) and isinstance(d.get("options"), list):
        options = [o for o in (_text(x, 200) for x in d["options"]) if o][:4]
        if len(options) >= 2:
            default = _text(d.get("default"), 200)
            entry["decision"] = {"question": _text(d["question"], 300), "options": options, "default": default if default in options else options[0]}
    return entry, dropped


def _parse(text: str) -> list[dict]:
    m = re.search(r"\[.*\]", text, re.S)
    try:
        data = json.loads(m.group(0)) if m else []
    except json.JSONDecodeError:
        return []
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _batches(nodes: list[dict], project: Project) -> list[list[dict]]:
    out: list[list[dict]] = []
    size = 0
    for n in nodes:
        length = len(_source_of(project, n))
        if not out or len(out[-1]) >= BATCH_NODES or size + length > BATCH_CHARS or out[-1][-1]["module"] != n["module"]:
            out.append([])
            size = 0
        out[-1].append(n)
        size += length
    return out


async def enrich(
    project: Project,
    g: KnowledgeGraph,
    module_order: list[str],
    ask: Callable[[str, str], Awaitable[str]],
    progress: Callable[[int, int], Awaitable[None]],
    previous: dict | None = None,
    force: bool = False,
    only: set[str] | None = None,
) -> dict:
    """{"version", "nodes": {id: entry}, "stats"}. `only` limits the work to some nodes; `force` redoes unchanged ones."""
    old = (previous or {}).get("nodes", {})
    onto = ontology_prompt()
    nodes = order_nodes(g, module_order)
    done: dict[str, dict] = {}
    todo: list[dict] = []
    digests: dict[str, str] = {}
    for n in nodes:
        nid = n["id"]
        digests[nid] = _digest(str(VERSION), onto, _source_of(project, n), json.dumps(_facts(g, n), sort_keys=True))
        e = old.get(nid)
        keep = e and (e.get("origin") == "human" or (e.get("digest") == digests[nid] and e.get("origin") == "model" and not force))
        if e and only is not None and nid not in only:
            keep = True
        if keep:
            done[nid] = e
        elif only is None or nid in only:
            todo.append(n)
    dropped: list[str] = []
    failure = ""
    finished = 0
    for batch in _batches(todo, project):
        await progress(finished, len(todo))
        pending = {n["id"]: n for n in batch}
        for attempt in range(2):
            if not pending or failure:
                break
            try:
                reply = await ask(SYSTEM, _prompt(project, g, list(pending.values()), done, onto, retry=attempt > 0))
            except BudgetError:
                raise
            except LLMError as e:  # keep what exists; the migration can go on without the rest
                failure = str(e)[:200]
                break
            for raw in _parse(reply):
                node = pending.get(raw.get("id") or "")
                if node is None:
                    continue
                entry, notes = check_entry(g, node, raw)
                dropped += notes
                if entry:
                    done[node["id"]] = {**entry, "digest": digests[node["id"]]}
                    del pending[node["id"]]
        for nid, n in pending.items():
            done[nid] = {**fallback(g, n, failure or "the model gave no usable description"), "digest": digests[nid]}
        finished += len(batch)
    origins = [e.get("origin") for e in done.values()]
    return {
        "version": VERSION,
        "nodes": {n["id"]: done[n["id"]] for n in nodes if n["id"] in done},
        "stats": {
            "units": len(nodes),
            "described": origins.count("model") + origins.count("human"),
            "from_structure": origins.count("structure"),
            "reused": len(nodes) - len(todo),
            "unsupported_claims_removed": len(dropped),
            "problem": failure,
        },
    }


def _prompt(project: Project, g: KnowledgeGraph, nodes: list[dict], done: dict, onto: str, retry: bool) -> str:
    ids = {n["id"] for n in nodes}
    context = []
    for d in dict.fromkeys(d for n in nodes for d in g.out(n["id"], "CALLS", "USES", "INHERITS") if d in done and d not in ids):
        context.append(f"- {d}: {done[d]['source'][:240]}")
    parts = [onto, ""]
    if context:
        parts += ["Already analysed units these depend on:", *context[:30], ""]
    parts.append("Units to analyse:")
    for n in nodes:
        parts += ["", "facts: " + json.dumps(_facts(g, n)), "source:", "```", _source_of(project, n), "```"]
    if retry:
        parts += ["", f"Your previous reply had no valid object for these ids: {', '.join(sorted(ids))}. Return the JSON array for exactly these."]
    return "\n".join(parts)


def notes_for_module(enrichment: dict | None, g: KnowledgeGraph, module: str) -> str:
    """The enriched context for the translator: meaning, target shape and settled decisions, for one module."""
    nodes = (enrichment or {}).get("nodes", {})
    lines = []
    for n in g.code_nodes(module):
        e = nodes.get(n["id"])
        if not e or not e.get("target"):
            continue
        label = f"{n['owner']}.{n['name']}" if n.get("owner") else n["name"]
        lines.append(f"- {label}: {e['source']} Target: {e['target']}")
        if d := e.get("decision"):
            lines.append(f"  Decided: {d['question']} -> {d.get('choice') or d['default']}")
    if not lines:
        return ""
    return "Pre-migration analysis of this module (the source code wins where they disagree):\n" + "\n".join(lines)
