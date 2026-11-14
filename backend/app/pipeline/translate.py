"""Per-item translation: a compilable skeleton first (all types, every fn as a signature with `todo!()`), then the
body of one function/class at a time in dependency order, with `cargo check` after each item and an item-scoped
repair when it fails. Large files no longer hit the model's output limit, and each repair is small."""

import re
from dataclasses import dataclass, field

from app.analysis.items import Item, extract_items, order_items
from app.config import settings
from app.pipeline import prompts

MARK = re.compile(r"^[ \t]*//[ \t]*@fn[ \t]+(\S+)[ \t]*$", re.M)


@dataclass
class ItemLog:
    id: str
    kind: str
    status: str = "pending"  # done | fixed | failed | skipped
    fixes: int = 0
    note: str = ""
    marked: list[str] = field(default_factory=list)


def _sig_end(src: str, start: int) -> int | None:
    """Index of the `{` or `;` that ends a fn signature (brackets and parentheses balanced)."""
    depth = 0
    for i in range(start, len(src)):
        c = src[i]
        if c in "([":
            depth += 1
        elif c in ")]":
            depth -= 1
        elif depth == 0 and c in "{;":
            return i
    return None


def _fn_extent(src: str, start: int) -> int | None:
    """End offset (exclusive) of the fn that starts at or after `start`: balances braces, skipping strings/comments."""
    i = _sig_end(src, start)
    if i is None:
        return None
    if src[i] == ";":  # a declaration without a body (trait method)
        return i + 1
    depth = 0
    n = len(src)
    while i < n:
        c = src[i]
        if c == "/" and src.startswith("//", i):
            i = src.find("\n", i)
            if i < 0:
                return None
            continue
        if c == "/" and src.startswith("/*", i):
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c == '"':
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
            continue
        if c == "'" and i + 2 < n and (src[i + 2] == "'" or src[i + 1] == "\\"):
            j = src.find("'", i + 2)
            i = n if j < 0 else j + 1
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return None


def marked_functions(src: str) -> dict[str, tuple[int, int]]:
    """name -> (start of marker line, end of fn) for every `// @fn` marker in src."""
    out: dict[str, tuple[int, int]] = {}
    for m in MARK.finditer(src):
        end = _fn_extent(src, m.end())
        if end is not None:
            out[m.group(1)] = (m.start(), end)
    return out


def replace_marked(skeleton: str, replacement: str) -> tuple[str, list[str], list[str]]:
    """Replace every marked fn in `skeleton` that also appears in `replacement`; returns (new text, replaced, unknown).
    Unknown markers (helpers the model added) are appended after the last fn of the same owner, else at the end."""
    new_fns = marked_functions(replacement)
    replaced: list[str] = []
    unknown: list[str] = []
    text = skeleton
    for name, (s, e) in sorted(new_fns.items(), key=lambda kv: -kv[1][0]):
        body = replacement[s:e]
        have = marked_functions(text)
        if name in have:
            hs, he = have[name]
            text = text[:hs] + body + text[he:]
            replaced.append(name)
        else:
            unknown.append(name)
            owner = name.split(".")[0]
            siblings = [(hs, he) for n, (hs, he) in have.items() if n.split(".")[0] == owner]
            if siblings:
                ins = max(he for _, he in siblings)
                text = text[:ins] + "\n\n" + body + text[ins:]
            else:
                text = text.rstrip() + "\n\n" + body + "\n"
    return text, replaced, unknown


def item_markers(item: Item) -> list[str]:
    """Marker names an item is expected to own."""
    if item.kind == "class":
        names = [f"{item.id}.{m}" for m in item.methods if m]
        return names + [f"{item.id}.new"]
    if item.kind == "function":
        return [item.id]
    return []


def markers_for_item(skeleton: str, item: Item) -> list[str]:
    """Markers in the skeleton that belong to this item (prefix match on the owner name, tolerant to renames)."""
    have = marked_functions(skeleton)
    want = set(item_markers(item))
    out = [n for n in have if n in want]
    if item.kind == "class":
        out += [n for n in have if n.split(".")[0] == item.id and n not in out]
    elif item.kind == "function":
        out += [n for n in have if n.split(".")[0] == item.id and n not in out]
    return out


def todo_count(src: str) -> int:
    return len(re.findall(r"\btodo!\(\)", src))


def plan_items(language: str, files: dict[str, str]) -> list[Item]:
    return order_items(extract_items(language, files))


def use_items(language: str, files: dict[str, str]) -> bool:
    if not settings.item_translation or settings.off("items"):
        return False
    loc = sum(len([ln for ln in t.splitlines() if ln.strip()]) for t in files.values())
    return loc >= settings.item_threshold_loc


def item_prompt(lang: str, unit: str, item: Item, skeleton: str, done: list[str], contract: str) -> str:
    return prompts.ITEM_TASK.format(
        lang=lang,
        item=item.id,
        unit=unit,
        contract=contract,
        skeleton=skeleton[:30000],
        done=", ".join(done) if done else "(none yet)",
        source=item.source[:20000],
    )
