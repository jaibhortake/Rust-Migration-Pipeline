"""Planted bugs: small changes to the Rust that a good test suite must notice.

A suite that passes says little if it would also pass with a bug in the code. So bugs are planted on purpose, one at a
time, and the recorded tests are run against each. The share they catch measures the tests, not the translation; a bug
nobody catches points at behaviour that is not checked yet, and an input that catches it is a test worth having.

Besides the classic operators (+/-, </<=, constants, ...) there are ones for the mistakes translations really contain:
bytes instead of characters, the last of several equal maxima instead of the first, truncating instead of flooring."""

import random
import re
from dataclasses import asdict, dataclass


@dataclass
class Mutant:
    path: str
    line: int
    kind: str
    was: str
    now: str
    start: int
    end: int
    text: str  # replaces source[start:end]

    def apply(self, source: str) -> str:
        return source[: self.start] + self.text + source[self.end :]

    def public(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k in ("path", "line", "kind", "was", "now")}


# (kind, pattern, replacement). The first group is about translation mistakes and is always tried first.
TRANSLATION = [
    ("characters / bytes", r"\.chars\(\)\.count\(\)", ".len()"),
    ("characters / bytes", r"\.len\(\)", ".chars().count()"),
    ("first / last of equals", r"\.rev\(\)(\s*)\.(max_by|min_by)", r"\1.\2"),
    ("first / last of equals", r"\.(max_by_key|max_by|min_by_key|min_by)\(", r".rev().\1("),
    ("rounding of division", r"\.div_euclid\(([^()]*)\)", r".wrapping_div(\1)"),
    ("sign of remainder", r"\.rem_euclid\(([^()]*)\)", r".wrapping_rem(\1)"),
]
CLASSIC = [
    ("arithmetic", r" \+ ", " - "),
    ("arithmetic", r" - ", " + "),
    ("arithmetic", r" \* ", " + "),
    ("arithmetic", r" / ", " * "),
    ("arithmetic", r" % ", " / "),
    ("arithmetic", r" \+= ", " -= "),
    ("arithmetic", r" -= ", " += "),
    ("comparison", r" < ", " <= "),
    ("comparison", r" <= ", " < "),
    ("comparison", r" > ", " >= "),
    ("comparison", r" >= ", " > "),
    ("comparison", r" == ", " != "),
    ("comparison", r" != ", " == "),
    ("logic", r" && ", " || "),
    ("logic", r" \|\| ", " && "),
    ("logic", r"\btrue\b", "false"),
    ("logic", r"\bfalse\b", "true"),
    ("range", r"(?<=[\w)])\.\.=(?=[\w(])", ".."),
    ("range", r"(?<=[\w)])\.\.(?=[\w(])", "..="),
    ("constant", r"(?<![\w.#])\d+(?![\w.])", None),  # n + 1
]
# declarations, imports, attributes and matches on types hold no behaviour a test could see
SKIP_LINE = re.compile(r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:use|mod|impl|trait|struct|enum|type|fn|where|unsafe fn|const fn|async fn|#|//)\b|^\s*(?:#|//)")


def mask(src: str) -> str:
    """The source with comments and literals blanked, every character still at its place."""
    pat = r'//[^\n]*|/\*.*?\*/|b?r(#*)".*?"\1|b?"(?:\\.|[^"\\])*"|b?\'(?:\\[^\n]{1,8}?|[^\\\'\n])\''
    return re.sub(pat, lambda m: re.sub(r"[^\n]", "\x00", m.group()), src, flags=re.S)


def _sites(path: str, src: str, table: list) -> list[Mutant]:
    hidden, out = mask(src), []
    lines = src.splitlines()
    for kind, pattern, new in table:
        for m in re.finditer(pattern, hidden):
            line = hidden.count("\n", 0, m.start())
            if SKIP_LINE.match(lines[line]) or "\x00" in m.group():
                continue
            text = str(int(m.group()) + 1) if new is None else m.expand(new)
            begin = src.rfind("\n", 0, m.start()) + 1
            stop = src.find("\n", m.end())
            stop = len(src) if stop < 0 else stop
            changed = src[begin : m.start()] + text + src[m.end() : stop]
            out.append(Mutant(path, line + 1, kind, src[begin:stop].strip(), changed.strip(), m.start(), m.end(), text))
    return out


def plant(rust: dict[str, str], seed: int = 7) -> list[Mutant]:
    """Candidates in the order to try them: translation mistakes first, then classic ones spread over the code."""
    rng = random.Random(seed)
    special, classic = [], []
    for path, src in sorted(rust.items()):
        special += _sites(path, src, TRANSLATION)
        classic += _sites(path, src, CLASSIC)
    rng.shuffle(special)
    rng.shuffle(classic)
    # One per line before a second one on the same line, and all kinds before many of one kind (constants are plentiful).
    seen_line: dict[tuple, int] = {}
    seen_kind: dict[str, int] = {}
    ranked = []
    for m in classic:
        a = seen_line[(m.path, m.line)] = seen_line.get((m.path, m.line), -1) + 1
        b = seen_kind[m.kind] = seen_kind.get(m.kind, -1) + 1
        ranked.append((a, b, len(ranked), m))
    return special[:8] + [m for *_, m in sorted(ranked, key=lambda r: r[:3])]
