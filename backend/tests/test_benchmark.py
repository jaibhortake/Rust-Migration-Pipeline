"""The scoring of the benchmark: a mistake here would make every published figure wrong."""

from conftest import needs_docker

from app.pipeline.runner import cargo_toml
from scripts import benchmark as b

SUITE = {
    "files": {"m.py": "n = int(input())\nprint(n * 2)\n"},
    "cases": [
        {"stdin": "2\n", "expected": "4\n", "origin": "model"},
        {"stdin": "-3\n", "expected": "-6\n", "origin": "model"},
        {"stdin": "x\n", "expected": "", "origin": "error exit", "exit": {"code": 1, "crash": "ValueError"}},
    ],
}
RUST = """fn main() {
    let mut s = String::new();
    std::io::stdin().read_line(&mut s).unwrap();
    let n: i64 = s.trim().parse().PARSE;
    println!("{}", n * 2);
}
"""


@needs_docker
async def test_a_correct_a_nearly_correct_and_a_broken_crate_are_told_apart():
    async def score(code):
        return await b.evaluate({"Cargo.toml": cargo_toml([]), "src/main.rs": code}, SUITE)

    good, lenient, broken = [await score(c) for c in (RUST.replace("PARSE", "unwrap()"), RUST.replace("PARSE", "unwrap_or(0)"), "fn main() {")]
    assert b.correct(good) and (good["passed"], good["normal_passed"]) == (3, 2)
    assert not b.correct(lenient) and (lenient["passed"], lenient["normal_passed"]) == (2, 2)
    spaced = await score(RUST.replace("PARSE", "unwrap()").replace("{}", "{} \\n").replace("println", 'print!("\\n");println'))
    assert (spaced["passed"], spaced["passed_loose"]) == (1, 3)
    assert not broken["compiles"] and not b.correct(broken)


def test_statistics():
    low, high = b.wilson(18, 24)
    assert 0.55 < low < 0.56 and 0.87 < high < 0.89
    assert b.mcnemar(0, 0) == 1.0 and b.mcnemar(6, 0) == 0.03125 and b.mcnemar(3, 3) == 1.0
