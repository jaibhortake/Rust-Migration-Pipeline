"""Control-flow graph of one function, built from its syntax tree.

Edges use the shape {"source_node", "target_node", "relationship"}. Straight-line statements are merged into one step, so
the graph shows the decisions: branches, loops, early exits and error paths, which is where translations drift."""

import re

from tree_sitter import Node

from app.analysis.symbols import text

MAX_NODES = 80
_LOOPS = {"while_statement", "for_statement", "for_range_loop", "do_statement"}
_LEAVE = {"return_statement": "return", "raise_statement": "raise", "throw_statement": "throw"}
Preds = list[tuple[str, str]]  # (node, label of the edge that leaves it)


def _short(s: str, n: int = 70) -> str:
    s = re.sub(r"\s+", " ", s).strip()
    return s if len(s) <= n else s[: n - 1] + "…"


class _Builder:
    def __init__(self) -> None:
        self.edges: list[dict] = []
        self.count = 0
        self.breaks: list[Preds] = []
        self.continues: list[Preds] = []

    def node(self, line: int, label: str, preds: Preds) -> str:
        self.count += 1
        name = f"L{line}: {_short(label)}"
        self.link(preds, name)
        return name

    def link(self, preds: Preds, target: str) -> None:
        for src, rel in preds:
            e = {"source_node": src, "target_node": target, "relationship": rel}
            if e not in self.edges:
                self.edges.append(e)

    def block(self, n: Node | None, preds: Preds) -> Preds:
        """Statements in order; returns the open ends that flow into whatever comes next."""
        if n is None:
            return preds
        kids = n.named_children if n.type in ("block", "compound_statement", "module", "translation_unit") else [n]
        plain: list[Node] = []

        def flush(p: Preds) -> Preds:
            if not plain:
                return p
            extra = f" (+{len(plain) - 1} more)" if len(plain) > 1 else ""
            step = self.node(plain[0].start_point[0] + 1, _short(text(plain[0]), 60) + extra, p)
            plain.clear()
            return [(step, "next")]

        for c in kids:
            if c.type == "comment":
                continue
            if not self._is_control(c):
                plain.append(c)
                continue
            preds = self.control(c, flush(preds))
        return flush(preds)

    @staticmethod
    def _is_control(n: Node) -> bool:
        return (
            n.type in _LOOPS
            or n.type in _LEAVE
            or n.type
            in (
                "if_statement",
                "try_statement",
                "with_statement",
                "switch_statement",
                "match_statement",
                "break_statement",
                "continue_statement",
                "compound_statement",
            )
        )

    def control(self, n: Node, preds: Preds) -> Preds:
        line = n.start_point[0] + 1
        t = n.type
        if t == "compound_statement":
            return self.block(n, preds)
        if t in _LEAVE:
            self.link([(self.node(line, text(n), preds), _LEAVE[t])], "exit")
            return []
        if t == "break_statement":
            if self.breaks:
                self.breaks[-1] += [(p, "break" if r == "next" else r) for p, r in preds]
            return []
        if t == "continue_statement":
            if self.continues:
                self.continues[-1] += [(p, "continue" if r == "next" else r) for p, r in preds]
            return []
        if t == "with_statement":
            return self.block(n.child_by_field_name("body"), preds)
        if t == "if_statement":
            return self._if(n, line, preds)
        if t in _LOOPS:
            return self._loop(n, line, preds)
        if t == "try_statement":
            return self._try(n, line, preds)
        return self._switch(n, line, preds)

    def _if(self, n: Node, line: int, preds: Preds) -> Preds:
        cond = self.node(line, "if " + text(n.child_by_field_name("condition")), preds)
        out = self.block(n.child_by_field_name("consequence"), [(cond, "true")])
        other: Preds = [(cond, "false")]
        for alt in n.children_by_field_name("alternative"):
            if alt.type == "elif_clause":
                c = self.node(alt.start_point[0] + 1, "elif " + text(alt.child_by_field_name("condition")), other)
                out += self.block(alt.child_by_field_name("consequence"), [(c, "true")])
                other = [(c, "false")]
            else:
                body = alt.child_by_field_name("body") or (alt.named_children[-1] if alt.named_children else None)
                out += self.block(body, other)
                other = []
        return out + other

    def _loop(self, n: Node, line: int, preds: Preds) -> Preds:
        body = n.child_by_field_name("body")
        head_text = (
            text(n)[: (body.start_byte - n.start_byte)]
            if body is not None and n.type != "do_statement"
            else "do … while " + text(n.child_by_field_name("condition"))
        )
        head = self.node(line, head_text.rstrip(" :\n"), preds)
        self.breaks.append([])
        self.continues.append([])
        ends = self.block(body, [(head, "each iteration")])
        self.link([(p, "repeat" if r == "next" else r) for p, r in ends + self.continues.pop()], head)
        return [(head, "done"), *self.breaks.pop()]

    def _try(self, n: Node, line: int, preds: Preds) -> Preds:
        head = self.node(line, "try", preds)
        out = self.block(n.child_by_field_name("body"), [(head, "next")])
        final = None
        for c in n.named_children:
            body = c.child_by_field_name("body") or next((x for x in c.named_children if x.type in ("block", "compound_statement")), None)
            if c.type in ("except_clause", "except_group_clause", "catch_clause"):
                label = text(c)[: (body.start_byte - c.start_byte)] if body is not None else text(c)
                handler = self.node(c.start_point[0] + 1, label.rstrip(" :\n"), [(head, "on error")])
                out += self.block(body, [(handler, "next")])
            elif c.type == "else_clause":
                out = self.block(body, out)
            elif c.type == "finally_clause":
                final = body
        return self.block(final, out) if final is not None else out

    def _switch(self, n: Node, line: int, preds: Preds) -> Preds:
        subject = n.child_by_field_name("condition") or n.child_by_field_name("subject")
        head = self.node(line, ("switch " if n.type == "switch_statement" else "match ") + text(subject), preds)
        body = n.child_by_field_name("body")
        cases = [c for c in (body.named_children if body is not None else []) if c.type in ("case_statement", "case_clause")]
        out: Preds = []
        fall: Preds = []
        default = False
        self.breaks.append([])
        for c in cases:
            if c.type == "case_clause":  # Python: no fall-through
                label = text(c).split(":", 1)[0]
                out += self.block(c.child_by_field_name("consequence"), [(head, _short(label, 40))])
                default |= label.strip() == "case _"
                continue
            value = c.child_by_field_name("value")
            label = "case " + text(value) if value is not None else "default"
            default |= value is None
            fall = [(head, _short(label, 40)), *fall]
            for stmt in c.named_children:
                if value is None or stmt.id != value.id:
                    fall = self.block(stmt, fall)
        out += fall + self.breaks.pop()
        return out if default else [*out, (head, "no case matches")]


def build_cfg(body: Node | None) -> dict:
    """{"entry", "exit", "flow": [edges]}. `truncated` is set when the function has too many steps to be useful."""
    b = _Builder()
    b.link(b.block(body, [("entry", "start")]), "exit")
    out = {"entry": "entry", "exit": "exit", "flow": b.edges}
    if b.count > MAX_NODES:
        out["flow"], out["truncated"] = b.edges[: MAX_NODES * 2], True
    return out
