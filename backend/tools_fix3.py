import pathlib

p = pathlib.Path("app/pipeline/prompts.py")
t = p.read_text(encoding="utf-8")
old = "Module init: `#[pymodule] fn {modname}(m: &Bound<'_, PyModule>) -> PyResult<()>`."
assert old in t
new = (
    "Module init: `#[pymodule(name = \"{modname}\")] fn bridge_init(m: &Bound<'_, PyModule>) -> PyResult<()>`. The Rust "
    "function MUST be named `bridge_init` (a function named like a crate module would clash with it); `name = ` gives "
    "the Python module its name."
)
t = t.replace(old, new, 1)
p.write_text(t, encoding="utf-8")

q = pathlib.Path("tests/test_pipeline_items.py")
s = q.read_text(encoding="utf-8")
old2 = "#[pymodule]\nfn calc(m: &Bound<'_, PyModule>) -> PyResult<()> {"
assert old2 in s
s = s.replace(old2, '#[pymodule(name = "calc")]\nfn bridge_init(m: &Bound<\'_, PyModule>) -> PyResult<()> {', 1)
q.write_text(s, encoding="utf-8")

d = pathlib.Path("tools_bridge_debug.py")
d.write_text(d.read_text(encoding="utf-8"), encoding="utf-8")
print("ok")
