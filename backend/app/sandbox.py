"""Where untrusted code is compiled and run: one Docker container per job.

The container is started from the sandbox image with no network, a memory, CPU and process limit, all capabilities
dropped, no-new-privileges and a non-root user. The job directory is the only host path it can see. Every command
runs through `timeout` inside the container and is also killed from the host.
"""

import asyncio
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.config import settings


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    seconds: float = 0.0

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


class SandboxError(RuntimeError):
    pass


async def _exec(argv: list[str], *, stdin: str, timeout: float) -> RunResult:
    """Run argv on the host (no shell) with a hard timeout and capped output."""
    t0 = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    cap = settings.max_output_bytes

    async def read(stream: asyncio.StreamReader) -> bytes:
        buf = bytearray()
        while chunk := await stream.read(65536):
            if len(buf) < cap:
                buf += chunk[: cap - len(buf)]
        return bytes(buf)

    async def feed() -> None:
        try:
            if stdin:
                proc.stdin.write(stdin.encode())  # type: ignore[union-attr]
                await proc.stdin.drain()  # type: ignore[union-attr]
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            proc.stdin.close()  # type: ignore[union-attr]

    try:
        _, out, err, _ = await asyncio.wait_for(
            asyncio.gather(feed(), read(proc.stdout), read(proc.stderr), proc.wait()),  # type: ignore[arg-type]
            timeout,
        )
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return RunResult(-1, "", "timed out", timed_out=True, seconds=round(time.monotonic() - t0, 3))
    rc = proc.returncode or 0
    return RunResult(
        rc,
        out.decode(errors="replace"),
        err.decode(errors="replace"),
        timed_out=rc == 124,  # coreutils `timeout` exit code inside the container
        seconds=round(time.monotonic() - t0, 3),
    )


class Sandbox:
    """Paths given to run() are relative to the job directory; cwd is relative too."""

    name = "docker"
    target_dir = "/tmp/target"  # CARGO_TARGET_DIR inside the container: faster than the bind mount
    scratch = "/tmp"  # tmpfs; SQLite on a Windows bind mount is very slow

    def __init__(self, job_dir: Path):
        self.job_dir = job_dir
        self.container = f"mig-{uuid.uuid4().hex[:12]}"

    async def start(self) -> None:
        r = await _exec(
            [
                "docker", "run", "-d", "--rm", "--name", self.container, "--label", "rust-migrator=1",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "-e", "ASAN_OPTIONS=detect_leaks=0:abort_on_error=0",  # leak detection needs ptrace, which the container has no rights to
                "-e", "UBSAN_OPTIONS=print_stacktrace=0",
                "--network", "none",
                "--memory", settings.sandbox_memory, "--memory-swap", settings.sandbox_memory,
                "--cpus", settings.sandbox_cpus,
                "--pids-limit", str(settings.sandbox_pids),
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--tmpfs", "/tmp:rw,exec,size=2g",
                "-e", f"CARGO_TARGET_DIR={self.target_dir}",
                "-v", f"{self.job_dir.resolve()}:/work",
                "-w", "/work",
                settings.sandbox_image, "sleep", "infinity",
            ],
            stdin="",
            timeout=60,
        )  # fmt: skip
        if not r.ok:
            raise SandboxError(f"could not start sandbox container: {r.stderr.strip()[:500]}")

    async def stop(self) -> None:
        await _exec(["docker", "rm", "-f", self.container], stdin="", timeout=30)

    async def run(self, cmd: list[str], cwd: str = ".", stdin: str = "", timeout: float | None = None) -> RunResult:
        t = int(timeout or settings.run_timeout_s)
        workdir = "/work" if cwd in (".", "") else f"/work/{cwd}"
        argv = ["docker", "exec", "-i", "-w", workdir, self.container, "timeout", "-k", "2", str(t), *cmd]
        return await _exec(argv, stdin=stdin, timeout=t + 15)

    def rust_exe(self, name: str = "migrated") -> str:
        return f"{self.target_dir}/release/{name}"


def make_sandbox(job_dir: Path) -> Sandbox:
    return Sandbox(job_dir)


async def sandbox_status() -> dict:
    r = await _exec(["docker", "image", "inspect", settings.sandbox_image, "--format", "{{.Id}}"], stdin="", timeout=20)
    if r.ok:
        return {"mode": "docker", "ready": True, "image": settings.sandbox_image, "error": ""}
    daemon_down = "cannot connect" in r.stderr.lower() or "pipe" in r.stderr.lower()
    return {
        "mode": "docker",
        "ready": False,
        "image": settings.sandbox_image,
        "error": "Docker is not running: start Docker Desktop" if daemon_down else "sandbox image missing: run scripts/setup.ps1",
    }


async def remove_orphans() -> None:
    """Containers left behind when the server was killed mid-job."""
    r = await _exec(["docker", "ps", "-aq", "--filter", "label=rust-migrator=1"], stdin="", timeout=30)
    ids = r.stdout.split()
    if ids:
        await _exec(["docker", "rm", "-f", *ids], stdin="", timeout=60)
