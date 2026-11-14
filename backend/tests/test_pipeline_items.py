"""Per-item translation and the PyO3 bridge, end to end in the Docker sandbox with a scripted fake LLM."""

import json
import subprocess

import pytest

from app.analysis.project import build_project
from app.config import settings
from app.pipeline import prompts, runner


def _image_ready() -> bool:
    try:
        r = subprocess.run(["docker", "image", "inspect", settings.sandbox_image], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return r.returncode == 0


pytestmark = pytest.mark.skipif(not _image_ready(), reason="sandbox image not built")

PROGRAM = """import sys


def double(x):
    return x * 2


def main():
    n = int(sys.stdin.read())
    print(double(n))


if __name__ == "__main__":
    main()
"""

SKELETON = """use std::io::Read;

// @fn double
fn double(x: i64) -> i64 {
    todo!()
}

// @fn main
fn main() {
    todo!()
}
"""

DOUBLE = """// @fn double
fn double(x: i64) -> i64 {
    x * 2
}
"""

MAIN = """// @fn main
fn main() {
    let mut s = String::new();
    std::io::stdin().read_to_string(&mut s).unwrap();
    let n: i64 = s.trim().parse().unwrap();
    println!("{}", double(n));
}
"""


async def emit(*_a):
    pass


async def test_large_units_are_translated_one_function_at_a_time(monkeypatch):
    calls = {"skeleton": 0, "items": []}

    async def fake_chat(messages, usage=None, temperature=0.2, variant=0, cheap=False):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system == prompts.TESTS_SYSTEM:
            return json.dumps(["4\n", "-3\n", "0\n"])
        if system == prompts.TARGETED_SYSTEM:
            return "[]"
        if "Rust SKELETON" in user:
            calls["skeleton"] += 1
            return f"```rust\n{SKELETON}```"
        if "Implement the Rust for the" in user:
            name = "double" if "item `double`" in user else "main"
            calls["items"].append(name)
            return f"```rust\n{DOUBLE if name == 'double' else MAIN}```"
        if "clippy" in user:
            return "no changes"
        raise AssertionError("whole-file translation must not be used for this unit: " + user[:80])

    monkeypatch.setattr(runner, "chat", fake_chat)
    monkeypatch.setattr(settings, "item_threshold_loc", 1)
    monkeypatch.setattr(settings, "unit_tests", False)
    monkeypatch.setattr(settings, "bridges", False)

    res = await runner.run_migration(build_project({"main.py": PROGRAM}), {}, emit)
    assert res["status"] == "equivalent", res["message"]
    assert calls["skeleton"] == 1 and calls["items"] == ["double", "main"]  # dependency order: callee first
    items = res["items"]["m_main"]
    assert [(i["id"], i["status"]) for i in items] == [("double", "done"), ("main", "done")]
    assert "todo!" not in res["files"]["src/main.rs"] and "x * 2" in res["files"]["src/main.rs"]


CALC_PY = """def add(a, b):
    return a + b
"""

MAIN_PY = """from calc import add

n = int(input())
print(add(n, 1))
"""

CALC_RS = """pub fn add(a: i64, b: i64) -> i64 {
    a + b
}
"""

MAIN_RS = """use crate::calc::add;
use std::io::Read;

fn main() {
    let mut s = String::new();
    std::io::stdin().read_to_string(&mut s).unwrap();
    let n: i64 = s.trim().parse().unwrap();
    println!("{}", add(n, 1));
}
"""

BRIDGE_LIB = """use pyo3::prelude::*;

#[pyfunction]
fn add(a: i64, b: i64) -> i64 {
    calc::add(a, b)
}

#[pymodule(name = "calc")]
fn bridge_init(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_function(wrap_pyfunction!(add, m)?)?;
    Ok(())
}
"""


async def test_python_module_can_be_swapped_for_rust_through_a_pyo3_bridge(monkeypatch):
    async def fake_chat(messages, usage=None, temperature=0.2, variant=0, cheap=False):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system == prompts.TESTS_SYSTEM:
            return json.dumps(["4\n", "-3\n", "0\n"])
        if system == prompts.TARGETED_SYSTEM:
            return "[]"
        if "PyO3 extension module" in user:
            return f"```rust\n{BRIDGE_LIB}```"
        if "Translate the Python module `calc`" in user:
            return f"```rust\n{CALC_RS}```"
        if "Translate the Python module" in user:
            return f"```rust\n{MAIN_RS}```"
        if "clippy" in user:
            return "no changes"
        raise AssertionError("unexpected prompt: " + user[:80])

    monkeypatch.setattr(runner, "chat", fake_chat)
    monkeypatch.setattr(settings, "unit_tests", False)

    res = await runner.run_migration(build_project({"calc.py": CALC_PY, "main.py": MAIN_PY}), {}, emit)
    assert res["status"] == "equivalent", res["message"]
    (bridge,) = res["bridges"]
    assert bridge["unit"] == "calc" and bridge["status"] == "verified", bridge
    assert bridge["tests_passed"] == bridge["tests_total"] >= 3
    assert "bridge/src/lib.rs" in bridge["files"] and "#[pymodule(" in bridge["files"]["bridge/src/lib.rs"]
