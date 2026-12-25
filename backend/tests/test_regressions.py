"""Defects found in review, one test each, with the guarantees that go with them."""

import random

import pytest

from app import db
from app.analysis.assess import analyze
from app.analysis.project import ProjectError, build_project, files_from_folder
from app.llm import client
from app.pipeline import bridge, translate
from app.pipeline.runner import Migration, compare, extract_files, judge
from app.sandbox import RunResult, SandboxError, _tar, decode
from app.verify import cases, fuzz, rustfix


def units(files):
    a, _ = analyze(build_project(files))
    return a, {u["id"]: u for u in a["units"]}


# ---- comparing outputs


def test_leading_whitespace_is_content():
    assert compare("    5\n", "5\n") == "diff"
    assert compare("a\n\n", "a") == "whitespace"


def test_float_tolerance_is_relative_so_small_numbers_are_not_all_equal():
    assert compare("0.000000000001", "0.0000000005") == "diff"
    assert compare("1000000000.1", "1000000000.2") == "numeric"
    assert compare("1e-12", "1.0000000000001e-12") == "numeric"
    assert compare("0.0", "-0.0") == "numeric"


def test_integers_are_never_compared_with_a_tolerance():
    assert compare("1000000000000", "1000000000001") == "diff"


def test_different_invalid_bytes_stay_different():
    assert decode(b"\xff") != decode(b"\xfe")


def test_truncated_or_failed_runs_never_match():
    case = {"stdin": "", "expected": "x"}
    assert judge(case, RunResult(0, "x", "")) == "exact"
    assert judge(case, RunResult(0, "x", "", truncated=True)) == "diff"
    assert judge(case, RunResult(1, "x", "")) == "diff"


def test_files_are_part_of_the_behaviour():
    case = {"stdin": "", "expected": "", "expected_files": {"out.txt": "1.5\n"}}
    assert judge(case, RunResult(0, "", "", files={"out.txt": "1.5000000000001\n"})) == "numeric"
    assert judge(case, RunResult(0, "", "", files={"out.txt": "2.5\n"})) == "diff"
    assert judge(case, RunResult(0, "", "", files={})) == "diff"
    assert judge(case, RunResult(0, "", "", files={"out.txt": "1.5\n", "extra": ""})) == "diff"


# ---- structure


def test_two_files_never_share_a_module_name():
    _, u = units({"a/b.py": "def f():\n    return 1\n", "a_b.py": "def g():\n    return 2\n", "main.py": "import a_b\nprint(a_b.g(), input())\n"})
    assert len(u) == 3 and all(len(x["files"]) == 1 for x in u.values())


def test_include_and_src_folders_form_one_unit():
    _, u = units(
        {
            "include/x.h": "int f(int);\n",
            "src/x.cpp": '#include "x.h"\nint f(int a){return a;}\n',
            "src/main.cpp": '#include <iostream>\n#include "x.h"\nint main(){int n;std::cin>>n;std::cout<<f(n);}\n',
        }
    )
    assert sorted(["include/x.h", "src/x.cpp"]) in [sorted(x["files"]) for x in u.values()]


def test_modules_in_a_cycle_with_the_entry_are_still_translated():
    a, u = units(
        {
            "main.py": "import h\ndef k():\n    return 1\nif __name__=='__main__':\n    print(h.f(input()))\n",
            "h.py": "import main\ndef f(x):\n    return main.k()\n",
        }
    )
    g = a["graph"]
    waves = Migration._waves(None, g["order"], u, g["entry"])
    assert sorted(x for w in waves for grp in w for x in grp) == sorted(u)
    assert g["entry"] in waves[-1][0]


def test_unsupported_sources_are_reported_not_dropped():
    a, _ = units({"main.cpp": "int main(){}", "fast.c": "int f(){return 1;}"})
    assert any("fast.c" in w for w in a["summary"]["warnings"])


def test_a_module_that_does_not_fit_the_prompt_is_refused_not_cut(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "max_unit_chars", 100)
    a, _ = units({"main.py": "def f(x):\n    return x\n" * 20 + "print(f(input()))\n"})
    assert a["summary"]["blockers"]


@pytest.mark.parametrize("path", ["../x.py", "/etc/x.py", "a/../../x.py", "C:\\x.py"])
def test_upload_paths_cannot_leave_the_project(path):
    with pytest.raises(ProjectError):
        build_project({path: "x = 1"})


def test_folder_upload_skips_dependencies_and_strips_the_root():
    got = files_from_folder({"proj/main.py": "a", "proj/node_modules/x.py": "b", "proj/pkg/m.py": "c", "proj/logo.png": "d"})
    assert got == {"main.py": "a", "pkg/m.py": "c"}


