"""The sandbox itself, the skill files' Rust, and the delivered test suite, in the real container."""

import io
import re
import zipfile

import pytest
from conftest import needs_docker

from app.analysis.assess import analyze
from app.analysis.project import build_project
from app.knowledge.ontology import load_skills
from app.pipeline.deliver import crate_zip
from app.pipeline.runner import cargo_toml
from app.sandbox import Sandbox

pytestmark = needs_docker


@pytest.fixture
async def sb():
    s = Sandbox()
    await s.start()
    yield s
    await s.stop()


async def test_untrusted_code_is_confined(sb):
    script = """
import os, socket
print(os.getuid() != 0)
for name, act in [
    ("network", lambda: socket.create_connection(("1.1.1.1", 53), 2)),
    ("root", lambda: open("/etc/x", "w")),
    ("docker", lambda: os.stat("/var/run/docker.sock")),
]:
    try:
        act()
        print(name, "ALLOWED")
    except OSError:
        print(name, "refused")
"""
    r = await sb.run(["python3", "-c", script])
    assert r.stdout.split("\n")[:4] == ["True", "network refused", "root refused", "docker refused"], r.stderr


async def test_files_round_trip_and_links_are_ignored(sb):
    await sb.write_files("d", {"a/b.txt": "zwölf\n", "c": ""})
    await sb.run(["ln", "-s", "/etc/passwd", "link"], "d")
    files, complete = await sb.read_tree("d")
    assert complete and files == {"a/b.txt": "zwölf\n", "c": ""}
    await sb.write_files("d", {"new": "x"}, clean=True)
    assert (await sb.read_tree("d"))[0] == {"new": "x"}


async def test_limits_are_reported(sb):
    r = await sb.run(["sleep", "5"], timeout=1)
    assert r.timed_out and not r.ok
    r = await sb.run(["head", "-c", "3000000", "/dev/zero"])
    assert r.truncated
    r = await sb.run(["python3", "-c", "import sys; sys.stdout.buffer.write(b'\\xff')"])
    assert r.stdout == "\\xff"


async def test_starting_a_server_removes_only_its_own_leftovers(sb, monkeypatch):
    from app import sandbox

    mine = sandbox.owner()
    monkeypatch.setattr(sandbox, "owner", lambda: "someone-else")
    await sandbox.remove_orphans()
    assert (await sb.run(["true"])).ok
    monkeypatch.setattr(sandbox, "owner", lambda: mine)
    await sandbox.remove_orphans()
    assert not (await sb.run(["true"])).ok


async def build(sb, main: str):
    await sb.write_files("rust", {"Cargo.toml": cargo_toml([]), "src/main.rs": main}, clean=True)
    r = await sb.run(["cargo", "build", "--release", "--quiet", "--offline"], "rust", timeout=200)
    assert r.ok, r.stderr
    return await sb.run([sb.rust_exe()], "rust", "")


def attempt(convert, text: str) -> str:
    try:
        return f"Some({convert(text)})"
    except ValueError:
        return "None"


