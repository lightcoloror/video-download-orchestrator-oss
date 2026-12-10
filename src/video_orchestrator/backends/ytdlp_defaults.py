from __future__ import annotations

DEFAULT_SUBTITLE_LANGS = "zh-Hans,zh-CN,zh-Hant,zh-TW,en"


def has_ffmpeg_location_arg(command: list[str]) -> bool:
    return any(arg == "--ffmpeg-location" or arg.startswith("--ffmpeg-location=") for arg in command)


def remove_ffmpeg_location_args(command: list[str]) -> list[str]:
    cleaned: list[str] = []
    skip_next = False
    for arg in command:
        if skip_next:
            skip_next = False
            continue
        if arg == "--ffmpeg-location":
            skip_next = True
            continue
        if arg.startswith("--ffmpeg-location="):
            continue
        cleaned.append(arg)
    return cleaned


def inject_ffmpeg_location(command: list[str], ffmpeg_dir: str | None) -> list[str]:
    """Insert `--ffmpeg-location <dir>` before the target URL when missing."""
    if not command or not ffmpeg_dir or has_ffmpeg_location_arg(command):
        return list(command)
    return [*command[:-1], "--ffmpeg-location", ffmpeg_dir, command[-1]]


def strip_ytdlp_subtitle_flags(command: list[str]) -> list[str]:
    """Downgrade a yt-dlp command to skip subtitle downloads cleanly."""
    if not command:
        return []
    cleaned: list[str] = []
    skip_next = False
    for arg in command[:-1]:
        if skip_next:
            skip_next = False
            continue
        if arg in {"--write-subs", "--write-auto-subs", "--no-write-subs", "--no-write-auto-subs"}:
            continue
        if arg == "--sub-langs":
            skip_next = True
            continue
        if arg.startswith("--sub-langs="):
            continue
        cleaned.append(arg)
    return [*cleaned, "--no-write-subs", "--no-write-auto-subs", command[-1]]