# ---- untrusted model output


def test_bridge_files_are_limited_to_the_expected_paths():
    evil = "```rust\n// file: a/../../../../evil.rs\nx\n```\n```rust\n// file: src/ffi.rs\ny\n```"
    assert bridge._files_from(evil, {"src/ffi.rs"}) == {"src/ffi.rs": "y\n"}


def test_crate_files_are_flat_modules_only():
    text = "\n".join(f"```rust\n// file: {p}\nx\n```" for p in ("src/a/b.rs", "src/lib.rs", "Cargo.toml", "build.rs", "src/ok.rs"))
    assert set(extract_files(text)) == {"src/ok.rs"}


def test_sandbox_refuses_to_write_outside_its_directory():
    for p in ("../x", "/etc/x", "a/../../x"):
        with pytest.raises(SandboxError):
            _tar({p: ""})


def test_overloads_with_the_same_marker_are_replaced_one_to_one():
    skeleton = "// @fn f\nfn f(a: i32) { todo!() }\n// @fn f\nfn f2(a: f64) { todo!() }\n"
    new, _, _ = translate.replace_marked(skeleton, "// @fn f\nfn f(a: i32) { one() }\n// @fn f\nfn f2(a: f64) { two() }\n")
    assert new.count("one()") == 1 and new.count("two()") == 1 and translate.todo_count(new) == 0


def test_todo_count_ignores_comments_and_strings():
    assert translate.todo_count('fn a() { todo!() }\n// todo!()\nfn b() { println!("todo!()"); unimplemented!("x") }') == 2


def test_imports_go_after_inner_attributes():
    files = {"src/main.rs": "#![allow(dead_code)]\nfn main(){}\n"}
    spans = [{"is_primary": True, "file_name": "src/main.rs"}]
    rustfix.apply_known_rewrites(files, [{"level": "error", "message": "cannot find type `HashMap` in this scope", "spans": spans}])
    assert files["src/main.rs"].startswith("#![allow(dead_code)]\nuse std::collections::HashMap;")


# ---- inputs


async def test_minimize_reaches_the_smallest_input():
    async def still_fails(s: str) -> bool:
        return "777" in s.split()

    assert (await fuzz.minimize("1000 2000 777", still_fails)).split() == ["777"]


def test_mutation_survives_huge_integers():
    assert isinstance(fuzz.mutations("9" * 5000, random.Random(1), 5), list)


def test_cases_with_args_and_files():
    text = '["1\\n", {"stdin": "", "args": ["-v", 3], "files": {"in/a.txt": "x"}}, {"files": {"../evil": "x"}}, {"other": 1}, 7]'
    got = cases.parse_cases(text)
    assert got == [{"stdin": "1\n"}, {"stdin": "", "args": ["-v", "3"], "files": {"in/a.txt": "x"}}, {"stdin": "7"}]


async def test_minimising_a_case_shrinks_files_too():
    async def still_fails(c: dict) -> bool:
        return "bad" in c.get("files", {}).get("a.txt", "")

    small = await cases.minimize_case({"stdin": "1 2 3", "files": {"a.txt": "ok\nok\nbad\nok\n"}}, still_fails, budget=60)
    assert small["files"]["a.txt"].strip() == "bad"


# ---- model client


async def test_unreachable_local_model_is_an_llm_error(monkeypatch):
    for k, v in {"ollama_base_url": "http://127.0.0.1:9", "llm_providers": "ollama", "cheap_llm": "ollama"}.items():
        monkeypatch.setattr(client.settings, k, v)
    with pytest.raises(client.LLMError):
        await client.chat([{"role": "user", "content": "x"}], cheap=True)


async def test_a_runaway_job_hits_the_call_budget(monkeypatch):
    monkeypatch.setattr(client.settings, "max_llm_calls_per_job", 2)
    monkeypatch.setattr(client.settings, "llm_providers", "groq")
    monkeypatch.setattr(client.settings, "groq_api_key", "x")

    async def fake(messages, temperature, usage, **_k):
        return "ok", False

    monkeypatch.setattr(client, "_groq", fake)
    usage = client.Usage()
    for i in range(2):
        await client.chat([{"role": "user", "content": f"{i}"}], usage)
    with pytest.raises(client.BudgetError):
        await client.chat([{"role": "user", "content": "3"}], usage)


# ---- storage


