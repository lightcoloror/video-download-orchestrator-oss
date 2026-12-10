"""Offline helpers; never discover browser directories or read cookie databases."""
from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from configparser import ConfigParser, Error
from importlib import metadata as importlib_metadata
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
from typing import Any

from video_orchestrator.runtime.config import ffmpeg_location as configured_ffmpeg_location
from video_orchestrator.runtime.subprocess_runner import CommandResult, resolve_command, run_command


def select_firefox_profile(metadata: str, available_paths: set[str]) -> dict:
    """Choose only from caller-supplied metadata and explicitly available paths."""
    parser = ConfigParser(interpolation=None)
    try:
        parser.read_string(metadata)
    except Error:
        return {"status": "review_required", "reason": "invalid_profile_metadata"}
    install = {parser.get(s, "Default") for s in parser.sections()
               if s.startswith("Install") and parser.has_option(s, "Default")}
    defaults = {parser.get(s, "Path") for s in parser.sections()
                if s.startswith("Profile") and parser.get(s, "Default", fallback="0") == "1"
                and parser.has_option(s, "Path")}
    candidates = install or defaults
    if len(candidates) != 1:
        return {"status": "review_required", "reason": "ambiguous_or_missing_profile"}
    selected = next(iter(candidates))
    if selected not in available_paths:
        return {"status": "review_required", "reason": "profile_missing"}
    return {"status": "selected", "profile": selected, "will_extract_cookies": False}


def aria2_ca_arguments(ca_path: str) -> str:
    """yt-dlp parses this value with POSIX shlex, even on Windows."""
    if not Path(ca_path).is_file():
        raise ValueError("CA bundle must be an existing file")
    return "aria2c:" + shlex.join([
        "--check-certificate=true", "--ca-certificate=" + ca_path.replace("\\", "/")])


def _ffmpeg_binary_names() -> tuple[str, ...]:
    return ("ffmpeg.exe", "ffmpeg") if os.name == "nt" else ("ffmpeg",)


def _ffprobe_binary_names() -> tuple[str, ...]:
    return ("ffprobe.exe", "ffprobe") if os.name == "nt" else ("ffprobe",)


def _normalize_ffmpeg_dir(raw_path: str | Path | None) -> Path | None:
    if not raw_path:
        return None
    candidate = Path(str(raw_path).strip().strip('"')).expanduser()
    try:
        if candidate.is_file():
            if candidate.name.lower() in {"ffmpeg", "ffmpeg.exe"}:
                return candidate.parent
            return None
        if candidate.is_dir():
            for name in _ffmpeg_binary_names():
                if (candidate / name).is_file():
                    return candidate
    except OSError:
        return None
    return None


def _version_sort_key(name: str) -> tuple[bool, tuple[int, ...], str]:
    numbers = tuple(int(part) for part in re.findall(r"\d+", name))
    return (bool(numbers), numbers, name.lower())


def _default_ffmpeg_known_roots(env: Mapping[str, str]) -> list[Path]:
    if os.name != "nt":
        return []
    roots = [
        Path("C:/ffmpeg/bin"),
    ]
    local_app_data = env.get("LOCALAPPDATA")
    if local_app_data:
        roots.append(Path(local_app_data) / "Microsoft" / "WinGet" / "Links")
    return roots


def _scan_ffmpeg_root(root: Path) -> Path | None:
    direct = _normalize_ffmpeg_dir(root)
    if direct is not None:
        return direct
    try:
        if not root.is_dir():
            return None
        children = [entry for entry in root.iterdir() if entry.is_dir()]
    except OSError:
        return None
    for child in sorted(children, key=lambda entry: _version_sort_key(entry.name), reverse=True):
        resolved = _normalize_ffmpeg_dir(child)
        if resolved is not None:
            return resolved
    return None


