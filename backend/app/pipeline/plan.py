"""Phase 4: the graph and its enrichment as a work breakdown: epics, user stories, tasks, and the bugs verification found.

Computed from facts, without a model, so it is always current: once a migration has run, every story carries its real
state. Epics follow the dependency order, so finishing them in sequence never needs something that is not migrated yet."""

import csv
import io

from app.knowledge.graph import KnowledgeGraph


def _waves(assessment: dict) -> list[list[str]]:
    """Modules grouped so that each group only depends on earlier ones."""
    units = {u["id"]: u for u in assessment["units"]}
    level: dict[str, int] = {}
    for group in assessment["graph"]["order"]:
        deps = [level[d] for u in group for d in units[u]["deps"] if d in level]
        for u in group:
            level[u] = 1 + max(deps, default=-1)
    entry = assessment["graph"]["entry"]
    if entry in level:
        level[entry] = max(level.values())
        if len(level) > 1 and sum(v == level[entry] for v in level.values()) > 1:
            level[entry] += 1
    out: dict[int, list[str]] = {}
    for u, n in level.items():
        out.setdefault(n, []).append(u)
    return [sorted(out[n]) for n in sorted(out)]


def build_plan(name: str, assessment: dict, graph: KnowledgeGraph, enrichment: dict | None, result: dict | None = None, signoff: dict | None = None) -> dict:
    units = {u["id"]: u for u in assessment["units"]}
    entry = assessment["graph"]["entry"]
    nodes = (enrichment or {}).get("nodes", {})
    result = result or {}
    state = {m["id"]: m["status"] for m in result.get("modules", [])}
    items = {(uid, i["id"]): i["status"] for uid, its in (result.get("items") or {}).items() for i in its}
    missing = {m["id"] for m in (result.get("conformance") or {}).get("missing", [])}
    verified = result.get("status") == "equivalent"
    epics = []
    waves = _waves(assessment)
    for i, wave in enumerate(waves, 1):
        stories = []
        for uid in wave:
            u = units[uid]
            tasks = []
            for n in graph.code_nodes(uid):
                e = nodes.get(n["id"], {})
                label = f"{n['owner']}.{n['name']}" if n.get("owner") else n["name"]
                item = items.get((uid, n.get("owner") or n["name"]))
                done = bool(state.get(uid)) and state[uid] != "failed" and n["id"] not in missing and item != "failed"
                tasks.append(
                    {
                        "id": n["id"],
                        "title": f"{n['kind']} {label}",
                        "steps": e.get("tasks") or [f"Translate {label}"],
                        "hazards": n.get("risks", []),
                        "decision": e.get("decision"),
                        "status": "done" if done else "open",
                        "owner": "Developer",
                    }
                )
            status = "open"
            if uid in state:
                status = "blocked" if state[uid] == "failed" else "verified" if verified else "translated"
            what = [nodes[n["id"]]["source"] for n in graph.code_nodes(uid) if nodes.get(n["id"], {}).get("origin") in ("model", "human")][:3]
            stories.append(
                {
                    "id": f"story:{uid}",
                    "module": uid,
                    "title": f"Migrate {', '.join(u['files'])}",
                    "description": " ".join(what)[:900] or f"{u['functions']} functions and {u['classes']} classes, {u['loc']} lines.",
                    "depends_on": [f"story:{d}" for d in u["deps"]],
                    "affects": sorted({x.split(":", 1)[1].split(".")[0] for x in graph.impact(f"module:{uid}") if x.startswith("module:")}),
                    "acceptance": [
                        "Every class and function has a counterpart in Rust (structural mapping review)",
                        "The crate compiles without unfinished bodies (todo!)",
                        "Recorded tests give the same output as the original",
                    ],
                    "estimate_hours": u["manual_hours"],
                    "owner": "Business Analyst",
                    "status": status,
                    "tasks": tasks,
                }
            )
        last = i == len(waves)
        title = (
            "Program entry point"
            if last and wave == [entry] and len(waves) > 1
            else "Foundation modules"
            if i == 1 and len(waves) > 1
            else f"Modules of layer {i}"
            if len(waves) > 1
            else "Whole program"
        )
        epics.append(
            {
                "id": f"epic:{i}",
                "title": f"{title}: {', '.join(wave)}",
                "why": "Nothing else in the project depends on unfinished work once these are done."
                if not last
                else "Completes the migration: the program runs end to end in Rust.",
                "owner": "Product Owner / Architect",
                "estimate_hours": round(sum(s["estimate_hours"] for s in stories), 1),
                "status": _rollup([s["status"] for s in stories]),
                "stories": stories,
            }
        )
    all_nodes = [n["id"] for n in graph.code_nodes()]
    return {
        "name": name,
        "epics": epics,
        "bugs": _bugs(result),
        "decisions": [{"id": i, **nodes[i]["decision"]} for i in all_nodes if nodes.get(i, {}).get("decision")],
        "signoff": signoff,
        "totals": {
            "epics": len(epics),
            "stories": len(units),
            "tasks": len(all_nodes),
            "hours": round(sum(e["estimate_hours"] for e in epics), 1),
        },
    }