def test_human_edits_survive_a_running_enrichment():
    db.insert_project("p", "n", "python", {}, {"summary": {}}, {}, {})
    db.merge_enrichment("p", {"nodes": {"a": {"origin": "model", "source": "m"}}})
    db.merge_enrichment("p", {"nodes": {"a": {"origin": "human", "source": "h"}}}, human=True)
    db.merge_enrichment("p", {"nodes": {"a": {"origin": "model", "source": "m2"}, "b": {"origin": "model"}}, "stats": {"units": 2}})
    e = db.get_project("p")["enrichment"]
    assert e["nodes"]["a"]["source"] == "h" and "b" in e["nodes"] and e["stats"] == {"units": 2}


def test_a_database_from_the_first_release_is_upgraded(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite3"
    c = sqlite3.connect(path)
    c.executescript(
        "CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, language TEXT NOT NULL, files TEXT NOT NULL,"
        " assessment TEXT NOT NULL, mappings TEXT NOT NULL, created REAL NOT NULL);"
        "CREATE TABLE jobs (id TEXT PRIMARY KEY, project_id TEXT NOT NULL, status TEXT NOT NULL, events TEXT NOT NULL, result TEXT, created REAL NOT NULL);"
        "INSERT INTO projects VALUES ('p', 'n', 'python', '{}', '{}', '{}', 1);"
    )
    c.commit()
    c.close()
    db.connect(path)
    assert db.get_project("p")["enrichment"] == {} and db.get_job("none") is None


def test_a_harness_that_decides_types_at_run_time_is_sent_back():
    from app.pipeline.unit import harness_problem

    assert "getattr" in harness_problem("import inspect\ngetattr(x, 'y')(1)") and "inspect" in harness_problem("import inspect\n")
    assert harness_problem("if p[0] == 'half':\n    print(half(int(p[1])))\n") == ""


def test_the_first_of_equal_maxima_is_a_known_hazard():
    from app.analysis.assess import analyze
    from app.analysis.project import build_project

    for files in (
        {"m.py": "print(max(input().split(), key=len))\n"},
        {"m.cpp": "#include <algorithm>\nint main(){ int a[2]={1,1}; return *std::max_element(a, a+2) - 1; }\n"},
    ):
        assert "tie-order" in {r["rule"] for r in analyze(build_project(files))[0]["risks"]}


def test_text_length_in_characters_is_a_known_hazard():
    from app.analysis.assess import analyze
    from app.analysis.project import build_project

    for src in ("print(max(input().split(), key=len))\n", "print(sum(len(w) for w in input().split()))\n", "print(input().rjust(9))\n"):
        assert "str-index" in {r["rule"] for r in analyze(build_project({"m.py": src}))[0]["risks"]}


def test_markers_in_front_of_a_struct_or_impl_are_not_functions():
    from app.pipeline.translate import marked_functions, replace_marked, strip_markers, todo_count

    def code(new, add):
        return (
            "// @fn Big.new\n#[derive(Debug)]\npub struct Big {\n    pub v: i64,\n}\n\n// @fn Big.new\nimpl Big {\n    // @fn Big.new\n    /// Makes one.\n"
            f"    #[inline]\n    pub const fn new(v: i64) -> Self {{\n        {new}\n    }}\n}}\n\n// @fn Big.operator+\nimpl Add for Big {{\n"
            "    type Output = Big;\n\n"
            f"    // @fn Big.operator+\n    fn add(self, o: Big) -> Big {{\n        {add}\n    }}\n}}\n"
        )

    skeleton, done = code("todo!()", "todo!()"), code("Big { v }", "Big::new(self.v + o.v)")
    assert set(marked_functions(skeleton)) == {"Big.new", "Big.operator+"}
    text, replaced, unknown = replace_marked(skeleton, done[done.index("// @fn Big.new\nimpl") :])
    assert (text, sorted(replaced), unknown) == (done, ["Big.new", "Big.operator+"], []) and todo_count(text) == 0
    assert "@fn" not in strip_markers(text + "// @fn Literal (no methods)\n") and "/// Makes one." in strip_markers(text)


def test_how_a_run_ended_is_classified_and_compared():
    from app.pipeline.runner import judge
    from app.sandbox import RunResult
    from app.verify.exits import exit_of, signature, without_names

    trace = "Traceback (most recent call last):\n  File\nValueError: bad 'x'\n"
    assert exit_of("python", RunResult(0, "", "warning")) == {}
    assert exit_of("python", RunResult(1, "", trace))["crash"] == "ValueError: bad 'x'"
    assert exit_of("cpp", RunResult(2, "", "usage")) == {"code": 2, "stderr": "usage"}
    assert exit_of("cpp", RunResult(139, "", "")) is None and exit_of("cpp", RunResult(124, "", "", timed_out=True)) is None
    assert "crash" in exit_of("cpp", RunResult(134, "", "terminate called after throwing"))
    assert signature({"code": 1, "stderr": "bad 'x' 3"}) == signature({"code": 1, "stderr": "bad 'yy' 77"})
    assert without_names("usage: /w/orig/main.py N\nmain.py: xmain.py", ["/w/orig/main.py", "main.py"]) == "usage: <program> N\n<program>: xmain.py"

    chosen = {"stdin": "", "expected": "a", "exit": {"code": 2, "stderr": "bad 1"}}
    assert judge(chosen, RunResult(2, "a", "bad 1\n")) == "whitespace"
    for r in (RunResult(0, "a", "bad 1"), RunResult(1, "a", "bad 1"), RunResult(2, "a", "bad 2"), RunResult(2, "b", "bad 1")):
        assert judge(chosen, r) == "diff"
    crash = {"stdin": "", "expected": "a", "exit": {"code": 1, "crash": "ValueError"}}
    assert judge(crash, RunResult(101, "a", "panicked")) == "exact" and judge(crash, RunResult(0, "a", "")) == "diff"
    assert judge({"stdin": "", "expected": "a"}, RunResult(101, "a", "")) == "diff"


def test_bugs_are_planted_in_code_only():
    from app.verify.mutants import plant

    src = """use std::io;
fn f(w: &[String]) -> usize {
    let s = "a + b < 3"; // x + 4
    let n = w.iter().max_by_key(|x| x.len()).unwrap().chars().count();
    if n > 3 && s.is_empty() { return n + 1; }
    let c = '+';
    n
}
"""
    found = plant({"src/main.rs": src})
    assert {m.line for m in found} == {4, 5} and found[0].kind in ("characters / bytes", "first / last of equals")
    assert all(m.apply(src) != src and m.now in m.apply(src) for m in found)


def test_valid_cpp_that_the_parser_does_not_know_is_not_refused():
    from app.analysis.assess import analyze
    from app.analysis.project import build_project

    src = "#include <iostream>\nint main() {\n    double **a = new double *[3], **b = new double *[2];\n    std::cout << (a != b);\n}\n"
    s = analyze(build_project({"m.cpp": src}))[0]["summary"]
    assert s["blockers"] == [] and "line 3" in s["warnings"][0]
    assert analyze(build_project({"m.py": "def f(:\n    return 1\nprint(f())\n"}))[0]["summary"]["blockers"]


def test_command_lines_written_as_strings_are_understood():
    from app.verify.cases import parse_cases

    assert parse_cases('["240 46", "", "\'a b\' c"]', args_only=True) == [
        {"stdin": "", "args": ["240", "46"]},
        {"stdin": ""},
        {"stdin": "", "args": ["a b", "c"]},
    ]
    assert parse_cases('["{\\"args\\": [\\"-r\\", \\"IV\\"]}"]') == [{"stdin": "", "args": ["-r", "IV"]}]
    assert parse_cases('["{\\"a\\": 1}", "240 46"]') == [{"stdin": '{"a": 1}'}, {"stdin": "240 46"}]


def test_formatted_input_is_a_hazard_with_its_own_inputs():
    import random

    from app.analysis.assess import analyze
    from app.analysis.project import build_project
    from app.knowledge.ontology import select_skills
    from app.verify.fuzz import mutations

    src = "#include <iostream>\\nint main() {\\n    int n;\\n    std::cin >> n;\\n    std::cout << n;\\n}\\n".replace("\\\\n", "\\n")
    risks = analyze(build_project({"m.cpp": src}))[0]["risks"]
    assert any(r["rule"] == "cin-extract" for r in risks)
    assert "cpp-formatted-input" in {s.name for s in select_skills("cpp", {"risk:cin-extract"})}
    assert "5.5" in mutations("5", random.Random(1), 30, ["cin-extract"])


def test_functions_the_model_was_not_asked_for_are_not_taken_over():
    from app.pipeline.translate import replace_marked, todo_count

    skeleton = "// @fn a\nfn a() -> i32 { todo!() }\n\n// @fn main\nfn main() { todo!() }\n"
    reply = '// @fn a\nfn a() -> i32 { helper() }\n// @fn helper\nfn helper() -> i32 { 1 }\n// @fn main\nfn main() { println!("a guess") }\n'
    text, replaced, unknown = replace_marked(skeleton, reply, ["a"])
    assert replaced == ["a"] and unknown == ["helper"] and todo_count(text) == 1 and "guess" not in text


def test_the_first_difference_shows_invisible_characters():
    from app.pipeline.runner import first_difference

    assert first_difference("a\nb: \n", "a\nb:\n") == "First difference in line 2: expected 'a\\nb: \\n', got 'a\\nb:\\n'"
    assert "exit status" in first_difference("a", "a")
