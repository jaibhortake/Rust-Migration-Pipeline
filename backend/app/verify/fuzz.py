"""Mutation of test inputs (no LLM) and delta-debugging minimisation of failing inputs.

Mutations are structure preserving (numbers replaced, lines duplicated/dropped/swapped). When the static analysis
flagged hazards, the mutation mix is biased toward the values that expose them: negative numbers for floor
division, huge values for overflow, repeated keys for ordering, boundaries for off-by-one loops.
"""

import random
import re
from collections.abc import Awaitable, Callable

_NUM = re.compile(r"-?\d+")

# risk rule -> extra mutation operators that target it
HAZARD_OPS: dict[str, list[str]] = {
    "floor-div": ["negate", "negate", "boundary"],
    "modulo": ["negate", "negate"],
    "big-int": ["huge", "huge", "grow"],
    "unsigned-wrap": ["boundary", "negate", "huge"],
    "dict-order": ["dup_token", "shuffle_tokens"],
    "set-order": ["dup_token", "shuffle_tokens"],
    "round": ["half"],
    "float-print": ["huge", "tiny", "wide"],
    "cout-float": ["wide", "wide", "half"],
    "int-parse": ["loose", "half"],
    "str-index": ["empty_token", "dup_token", "accent"],
    "recursion": ["grow", "grow"],
    "char-arith": ["boundary"],
    "uninit": ["boundary", "dup_line"],
    "cin-extract": ["half", "misfit", "misfit"],
    "manual-memory": ["dup_line", "drop_line", "grow"],
    "pointer-arith": ["dup_line", "drop_line", "boundary"],
}
BASE_OPS = ["boundary", "negate", "grow", "shrink", "dup_line", "drop_line", "swap_lines"]


def hazard_hints(rules: list[str]) -> list[str]:
    """Prompt lines telling the test generator what the analysis found worth probing."""
    text = {
        "floor-div": "integer division / modulo with NEGATIVE operands (Python floors, Rust truncates)",
        "modulo": "modulo with negative left operands",
        "big-int": "values large enough to overflow 64-bit integers (e.g. 10^18 and products of such values)",
        "unsigned-wrap": "subtractions that go below zero and sizes of 0",
        "dict-order": "several keys inserted in non-sorted order, repeated keys, keys that collide",
        "set-order": "sets built in non-sorted order",
        "round": "values exactly halfway between integers (x.5)",
        "float-print": "very large, very small and non-terminating floats (1e16, 1e-7, 1/3)",
        "str-index": "empty strings, single characters, slices past the end, non-ASCII characters",
        "recursion": "inputs that force deep recursion (long chains, large n)",
        "exceptions": "inputs that trigger every error path (invalid values, missing items, division by zero)",
        "generator": "empty sequences and sequences consumed more than once",
        "char-arith": "characters at the ends of their ranges (a, z, 0, 9) and non-letters",
        "cout-float": "results of a million and more, below 0.0001, and with more than 6 significant digits",
        "int-parse": "numbers written unusually ( 7 , +7, 1_000) and text that is not a number (3.5 for an integer, abc)",
        "cin-extract": "numbers that fit their type only in part (3.5, 12abc), do not fit at all (abc, 99999999999) or are missing at the end",
        "uninit": "code paths that read a variable before any assignment",
        "manual-memory": "insert/remove sequences that empty the structure and refill it",
        "pointer-arith": "removing the first, last and only elements; empty lists",
        "variant-visit": "every alternative of the variant and the error alternative",
    }
    return [text[r] for r in dict.fromkeys(rules) if r in text]


def _numbers(text: str) -> list[re.Match[str]]:
    """Integers in the text. Extremely long digit strings are left alone (Python refuses to convert them)."""
    return [m for m in _NUM.finditer(text) if len(m.group()) <= 400]


