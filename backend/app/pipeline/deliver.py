"""The download: the crate, the original, the recorded tests as `cargo test`, and the documentation built on the way."""

import io
import json
import zipfile
from pathlib import Path

from app.analysis.project import Project
from app.knowledge.graph import KnowledgeGraph, build_knowledge_graph
from app.knowledge.ontology import ontology_text
from app.pipeline.plan import build_plan, plan_csv, plan_markdown
from app.pipeline.report import report_markdown

GOLDEN_RS = (Path(__file__).parent / "golden.rs").read_text(encoding="utf-8")


def _original(project: dict, result: dict | None) -> Project:
    """The source as it was migrated: with the driver when the tool had to add one."""
    return Project(project["language"], (result or {}).get("original_files") or project["files"], project.get("manifest", {}))


def project_graph(project: dict) -> KnowledgeGraph:
    return build_knowledge_graph(Project(project["language"], project["files"], project.get("manifest", {})), project["assessment"])


def project_plan(project: dict, job: dict | None) -> dict:
    result = (job or {}).get("result")
    return build_plan(project["name"], project["assessment"], project_graph(project), project.get("enrichment"), result, (job or {}).get("signoff"))


def crate_zip(project: dict, job: dict) -> bytes:
    res = job["result"]
    files = {f"{p}": t for p, t in res["files"].items()}
    files |= {f"original/{p}": t for p, t in _original(project, res).files.items()}
    for b in res.get("bridges") or []:  # incremental-migration bridges, one folder per bridged module
        files |= {f"bridges/{b['unit']}/{p}": t for p, t in (b.get("files") or {}).items()}
    # the differential tests become a regression suite: `cargo test` replays them against the binary
    for i, c in enumerate(res.get("tests", [])):
        d = f"tests/cases/{i:03}"
        files[f"{d}/stdin"] = c["stdin"]
        files[f"{d}/stdout"] = c["expected"]
        files |= {f"{d}/args/{n:02}": a for n, a in enumerate(c.get("args", []))}
        files |= {f"{d}/files/{n}": t for n, t in c.get("files", {}).items()}
        if end := c.get("exit"):  # "2" = this status and message, "fails" = any failure
            files[f"{d}/exit"] = "fails" if "crash" in end else str(end["code"])
            if "crash" not in end:
                files[f"{d}/stderr"] = end["stderr"]
            if end.get("no_output"):
                files[f"{d}/ignore_output"] = ""
        if "expected_files" in c:
            files[f"{d}/checks_files"] = ""
            files |= {f"{d}/expected_files/{n}": t for n, t in c["expected_files"].items()}
    if res.get("tests"):
        files["tests/golden.rs"] = GOLDEN_RS
    files["MIGRATION_REPORT.md"] = report_markdown(project["name"], project, res, job.get("signoff"))
    # the graph, its enrichment and the plan stay useful after the migration: they are the system's documentation
    graph, plan = project_graph(project), project_plan(project, job)
    files["docs/PLAN.md"] = plan_markdown(plan)
    files["docs/plan.csv"] = plan_csv(plan)
    files["docs/graph.json"] = json.dumps(graph.to_dict(), indent=1)
    files["docs/graph.cypher"] = graph.to_cypher()
    files["docs/enrichment.json"] = json.dumps(res.get("enrichment") or project.get("enrichment") or {}, indent=1)
    files["docs/ontology.toml"] = ontology_text()
    if job.get("signoff"):
        files["docs/signoff.json"] = json.dumps(job["signoff"], indent=1)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for path, text in files.items():
            z.writestr(f"migrated/{path}", text)
    return buf.getvalue()
