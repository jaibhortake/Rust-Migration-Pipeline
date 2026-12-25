"""Where untrusted code is compiled and run: one Docker container per job.

The container is started from the sandbox image with no network, a memory, CPU and process limit, all capabilities
dropped, no-new-privileges, a read-only root filesystem and a non-root user. It sees NO host path: files go in and come
out as tar streams that are parsed in memory. (A shared directory would let the untrusted program plant a symlink that
the server then follows when it reads or writes "its own" files, and it depends on matching user ids on Linux hosts.)
Every command runs through `timeout` inside the container and is also killed from the host.
"""

import asyncio
import hashlib
import io
import os
import posixpath
import subprocess
import tarfile
import time
import uuid
from dataclasses import dataclass, field

from app import db
from app.config import settings

TIMEOUT_EXIT = 124  # coreutils `timeout`


@dataclass
class RunResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False
    seconds: float = 0.0
    truncated: bool = False  # more output than max_output_bytes: stdout is only a prefix, so it must not be compared
    files: dict[str, str] = field(default_factory=dict)  # files present in the case directory afterwards

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def owner() -> str:
    """Marks containers with the installation (its database) they belong to, so that starting one server does not remove
    the running jobs of another."""
    where = f"pid {os.getpid()}" if str(db.DB_PATH) == ":memory:" else str(db.DB_PATH.resolve())
    return hashlib.sha256(where.encode()).hexdigest()[:16]


class SandboxError(RuntimeError):
    pass


def decode(data: bytes) -> str:
    """Text of a program's output. Bytes that are not UTF-8 become \\xNN escapes, so two different outputs never turn
    into the same text (errors="replace" would map every bad byte to one character)."""
    return data.decode("utf-8", errors="backslashreplace")


async def _exec_raw(argv: list[str], *, stdin: bytes, timeout: float, cap: int) -> tuple[int, bytes, bytes, bool, bool, float]:
    """Run argv on the host (no shell) with a hard timeout and capped output.
    Returns (exit code, stdout, stderr, timed out, truncated, seconds)."""
    t0 = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except FileNotFoundError as e:
        raise SandboxError(f"{argv[0]} is not installed or not on PATH") from e
    truncated = False

    async def read(stream: asyncio.StreamReader) -> bytes:
        nonlocal truncated
        buf = bytearray()
        while chunk := await stream.read(65536):
            room = cap - len(buf)
            if len(chunk) > room:
                truncated = True
            buf += chunk[: max(0, room)]
        return bytes(buf)

    async def feed() -> None:
        try:
            if stdin:
                proc.stdin.write(stdin)  # type: ignore[union-attr]
                await proc.stdin.drain()  # type: ignore[union-attr]
        except (BrokenPipeError, ConnectionResetError):
            pass  # the program exited without reading all its input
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
        return -1, b"", b"timed out", True, False, round(time.monotonic() - t0, 3)
    except BaseException:  # cancelled job: do not leave the client process behind
        if proc.returncode is None:
            proc.kill()
        raise
    return proc.returncode or 0, out, err, False, truncated, round(time.monotonic() - t0, 3)


async def _exec(argv: list[str], *, stdin: str = "", timeout: float) -> RunResult:
    rc, out, err, timed_out, truncated, seconds = await _exec_raw(
        argv, stdin=stdin.encode("utf-8", errors="surrogatepass"), timeout=timeout, cap=settings.max_output_bytes
    )
    return RunResult(rc, decode(out), decode(err), timed_out or rc == TIMEOUT_EXIT, seconds, truncated)


def _tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as t:
        for path, text in files.items():
            norm = posixpath.normpath(path)
            if norm.startswith(("/", "..")) or norm == ".":
                raise SandboxError(f"refusing to write outside the job directory: {path!r}")
            data = text.encode("utf-8", errors="surrogatepass")
            info = tarfile.TarInfo(norm)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _untar(data: bytes) -> dict[str, str]:
    """Regular files only; links and devices made by the untrusted program are ignored."""
    out: dict[str, str] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as t:
            for m in t:
                if m.isreg():
                    f = t.extractfile(m)
                    out[posixpath.normpath(m.name)] = decode(f.read()) if f else ""
    except tarfile.TarError as e:
        raise SandboxError(f"could not read files back from the sandbox: {e}") from e
    return dict(sorted(out.items()))