async def test_the_rust_in_the_skill_files_compiles_and_behaves_like_the_original_language(sb):
    code = {s.name: "\n".join(re.findall(r"```rust\n(.*?)```", s.text, re.S)) for s in load_skills()}
    mods = "".join(f"mod {n.replace('-', '_')} {{\n{c}\n}}\n" for n, c in code.items() if c)
    floats = [0.0, -0.0, 1.0, 0.1, 1e16, 1e15, 123456789.125, 1e-4, 1e-5, 1.5e300, 2.5e-7, 100.0, 1 / 3]
    streams = [0.0, 1.0, 0.1, 100000.0, 1000000.0, 1234567.0, 0.0001, 0.00001, 1 / 3, 999999.5, 123.456789, 1e100]
    pairs = [(7, 2), (-7, 2), (7, -2), (-7, -2), (6, 3), (-6, 3), (0, -5)]
    main = "#![allow(dead_code, unused_imports)]\n" + mods + "fn main() {\n"
    main += "".join(f'println!("{{}}", python_float_output::py_float({x!r}f64));\n' for x in floats)
    main += "".join(f'println!("{{}} {{}}", python_integers::floor_div({a}, {b}), python_integers::floor_mod({a}, {b}));\n' for a, b in pairs)
    main += 'println!("{}", first_maximum::first_longest(&["a", "bb", "cc"]).unwrap());\n'
    texts = ["7", " 7 ", "+7", "1_000", "_1", "1_", "1__0", "3.5", "", "-_1", "1e3", "abc", "inf"]
    main += "".join(f'println!("{{:?}} {{:?}}", python_number_parsing::py_int("{x}"), python_number_parsing::py_float_from("{x}"));\n' for x in texts)
    main += 'let t: Vec<char> = "héllo".chars().collect();\n'
    main += "".join(f'println!("{{}}", text_by_character::slice(&t, {a}, {b}));\n' for a, b in [(1, 3), (-3, 99), (4, 2)])
    main += "".join(f'println!("{{}}", cpp_stream_formatting::cout_f64({x!r}f64));\n' for x in streams) + "}\n"
    r = await build(sb, main)
    cpp = "#include <iostream>\nint main(){" + "".join(f"std::cout << {x!r} << '\\n';" for x in streams) + "}"
    await sb.write_files("c", {"m.cpp": cpp})
    c = await sb.run(["sh", "-c", "g++ m.cpp -o m && ./m"], "c", timeout=60)
    expected = [repr(x) for x in floats] + [f"{a // b} {a % b}" for a, b in pairs] + [max(["a", "bb", "cc"], key=len)]
    expected += [f"{attempt(int, x)} {attempt(float, x)}" for x in texts]
    expected += ["héllo"[a:b] for a, b in [(1, 3), (-3, 99), (4, 2)]] + c.stdout.split("\n")[:-1]
    assert r.stdout.split("\n")[:-1] == expected, r.stderr


CIN_CPP = """#include <iostream>
#include <string>
int main() {
    int n = 7, m = 8; double d = 1.5; std::string w = "-", l = "-"; char c = '-';
    std::cin >> n >> m; std::cout << n << ' ' << m << ' ' << bool(std::cin) << '\\n'; std::cin.clear();
    std::cin >> d; std::cout << std::fixed << d << ' ' << bool(std::cin) << '\\n'; std::cin.clear();
    std::cin >> c >> w; std::cout << c << w << ' ' << bool(std::cin) << '\\n'; std::cin.clear();
    std::getline(std::cin, l); std::cout << l << ' ' << bool(std::cin) << '\\n';
}
"""
CIN_RS = """fn main() {
    let (lo, hi) = (i64::from(i32::MIN), i64::from(i32::MAX));
    let mut cin = Cin::new();
    let n = cin.int(7, lo, hi);
    let m = cin.int(8, lo, hi);
    println!("{n} {m} {}", i32::from(cin.ok)); cin.ok = true;
    let d = cin.double(1.5);
    println!("{d:.6} {}", i32::from(cin.ok)); cin.ok = true;
    let c = cin.char().unwrap_or(b'-') as char;
    let w = cin.word().unwrap_or("-".into());
    println!("{c}{w} {}", i32::from(cin.ok)); cin.ok = true;
    let l = cin.line();
    println!("{} {}", l.clone().unwrap_or_default(), i32::from(l.is_some()));
}
"""


