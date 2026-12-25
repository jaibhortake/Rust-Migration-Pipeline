"""Incremental ("strangler") migration bridges.

After a project is migrated and verified as a whole, one module at a time can be swapped into the ORIGINAL program:
  Python: a PyO3 extension module (`<unit>.so`) replaces `<unit>.py`; the rest of the Python code is untouched.
  C++:    a `staticlib` with an `extern "C"` surface, plus a generated `<unit>_bridge.cpp` that implements the
          original header by calling into Rust; the other translation units compile unchanged and link against it.
Each bridge is built in the sandbox and the hybrid program is run on the recorded tests. The delivered zip contains the
bridge sources, the build commands and the verdict, so a team can migrate module by module in production.
"""

import re

from app.analysis.project import is_cpp_header, is_cpp_source
from app.config import settings
from app.llm.client import LLMError
from app.pipeline import prompts
from app.verify import cases

MAX_BRIDGES = 2


def _files_from(text: str, allowed: set[str]) -> dict[str, str]:
    """`// file: <path>` blocks, only for the paths that were asked for: the reply is untrusted, and its paths end up in
    the sandbox and in the downloaded zip."""
    out: dict[str, str] = {}
    for b in re.findall(r"```[a-zA-Z+]*[ \t]*\n(.*?)```", text, re.DOTALL):
        m = re.match(r"\s*//\s*file:\s*(\S+)\s*\n", b)
        if m and (path := m.group(1).removeprefix("./")) in allowed:
            out[path] = b[m.end() :].strip() + "\n"
    return out


def candidates(migration) -> list[dict]:
    """Non-entry units that other units import: the ones worth swapping in first."""
    g = migration.assessment["graph"]
    units = {u["id"]: u for u in migration.assessment["units"]}
    entry = g["entry"]
    used_by: dict[str, int] = {}
    for u in units.values():
        for d in u["deps"]:
            used_by[d] = used_by.get(d, 0) + 1
    out = [units[u] for u in units if u != entry and used_by.get(u) and f"src/{u}.rs" in migration.rust]
    out.sort(key=lambda u: (-used_by.get(u["id"], 0), u["loc"]))
    return out[:MAX_BRIDGES]