def mutations(seed: str, rng: random.Random, n: int = 6, hazards: list[str] | None = None) -> list[str]:
    out: list[str] = []
    nums = _numbers(seed)
    lines = seed.splitlines()
    ops = list(BASE_OPS)
    for h in hazards or []:
        ops += HAZARD_OPS.get(h, [])
    for _ in range(n * 4):
        if len(out) >= n:
            break
        op = rng.choice(ops)
        m = seed
        if op in ("boundary", "negate", "grow", "shrink", "huge", "tiny", "half", "misfit", "wide", "loose") and nums:
            tok = rng.choice(nums)
            v = int(tok.group())
            new = {
                "boundary": str(rng.choice([0, 1, -1, 2, 10, 100])),
                "negate": str(-v),
                "grow": str(v * rng.choice([2, 10]) + 1),
                "shrink": str(v // 2),
                "huge": str(rng.choice([2**31 - 1, 2**31, 2**63 - 1, 10**18, -(2**63)])),
                "tiny": "0",
                "half": f"{v}.5",
                "wide": rng.choice(["1500000", "1234567.8", "0.00001234", "0.1", "1e7"]),
                "loose": rng.choice([f" {v} ", f"+{abs(v)}", "1_000", f"{v}x", "1e3"]),
                "misfit": rng.choice([f"{v}x", "x", f"+{abs(v)}", "99999999999", f"{v}-1"]),
            }[op]
            m = seed[: tok.start()] + new + seed[tok.end() :]
        elif op == "dup_line" and len(lines) > 1:
            i = rng.randrange(1, len(lines))
            m = "\n".join(lines[: i + 1] + [lines[i]] + lines[i + 1 :]) + "\n"
        elif op == "drop_line" and len(lines) > 2:
            i = rng.randrange(1, len(lines))
            m = "\n".join(lines[:i] + lines[i + 1 :]) + "\n"
        elif op == "swap_lines" and len(lines) > 2:
            i, j = rng.sample(range(1, len(lines)), 2)
            ls = lines[:]
            ls[i], ls[j] = ls[j], ls[i]
            m = "\n".join(ls) + "\n"
        elif op in ("dup_token", "shuffle_tokens", "empty_token") and lines:
            i = rng.randrange(len(lines))
            toks = lines[i].split()
            if len(toks) > 1:
                if op == "dup_token":
                    toks.insert(rng.randrange(len(toks)), rng.choice(toks))
                elif op == "shuffle_tokens":
                    rng.shuffle(toks)
                else:
                    toks.pop(rng.randrange(len(toks)))
                ls = lines[:]
                ls[i] = " ".join(toks)
                m = "\n".join(ls) + "\n"
        elif op == "accent" and (letters := [k for k, ch in enumerate(seed) if ch.isascii() and ch.isalpha()]):
            k = rng.choice(letters)
            m = seed[:k] + rng.choice("éß中") + seed[k + 1 :]
        if m != seed and m not in out:
            out.append(m)
    return out


async def minimize(failing: str, still_fails: Callable[[str], Awaitable[bool]], budget: int = 40) -> str:
    """ddmin over lines, then over whitespace-separated tokens. still_fails(input) must re-run BOTH programs and
    return True only when the original accepts the input and the outputs still differ."""
    best = failing
    calls = 0

    async def reduce(parts: list[str], join: str) -> list[str]:
        nonlocal calls
        n = 2
        while len(parts) >= 2 and calls < budget:
            chunk = max(1, len(parts) // n)
            reduced = False
            for i in range(0, len(parts), chunk):
                cand = parts[:i] + parts[i + chunk :]
                if not cand:
                    continue
                calls += 1
                if await still_fails(join.join(cand) + ("\n" if join == "\n" else "")):
                    parts, n, reduced = cand, max(n - 1, 2), True
                    break
                if calls >= budget:
                    break
            if not reduced:
                if chunk == 1:
                    break
                n = min(len(parts), n * 2)
        return parts

    lines = best.splitlines()
    if len(lines) > 1:
        reduced = await reduce(lines, "\n")
        if len(reduced) < len(lines):
            best = "\n".join(reduced) + "\n"
    if best.count("\n") <= 1:  # one long line, e.g. a list of numbers
        words = best.split()
        if len(words) > 2:
            shorter = await reduce(words, " ")
            if len(shorter) < len(words):
                best = " ".join(shorter)
    # shrink numbers toward zero, last one first: a replacement moves the offsets of everything after it
    for tok in reversed(_numbers(best)[:10]):
        v = int(tok.group())
        for smaller in (0, 1, v // 2):
            if smaller == v or calls >= budget:
                continue
            cand = best[: tok.start()] + str(smaller) + best[tok.end() :]
            calls += 1
            if await still_fails(cand):
                best = cand
                break
    return best
