"""How a program ended. Error exits are behaviour too: scripts and other programs react to them.

`exit` of a recorded case is absent for a normal end. Otherwise it is one of
  {"code": 2, "stderr": "usage: ..."}   the program chose to stop: the same status and the same message are required
  {"code": 1, "crash": "ValueError: …"} an unhandled error (Python traceback, uncaught C++ exception): the Rust must fail
                                        too, but a panic has its own status and text, so only the failure is required
Timeouts, signals and memory errors say nothing a translation could be judged by; such inputs are set aside."""

import re

ABORTED = 134  # 128 + SIGABRT: an uncaught C++ exception ends here
PROGRAM = "<program>"


def exit_of(language: str, r) -> dict | None:
    """The `exit` entry for a finished run, {} for a normal end, None when the run cannot serve as a reference."""
    if r.timed_out or r.truncated:
        return None
    if r.returncode == 0:
        return {}
    if language == "python" and "Traceback (most recent call last)" in r.stderr:
        return {"code": r.returncode, "crash": (r.stderr.strip().splitlines() or [""])[-1][:300]}
    if language == "cpp" and r.returncode == ABORTED and "terminate called" in r.stderr:
        return {"code": r.returncode, "crash": " ".join(r.stderr.split())[:300]}
    if 0 < r.returncode < 124:
        return {"code": r.returncode, "stderr": r.stderr}
    return None


def signature(end: dict) -> str:
    """Ends that show the same error path: same status and message, apart from quoted text and numbers."""
    text = (end.get("crash") or end.get("stderr") or "")[:300]
    return f"{end.get('code')} {bool(end.get('crash'))} " + re.sub(r"'[^']*'|\"[^\"]*\"|\d+", "_", text)


def without_names(stderr: str, names: list[str]) -> str:
    """Programs like to print their own name, which necessarily differs. Longest first: paths before file names."""
    for n in sorted(names, key=len, reverse=True):
        stderr = re.sub(rf"(?<![\w./-]){re.escape(n)}(?![\w-])", PROGRAM, stderr)
    return stderr


def describe(end: dict | None) -> str:
    """For prompts and reports."""
    if not end:
        return ""
    if "crash" in end:
        return f"\n[ends with an unhandled error: {end['crash']}] (required: a non-zero exit status, e.g. a panic)"
    return f"\n[exit status {end['code']}]" + (f"\nstderr:\n{end['stderr'][:1500]}" if end["stderr"].strip() else "")