class Sandbox:
    """Directories and paths are relative to the job directory (/work) inside the container."""

    name = "docker"
    root = "/work"
    target_dir = "/tmp/target"  # CARGO_TARGET_DIR
    scratch = "/tmp"

    def __init__(self) -> None:
        self.container = f"mig-{uuid.uuid4().hex[:12]}"

    async def start(self) -> None:
        r = await _exec(
            [
                "docker", "run", "-d", "--rm", "--init", "--name", self.container, "--label", "rust-migrator=1", "--label", f"rust-migrator.owner={owner()}",
                "-e", "PYTHONDONTWRITEBYTECODE=1",
                "-e", "ASAN_OPTIONS=detect_leaks=0:abort_on_error=0",  # leak detection needs ptrace, which the container has no rights to
                "-e", "UBSAN_OPTIONS=print_stacktrace=0",
                "--network", "none",
                "--memory", settings.sandbox_memory, "--memory-swap", settings.sandbox_memory,
                "--cpus", settings.sandbox_cpus,
                "--pids-limit", str(settings.sandbox_pids),
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
                "--read-only",
                "--tmpfs", "/tmp:rw,exec,size=2g",
                "--tmpfs", f"{self.root}:rw,exec,mode=1777,size=512m",
                "-e", f"CARGO_TARGET_DIR={self.target_dir}",
                "-w", self.root,
                settings.sandbox_image, "sleep", "infinity",
            ],
            timeout=60,
        )  # fmt: skip
        if not r.ok:
            raise SandboxError(f"could not start sandbox container: {r.stderr.strip()[:500]}")

    async def stop(self) -> None:
        await _exec(["docker", "rm", "-f", self.container], timeout=30)

    def _abs(self, rel: str) -> str:
        return self.root if rel in (".", "") else f"{self.root}/{rel}"

    def _argv(self, cwd: str, timeout: int, cmd: list[str]) -> list[str]:
        return ["docker", "exec", "-i", "-w", self._abs(cwd), self.container, "timeout", "-k", "2", str(timeout), *cmd]

    async def run(self, cmd: list[str], cwd: str = ".", stdin: str = "", timeout: float | None = None, cap: int | None = None) -> RunResult:
        t = int(timeout or settings.run_timeout_s)
        if cap is None:
            return await _exec(self._argv(cwd, t, cmd), stdin=stdin, timeout=t + 15)
        rc, out, err, timed_out, truncated, s = await _exec_raw(self._argv(cwd, t, cmd), stdin=stdin.encode(), timeout=t + 15, cap=cap)
        return RunResult(rc, decode(out), decode(err), timed_out or rc == TIMEOUT_EXIT, s, truncated)

    async def write_files(self, directory: str, files: dict[str, str], clean: bool = False) -> None:
        """Create `directory` (emptied first with clean=True) and write `files` below it."""
        d = self._abs(directory)
        if clean:
            await self._must(["rm", "-rf", "--", d])
        await self._must(["mkdir", "-p", "--", d])
        if files:  # -m: real modification times; cargo would miss an edit stamped with the second of the last build
            await self._must(["tar", "-xf", "-", "-C", d, "--no-same-owner", "-m"], _tar(files))

    async def read_tree(self, directory: str) -> tuple[dict[str, str], bool]:
        """(files, complete). `complete` is False when there was more than max_output_bytes."""
        # --sort keeps the listing independent of creation order
        argv = self._argv(directory, 30, ["tar", "-cf", "-", "--sort=name", "."])
        rc, out, _, _, truncated, _ = await _exec_raw(argv, stdin=b"", timeout=45, cap=settings.max_output_bytes * 2)
        if truncated or rc != 0:
            return {}, False
        return _untar(out), True

    async def read_file(self, path: str, cap: int = 64_000_000) -> str | None:
        rc, out, _, _, truncated, _ = await _exec_raw(self._argv(".", 30, ["cat", "--", self._abs(path)]), stdin=b"", timeout=45, cap=cap)
        return None if rc != 0 or truncated else decode(out)

    async def _must(self, cmd: list[str], stdin: bytes = b"") -> None:
        rc, _, err, _, _, _ = await _exec_raw(self._argv(".", 60, cmd), stdin=stdin, timeout=75, cap=10_000)
        if rc != 0:
            raise SandboxError(f"sandbox file operation failed: {decode(err).strip()[:300]}")

    def rust_exe(self, name: str = "migrated") -> str:
        return f"{self.target_dir}/release/{name}"


def make_sandbox() -> Sandbox:
    return Sandbox()


_status: tuple[float, dict] | None = None


async def sandbox_status(max_age: float = 5.0) -> dict:
    """Cached briefly: the health endpoint is public and must not start a process per request."""
    global _status
    if _status and time.monotonic() - _status[0] < max_age:
        return _status[1]
    out = {"mode": "docker", "ready": False, "image": settings.sandbox_image, "error": ""}
    try:
        r = await _exec(["docker", "image", "inspect", settings.sandbox_image, "--format", "{{.Id}}"], timeout=20)
    except SandboxError as e:
        out["error"] = f"Docker is not available: {e}"
    else:
        err = r.stderr.lower()
        if r.ok:
            out["ready"] = True
        elif "no such image" in err:
            out["error"] = "sandbox image missing: run the setup script (scripts/setup.ps1 or scripts/setup.sh)"
        else:
            out["error"] = "Docker is not running or not reachable: start Docker"
    _status = (time.monotonic(), out)
    return out


async def remove_orphans() -> None:
    """Containers this installation left behind when its server was killed mid-job."""
    try:
        r = await _exec(["docker", "ps", "-aq", "--filter", f"label=rust-migrator.owner={owner()}"], timeout=30)
        ids = r.stdout.split()
        if r.ok and ids:
            await _exec(["docker", "rm", "-f", *ids], timeout=60)
    except SandboxError:
        pass  # no Docker: the health check reports it
