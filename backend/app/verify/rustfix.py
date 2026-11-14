"""Compiler-first repair: apply rustc's own machine-applicable suggestions and a few known rewrites before asking a
model. Cheaper, deterministic, and it keeps the model's attention for real problems."""

import json
import re
from dataclasses import dataclass, field

# Known mechanical fixes: (error code or regex on the message, replacement function on the whole file text)
KNOWN_IMPORTS = {
    "HashMap": "std::collections::HashMap",
    "HashSet": "std::collections::HashSet",
    "BTreeMap": "std::collections::BTreeMap",
    "BTreeSet": "std::collections::BTreeSet",
    "VecDeque": "std::collections::VecDeque",
    "BinaryHeap": "std::collections::BinaryHeap",
    "Reverse": "std::cmp::Reverse",
    "Ordering": "std::cmp::Ordering",
    "Rc": "std::rc::Rc",
    "RefCell": "std::cell::RefCell",
    "Arc": "std::sync::Arc",
    "Mutex": "std::sync::Mutex",
    "BufRead": "std::io::BufRead",
    "Read": "std::io::Read",
    "Write": "std::io::Write",
    "FromStr": "std::str::FromStr",
    "fmt": "std::fmt",
}


@dataclass
class Fix:
    file: str
    kind: str  # suggestion | import | rewrite
    detail: str


@dataclass
class FixReport:
    applied: list[Fix] = field(default_factory=list)
    remaining_errors: int = 0

    def summary(self) -> str:
        if not self.applied:
            return ""
        kinds = {}
        for f in self.applied:
            kinds[f.kind] = kinds.get(f.kind, 0) + 1
        return ", ".join(f"{v} {k}{'s' if v > 1 else ''}" for k, v in kinds.items())


def parse_messages(stdout: str) -> list[dict]:
    out = []
    for line in stdout.splitlines():
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if msg.get("reason") == "compiler-message":
            out.append(msg["message"])
    return out


def _apply_span(files: dict[str, str], span: dict, replacement: str) -> bool:
    path = span.get("file_name", "")
    if path not in files:
        return False
    src = files[path].encode()
    lo, hi = span.get("byte_start"), span.get("byte_end")
    if lo is None or hi is None or lo > hi or hi > len(src):
        return False
    files[path] = (src[:lo] + replacement.encode() + src[hi:]).decode(errors="replace")
    return True


def apply_compiler_suggestions(files: dict[str, str], messages: list[dict]) -> FixReport:
    """files: path -> text (mutated in place). Applies at most one suggestion per file per call, from the end of the
    file backwards, so byte offsets stay valid."""
    rep = FixReport()
    edits: list[tuple[str, int, dict, str, str]] = []
    for m in messages:
        if m.get("level") != "error":
            continue
        rep.remaining_errors += 1
        code = (m.get("code") or {}).get("code") or ""
        for child in m.get("children", []):
            for sp in child.get("spans", []):
                repl = sp.get("suggested_replacement")
                appl = sp.get("suggestion_applicability")
                if repl is None:
                    continue
                ok = appl == "MachineApplicable" or (appl == "MaybeIncorrect" and child.get("message", "").startswith("consider importing"))
                if ok and sp.get("file_name") in files:
                    label = child.get("message", "")[:80]
                    edits.append((sp["file_name"], sp["byte_start"], sp, repl, f"{code}: {label}"))
    seen_files: set[str] = set()
    seen_pos: set[tuple[str, int]] = set()
    for path, start, sp, repl, label in sorted(edits, key=lambda e: (e[0], -e[1])):
        if (path, start) in seen_pos:
            continue
        # several edits in one file are safe only from the end backwards, which the sort gives us
        if _apply_span(files, sp, repl):
            seen_pos.add((path, start))
            seen_files.add(path)
            rep.applied.append(Fix(path, "import" if "importing" in label else "suggestion", label))
    return rep


def apply_known_rewrites(files: dict[str, str], messages: list[dict]) -> FixReport:
    rep = FixReport()
    for m in messages:
        if m.get("level") != "error":
            continue
        code = (m.get("code") or {}).get("code") or ""
        text = m.get("message", "")
        spans = [s for s in m.get("spans", []) if s.get("is_primary")]
        path = spans[0].get("file_name") if spans else None
        if path not in files:
            continue
        # E0412/E0433: unknown type/path that is a well-known std item -> add the import
        mm = re.search(r"cannot find (?:type|struct|trait|value|function|macro) `(\w+)`|failed to resolve: use of undeclared type `(\w+)`", text)
        name = (mm.group(1) or mm.group(2)) if mm else None
        if name in KNOWN_IMPORTS and f"use {KNOWN_IMPORTS[name]}" not in files[path]:
            files[path] = f"use {KNOWN_IMPORTS[name]};\n" + files[path]
            rep.applied.append(Fix(path, "import", f"{code}: use {KNOWN_IMPORTS[name]}"))
        # E0599 `.abs()` ambiguity etc. are left to the model.
    return rep
