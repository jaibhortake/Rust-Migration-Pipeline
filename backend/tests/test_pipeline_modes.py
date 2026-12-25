"""Programs with arguments and files, libraries without a main program, enrichment, unfinished code, resume, cancel."""

import asyncio
import json

from conftest import needs_docker

from app.analysis.project import build_project
from app.config import settings
from app.pipeline import enrich, prompts, runner

pytestmark = needs_docker


async def quiet(*_a):
    pass


def script(monkeypatch, answers, unit=False):
    """A scripted model: the first (predicate, reply) whose predicate matches wins."""
    log = []

    async def fake_chat(messages, usage=None, temperature=0.2, variant=0, cheap=False):
        system, user = messages[0]["content"], messages[-1]["content"]
        log.append((system, user))
        for match, reply in answers:
            if match(system, user):
                return reply(user) if callable(reply) else reply
        if system == prompts.TARGETED_SYSTEM:
            return "[]"
        if "clippy" in user:
            return "no changes"
        raise AssertionError("unexpected prompt: " + user[:200])

    monkeypatch.setattr(runner, "chat", fake_chat)
    monkeypatch.setattr(settings, "unit_tests", unit)
    monkeypatch.setattr(settings, "bridges", False)
    return log


COPY_PY = """import sys


def main():
    src, dst = sys.argv[1], sys.argv[2]
    with open(src) as f:
        lines = f.read().split("\\n")
    with open(dst, "w") as f:
        for i, line in enumerate(lines):
            f.write(f"{i}:{line}\\n")
    print(len(lines))


if __name__ == "__main__":
    main()
"""
COPY_RS = """use std::fmt::Write;
fn main() {
    let a: Vec<String> = std::env::args().collect();
    let text = std::fs::read_to_string(&a[1]).unwrap();
    let mut out = String::new();
    let lines: Vec<&str> = text.split('\\n').collect();
    for (i, l) in lines.iter().enumerate() {
        writeln!(out, "{i}:{l}").unwrap();
    }
    std::fs::write(&a[2], out).unwrap();
    println!("{}", lines.len());
}
"""


async def test_arguments_and_files_are_compared(monkeypatch):
    inputs = [
        {"args": ["a.txt", "b.txt"], "files": {"a.txt": "x\ny\n"}},
        {"args": ["d/in.txt", "out.txt"], "files": {"d/in.txt": ""}},
        {"args": ["missing.txt", "out.txt"]},
    ]
    wrong = COPY_RS.replace("{i}:{l}", "{i}={l}")
    log = script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.TESTS_SYSTEM, json.dumps(inputs)),
            (lambda s, u: "behaviour differs" in u, f"```rust\n// file: src/main.rs\n{COPY_RS}```"),
            (lambda s, u: "Translate the Python module" in u, f"```rust\n{wrong}```"),
        ],
    )
    res = await runner.run_migration(build_project({"main.py": COPY_PY}), {}, quiet)
    assert res["status"] == "equivalent", res["message"]
    assert "command-line arguments" in log[0][1]
    fix = next(u for _, u in log if "behaviour differs" in u)
    assert "0:" in fix and "0=" in fix  # stdout is the same: only the written file shows the bug
    assert res["evidence"]["error_exits"] >= 1  # the missing file
    assert all("expected_files" in t for t in res["tests"])
    assert "args-and-files" in res["skills"]


LIB_PY = """class Acc:
    def __init__(self, start):
        self.n = start

    def add(self, k):
        self.n += k
        return self.n


def half(x):
    return x // 2


def same(x):
    return x
"""
DRIVER_PY = """import sys
from acc import Acc, half, same


def main():
    acc = Acc(0)
    for line in sys.stdin:
        p = line.split()
        if not p:
            continue
        if p[0] == "half":
            print(same(half(int(p[1]))))
        elif p[0] == "add":
            print(acc.add(int(p[1])))


if __name__ == "__main__":
    main()
"""
LIB_RS = """pub struct Acc { n: i64 }
impl Acc {
    pub fn new(start: i64) -> Self { Acc { n: start } }
    pub fn add(&mut self, k: i64) -> i64 { self.n += k; self.n }
}
"""
HALF_RS = "pub fn half(x: i64) -> i64 { x.div_euclid(2) }\npub fn same(x: i64) -> i64 { x }\n"
DRIVER_RS = """use crate::acc::{half, Acc};
fn main() {
    let mut acc = Acc::new(0);
    for line in std::io::stdin().lines() {
        let line = line.unwrap();
        let p: Vec<&str> = line.split_whitespace().collect();
        if p.is_empty() { continue; }
        match p[0] {
            "half" => println!("{}", half(p[1].parse().unwrap())),
            "add" => println!("{}", acc.add(p[1].parse().unwrap())),
            _ => {}
        }
    }
}
"""


