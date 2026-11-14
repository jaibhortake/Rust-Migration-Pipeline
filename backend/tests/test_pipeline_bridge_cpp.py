"""C++ strangler bridge: a C++ unit is replaced by Rust behind a generated C ABI, and the original program still passes."""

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

UTIL_H = """#pragma once
int triple(int x);
"""
UTIL_CPP = """#include "util.h"
int triple(int x) { return x * 3; }
"""
MAIN_CPP = """#include <iostream>
#include "util.h"

int main() {
    int n;
    std::cin >> n;
    std::cout << triple(n) << std::endl;
    return 0;
}
"""

UTIL_RS = """pub fn triple(x: i64) -> i64 {
    x * 3
}
"""
MAIN_RS = """use crate::util::triple;
use std::io::Read;

fn main() {
    let mut s = String::new();
    std::io::stdin().read_to_string(&mut s).unwrap();
    let n: i64 = s.trim().parse().unwrap();
    println!("{}", triple(n));
}
"""

FFI_RS = """#[no_mangle]
pub extern "C" fn util_triple(x: i64) -> i64 {
    crate::util::triple(x)
}
"""
BRIDGE_H = """#pragma once
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif
int64_t util_triple(int64_t x);
#ifdef __cplusplus
}
#endif
"""
BRIDGE_CPP = """#include "util.h"
#include "util_bridge.h"

int triple(int x) { return static_cast<int>(util_triple(x)); }
"""


async def emit(*_a):
    pass


async def test_cpp_unit_can_be_swapped_for_rust_through_a_c_abi(monkeypatch):
    async def fake_chat(messages, usage=None, temperature=0.2, variant=0, cheap=False):
        system, user = messages[0]["content"], messages[-1]["content"]
        if system == prompts.TESTS_SYSTEM:
            return json.dumps(["4\n", "-3\n", "0\n"])
        if system == prompts.TARGETED_SYSTEM:
            return "[]"
        if "Write the pieces that let the ORIGINAL C++ program" in user:
            return (
                f"```rust\n// file: src/ffi.rs\n{FFI_RS}```\n"
                f"```cpp\n// file: bridge/util_bridge.h\n{BRIDGE_H}```\n"
                f"```cpp\n// file: bridge/util_bridge.cpp\n{BRIDGE_CPP}```"
            )
        if "Translate the C++ module `util`" in user:
            return f"```rust\n{UTIL_RS}```"
        if "Translate the C++ module" in user:
            return f"```rust\n{MAIN_RS}```"
        if "clippy" in user:
            return "no changes"
        raise AssertionError("unexpected prompt: " + user[:80])

    monkeypatch.setattr(runner, "chat", fake_chat)
    monkeypatch.setattr(settings, "unit_tests", False)

    project = build_project({"util.h": UTIL_H, "util.cpp": UTIL_CPP, "main.cpp": MAIN_CPP})
    res = await runner.run_migration(project, {}, emit)
    assert res["status"] == "equivalent", res["message"]
    (bridge,) = res["bridges"]
    assert bridge["unit"] == "util" and bridge["status"] == "verified", bridge
    assert bridge["tests_passed"] == bridge["tests_total"] >= 3
    assert {"bridge/src/ffi.rs", "bridge/bridge/util_bridge.h", "bridge/bridge/util_bridge.cpp"} <= set(bridge["files"])
