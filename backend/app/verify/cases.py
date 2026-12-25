"""One recorded run of a program: stdin, command-line arguments, input files, and what came out.

A case is a plain dict so it can be stored and sent to the UI: {"stdin", "expected", "origin"} plus, only when used,
"args" (list), "files" (name -> text present before the run) and "expected_files" (name -> text after the run)."""

import json
import posixpath
import random
import re
import shlex
from collections.abc import Awaitable, Callable

from app.verify.fuzz import minimize, mutations

MAX_ARGS, MAX_ARG_CHARS, MAX_FILES, MAX_FILE_CHARS = 32, 2_000, 10, 100_000


def make_case(raw: object, args_only: bool = False) -> dict | None:
    """A case from model output: a string is stdin; an object may have stdin, args and files. None when unusable.
    With args_only (the program never reads stdin) a plain string can only mean a command line."""
    if isinstance(raw, str) and raw.lstrip().startswith("{"):  # an object that was written as a string
        try:
            inner = json.loads(raw)
            raw = inner if isinstance(inner, dict) and inner and set(inner) <= {"stdin", "args", "files"} else raw
        except json.JSONDecodeError:
            pass
    if isinstance(raw, str) and args_only:
        try:
            raw = {"args": shlex.split(raw)}
        except ValueError:  # unbalanced quotes
            raw = {"args": raw.split()}
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        raw = str(raw)
    if isinstance(raw, str):
        return {"stdin": raw}
    if not isinstance(raw, dict) or not set(raw) & {"stdin", "args", "files"}:
        return {"stdin": json.dumps(raw)} if isinstance(raw, list) else None
    stdin, args, files = raw.get("stdin") or "", raw.get("args") or [], raw.get("files") or {}
    if not isinstance(stdin, str) or not isinstance(args, list) or not isinstance(files, dict):
        return None
    args = [a if isinstance(a, str) else json.dumps(a) for a in args]
    if len(args) > MAX_ARGS or any(len(a) > MAX_ARG_CHARS or "\0" in a or "\n" in a for a in args) or len(files) > MAX_FILES:
        return None
    clean: dict[str, str] = {}
    for name, body in files.items():
        norm = posixpath.normpath(str(name).replace("\\", "/"))
        if not isinstance(body, str) or len(body) > MAX_FILE_CHARS or norm.startswith(("/", "..")) or norm in (".", "") or "\0" in norm:
            return None
        clean[norm] = body
    case: dict = {"stdin": stdin}
    if args:
        case["args"] = args
    if clean:
        case["files"] = clean
    return case


def parse_cases(text: str, args_only: bool = False) -> list[dict]:
    """The JSON array in a model reply. Broken entries are dropped, not guessed at."""
    m = re.search(r"\[.*\]", text, re.DOTALL)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    return [c for c in (make_case(d, args_only) for d in data) if c] if isinstance(data, list) else []


def inputs(case: dict) -> dict:
    return {k: case[k] for k in ("stdin", "args", "files") if case.get(k) or k == "stdin"}


def key(case: dict) -> str:
    return json.dumps(inputs(case), sort_keys=True)


def example(case: dict) -> object:
    """How a case is shown to a model: just the string when it is stdin only."""
    i = inputs(case)
    return i if len(i) > 1 else i["stdin"]


def show(case: dict, limit: int = 2000) -> str:
    """The inputs as text, for prompts and reports."""
    parts = []
    if case.get("args"):
        parts.append("command-line arguments: " + json.dumps(case["args"]))
    parts += [f"file {n}:\n{t[:limit]}" for n, t in case.get("files", {}).items()]
    if case["stdin"] or not parts:
        parts.append(("stdin:\n" if parts else "") + case["stdin"][:limit])
    return "\n".join(parts)


def show_output(stdout: str, files: dict[str, str] | None, reference: dict[str, str] | None = None, limit: int = 2000) -> str:
    """stdout, then the files (only those that differ from `reference` when it is given)."""
    parts = [stdout[:limit]]
    for n, t in (files or {}).items():
        if reference is None or reference.get(n) != t:
            parts.append(f"--- file {n}\n{t[:limit]}")
    parts += [f"--- file {n} is missing" for n in reference or {} if n not in (files or {})]
    return "\n".join(p for p in parts if p)


def _fields(case: dict) -> list[tuple[str, object]]:
    """Every piece of text in the inputs that can be varied."""
    out: list[tuple[str, object]] = [("stdin", None)] if case["stdin"] else []
    out += [("args", i) for i in range(len(case.get("args", [])))]
    return out + [("files", n) for n in case.get("files", {})]


def _get(case: dict, f: tuple[str, object]) -> str:
    return case["stdin"] if f[0] == "stdin" else case[f[0]][f[1]]


def _with(case: dict, f: tuple[str, object], value: str) -> dict:
    new = {k: (list(v) if isinstance(v, list) else dict(v) if isinstance(v, dict) else v) for k, v in inputs(case).items()}
    if f[0] == "stdin":
        new["stdin"] = value
    else:
        new[f[0]][f[1]] = value
    return new


def mutate(case: dict, rng: random.Random, n: int, hazards: list[str] | None = None) -> list[dict]:
    fields = _fields(case)
    out: list[dict] = []
    for _ in range(n):
        if not fields:
            break
        f = fields[0] if len(fields) == 1 else rng.choice(fields)
        out += [_with(case, f, m) for m in mutations(_get(case, f), rng, 1 if len(fields) > 1 else n, hazards)]
        if len(fields) == 1:
            break
    return out[:n]


async def minimize_case(case: dict, still_fails: Callable[[dict], Awaitable[bool]], budget: int = 30) -> dict:
    """Shrink every text input in turn, sharing one budget of runs."""
    best = inputs(case)
    fields = _fields(best)
    for f in fields:

        async def check(text: str, field=f, base=best) -> bool:
            return await still_fails(_with(base, field, text))

        best = _with(best, f, await minimize(_get(best, f), check, budget=max(6, budget // len(fields))))
    return best