async def test_a_library_is_migrated_through_a_generated_driver(monkeypatch):
    log = script(
        monkeypatch,
        [
            (
                lambda s, u: s == prompts.HARNESS_SYSTEM and "previous harness failed" not in u,
                "```python\nimport nothing_here\nif __name__ == '__main__':\n    print(1)\n```",
            ),
            (lambda s, u: s == prompts.HARNESS_SYSTEM, f"```python\n{DRIVER_PY}```"),
            (lambda s, u: s == prompts.UNIT_TESTS_SYSTEM, json.dumps(["add 3\nadd -5\nhalf -7\n", "half 9\n"])),
            (lambda s, u: "have no counterpart" in u, f"```rust\n// file: src/acc.rs\n{LIB_RS}{HALF_RS}```"),
            (lambda s, u: "Translate the Python module `acc`" in u, f"```rust\n{LIB_RS}```"),  # leaves half() out
            (lambda s, u: "Translate the Python module" in u, f"```rust\n{DRIVER_RS}```"),
        ],
    )
    checkpoints = []

    async def keep(data):
        checkpoints.append(json.loads(json.dumps(data)))

    project = build_project({"acc.py": LIB_PY})
    res = await runner.run_migration(project, {}, quiet, on_checkpoint=keep)
    assert res["status"] == "equivalent", res["message"]
    assert res["library"] and "pub mod acc;" in res["files"]["src/lib.rs"]
    assert "nothing_here" in next(u for s, u in log if "previous harness failed" in u)
    assert res["conformance"]["missing"] == [] and res["conformance"]["total"] == 5  # the driver is not counted
    assert res["evidence"]["line_coverage"] == 1.0 and "migrator_driver.py" in res["original_files"]

    # resume: the same driver, recorded cases and finished module are used again
    before = len(log)
    again = await runner.run_migration(project, {}, quiet, resume=checkpoints[-1])
    assert again["status"] == "equivalent", again["message"]
    asked = [u for s, u in log[before:]]
    assert not any("module `acc`" in u for u in asked) and all(s != prompts.HARNESS_SYSTEM for s, _ in log[before:])


HELLO = "def twice(x):\n    return x * 2\n\n\nprint(twice(int(input())))\n"
HELLO_RS = """fn twice(x: i64) -> i64 { x * 2 }
fn main() {
    let mut s = String::new();
    std::io::stdin().read_line(&mut s).unwrap();
    println!("{}", twice(s.trim().parse().unwrap()));
}
"""


async def test_code_that_still_has_stubs_is_never_called_equivalent(monkeypatch):
    stub = HELLO_RS + "#[allow(dead_code)]\nfn later() { todo!() }\n"
    script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.TESTS_SYSTEM, '["1\\n", "2\\n"]'),
            (lambda s, u: "Translate the Python" in u or "still `todo!()`" in u, f"```rust\n// file: src/main.rs\n{stub}```"),
        ],
    )
    monkeypatch.setattr(settings, "max_verify_attempts", 1)
    res = await runner.run_migration(build_project({"main.py": HELLO}), {}, quiet)
    assert res["status"] == "partial" and res["unfinished"] == 1
    assert res["evidence"]["tests_passed"] == res["evidence"]["tests_total"] and "unfinished" in res["message"]
    assert res["explanation"]["title"] == "Some functions were not written"


async def test_a_repair_that_makes_things_worse_is_not_delivered(monkeypatch):
    almost = HELLO_RS.replace("x * 2", "if x < 0 { 0 } else { x * 2 }")
    script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.TESTS_SYSTEM, '["1\\n", "2\\n", "-4\\n"]'),
            (lambda s, u: "behaviour differs" in u, f"```rust\n// file: src/main.rs\n{HELLO_RS.replace('x * 2', 'x * 3')}```"),
            (lambda s, u: "Translate the Python" in u, f"```rust\n{almost}```"),
        ],
    )
    monkeypatch.setattr(settings, "max_verify_attempts", 1)
    res = await runner.run_migration(build_project({"main.py": HELLO}), {}, quiet)
    assert res["status"] == "partial" and "x * 2" in res["files"]["src/main.rs"]
    assert res["evidence"]["tests_passed"] >= 2


