"""Graph, ontology, skills, enrichment, plan and the structural mapping review."""

import csv
import io
import json

import pytest
from conftest import load_dir

from app.analysis.assess import analyze
from app.analysis.project import build_project
from app.knowledge.graph import KnowledgeGraph, build_knowledge_graph
from app.knowledge.ontology import KnowledgeError, load_ontology, load_skills, parse_ontology, parse_skill, select_skills
from app.llm.client import LLMError
from app.pipeline.enrich import SYSTEM, enrich, notes_for_module, order_nodes
from app.pipeline.plan import build_plan, plan_csv, plan_markdown
from app.verify.conformance import review

SRC = {
    "store.py": "class Store:\n    def __init__(self):\n        self.items = {}\n\n    def put(self, k, v):\n        self.items[k] = v // 2\n\n"
    "    def total(self):\n        return sum(self.items.values())\n",
    "main.py": "from store import Store\n\n\ndef load(s, line):\n    k, v = line.split()\n    s.put(k, int(v))\n\n\ndef main():\n    s = Store()\n"
    "    load(s, input())\n    print(s.total())\n\n\nif __name__ == '__main__':\n    main()\n",
}


@pytest.fixture
def ctx():
    project = build_project(SRC)
    a, mappings = analyze(project)
    return project, a, build_knowledge_graph(project, a), mappings


def test_graph_has_calls_fields_and_streams(ctx):
    _, _, g, _ = ctx
    assert "fn:store.Store.put" in g.out("fn:m_main.load", "CALLS")
    assert "field:store.Store.items" in g.out("fn:store.Store.total", "READS")
    assert "field:store.Store.items" in g.out("fn:store.Store.put", "WRITES")
    assert "io:stdout" in g.out("fn:m_main.main", "WRITES")
    assert "module:store" in g.out("module:m_main", "DEPENDS_ON")


def test_impact_follows_callers_transitively(ctx):
    _, _, g, _ = ctx
    hit = g.impact("fn:store.Store.put")
    assert "fn:m_main.load" in hit and "fn:m_main.main" in hit and "fn:store.Store.total" not in hit


def test_graph_round_trips_and_exports_cypher(ctx):
    _, _, g, _ = ctx
    again = KnowledgeGraph.from_dict(json.loads(json.dumps(g.to_dict())))
    assert again.to_dict() == g.to_dict()
    script = g.to_cypher()
    assert script.count("MERGE (n:MigrationNode") == len(g.nodes) and "-[r:CALLS]->" in script
    assert all(line.endswith(";") for line in script.splitlines())


def test_virtual_calls_point_at_the_base_class():
    project = build_project(load_dir("cpp_shapes"))
    a, _ = analyze(project)
    g = build_knowledge_graph(project, a)
    assert any(e["rel"] == "INHERITS" for e in g.edges)
    assert any(e["rel"] == "CALLS" and e.get("inferred") and ".Shape." in e["to"] for e in g.edges)


def test_every_skill_condition_can_become_true():
    from pathlib import Path

    from app.mapping.classes import STRATEGIES

    rules = Path(analyze.__code__.co_filename).with_name("risks.py").read_text()
    assert load_ontology()["concept"] and len(load_skills()) >= 10
    for s in load_skills():
        for w in s.when:
            kind, _, name = w.partition(":")
            if kind == "risk":
                assert f'"{name}"' in rules, f"{s.name}: no rule {name}"
            elif kind == "strategy":
                assert name in STRATEGIES, f"{s.name}: no strategy {name}"
            else:
                assert w == "always" or kind in ("lib", "channel"), w


def test_skills_are_chosen_by_language_and_facts():
    names = {s.name for s in select_skills("python", {"risk:floor-div", "channel:stdin"})}
    assert {"python-integers", "stdin-reading"} <= names and not any(n.startswith("cpp") for n in names)


def test_broken_knowledge_files_name_the_problem():
    with pytest.raises(KnowledgeError, match="mine.toml"):
        parse_ontology("concept = [", "mine.toml")
    with pytest.raises(KnowledgeError, match="when"):
        parse_skill("---\nname: x\n---\nbody", "x.md")


def answer(user: str, **extra) -> str:
    ids = [json.loads(ln[7:])["id"] for ln in user.splitlines() if ln.startswith("facts: ")]
    return json.dumps([{"id": i, "source": f"does {i}", "target": "a function", "uses": [], "tasks": ["write it"], **extra} for i in ids])