def _rollup(states: list[str]) -> str:
    if "blocked" in states:
        return "blocked"
    return states[0] if len(set(states)) == 1 else "open"


def _bugs(r: dict) -> list[dict]:
    """Follow-ups found by verification, most serious first."""
    out = []
    for f in r.get("failures", []):
        out.append({"title": "Output differs from the original", "detail": (f.get("minimized") or f["stdin"])[:300], "severity": "high"})
    if n := r.get("unfinished"):
        out.append({"title": f"{n} function bodies are still todo!()", "detail": "The crate compiles, but these panic when called.", "severity": "high"})
    for m in (r.get("conformance") or {}).get("missing", []):
        out.append({"title": f"No Rust counterpart for {m['name']}", "detail": f"{m['file']}:{m['line']}", "severity": "medium"})
    for f in (r.get("unit") or {}).get("failures", []):
        out.append({"title": "A function differs when called directly", "detail": f["stdin"][:300], "severity": "medium"})
    for e in (r.get("ub") or {}).get("examples", []):
        out.append({"title": "Undefined behaviour in the ORIGINAL", "detail": e["report"], "severity": "medium"})
    return out


def plan_markdown(p: dict) -> str:
    t = p["totals"]
    out = [
        f"# Migration plan: {p['name']}",
        "",
        f"{t['epics']} epics, {t['stories']} stories, {t['tasks']} tasks, about {t['hours']} hours if done by hand.",
        "",
    ]
    for e in p["epics"]:
        out += [f"## Epic: {e['title']}", "", f"{e['why']} Owner: {e['owner']}. Estimate: {e['estimate_hours']} h. Status: **{e['status']}**.", ""]
        for s in e["stories"]:
            out += [f"### Story: {s['title']}", "", s["description"], "", f"- Status: **{s['status']}**, estimate {s['estimate_hours']} h"]
            if s["depends_on"]:
                out.append("- Depends on: " + ", ".join(d.split(":", 1)[1] for d in s["depends_on"]))
            if s["affects"]:
                out.append("- A change here affects: " + ", ".join(s["affects"]))
            out += ["- Accepted when:", *[f"  - {a}" for a in s["acceptance"]], "- Tasks:"]
            for k in s["tasks"]:
                hazards = f" (hazards: {', '.join(k['hazards'])})" if k["hazards"] else ""
                out.append(f"  - [{'x' if k['status'] == 'done' else ' '}] {k['title']}{hazards}")
                out += [f"    - {x}" for x in k["steps"]]
            out.append("")
    if p["decisions"]:
        out += ["## Design decisions", ""]
        out += [f"- `{d['id']}`: {d['question']} **{d.get('choice') or d['default']}** (options: {'; '.join(d['options'])})" for d in p["decisions"]] + [""]
    if p["bugs"]:
        out += ["## Bugs and follow-ups", ""]
        out += [f"- [{b['severity']}] {b['title']}: {' '.join(b['detail'].split())}" for b in p["bugs"]] + [""]
    s = p.get("signoff")
    out += ["## Sign-off", "", f"{s['decision']} by {s['reviewer']} on {s['date']}. {s['note']}".strip() if s else "Not signed off yet."]
    return "\n".join(out) + "\n"


def plan_csv(p: dict) -> str:
    """One row per epic, story and task, for import into an issue tracker."""

    def safe(v: object) -> str:  # a cell that starts like a formula would run in a spreadsheet
        s = str(v)
        return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s

    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["type", "id", "parent", "title", "description", "status", "estimate_hours", "owner"])
    rows: list[list] = []
    for e in p["epics"]:
        rows.append(["Epic", e["id"], "", e["title"], e["why"], e["status"], e["estimate_hours"], e["owner"]])
        for s in e["stories"]:
            rows.append(["Story", s["id"], e["id"], s["title"], s["description"], s["status"], s["estimate_hours"], s["owner"]])
            rows += [["Task", k["id"], s["id"], k["title"], "; ".join(k["steps"]), k["status"], "", k["owner"]] for k in s["tasks"]]
    rows += [["Bug", f"bug:{i}", "", b["title"], b["detail"], "open", "", "Developer"] for i, b in enumerate(p["bugs"], 1)]
    w.writerows([safe(c) for c in r] for r in rows)
    return buf.getvalue()