async def test_enrichment_reaches_the_translator_and_the_result(monkeypatch):
    def describe(user):
        ids = [json.loads(ln[7:])["id"] for ln in user.splitlines() if ln.startswith("facts: ")]
        return json.dumps([{"id": i, "source": "doubles", "target": "fn twice(i64) -> i64", "tasks": ["x"]} for i in ids])

    log = script(
        monkeypatch,
        [
            (lambda s, u: s == enrich.SYSTEM, describe),
            (lambda s, u: s == prompts.TESTS_SYSTEM, '["1\\n"]'),
            (lambda s, u: "Translate the Python" in u, f"```rust\n{HELLO_RS}```"),
        ],
    )
    monkeypatch.setattr(settings, "enrichment", True)
    res = await runner.run_migration(build_project({"main.py": HELLO}), {}, quiet)
    assert res["status"] == "equivalent", res["message"]
    task = next(u for s, u in log if "Translate the Python" in u)
    assert "Target: fn twice(i64) -> i64" in task and "Ontology" in task
    assert res["enrichment"]["nodes"]["fn:m_main.twice"]["origin"] == "model"


async def test_cancelling_removes_the_container(monkeypatch):
    started = asyncio.Event()

    async def hang(*_a, **_k):
        started.set()
        await asyncio.sleep(60)

    monkeypatch.setattr(runner, "chat", hang)
    boxes = []
    make = runner.make_sandbox
    monkeypatch.setattr(runner, "make_sandbox", lambda: boxes.append(make()) or boxes[-1])
    t = asyncio.create_task(runner.run_migration(build_project({"main.py": HELLO}), {}, quiet))
    await asyncio.wait_for(started.wait(), 60)
    t.cancel()
    await asyncio.gather(t, return_exceptions=True)
    assert t.cancelled()
    r = await runner.Sandbox.run(boxes[0], ["true"])
    assert not r.ok  # the container is gone


COPY_CPP = """#include <fstream>
#include <iostream>
#include <string>
int main(int argc, char** argv) {
    if (argc < 3) return 2;
    std::ifstream in(argv[1]);
    if (!in) return 3;
    std::ofstream out(argv[2]);
    std::string line;
    int n = 0;
    while (std::getline(in, line)) out << n++ << ':' << line << '\\n';
    std::cout << n << std::endl;
}
"""


async def test_cpp_arguments_and_files_are_compared(monkeypatch):
    right = COPY_RS.replace("text.split('\\n')", "text.lines()")
    right = right.replace("&a[1]).unwrap()", "&a[1]).unwrap_or_else(|_| std::process::exit(3))")
    right = right.replace("    let text", "    if a.len() < 3 { std::process::exit(2) }\n    let text")
    inputs = [
        {"args": ["a.txt", "b.txt"], "files": {"a.txt": "x\ny\n"}},
        {"args": ["a.txt", "b.txt"], "files": {"a.txt": "last line without newline"}},
        {"args": ["only-one"]},
    ]
    log = script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.TESTS_SYSTEM, json.dumps(inputs)),
            (lambda s, u: "behaviour differs" in u, f"```rust\n// file: src/main.rs\n{right}```"),
            (lambda s, u: "Translate the C++" in u, f"```rust\n{right.replace('{i}:{l}', '{i}={l}')}```"),
        ],
    )
    res = await runner.run_migration(build_project({"main.cpp": COPY_CPP}), {}, quiet)
    assert res["status"] == "equivalent", res["message"]
    assert any("behaviour differs" in u for _, u in log)  # the written file gave the first version away
    assert res["evidence"]["error_exits"] == 1 and any(t.get("exit") == {"code": 2, "stderr": ""} for t in res["tests"])


ACC_H = """#pragma once
class Acc {
public:
    explicit Acc(long start) : n(start) {}
    long add(long k);
private:
    long n;
};
long half(long x);
"""
ACC_CPP = """#include "acc.h"
long Acc::add(long k) { n += k; return n; }
long half(long x) { return x / 2; }
"""
DRIVER_CPP = """#include <iostream>
#include <string>
#include "acc.h"
int main() {
    Acc acc(0);
    std::string op;
    long v;
    while (std::cin >> op >> v) {
        if (op == "half") std::cout << half(v) << "\\n";
        else if (op == "add") std::cout << acc.add(v) << "\\n";
    }
}
"""


async def test_a_cpp_library_is_migrated_through_a_generated_driver(monkeypatch):
    lib = LIB_RS + "pub fn half(x: i64) -> i64 { x / 2 }\n"
    script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.HARNESS_SYSTEM, f"```cpp\n{DRIVER_CPP}```"),
            (lambda s, u: s == prompts.UNIT_TESTS_SYSTEM, json.dumps(["add 3\nadd -5\nhalf -7\n", "half 9\n"])),
            (lambda s, u: "Translate the C++ module `acc`" in u, f"```rust\n{lib}```"),
            (lambda s, u: "Translate the C++ module" in u, f"```rust\n{DRIVER_RS}```"),
        ],
    )
    res = await runner.run_migration(build_project({"acc.h": ACC_H, "acc.cpp": ACC_CPP}), {}, quiet)
    assert res["status"] == "equivalent", res["message"]
    assert res["library"] and "pub mod acc;" in res["files"]["src/lib.rs"]
    assert res["conformance"]["missing"] == [] and res["evidence"]["line_coverage"] == 1.0


