"""Loads the ontology and the skill files: the reusable, project-independent knowledge about the target.

A skill is a short Markdown document with a header saying when it applies:

    ---
    name: floor-division
    lang: python
    when: risk:floor-div, risk:modulo
    ---

Conditions: `always`, `risk:<rule>`, `lib:<name>`, `strategy:<class strategy>`, `channel:stdin|args|files`. Files in
KNOWLEDGE_DIR/skills are added to the built-in ones; the same name replaces the built-in skill."""

import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.config import settings

HERE = Path(__file__).resolve().parent
NODE_KINDS = {"Module", "Class", "Function", "Field", "Library", "DataFile", "Stream"}
MAX_SKILL_CHARS = 14_000  # per prompt


class KnowledgeError(ValueError):
    """A knowledge file the user supplied is wrong; the message says which and why."""


@dataclass(frozen=True)
class Skill:
    name: str
    lang: str  # python | cpp | any
    when: tuple[str, ...]
    text: str

    def applies(self, language: str, facts: set[str]) -> bool:
        return self.lang in ("any", language) and ("always" in self.when or any(w in facts for w in self.when))


def _override_dir() -> Path | None:
    return Path(settings.knowledge_dir) if settings.knowledge_dir else None


def parse_ontology(raw: str, origin: str) -> dict:
    try:
        o = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as e:
        raise KnowledgeError(f"{origin}: {e}") from e
    missing = {"skeleton", "concept"} - set(o)
    if missing:
        raise KnowledgeError(f"{origin}: missing {', '.join(sorted(missing))}")
    for c in o["concept"]:
        if c.get("source") not in NODE_KINDS or not c.get("target"):
            raise KnowledgeError(f"{origin}: every concept needs a target and a source out of {', '.join(sorted(NODE_KINDS))}")
    return o


def parse_skill(raw: str, origin: str) -> Skill:
    m = re.match(r"---\n(.*?)\n---\n(.*)", raw.replace("\r\n", "\n"), re.S)
    if not m:
        raise KnowledgeError(f"{origin}: a skill starts with a --- header")
    head = dict(ln.split(":", 1) for ln in m.group(1).splitlines() if ":" in ln)
    head = {k.strip(): v.strip() for k, v in head.items()}
    when = tuple(w.strip() for w in head.get("when", "").split(",") if w.strip())
    if not head.get("name") or not when:
        raise KnowledgeError(f"{origin}: the header needs `name` and `when`")
    return Skill(head["name"], head.get("lang", "any"), when, m.group(2).strip())


def ontology_text() -> str:
    over = _override_dir()
    path = over / "ontology.toml" if over and (over / "ontology.toml").exists() else HERE / "ontology.toml"
    return path.read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def load_ontology() -> dict:
    return parse_ontology(ontology_text(), "ontology.toml")


@lru_cache(maxsize=1)
def load_skills() -> tuple[Skill, ...]:
    found: dict[str, Skill] = {}
    over = _override_dir()
    for d in (HERE / "skills", *([over / "skills"] if over else [])):
        for f in sorted(d.glob("*.md")) if d.exists() else []:
            s = parse_skill(f.read_text(encoding="utf-8"), f.name)
            found[s.name] = s
    return tuple(found.values())


def facts_for(assessment: dict, mappings: dict, files: list[str], libraries: list[str]) -> set[str]:
    """What is known about these files, in the vocabulary of the skills' `when` conditions."""
    s = assessment["summary"]
    facts = {f"risk:{r['rule']}" for r in assessment.get("risks", []) if r["file"] in files}
    facts |= {f"lib:{x}" for x in libraries}
    facts |= {f"strategy:{c['strategy']}" for c in mappings.get("classes", []) if c.get("file") in files and c.get("strategy")}
    facts |= {f"channel:{k}" for k, flag in (("stdin", "reads_stdin"), ("args", "reads_args"), ("files", "uses_files")) if s.get(flag)}
    return facts


def select_skills(language: str, facts: set[str]) -> list[Skill]:
    if settings.off("skills"):
        return []
    out, size = [], 0
    for s in load_skills():
        if s.applies(language, facts) and size + len(s.text) <= MAX_SKILL_CHARS:
            out.append(s)
            size += len(s.text)
    return out


def ontology_prompt() -> str:
    o = load_ontology()
    lines = [f"Target architecture: {o.get('architecture', '')}", "Ontology (source concept -> target concept):"]
    lines += [f"- {c['source']} -> {c['target']}. {c.get('rule', '')}" for c in o["concept"]]
    return "\n".join(lines)