class BridgeBuilder:
    def __init__(self, migration):
        self.m = migration
        self.sb = migration.sb

    async def run(self) -> list[dict]:
        results = []
        for u in candidates(self.m):
            try:
                results.append(await self._one(u))
            except LLMError as e:
                results.append({"unit": u["id"], "status": "skipped", "reason": f"LLM unavailable: {str(e)[:120]}", "files": {}})
            except Exception as e:  # the bridge is an extra deliverable; never fail the job
                results.append({"unit": u["id"], "status": "skipped", "reason": f"{type(e).__name__}: {str(e)[:160]}", "files": {}})
        return results

    async def _one(self, u: dict) -> dict:
        uid = u["id"]
        await self.m.emit("bridge", "running", {"module": uid, "phase": "writing the bridge"})
        if self.m.project.language == "python":
            res = await self._python(u)
        else:
            res = await self._cpp(u)
        await self.m.emit("bridge", "ok" if res["status"] == "verified" else "failed", {"module": uid, "status": res["status"]})
        return res

    # ------------------------------------------------------------ shared
    def _api(self, uid: str) -> str:
        from app.pipeline.runner import public_api

        return public_api(self.m.rust[f"src/{uid}.rs"], 120)

    def _crate_dir(self, uid: str, kind: str) -> str:
        return f"bridge_{uid}"

    async def _write_crate(self, uid: str, crate_type: str, lib_rs: str, extra: dict[str, str], name: str) -> None:
        deps = ""
        if crate_type == "cdylib":
            deps = 'pyo3 = { version = "0.23", features = ["extension-module"] }\n'
        from app.mapping.libraries import crates_for

        deps += "".join(x + "\n" for x in crates_for(self.m.mappings.get("libraries", [])))
        files = {
            "Cargo.toml": f'[package]\nname = "{name}"\nversion = "0.1.0"\nedition = "2021"\n\n[lib]\nname = "{name}"\ncrate-type = ["{crate_type}"]\n\n'
            f"[dependencies]\n{deps}\n[profile.release]\nopt-level = 2\noverflow-checks = true\n"
        }
        # the migrated modules the bridged unit depends on come along, so `crate::<dep>` keeps resolving
        mods = [p[4:-3] for p in self.m.rust if p != "src/main.rs"]
        files |= {f"src/{mod}.rs": self.m.rust[f"src/{mod}.rs"] for mod in mods}
        header = "#![allow(dead_code, unused_imports, clippy::all)]\n" + "".join(f"pub mod {mod};\n" for mod in mods)
        files["src/lib.rs"] = header + lib_rs
        self.crate_files = {f"bridge/{k}": v for k, v in files.items()}  # what is delivered builds exactly like what was tested
        await self.sb.write_files(self._crate_dir(uid, crate_type), {**files, **extra}, clean=True)

    async def _build(self, uid: str, crate_type: str):
        cmd = ["cargo", "build", "--release", "--quiet", "--color", "never", "--offline"]
        return await self.sb.run(cmd, self._crate_dir(uid, crate_type), timeout=settings.build_timeout_s)

    # ------------------------------------------------------------ python
    async def _python(self, u: dict) -> dict:
        uid = u["id"]
        src_path = u["files"][0]
        modname = src_path[:-3].split("/")[-1]
        names = self._py_names_used(modname)
        task = prompts.PY_BRIDGE_TASK.format(
            modname=modname,
            unit=uid,
            names=", ".join(names) or "(whatever the module defines)",
            api=self._api(uid),
            source=self.m.project.files[src_path],
        )
        from app.pipeline.runner import extract_block, extract_files

        lib = extract_block(await self.m.ask(prompts.TRANSLATE_SYSTEM.format(lang="Python"), task))
        err = ""
        for attempt in range(3):
            await self._write_crate(uid, "cdylib", lib, {}, modname)
            r = await self._build(uid, "cdylib")
            if r.ok:
                break
            err = r.stderr
            if attempt == 2:
                return {
                    "unit": uid,
                    "status": "build_failed",
                    "reason": err.strip().splitlines()[0][:200] if err.strip() else "build failed",
                    "files": {"bridge/src/lib.rs": lib},
                }
            fix = await self.m.ask(
                prompts.TRANSLATE_SYSTEM.format(lang="Python"),
                f"Current src/lib.rs:\n```rust\n{lib}```\n\n" + prompts.FIX_BRIDGE.format(errors=err[-5000:]),
            )
            lib = extract_files(fix, "src/lib.rs").get("src/lib.rs") or lib
        # hybrid: the original program with <modname>.py replaced by the extension module
        await self.sb.write_files("hybrid", {p: t for p, t in self.m.project.files.items() if p != src_path}, clean=True)
        so_src = f"{self.sb.target_dir}/release/lib{modname}.so"
        cp = await self.sb.run(["cp", so_src, f"{self.sb.root}/hybrid/{src_path[:-3]}.so"], ".")
        if not cp.ok:
            return {"unit": uid, "status": "build_failed", "reason": "extension module not produced", "files": {"bridge/src/lib.rs": lib}}
        passed, failures = await self._run_hybrid(["python3", f"{self.sb.root}/hybrid/{self.m.entry_files[0]}"])
        status = "verified" if passed == len(self.m.cases) else "mismatch"
        files = {**self.crate_files, "bridge/README.md": self._py_readme(modname, uid)}
        return {
            "unit": uid,
            "status": status,
            "tests_passed": passed,
            "tests_total": len(self.m.cases),
            "failures": failures[:2],
            "files": files,
        }

    def _py_names_used(self, modname: str) -> list[str]:
        names: set[str] = set()
        for t in self.m.project.files.values():
            for m in re.finditer(rf"from\s+{re.escape(modname)}\s+import\s+([^\n]+)", t):
                names |= {x.strip().split(" as ")[0] for x in m.group(1).replace("(", "").replace(")", "").split(",") if x.strip()}
            for m in re.finditer(rf"\b{re.escape(modname)}\.(\w+)", t):
                names.add(m.group(1))
        return sorted(names)

    def _py_readme(self, modname: str, uid: str) -> str:
        return (
            f"# Bridge for `{modname}`\n\nThis crate builds a PyO3 extension module that replaces `{modname}.py` while the rest of the\n"
            f"Python program stays unchanged (verified on the recorded tests inside the migration sandbox).\n\n"
            f"Build (Linux/macOS):\n```\ncd bridge && cargo build --release\ncp target/release/lib{modname}.so ../{modname}.so   # .dylib on macOS, .pyd on Windows\n```\n"
            f"Then run the original program; `import {modname}` loads the Rust module. Migrate the next module the same way.\n"
        )

    # ------------------------------------------------------------ c++
    async def _cpp(self, u: dict) -> dict:
        uid = u["id"]
        header = next((f for f in u["files"] if is_cpp_header(f)), None)
        if header is None:
            return {"unit": uid, "status": "skipped", "reason": "unit has no header to re-implement", "files": {}}
        task = prompts.CPP_BRIDGE_TASK.format(unit=uid, header=header, api=self._api(uid), header_src=self.m.project.files[header])
        text = await self.m.ask(prompts.TRANSLATE_SYSTEM.format(lang="C++"), task)
        need = {"src/ffi.rs", f"bridge/{uid}_bridge.h", f"bridge/{uid}_bridge.cpp"}
        files = _files_from(text, need)
        if not need <= set(files):
            return {
                "unit": uid,
                "status": "build_failed",
                "reason": f"model did not return all files ({', '.join(sorted(need - set(files)))})",
                "files": files,
            }
        err = ""
        for attempt in range(3):
            await self._write_crate(
                uid,
                "staticlib",
                "pub mod ffi;\n",
                {k: v for k, v in files.items() if k != "src/ffi.rs"} | {"src/ffi.rs": files["src/ffi.rs"]},
                f"{uid}_bridge",
            )
            r = await self._build(uid, "staticlib")
            if r.ok:
                r = await self._link_hybrid(u, header, files)
            if r.ok:
                break
            err = r.stderr
            if attempt == 2:
                return {
                    "unit": uid,
                    "status": "build_failed",
                    "reason": err.strip().splitlines()[0][:200] if err.strip() else "build failed",
                    "files": {f"bridge/{k}": v for k, v in files.items()},
                }
            fix = await self.m.ask(
                prompts.TRANSLATE_SYSTEM.format(lang="C++"),
                "\n\n".join(f"```\n// file: {k}\n{v}```" for k, v in files.items()) + "\n\n" + prompts.FIX_BRIDGE.format(errors=err[-5000:]),
            )
            files.update(_files_from(fix, need))
        passed, failures = await self._run_hybrid([f"{self.sb.root}/hybrid/hybrid_bin"])
        status = "verified" if passed == len(self.m.cases) else "mismatch"
        out = {**self.crate_files, **{f"bridge/{k}": v for k, v in files.items()}}
        out["bridge/README.md"] = (
            f"# Bridge for C++ unit `{uid}`\n\n`src/ffi.rs` exposes the Rust module through a C ABI; `bridge/{uid}_bridge.cpp` implements\n"
            f"the original `{header}` on top of it, so every other translation unit compiles unchanged.\n\n"
            f"Build:\n```\ncd bridge && cargo build --release\ng++ -std=c++20 <other sources> bridge/{uid}_bridge.cpp -Ibridge -L target/release -l{uid}_bridge -lpthread -ldl -o app\n```\n"
            f"Verified on the recorded tests inside the migration sandbox: {status}.\n"
        )
        return {
            "unit": uid,
            "status": status,
            "tests_passed": passed,
            "tests_total": len(self.m.cases),
            "failures": failures[:2],
            "files": out,
        }

    async def _link_hybrid(self, u: dict, header: str, files: dict[str, str]):
        uid = u["id"]
        unit_files = set(u["files"])
        # the Rust version replaces the unit's own .cpp
        keep = {p: t for p, t in self.m.project.files.items() if not (p in unit_files and is_cpp_source(p))}
        mine = {k: files[k] for k in (f"bridge/{uid}_bridge.h", f"bridge/{uid}_bridge.cpp")}
        await self.sb.write_files("hybrid", {**keep, **mine}, clean=True)
        sources = [p for p in self.m.project.files if is_cpp_source(p) and p not in unit_files] + [f"bridge/{uid}_bridge.cpp"]
        base = getattr(self.m, "cpp_base", ["g++", "-std=c++20", "-I", "."])
        lib_dir = f"{self.sb.target_dir}/release"
        return await self.sb.run(
            [*base, "-O1", "-Ibridge", *sources, f"-L{lib_dir}", f"-l{uid}_bridge", "-lpthread", "-ldl", "-lm", "-o", "hybrid_bin"],
            "hybrid",
            timeout=settings.build_timeout_s,
        )

    async def _run_hybrid(self, cmd: list[str]) -> tuple[int, list[dict]]:
        from app.pipeline.runner import judge

        passed = 0
        failures: list[dict] = []
        for c in self.m.cases:
            r = await self.m.run_case(cmd, c)
            if judge(c, r) != "diff":
                passed += 1
            else:
                failures.append({"stdin": cases.show(c, 800), "expected": c["expected"][:800], "actual": (r.stdout + r.stderr[-300:])[:800]})
        return passed, failures
