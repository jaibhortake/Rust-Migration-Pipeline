"""HTTP API: projects, jobs and the documents made from them. Serves the built frontend too."""

import asyncio
import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
)
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from starlette.websockets import WebSocketDisconnect

from app import db
from app.analysis.assess import analyze
from app.analysis.project import Project, ProjectError, build_project, clean_path, files_from_folder, files_from_zip
from app.config import ROOT, config_problems, settings
from app.knowledge.ontology import KnowledgeError, load_ontology, load_skills
from app.llm.client import LLMError, Usage, available_providers, chat, probe
from app.mapping.classes import STRATEGIES
from app.mapping.libraries import ALLOWED_CRATES
from app.pipeline.deliver import crate_zip, project_graph, project_plan
from app.pipeline.enrich import enrich
from app.pipeline.plan import plan_csv, plan_markdown
from app.pipeline.report import report_markdown
from app.pipeline.runner import run_migration
from app.sandbox import remove_orphans, sandbox_status
from app.security import (
    COOKIE,
    Guard,
    check_password,
    issue_token,
    login_limiter,
    require_user,
    token_user,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("migrator")


class LiveJob:
    def __init__(self, jid: str, project_id: str):
        self.id, self.project_id = jid, project_id
        self.events: list[dict] = []
        self.subscribers: list[asyncio.Queue] = []
        self.done = False
        self.task: asyncio.Task | None = None

    async def emit(self, stage: str, status: str, data: dict) -> None:
        self.publish({"stage": stage, "status": status, **data})

    def publish(self, ev: dict) -> None:
        self.events.append(ev)
        for q in self.subscribers:
            q.put_nowait(ev)


LIVE: dict[str, LiveJob] = {}  # running jobs only; finished ones are read from the database
ENRICHING: dict[str, dict] = {}  # project id -> {"done", "total"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    problems = config_problems()
    try:
        load_ontology(), load_skills()
    except KnowledgeError as e:
        problems.append(str(e))
    if problems:
        raise RuntimeError("Refusing to start: " + "; ".join(problems) + " (see .env.example)")
    db.connect()
    db.mark_interrupted()
    db.cache_prune(settings.llm_cache_days)
    await remove_orphans()  # containers left by a server that was killed mid-job
    yield
    tasks = list(TASKS)
    for t in tasks:  # stops the containers of running jobs
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(title="Rust Migration Pipeline", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(Guard, max_body=settings.max_upload_bytes * 2 + 100_000)

TASKS: set[asyncio.Task] = set()


# ------------------------------------------------------------------ auth


class Login(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=500)


@app.post("/api/login")
async def login(body: Login, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    if not login_limiter.allow(ip):
        raise HTTPException(429, "too many login attempts, wait a minute")
    if not check_password(body.username, body.password):
        raise HTTPException(401, "invalid credentials")
    response.set_cookie(
        COOKIE,
        issue_token(body.username),
        httponly=True,
        samesite="strict",
        secure=settings.cookie_secure,
        max_age=settings.session_max_age_s,
    )
    return {"ok": True}


@app.post("/api/logout")
async def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
async def me(user: str = Depends(require_user)):
    return {"user": user}


@app.get("/api/health")
async def health():
    return {
        "ok": True,
        "llm": available_providers(),
        "login_required": settings.login_required,
        "sandbox": await sandbox_status(),
    }


# ------------------------------------------------------------------ settings (read-only view + provider test)


@app.get("/api/settings", dependencies=[Depends(require_user)])
async def get_settings():
    """What is configured, never the secrets themselves. Keys are set in .env (see .env.example)."""
    return {
        "providers": [
            {
                "id": "anthropic",
                "label": "Claude (Anthropic)",
                "configured": bool(settings.anthropic_api_key),
                "model": settings.anthropic_model,
                "env": "ANTHROPIC_API_KEY",
                "detail": f"effort {settings.anthropic_effort}",
            },
            {
                "id": "azure",
                "label": "Azure OpenAI",
                "configured": bool(settings.azure_openai_api_key and settings.azure_openai_endpoint),
                "model": settings.azure_openai_model,
                "env": "AZURE_OPENAI_API_KEY",
                "detail": f"effort {settings.azure_openai_effort}",
            },
            {
                "id": "groq",
                "label": "Groq",
                "configured": bool(settings.groq_api_key),
                "model": settings.groq_model,
                "env": "GROQ_API_KEY",
                "detail": "OpenAI-compatible hosted models",
            },
            {
                "id": "ollama",
                "label": "Local model (Ollama)",
                "configured": bool(settings.ollama_base_url),
                "model": settings.ollama_chat_model,
                "env": "OLLAMA_BASE_URL",
                "detail": settings.ollama_base_url,
            },
        ],
        "order": [x.strip() for x in settings.llm_providers.split(",") if x.strip()],
        "active": available_providers(),
        "cheap_llm": settings.cheap_llm,
        "features": {
            "enrichment": settings.enrichment,
            "unit_tests": settings.unit_tests,
            "bridges": settings.bridges,
            "item_translation": settings.item_translation,
            "ub_check": not settings.off("ub"),
        },
        "limits": {
            "max_upload_mb": round(settings.max_upload_bytes / 1_000_000, 1),
            "max_files": settings.max_files,
            "max_concurrent_jobs": settings.max_concurrent_jobs,
            "sandbox_memory": settings.sandbox_memory,
            "sandbox_cpus": settings.sandbox_cpus,
        },
        "login_required": settings.login_required,
    }


class ProbeBody(BaseModel):
    provider: str = Field(pattern="^(anthropic|azure|groq|ollama)$")


@app.post("/api/settings/test", dependencies=[Depends(require_user)])
async def test_provider(body: ProbeBody):
    return await probe(body.provider)


# ------------------------------------------------------------------ projects


class Paste(BaseModel):
    name: str = Field(default="", max_length=120)
    language: str = Field(pattern="^(cpp|python)$")
    files: dict[str, str] = Field(min_length=1)


def _create(name: str, project: Project) -> dict:
    assessment, mappings = analyze(project)
    pid = uuid.uuid4().hex[:12]
    name = name.strip() or next(iter(project.files)).rsplit("/", 1)[-1]
    db.insert_project(pid, name, project.language, project.files, assessment, mappings, project.manifest)
    return {"id": pid}


@app.post("/api/projects", dependencies=[Depends(require_user)])
async def create_project(body: Paste):
    try:
        project = build_project(body.files, body.language)
    except ProjectError as e:
        raise HTTPException(422, str(e)) from e
    return await asyncio.to_thread(_create, body.name, project)


@app.post("/api/projects/upload", dependencies=[Depends(require_user)])
async def upload_project(files: list[UploadFile] = File(...), name: str = Form("")):
    if len(files) > settings.max_files * 10:
        raise HTTPException(422, "too many files")
    collected: dict[str, str] = {}
    loose: dict[str, str] = {}
    total = 0
    for f in files:
        data = await f.read(settings.max_upload_bytes + 1)
        total += len(data)
        if total > settings.max_upload_bytes:
            raise HTTPException(413, "upload is too large")
        try:
            if (f.filename or "").lower().endswith(".zip"):
                collected.update(await asyncio.to_thread(files_from_zip, data))
            else:
                loose[clean_path(f.filename or "main")] = data.decode("utf-8", errors="replace")
        except ProjectError as e:
            raise HTTPException(422, str(e)) from e
    try:
        # a folder picked in the browser sends paths; single files keep their names
        collected.update(files_from_folder(loose) if any("/" in p for p in loose) else loose)
        project = build_project(collected)
    except ProjectError as e:
        raise HTTPException(422, str(e)) from e
    return await asyncio.to_thread(_create, name, project)


@app.get("/api/projects", dependencies=[Depends(require_user)])
async def list_projects():
    rows = await asyncio.to_thread(db.list_projects)
    for r in rows:
        if any(j.project_id == r["id"] for j in LIVE.values()):
            r["status"] = "running"
    return rows


def _project_or_404(pid: str) -> dict:
    p = db.get_project(pid)
    if not p:
        raise HTTPException(404, "no such project")
    return p


@app.get("/api/projects/{pid}", dependencies=[Depends(require_user)])
async def get_project(pid: str):
    p = await asyncio.to_thread(_project_or_404, pid)
    p["jobs"] = await asyncio.to_thread(db.project_jobs, pid)
    p["strategies"] = STRATEGIES
    p["enriching"] = ENRICHING.get(pid)
    return p


@app.delete("/api/projects/{pid}", dependencies=[Depends(require_user)])
async def delete_project(pid: str):
    if any(j.project_id == pid for j in LIVE.values()):
        raise HTTPException(409, "a migration of this project is running")
    if pid in ENRICHING:
        raise HTTPException(409, "this project is being analysed")
    await asyncio.to_thread(db.delete_project, pid)
    return {"ok": True}


class TypeRow(BaseModel):
    model_config = ConfigDict(extra="allow")
    source: str = Field(max_length=500)
    target: str = Field(max_length=500)
    note: str = Field(default="", max_length=1000)


class LibraryRow(BaseModel):
    model_config = ConfigDict(extra="allow")
    source: str = Field(max_length=200)
    target: str = Field(max_length=500)
    kind: str = Field(max_length=40)
    crates: list[str] = Field(default=[], max_length=20)
    note: str | None = Field(default="", max_length=1000)
    used_in: list[str] = Field(default=[], max_length=1000)


class ClassRow(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str = Field(max_length=200)
    file: str = Field(max_length=500)
    target: str = Field(max_length=1000)
    strategy: str = Field(max_length=40)
    rationale: str = Field(default="", max_length=2000)
    notes: str = Field(default="", max_length=2000)


class Mappings(BaseModel):
    types: list[TypeRow] = Field(max_length=200)
    libraries: list[LibraryRow] = Field(max_length=200)
    classes: list[ClassRow] = Field(max_length=500)


@app.put("/api/projects/{pid}/mappings", dependencies=[Depends(require_user)])
async def save_mappings(pid: str, body: Mappings):
    await asyncio.to_thread(_project_or_404, pid)
    for c in body.classes:
        if c.strategy not in STRATEGIES:
            raise HTTPException(422, f"unknown strategy for {c.name}")
    if unknown := {crate for x in body.libraries for crate in x.crates} - set(ALLOWED_CRATES):
        raise HTTPException(422, f"crate not available in the sandbox: {', '.join(sorted(unknown))}")
    data = body.model_dump()
    if len(json.dumps(data)) > 500_000:
        raise HTTPException(413, "mappings too large")
    await asyncio.to_thread(db.update_mappings, pid, data)
    return {"ok": True}


@app.post("/api/projects/{pid}/reset-mappings", dependencies=[Depends(require_user)])
async def reset_mappings(pid: str):
    p = await asyncio.to_thread(_project_or_404, pid)
    _, mappings = analyze(Project(p["language"], p["files"], p.get("manifest", {})))
    await asyncio.to_thread(db.update_mappings, pid, mappings)
    return mappings


# ------------------------------------------------------------------ understanding: graph, enrichment, plan


@app.get("/api/projects/{pid}/graph", dependencies=[Depends(require_user)])
async def graph(pid: str, format: Literal["json", "cypher"] = "json"):
    p = await asyncio.to_thread(_project_or_404, pid)
    g = await asyncio.to_thread(project_graph, p)
    if format == "cypher":
        return _file(g.to_cypher(), "text/plain", f"graph-{pid}.cypher")
    return g.to_dict()


@app.get("/api/projects/{pid}/impact", dependencies=[Depends(require_user)])
async def impact(pid: str, node: str):
    p = await asyncio.to_thread(_project_or_404, pid)
    g = await asyncio.to_thread(project_graph, p)
    if node not in g.nodes:
        raise HTTPException(404, "no such node")
    return {"node": node, "affects": g.impact(node)}


@app.post("/api/projects/{pid}/enrich", dependencies=[Depends(require_user)])
async def start_enrichment(pid: str, force: bool = False):
    """Describe every class and function and its Rust target. Unchanged and hand-edited entries are kept."""
    p = await asyncio.to_thread(_project_or_404, pid)
    if pid in ENRICHING or any(j.project_id == pid for j in LIVE.values()):
        raise HTTPException(409, "this project is already being worked on")
    if p["assessment"]["summary"]["blockers"]:
        raise HTTPException(422, "fix the blockers shown in the assessment first")
    ENRICHING[pid] = {"done": 0, "total": 0}

    async def progress(done: int, total: int) -> None:
        ENRICHING[pid] = {"done": done, "total": total}

    async def work() -> None:
        usage = Usage()

        async def ask(system: str, user: str) -> str:
            return await chat([{"role": "system", "content": system}, {"role": "user", "content": user}], usage)

        try:
            g = await asyncio.to_thread(project_graph, p)
            order = [u for grp in p["assessment"]["graph"]["order"] for u in grp]
            project = Project(p["language"], p["files"], p.get("manifest", {}))
            new = await enrich(project, g, order, ask, progress, p["enrichment"], force)
        except LLMError as e:
            new = {**(p["enrichment"] or {"version": 1, "nodes": {}}), "stats": {"problem": str(e)[:300]}}
        except Exception:
            log.exception("enrichment of %s failed", pid)
            new = {**(p["enrichment"] or {"version": 1, "nodes": {}}), "stats": {"problem": "internal error, see the server log"}}
        finally:
            ENRICHING.pop(pid, None)
        await asyncio.to_thread(db.merge_enrichment, pid, new)

    _spawn(work())
    return {"ok": True}


class EntryEdit(BaseModel):
    source: str | None = Field(default=None, max_length=1500)
    target: str | None = Field(default=None, max_length=1200)
    choice: str | None = Field(default=None, max_length=200)


@app.patch("/api/projects/{pid}/enrichment/{node}", dependencies=[Depends(require_user)])
async def edit_enrichment(pid: str, node: str, body: EntryEdit):
    """A person corrects a description or takes a design decision. From then on the entry is theirs: re-running keeps it."""
    p = await asyncio.to_thread(_project_or_404, pid)
    entry = p["enrichment"].get("nodes", {}).get(node)
    if entry is None:
        raise HTTPException(404, "no analysis for this unit yet")
    if body.choice is not None:
        if body.choice not in (entry.get("decision") or {}).get("options", []):
            raise HTTPException(422, "that is not one of the options")
        entry["decision"]["choice"] = body.choice
    for k in ("source", "target"):
        if (v := getattr(body, k)) is not None:
            entry[k] = " ".join(v.split())
    entry["origin"] = "human"
    entry.pop("note", None)
    await asyncio.to_thread(db.merge_enrichment, pid, {"nodes": {node: entry}}, True)
    return entry


@app.get("/api/projects/{pid}/plan", dependencies=[Depends(require_user)])
async def plan(pid: str, format: Literal["json", "md", "csv"] = "json"):
    """Epics, stories and tasks, with the state reached by the latest migration."""
    p = await asyncio.to_thread(_project_or_404, pid)
    jobs = await asyncio.to_thread(db.project_jobs, pid)
    latest = await asyncio.to_thread(db.get_job, jobs[0]["id"]) if jobs else None
    data = await asyncio.to_thread(project_plan, p, latest)
    if format == "md":
        return _file(plan_markdown(data), "text/markdown", f"plan-{pid}.md")
    if format == "csv":
        return _file(plan_csv(data), "text/csv", f"plan-{pid}.csv")
    return data


def _file(body: str | bytes, media_type: str, name: str) -> Response:
    if isinstance(body, str):
        media_type += "; charset=utf-8"
    return Response(body, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{name}"'})


def _spawn(coro) -> asyncio.Task:
    task = asyncio.create_task(coro)
    TASKS.add(task)
    task.add_done_callback(TASKS.discard)
    return task


@app.post("/api/projects/{pid}/migrate", dependencies=[Depends(require_user)])
async def migrate(pid: str, resume: str | None = None):
    """Start a migration. `resume=<job id>` continues from that job's checkpoint (recorded tests, finished modules)."""
    p = await asyncio.to_thread(_project_or_404, pid)
    if p["assessment"]["summary"]["blockers"]:
        raise HTTPException(422, "fix the blockers shown in the assessment first")
    checkpoint = None
    if resume:
        prev = await asyncio.to_thread(db.get_job, resume)
        if not prev or prev["project_id"] != pid:
            raise HTTPException(404, "no such job to resume")
        checkpoint = await asyncio.to_thread(db.get_checkpoint, resume)
        if not checkpoint:
            raise HTTPException(422, "that job has no checkpoint to resume from")
    # no await between this check and the registration: two clicks cannot both get through
    if any(j.project_id == pid for j in LIVE.values()) or pid in ENRICHING:
        raise HTTPException(409, "a migration of this project is already running")
    jid = uuid.uuid4().hex[:12]
    job = LIVE[jid] = LiveJob(jid, pid)
    try:
        await asyncio.to_thread(db.save_job, jid, pid, "running", [], None)
    except BaseException:
        LIVE.pop(jid, None)
        raise

    async def on_checkpoint(data: dict) -> None:
        await asyncio.to_thread(db.save_checkpoint, jid, data, list(job.events))

    async def work() -> None:
        final: dict = {}

        async def emit(stage: str, status: str, data: dict) -> None:
            if stage == "done":  # published only after the result is stored, so a client that reloads on it finds it
                final.update(stage=stage, status=status, **data)
            else:
                await job.emit(stage, status, data)

        cancelled = False
        try:
            project = Project(p["language"], p["files"], p.get("manifest", {}))
            result = await run_migration(project, p["mappings"], emit, checkpoint, on_checkpoint, p["enrichment"])
            status = result["status"]
        except asyncio.CancelledError:
            cancelled = True
            result, status = {"status": "cancelled", "message": "stopped by the user"}, "cancelled"
        except Exception as e:  # never leave a job "running"
            log.exception("job %s crashed", jid)
            result, status = {"status": "failed", "message": f"internal error: {type(e).__name__}"}, "failed"
        done = final or {"stage": "done", "status": status, "message": result.get("message", "")}
        try:
            db.save_job(jid, pid, status, [*job.events, done], result)
            if (result.get("enrichment") or {}).get("nodes"):
                db.merge_enrichment(pid, result["enrichment"])
        except Exception:
            log.exception("job %s: result could not be stored", jid)
        finally:
            job.done = True
            LIVE.pop(jid, None)
            job.publish(done)
        log.info("job %s finished: %s", jid, status)
        if cancelled:
            raise asyncio.CancelledError

    job.task = _spawn(work())
    return {"id": jid}


@app.post("/api/jobs/{jid}/cancel", dependencies=[Depends(require_user)])
async def cancel(jid: str):
    """Stop a running migration. What it established so far can be resumed."""
    job = LIVE.get(jid)
    if job is None or job.task is None:
        raise HTTPException(409, "that job is not running")
    job.task.cancel()
    return {"ok": True}


class SignOff(BaseModel):
    decision: Literal["approved", "changes requested"]
    reviewer: str = Field(min_length=1, max_length=120)
    note: str = Field(default="", max_length=2000)


@app.post("/api/jobs/{jid}/signoff", dependencies=[Depends(require_user)])
async def sign_off(jid: str, body: SignOff):
    """The human decision at the end. A result that does not match the original cannot be approved without a reason."""
    j = await asyncio.to_thread(db.get_job, jid)
    if not j or not j["result"] or not j["result"].get("files"):
        raise HTTPException(404, "no result to sign off")
    if body.decision == "approved" and j["status"] != "equivalent" and not body.note.strip():
        raise HTTPException(422, "this result is not verified as equivalent: say in the note why it is approved anyway")
    data = {**body.model_dump(), "date": time.strftime("%Y-%m-%d"), "result": j["status"]}
    await asyncio.to_thread(db.save_signoff, jid, data)
    return data


# ------------------------------------------------------------------ jobs


@app.get("/api/jobs/{jid}", dependencies=[Depends(require_user)])
async def get_job(jid: str):
    live = LIVE.get(jid)
    if live:
        return {"id": jid, "project_id": live.project_id, "status": "running", "events": live.events, "result": None}
    j = await asyncio.to_thread(db.get_job, jid)
    if not j:
        raise HTTPException(404, "no such job")
    return j


async def _job_with_project(jid: str) -> tuple[dict, dict]:
    j = await asyncio.to_thread(db.get_job, jid)
    if not j or not j["result"]:
        raise HTTPException(404, "no result for this job")
    return j, await asyncio.to_thread(_project_or_404, j["project_id"])


@app.get("/api/jobs/{jid}/download", dependencies=[Depends(require_user)])
async def download(jid: str):
    j, p = await _job_with_project(jid)
    if not j["result"].get("files"):
        raise HTTPException(404, "no result to download")
    return _file(await asyncio.to_thread(crate_zip, p, j), "application/zip", f"migrated-{jid}.zip")


@app.get("/api/jobs/{jid}/report", dependencies=[Depends(require_user)])
async def report_only(jid: str):
    """Just the written report (Markdown), without the code."""
    j, p = await _job_with_project(jid)
    return _file(report_markdown(p["name"], p, j["result"], j["signoff"]), "text/markdown", f"report-{jid}.md")


@app.websocket("/api/jobs/{jid}/ws")
async def job_ws(ws: WebSocket, jid: str):
    if not token_user(ws.cookies.get(COOKIE)):
        await ws.close(code=4401)
        return
    await ws.accept()
    job = LIVE.get(jid)
    if job is None:  # finished in a previous server run: replay from the database
        j = await asyncio.to_thread(db.get_job, jid)
        for ev in (j or {}).get("events", []):
            await ws.send_json(ev)
        await ws.close()
        return
    # no await from here to the subscription: an event in between would be lost
    q: asyncio.Queue = asyncio.Queue()
    for ev in job.events:
        q.put_nowait(ev)
    job.subscribers.append(q)
    try:
        while True:
            ev = await q.get()
            await ws.send_json(ev)
            if ev["stage"] == "done":
                break
    except (WebSocketDisconnect, RuntimeError):  # the browser went away
        pass
    finally:
        job.subscribers.remove(q)
        try:
            await ws.close()
        except RuntimeError:
            pass


@app.get("/api/benchmark", dependencies=[Depends(require_user)])
async def benchmark():
    path = ROOT / "backend" / "benchmark_results.json"
    if not path.exists():
        return {"available": False}
    return {"available": True, **json.loads(path.read_text(encoding="utf-8"))}


@app.get("/api/examples", dependencies=[Depends(require_user)])
async def examples():
    """Sample projects shipped in samples/ (single files and multi-file projects)."""
    out = []
    base = ROOT / "samples"
    for lang, ext in (("python", ".py"), ("cpp", ".cpp")):
        for f in sorted((base / lang).glob(f"*{ext}")):
            out.append({"name": f.stem.replace("_", " "), "language": lang, "kind": "file", "files": {f.name: f.read_text(encoding="utf-8")}})
    for d in sorted((base / "projects").glob("*")) if (base / "projects").exists() else []:
        files = {
            str(p.relative_to(d)).replace("\\", "/"): p.read_text(encoding="utf-8")
            for p in sorted(d.rglob("*"))
            if p.is_file() and p.suffix in (".py", ".cpp", ".h", ".hpp")
        }
        lang = "python" if any(k.endswith(".py") for k in files) else "cpp"
        out.append({"name": d.name.replace("_", " "), "language": lang, "kind": "project", "files": files})
    return out


# ------------------------------------------------------------------ production: serve the built frontend

DIST = ROOT / "frontend" / "dist"
if DIST.exists():
    app.mount("/assets", StaticFiles(directory=DIST / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def spa(path: str):
        if path == "api" or path.startswith("api/"):
            raise HTTPException(404, "no such endpoint")
        f = (DIST / path).resolve()
        if path and f.is_file() and Path(DIST.resolve()) in f.parents:
            return FileResponse(f)
        return FileResponse(DIST / "index.html")