async def no_progress(done, total):
    pass


async def test_enrichment_is_grounded_incremental_and_respects_people(ctx):
    project, a, g, _ = ctx
    order = [u for grp in a["graph"]["order"] for u in grp]
    prompts_seen = []

    async def ask(system, user):
        assert system == SYSTEM
        prompts_seen.append(user)
        return answer(user, uses=["fn:made.up"])

    first = await enrich(project, g, order, ask, no_progress)
    assert set(first["nodes"]) == {n["id"] for n in g.code_nodes()}
    assert first["stats"]["described"] == first["stats"]["units"] and first["stats"]["unsupported_claims_removed"] == len(first["nodes"])
    assert all(e["uses"] == [] for e in first["nodes"].values())
    assert "does fn:store.Store.put" in prompts_seen[-1]  # callers see the analysis of what they call
    before = len(prompts_seen)
    second = await enrich(project, g, order, ask, no_progress, first)
    assert len(prompts_seen) == before and second["stats"]["reused"] == len(first["nodes"])
    first["nodes"]["fn:m_main.load"].update(origin="human", source="mine")
    third = await enrich(project, g, order, ask, no_progress, first, force=True)
    assert third["nodes"]["fn:m_main.load"]["source"] == "mine"
    assert "mine" in notes_for_module(third, g, "m_main")


async def test_enrichment_without_a_model_falls_back_to_structure(ctx):
    project, a, g, _ = ctx

    async def ask(system, user):
        raise LLMError("offline")

    e = await enrich(project, g, [u for grp in a["graph"]["order"] for u in grp], ask, no_progress)
    assert e["stats"]["from_structure"] == len(e["nodes"]) and "offline" in e["stats"]["problem"]
    assert notes_for_module(e, g, "store") == ""  # structure-only text is not passed off as analysis


def test_nodes_are_analysed_dependencies_first(ctx):
    _, a, g, _ = ctx
    ids = [n["id"] for n in order_nodes(g, [u for grp in a["graph"]["order"] for u in grp])]
    assert ids.index("fn:store.Store.put") < ids.index("fn:m_main.load") < ids.index("fn:m_main.main")


RUST = {
    "src/store.rs": "pub struct Store;\nimpl Store { pub fn new() -> Self { Store } pub fn put(&mut self) {} /* fn total() */ }\n",
    "src/main.rs": "fn load() {}\nfn main() {}\n",
}


def test_conformance_reports_what_was_left_out(ctx):
    _, _, g, _ = ctx
    mods = {"store": "src/store.rs", "m_main": "src/main.rs"}
    r = review(g, RUST, mods)
    assert [m["name"] for m in r["missing"]] == ["Store.total"]
    moved = review(g, {**RUST, "src/main.rs": RUST["src/main.rs"] + "fn total() {}\n"}, mods)
    assert not moved["missing"] and [m["name"] for m in moved["moved"]] == ["Store.total"]
    assert not review(g, RUST, {"m_main": "src/main.rs"})["missing"]  # only the asked-for modules


def test_plan_follows_the_graph_and_the_result(ctx):
    _, a, g, _ = ctx
    p = build_plan("demo", a, g, {})
    assert [s["module"] for e in p["epics"] for s in e["stories"]] == ["store", "m_main"]
    assert p["epics"][0]["stories"][0]["affects"] == ["m_main"]
    result = {
        "status": "partial",
        "modules": [{"id": "store", "status": "compiles"}, {"id": "m_main", "status": "failed"}],
        "failures": [{"stdin": "=1+1"}],
        "conformance": {"missing": [{"id": "fn:store.Store.total", "name": "Store.total", "file": "store.py", "line": 8}]},
    }
    p = build_plan("demo", a, g, {}, result)
    tasks = {t["id"]: t["status"] for e in p["epics"] for s in e["stories"] for t in s["tasks"]}
    assert tasks["fn:store.Store.put"] == "done" and tasks["fn:store.Store.total"] == "open" and tasks["fn:m_main.load"] == "open"
    assert "- [x]" in plan_markdown(p) and "Not signed off yet" in plan_markdown(p)
    rows = list(csv.DictReader(io.StringIO(plan_csv(p))))
    assert {r["type"] for r in rows} == {"Epic", "Story", "Task", "Bug"}
    assert not any(v.startswith("=") for r in rows for v in r.values())