EXIT_PY = """import sys


def main():
    n = int(input())
    if n < 0:
        print("checking")
        sys.stderr.write(f"negative: {n}\\n")
        sys.exit(3)
    print(10 // n)


main()
"""


def exit_rs(status, on_bad):
    return f"""fn main() {{
    let mut s = String::new();
    std::io::stdin().read_line(&mut s).unwrap();
    let n: i64 = s.trim().parse().{on_bad};
    if n < 0 {{
        println!("checking");
        eprintln!("negative: {{n}}");
        std::process::exit({status});
    }}
    println!("{{}}", 10 / n);
}}
"""


async def test_error_exits_are_compared_and_repaired(monkeypatch):
    log = script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.TESTS_SYSTEM, json.dumps(["5\n", "3\n", "-2\n", "-9\n", "abc\n", "0\n"])),
            (lambda s, u: "differs from the original" in u and "exit status 3" in u, f"```rust\n// file: src/main.rs\n{exit_rs(3, 'unwrap_or(1)')}```"),
            (lambda s, u: "differs from the original" in u, f"```rust\n// file: src/main.rs\n{exit_rs(3, 'unwrap()')}```"),
            (lambda s, u: "Translate the Python module" in u, f"```rust\n{exit_rs(1, 'unwrap_or(1)')}```"),
        ],
    )
    res = await runner.run_migration(build_project({"main.py": EXIT_PY}), {}, quiet)
    assert res["status"] == "equivalent", res["message"]
    exits = [t["exit"] for t in res["tests"] if "exit" in t]
    assert {"code": 3, "stderr": "negative: -2\n"} in exits and sum("crash" in e for e in exits) == 2  # -9 shows nothing new
    assert res["evidence"]["error_exits"] == 3 and res["evidence"]["line_coverage"] == 1.0
    fixes = [u for _, u in log if "differs from the original" in u]
    assert len(fixes) == 2 and "[exit 1] negative: -" in fixes[0] and "ValueError" in fixes[1]


LONGEST_PY = """words = input().split()
best = max(words, key=len)
print(best, len(best))
for w in words:
    if len(w) > 3:
        print(w.upper())
"""
LONGEST_RS = """fn main() {
    let mut s = String::new();
    std::io::stdin().read_line(&mut s).unwrap();
    let words: Vec<&str> = s.split_whitespace().collect();
    let best = words.iter().rev().max_by_key(|w| w.chars().count()).unwrap();
    println!("{} {}", best, best.LENGTH);
    for w in &words {
        if w.chars().count() > 3 {
            println!("{}", w.to_uppercase());
        }
    }
}
"""


async def test_planted_bugs_lead_to_a_test_that_exposes_a_real_one(monkeypatch):
    bytes_, chars = LONGEST_RS.replace("LENGTH", "len()"), LONGEST_RS.replace("LENGTH", "chars().count()")
    log = script(
        monkeypatch,
        [
            (lambda s, u: s == prompts.TESTS_SYSTEM, json.dumps(["one three five\n", "a b\n", "word\n"])),
            (lambda s, u: "each of the bugs below" in u, json.dumps(["\u00e9t\u00e9 abc\n", "aa bb\n", "abc abcd\n"])),
            (lambda s, u: "differs from the original" in u, f"```rust\n// file: src/main.rs\n{chars}```"),
            (lambda s, u: "Translate the Python module" in u, f"```rust\n{bytes_}```"),
        ],
    )
    monkeypatch.setattr(settings, "mutation_tests", True)
    res = await runner.run_migration(build_project({"main.py": LONGEST_PY}), {}, quiet)
    assert res["status"] == "equivalent", res["message"]
    assert "best.chars().count()" in res["files"]["src/main.rs"]  # the first translation passed every ordinary test
    m = res["mutation"]
    assert m["real_bugs"] == 1 and m["planted"] >= 5 and m["caught"] / m["planted"] >= 0.7
    assert any(t["origin"] == "planted bug" for t in res["tests"]) and res["evidence"]["tests_passed"] == res["evidence"]["tests_total"]
    assert "characters / bytes" in next(u for _, u in log if "each of the bugs below" in u)
