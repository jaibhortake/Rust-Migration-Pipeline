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
        raw = re.compile(r'b?r(#*)"').match(src, i) if c in "br" and not (i and (src[i - 1].isalnum() or src[i - 1] == "_")) else None
        if raw:  # r#"..."#: no escapes, ends at the matching number of #
            j = src.find('"' + raw.group(1), raw.end())
            i = n if j < 0 else j + 1 + len(raw.group(1))
            continue
        if c == '"':
            i += 1
            while i < n and src[i] != '"':
                i += 2 if src[i] == "\\" else 1
            i += 1
            continue
        if c == "'" and i + 2 < n and (src[i + 2] == "'" or src[i + 1] == "\\"):
            j = src.find("'", i + 3 if src[i + 1] == "\\" else i + 2)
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


# Models also put markers before a struct or an impl. Taking the whole block for a function would make edits overlap.
_FN_NEXT = re.compile(
    r"""(?:\s+|//[^\n]*(?:\n|$)|\#\[[^\n]*\])*
        (?:(?:pub(?:\([^)]*\))?|default|const|async|unsafe|extern(?:\s+"[^"]*")?)\s+)*fn\b""",
    re.X,
)


def _marked(src: str) -> list[tuple[str, int, int]]:
    """(name, start of marker line, end of fn) for every `// @fn` marker, in source order. C++ overloads share a name."""
    out = []
    for m in MARK.finditer(src):
        if not _FN_NEXT.match(src, m.end()):
            continue
        end = _fn_extent(src, m.end())
        if end is not None:
            out.append((m.group(1), m.start(), end))
    return out


def strip_markers(src: str) -> str:
    """The markers are only for this pipeline; they do not belong in the delivered code."""
    return re.sub(r"^[ \t]*//[ \t]*@fn\b[^\n]*\n", "", src, flags=re.M)


def marked_functions(src: str) -> dict[str, tuple[int, int]]:
    """name -> (start of marker line, end of fn); for overloads, the last one."""
    return {name: (s, e) for name, s, e in _marked(src)}


def marked_code(src: str, names: list[str]) -> str:
    """The text of every marked fn (all overloads) with one of these names."""
    return "\n\n".join(src[s:e] for name, s, e in _marked(src) if name in names)


def _fn_name(body: str) -> str:
    m = re.search(r"\bfn\s+(\w+)", body)
    return m.group(1) if m else ""


def replace_marked(skeleton: str, replacement: str, only: list[str] | None = None) -> tuple[str, list[str], list[str]]:
    """Replace every marked fn in `skeleton` that also appears in `replacement`; returns (new text, replaced, unknown).
    Overloads share a marker name, so they are matched by their Rust fn name first and then by position.
    With `only`, other functions of the skeleton stay as they are: a model asked for one function sometimes returns all of
    them, and those it wrote without having seen their source.
    Unknown markers (helpers the model added) are appended after the last fn of the same owner, else at the end."""
    replaced: list[str] = []
    unknown: list[str] = []
    text = skeleton
    slots = _marked(skeleton)
    free = list(range(len(slots)))
    edits: list[tuple[int, int, str]] = []
    extra: list[tuple[str, str]] = []
    pending = [(name, replacement[s:e]) for name, s, e in _marked(replacement)]
    if only is not None:
        foreign = {name for name, _, _ in slots} - set(only)
        pending = [(name, body) for name, body in pending if name not in foreign]
    for exact in (True, False):
        rest = []
        for name, body in pending:
            hit = next((i for i in free if slots[i][0] == name and (not exact or _fn_name(skeleton[slots[i][1] : slots[i][2]]) == _fn_name(body))), None)
            if hit is None:
                rest.append((name, body))
                continue
            free.remove(hit)
            edits.append((slots[hit][1], slots[hit][2], body))
            if name not in replaced:
                replaced.append(name)
        pending = rest
    extra = pending
    for s, e, body in sorted(edits, reverse=True):
        text = text[:s] + body + text[e:]
    for name, body in extra:
        unknown.append(name)
        owner = name.split(".")[0]
        siblings = [e for n, _, e in _marked(text) if n.split(".")[0] == owner]
        if siblings:
            ins = max(siblings)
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


_STUB = re.compile(r"\b(?:todo|unimplemented)!\s*[(\[{]")


def _code_only(src: str) -> str:
    src = re.sub(r"/\*.*?\*/|//[^\n]*", "", src, flags=re.S)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', src, flags=re.S)


def todo_count(src: str) -> int:
    """Function bodies that were never written. They compile, so only this check stops them from being delivered."""
    return len(_STUB.findall(_code_only(src)))


def plan_items(language: str, files: dict[str, str], is_entry: bool = False) -> list[Item]:
    items = extract_items(language, files)
    if is_entry and language == "python":
        # The entry file's top-level statements are the program itself: they belong to `fn main`.
        glob = next((it for it in items if it.kind == "globals"), None)
        main = next((it for it in items if it.id == "main" and it.kind == "function"), None)
        if glob is not None and main is not None:
            main.source += "\n\n# top-level statements of the file\n" + glob.source
            main.deps = [i.id for i in items if i.id not in ("main", "globals") and re.search(rf"\b{re.escape(i.id)}\b", main.source)]
        elif glob is not None:
            items.append(Item("main", "function", glob.file, glob.start, glob.end, glob.source, [i.id for i in items if i.kind != "globals"]))
    return order_items(items)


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
        skeleton=skeleton,
        done=", ".join(done) if done else "(none yet)",
        source=item.source,
    )