def discover_ffmpeg_location(
    *,
    configured_location: str | None = None,
    env: Mapping[str, str] | None = None,
    which_func: Callable[[str], str | None] | None = None,
    known_roots: Sequence[Path] | None = None,
) -> str | None:
    """Discover a valid FFmpeg directory without scanning arbitrary user trees."""
    resolved_env = env if env is not None else os.environ
    resolved_which = which_func or shutil.which

    explicit_config = configured_location if configured_location is not None else configured_ffmpeg_location()
    for raw in (
        explicit_config,
        resolved_env.get("FFMPEG_BINARY"),
        resolved_env.get("LECTURE_FFMPEG_DIR"),
    ):
        found = _normalize_ffmpeg_dir(raw)
        if found is not None:
            return found.as_posix()

    which_ffmpeg = resolved_which("ffmpeg")
    if which_ffmpeg:
        found = _normalize_ffmpeg_dir(which_ffmpeg)
        if found is not None:
            return found.as_posix()

    roots = list(known_roots) if known_roots is not None else _default_ffmpeg_known_roots(resolved_env)
    for root in roots:
        found = _scan_ffmpeg_root(root)
        if found is not None:
            return found.as_posix()
    return None


def resolve_ffprobe_binary(
    *,
    which_func: Callable[[str], str | None] | None = None,
    ffmpeg_dir: str | None = None,
) -> str | None:
    """Resolve ffprobe from PATH first, then from the discovered FFmpeg directory."""
    resolved_which = which_func or shutil.which
    found = resolved_which("ffprobe")
    if found:
        return found
    directory = ffmpeg_dir or discover_ffmpeg_location(which_func=resolved_which)
    if not directory:
        return None
    base = Path(directory)
    for name in _ffprobe_binary_names():
        candidate = base / name
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    return None


