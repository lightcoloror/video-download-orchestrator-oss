from pathlib import Path

from video_orchestrator.backends.ytdlp_defaults import DEFAULT_SUBTITLE_LANGS
from video_orchestrator.backends.ytdlp_defaults import inject_ffmpeg_location
from video_orchestrator.runtime.download_environment import discover_ffmpeg_location


def build_ytdlp_command(url: str, output_dir: Path) -> list[str]:
    command = [
        "yt-dlp",
        "--newline",
        "--progress",
        "--no-color",
        "--no-playlist",
        "--write-info-json",
        "--write-description",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs",
        DEFAULT_SUBTITLE_LANGS,
        "-P",
        output_dir.as_posix(),
        url,
    ]
    return inject_ffmpeg_location(command, discover_ffmpeg_location())