async def test_the_reader_for_formatted_input_behaves_like_cin(sb):
    skill = next(s.text for s in load_skills() if s.name == "cpp-formatted-input")
    await sb.write_files("c", {"m.cpp": CIN_CPP})
    assert (await sb.run(["g++", "m.cpp", "-o", "m"], "c", timeout=60)).ok
    await build(sb, re.search(r"```rust\n(.*?)```", skill, re.S).group(1) + CIN_RS)
    inputs = ["3.14 9 a b\nline two", "12abc 5\n", "abc", "99999999999 -99999999999 1", "-5 +6 -1.5e2 z zz\n\n", "- 3", "1 2 .5.5 q", "1 2 1e", "1 2 1e5x 7\n"]
    inputs += ["1\v2\f3", "1 2 5. x", "+-3", "1 2 abc d e\nf", "1 2 -e3", "2147483647 2147483648 3", "1 2 3 4 5\n", "1 2 3 4 5 6  \n7", "1 2 1e2.5 k"]
    for text in inputs:
        a, b = await sb.run(["./m"], "c", stdin=text), await sb.run([sb.rust_exe()], "c", stdin=text)
        assert a.stdout == b.stdout, text


COPY_RS = """use std::io::Read;
fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let mut s = String::new();
    std::io::stdin().read_to_string(&mut s).unwrap();
    let text = std::fs::read_to_string("in.txt").unwrap();
    std::fs::write("out/copy.txt", format!("{text}{}", args.join("|"))).unwrap_or_else(|_| {
        std::fs::create_dir("out").unwrap();
        std::fs::write("out/copy.txt", format!("{text}{}", args.join("|"))).unwrap();
    });
    print!("{:>6}\\n{s}", 0.1 + 0.2);
}
"""


async def test_the_downloaded_crate_passes_its_own_cargo_test_and_fails_when_broken(sb):
    project = build_project({"main.py": "print(input())\n"})
    a, mappings = analyze(project)
    case = {"stdin": "big\n" * 40_000, "args": ["a b", ""], "files": {"in.txt": "x\n"}, "origin": "llm"}
    case |= {"expected": "0.30000000000000004\n" + case["stdin"], "expected_files": {"in.txt": "x\n", "out/copy.txt": "x\na b|"}}
    res = {"status": "equivalent", "files": {"Cargo.toml": cargo_toml([]), "src/main.rs": COPY_RS}, "tests": [case], "original_files": project.files}
    p = {"name": "n", "language": "python", "files": project.files, "assessment": a, "mappings": mappings, "manifest": {}, "enrichment": {}}

    async def cargo_test(result):
        with zipfile.ZipFile(io.BytesIO(crate_zip(p, {"result": result, "signoff": None}))) as z:
            names = {n.removeprefix("migrated/"): z.read(n).decode() for n in z.namelist()}
        assert {"docs/graph.json", "docs/graph.cypher", "docs/PLAN.md", "docs/ontology.toml", "MIGRATION_REPORT.md", "original/main.py"} <= set(names)
        await sb.write_files("dl", names, clean=True)
        return await sb.run(["cargo", "test", "--release", "--offline"], "dl", timeout=200)

    r = await cargo_test(res)
    assert r.ok, r.stdout + r.stderr
    broken = {**case, "expected_files": {"in.txt": "x\n", "out/copy.txt": "other"}}
    r = await cargo_test({**res, "tests": [broken]})
    assert not r.ok and "files differ" in r.stdout

    exits = """fn main() {
    let a: Vec<String> = std::env::args().collect();
    if a.len() < 2 { println!("x"); eprintln!("usage: {} N", a[0]); std::process::exit(2); }
    let n: i32 = a[1].parse().unwrap();
    println!("{n}");
}
"""
    usage = {"stdin": "", "origin": "error exit", "expected": "x\n", "exit": {"code": 2, "stderr": "usage: <program> N\n"}}
    crash = {"stdin": "", "args": ["z"], "origin": "error exit", "expected": "", "exit": {"code": 1, "crash": "ValueError"}}
    files = {**res["files"], "src/main.rs": exits}
    r = await cargo_test({**res, "files": files, "tests": [usage, crash]})
    assert r.ok, r.stdout + r.stderr
    r = await cargo_test({**res, "files": files, "tests": [{**usage, "exit": {"code": 3, "stderr": "usage: <program> N\n"}}]})
    assert not r.ok and "expected status 3" in r.stdout
