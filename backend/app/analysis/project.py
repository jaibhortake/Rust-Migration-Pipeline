"""A project is a set of source files in one language. Loads pasted code, uploaded files or a zip, safely."""

import io
import posixpath
import zipfile
from dataclasses import dataclass, field

from app.analysis.manifest import manifest_kind, parse_cmake, parse_requirements, select_cmake_target
from app.config import settings

EXTS = {"python": (".py",), "cpp": (".cpp", ".cc", ".cxx", ".hpp", ".hh", ".h", ".hxx", ".ipp", ".tpp", ".inl")}
CPP_SOURCES = (".cpp", ".cc", ".cxx")
CPP_HEADERS = (".hpp", ".hh", ".h", ".hxx", ".ipp", ".tpp", ".inl")
# Source code this tool cannot migrate. It must be reported, not skipped like a README: the project is incomplete without it.
OTHER_SOURCES = (
    ".c", ".m", ".mm", ".cu", ".cl", ".s", ".asm", ".pyx", ".pxd", ".java", ".kt", ".cs", ".go", ".js", ".ts", ".php", ".rb", ".pl",
    ".f", ".for", ".f77", ".f90", ".f95", ".cob", ".cbl", ".cpy", ".pas", ".vb", ".sql",
)  # fmt: skip
SKIP_DIRS = {"__pycache__", ".git", "build", "venv", ".venv", "node_modules", "target", "cmake-build-debug"}


def is_cpp_source(path: str) -> bool:
    return path.lower().endswith(CPP_SOURCES)


def is_cpp_header(path: str) -> bool:
    return path.lower().endswith(CPP_HEADERS)


class ProjectError(ValueError):
    pass


@dataclass
class Project:
    language: str
    files: dict[str, str] = field(default_factory=dict)  # posix relative path -> text
    manifest: dict = field(default_factory=dict)  # parsed requirements.txt / CMakeLists.txt

    @property
    def loc(self) -> int:
        return sum(len([ln for ln in t.splitlines() if ln.strip()]) for t in self.files.values())


def clean_path(raw: str) -> str:
    """Normalise to a safe relative posix path; reject traversal and absolute paths."""
    p = raw.replace("\\", "/").strip()
    if not p or p.startswith("/") or (len(p) > 1 and p[1] == ":"):
        raise ProjectError(f"invalid path: {raw!r}")
    norm = posixpath.normpath(p)
    if norm.startswith("..") or norm == "." or "/../" in f"/{norm}/":
        raise ProjectError(f"invalid path: {raw!r}")
    return norm


def language_of(path: str) -> str | None:
    for lang, exts in EXTS.items():
        if path.lower().endswith(exts):
            return lang
    return None


def build_project(files: dict[str, str], language: str | None = None) -> Project:
    if not files:
        raise ProjectError("no source files")
    cleaned: dict[str, str] = {}
    langs = set()
    manifest: dict = {}
    ignored: list[str] = []
    for raw, text in files.items():
        path = clean_path(raw)
        kind = manifest_kind(path)
        if kind == "requirements" and "requirements" not in manifest:
            manifest["requirements"] = parse_requirements(text)
            continue
        if kind == "cmake" and "cmake" not in manifest:
            manifest["cmake"] = parse_cmake(text, posixpath.dirname(path))
            continue
        lang = language_of(path)
        if lang is None:
            if path.lower().endswith(OTHER_SOURCES):
                ignored.append(path)
            continue  # READMEs, other build files, ...
        if len(text) > settings.max_file_chars:
            raise ProjectError(f"{path} is larger than {settings.max_file_chars} characters")
        if "\0" in text:
            raise ProjectError(f"{path} is a binary file or not UTF-8 text")
        langs.add(lang)
        cleaned[path] = text.removeprefix("\ufeff").replace("\r\n", "\n")
    if not cleaned:
        raise ProjectError("no C++ or Python source files found")
    if len(langs) > 1:
        raise ProjectError("mixed C++ and Python files: migrate one language per project")
    lang = langs.pop()
    if language and language != lang:
        raise ProjectError(f"files are {lang}, not {language}")
    if len(cleaned) > settings.max_files:
        raise ProjectError(f"too many files ({len(cleaned)} > {settings.max_files})")
    if sum(len(t) for t in cleaned.values()) > settings.max_upload_bytes:
        raise ProjectError("project is too large")
    if lang == "cpp" and manifest.get("cmake"):
        target, sources = select_cmake_target(manifest["cmake"], set(cleaned))
        if sources:
            cleaned = {p: t for p, t in cleaned.items() if not is_cpp_source(p) or p in sources}
            manifest["cmake"]["selected_target"] = target
    if ignored:
        manifest["ignored_sources"] = sorted(ignored)
    if lang != "python":
        manifest.pop("requirements", None)
    return Project(lang, dict(sorted(cleaned.items())), manifest)


def files_from_zip(data: bytes) -> dict[str, str]:
    if len(data) > settings.max_upload_bytes:
        raise ProjectError("zip is too large")
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise ProjectError("not a valid zip file") from e
    out: dict[str, str] = {}
    total = 0
    for info in zf.infolist():
        if info.is_dir() or not _wanted(info.filename):
            continue
        total += info.file_size  # declared size: guards against zip bombs before reading (zipfile never reads past it)
        if total > settings.max_upload_bytes * 4 or info.file_size > settings.max_file_chars * 4:
            raise ProjectError("zip contents are too large")
        if len(out) > settings.max_files * 10:
            raise ProjectError("too many files in the zip")
        try:
            data = b"" if language_of(info.filename) is None and manifest_kind(info.filename) is None else zf.read(info)
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError, ValueError) as e:  # encrypted, damaged, exotic compression
            raise ProjectError(f"cannot read {info.filename} from the zip: {e}") from e
        out[clean_path(info.filename)] = data.decode("utf-8", errors="replace")
    return _strip_common_root(out)


def _wanted(path: str) -> bool:
    parts = path.replace("\\", "/").split("/")
    if any(p in SKIP_DIRS for p in parts[:-1]):
        return False
    return language_of(path) is not None or manifest_kind(path) is not None or path.lower().endswith(OTHER_SOURCES)


def files_from_folder(files: dict[str, str]) -> dict[str, str]:
    """A folder picked in the browser: same filtering and root handling as a zip."""
    return _strip_common_root({clean_path(p): t for p, t in files.items() if _wanted(p)})


def _strip_common_root(files: dict[str, str]) -> dict[str, str]:
    """`myproj/src/a.py` and `myproj/b.py` -> `src/a.py`, `b.py`."""
    if not files:
        return files
    first = [p.split("/") for p in files]
    while all(len(p) > 1 for p in first) and len({p[0] for p in first}) == 1:
        first = [p[1:] for p in first]
    return {"/".join(p): t for p, t in zip(first, files.values(), strict=True)}