def parse_ytdlp_version(version_text: str) -> tuple[int, ...] | None:
    """Parse yt-dlp version strings like '2026.10.26' or '2026.11.24.232653'."""
    for line in str(version_text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = re.match(r"^(\d+(?:\.\d+)+)\b", stripped)
        if match:
            return tuple(int(part) for part in match.group(1).split("."))
        break
    return None


def _normalized_path_key(path: str | Path) -> str:
    try:
        resolved = Path(path).resolve()
    except OSError:
        resolved = Path(path)
    return os.path.normcase(str(resolved))


def _ytdlp_binary_names() -> tuple[str, ...]:
    return ("yt-dlp.exe", "yt-dlp") if os.name == "nt" else ("yt-dlp",)


def _excluded_venv_scripts_dirs(env: Mapping[str, str]) -> set[str]:
    excluded: set[str] = set()
    try:
        excluded.add(_normalized_path_key(Path(sys.executable).parent))
    except OSError:
        pass
    virtual_env = env.get("VIRTUAL_ENV")
    if virtual_env:
        venv_path = Path(virtual_env)
        excluded.add(_normalized_path_key(venv_path / "Scripts"))
        excluded.add(_normalized_path_key(venv_path / "bin"))
    return excluded


def discover_ytdlp_candidates(
    *,
    env: Mapping[str, str] | None = None,
    current_executable: str | None = None,
    extra_roots: Sequence[Path] | None = None,
) -> list[Path]:
    """Find external yt-dlp executables outside the active .venv."""
    resolved_env = env if env is not None else os.environ
    excluded_dirs = _excluded_venv_scripts_dirs(resolved_env)
    excluded_files: set[str] = set()
    if current_executable:
        candidate_curr = Path(current_executable)
        if candidate_curr.is_file():
            excluded_files.add(_normalized_path_key(candidate_curr))

    search_dirs: list[Path] = []
    raw_path = resolved_env.get("PATH") or ""
    for entry in raw_path.split(os.pathsep):
        cleaned = entry.strip().strip('"')
        if cleaned:
            search_dirs.append(Path(cleaned))

    if os.name == "nt":
        local_app_data = resolved_env.get("LOCALAPPDATA")
        app_data = resolved_env.get("APPDATA")
        if local_app_data:
            py_programs = Path(local_app_data) / "Programs" / "Python"
            try:
                if py_programs.is_dir():
                    for py_dir in sorted(py_programs.glob("Python*"), reverse=True):
                        search_dirs.append(py_dir / "Scripts")
            except OSError:
                pass
            search_dirs.append(Path(local_app_data) / "Microsoft" / "WinGet" / "Links")
        if app_data:
            py_roaming = Path(app_data) / "Python"
            try:
                if py_roaming.is_dir():
                    for py_dir in sorted(py_roaming.glob("Python*"), reverse=True):
                        search_dirs.append(py_dir / "Scripts")
            except OSError:
                pass
        program_data = resolved_env.get("ProgramData")
        if program_data:
            search_dirs.append(Path(program_data) / "chocolatey" / "bin")
        search_dirs.append(Path.home() / "scoop" / "shims")

    if extra_roots:
        search_dirs.extend(extra_roots)

    candidates: list[Path] = []
    seen_files: set[str] = set()
    for directory in search_dirs:
        if _normalized_path_key(directory) in excluded_dirs:
            continue
        for name in _ytdlp_binary_names():
            candidate = directory / name
            try:
                if not candidate.is_file():
                    continue
            except OSError:
                continue
            key = _normalized_path_key(candidate)
            if key in excluded_files or key in seen_files:
                continue
            seen_files.add(key)
            candidates.append(candidate)
    return candidates


def probe_ytdlp_version(
    executable: str | Path,
    *,
    run_command_func: Callable[..., CommandResult] | None = None,
) -> str | None:
    """Run `<executable> --version` with tight timeouts and parse version string."""
    runner = run_command_func or run_command
    result = runner([str(executable), "--version"], hard_timeout_seconds=5, idle_timeout_seconds=3)
    if result.returncode != 0:
        return None
    for line in result.stdout.splitlines():
        stripped = line.strip()
        if parse_ytdlp_version(stripped) is not None:
            return stripped
    return None


def _current_ytdlp_version(
    *,
    current_backend: str,
    current_command: Sequence[str],
    run_command_func: Callable[..., CommandResult],
) -> str | None:
    if not current_command:
        return None
    if current_backend == "yt-dlp-api":
        result = run_command_func(
            [current_command[0], "-m", "yt_dlp", "--version"],
            hard_timeout_seconds=5,
            idle_timeout_seconds=3,
        )
        if result.returncode == 0:
            for line in result.stdout.splitlines():
                stripped = line.strip()
                if parse_ytdlp_version(stripped) is not None:
                    return stripped
        entry_name = Path(current_command[0]).name.lower()
        if entry_name in {"python", "python.exe"} or _normalized_path_key(current_command[0]) == _normalized_path_key(sys.executable):
            try:
                version = importlib_metadata.version("yt-dlp")
                if parse_ytdlp_version(version) is not None:
                    return version
            except importlib_metadata.PackageNotFoundError:
                return None
        return None
    executable = resolve_command(current_command[0]) or current_command[0]
    return probe_ytdlp_version(executable, run_command_func=run_command_func)


def find_newer_global_ytdlp(
    *,
    current_backend: str,
    current_command: Sequence[str],
    run_command_func: Callable[..., CommandResult] | None = None,
    candidates: Sequence[Path] | None = None,
    exclude_executables: set[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> dict[str, Any] | None:
    """Return metadata for the newest external yt-dlp strictly newer than the active one."""
    runner = run_command_func or run_command
    current_version = _current_ytdlp_version(
        current_backend=current_backend,
        current_command=current_command,
        run_command_func=runner,
    )
    current_tuple = parse_ytdlp_version(current_version or "")
    if current_tuple is None:
        return None

    current_exe = (
        sys.executable
        if current_backend == "yt-dlp-api"
        else (resolve_command(current_command[0]) or current_command[0])
    )
    candidate_list = (
        list(candidates)
        if candidates is not None
        else discover_ytdlp_candidates(env=env, current_executable=current_exe)
    )
    excluded = {_normalized_path_key(item) for item in (exclude_executables or set())}
    best: tuple[tuple[int, ...], Path, str] | None = None
    for candidate in candidate_list:
        if _normalized_path_key(candidate) in excluded:
            continue
        version_str = probe_ytdlp_version(candidate, run_command_func=runner)
        version_tuple = parse_ytdlp_version(version_str or "")
        if version_tuple is None or version_tuple <= current_tuple:
            continue
        if best is None or version_tuple > best[0]:
            best = (version_tuple, candidate, version_str or "")
    if best is None:
        return None
    return {
        "executable": str(best[1]),
        "version": best[2],
        "current_version": current_version,
        "source": "global_ytdlp_newer_than_venv",
    }
