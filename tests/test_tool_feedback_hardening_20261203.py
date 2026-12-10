from __future__ import annotations

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from video_orchestrator.backends.ytdlp_defaults import inject_ffmpeg_location, strip_ytdlp_subtitle_flags
from video_orchestrator.runtime.backend_recovery import backend_fallback_decision
from video_orchestrator.runtime.download_environment import (
    discover_ffmpeg_location,
    find_newer_global_ytdlp,
    parse_ytdlp_version,
)
from video_orchestrator.runtime.execution import execute_manifest_core
from video_orchestrator.runtime.subprocess_runner import CommandResult
from video_orchestrator.runtime.task_store import TaskStore
from video_orchestrator.services import plan_download


class ToolFeedbackHardening20261203Tests(unittest.TestCase):
    def test_parse_ytdlp_version_compares_calver_with_build_suffix(self) -> None:
        v_old = parse_ytdlp_version("2026.10.26")
        v_new = parse_ytdlp_version("2026.11.24.232653")
        self.assertIsNotNone(v_old)
        self.assertIsNotNone(v_new)
        assert v_old is not None and v_new is not None
        self.assertGreater(v_new, v_old)

    def test_discover_ffmpeg_location_picks_newest_versioned_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "ffmpeg-versions"
            older = root / "6.9.0"
            newer = root / "6.10.0"
            older.mkdir(parents=True)
            newer.mkdir(parents=True)
            (older / "ffmpeg.exe").write_bytes(b"fake")
            (newer / "ffmpeg.exe").write_bytes(b"fake")

            found = discover_ffmpeg_location(
                configured_location="",
                env={},
                which_func=lambda _name: None,
                known_roots=[root],
            )
            self.assertEqual(found, newer.as_posix())

            cmd = inject_ffmpeg_location(["yt-dlp", "-o", "out.mp4", "https://example.com/v"], found)
            self.assertIn("--ffmpeg-location", cmd)
            idx = cmd.index("--ffmpeg-location")
            self.assertEqual(cmd[idx + 1], newer.as_posix())
            self.assertEqual(cmd[-1], "https://example.com/v")

    def test_strip_ytdlp_subtitle_flags_replaces_subs_with_no_write_subs(self) -> None:
        cmd = [
            "yt-dlp",
            "--no-playlist",
            "--write-subs",
            "--write-auto-subs",
            "--sub-langs",
            "zh-Hans,zh-CN,en",
            "https://www.youtube.com/watch?v=fJwhaC_Fn-8",
        ]
        downgraded = strip_ytdlp_subtitle_flags(cmd)
        self.assertNotIn("--write-subs", downgraded)
        self.assertNotIn("--write-auto-subs", downgraded)
        self.assertNotIn("--sub-langs", downgraded)
        self.assertIn("--no-write-subs", downgraded)
        self.assertIn("--no-write-auto-subs", downgraded)
        self.assertEqual(downgraded[-1], "https://www.youtube.com/watch?v=fJwhaC_Fn-8")

    def test_fallback_decision_marks_not_needed_when_returncode_zero(self) -> None:
        decision = backend_fallback_decision(
            url="https://www.bilibili.com/video/BV1sF18z9E5h",
            error_info={},
            remaining_backends=["yt-dlp"],
            returncode=0,
            fallback_used=False,
        )
        self.assertFalse(decision["continue"])
        self.assertEqual(decision["status"], "not_needed")
        self.assertEqual(decision["reason"], "primary_succeeded")

    def test_execute_manifest_falls_back_to_newer_global_ytdlp_on_js_solver_error(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            fake_global = tmp_path / "global_ytdlp" / "yt-dlp.exe"
            fake_global.parent.mkdir()
            fake_global.write_bytes(b"fake")

            manifest = plan_download(
                "https://www.youtube.com/watch?v=hlWzmtyr55Q",
                output_dir=out_dir,
                backend="yt-dlp-api",
            )
            store = TaskStore(tmp_path / "tasks.db")
            seen_commands: list[list[str]] = []

            def fake_run(command: list[str], **_kwargs) -> CommandResult:
                seen_commands.append(list(command))
                if command[-1] == "--version":
                    if str(fake_global) in command[0]:
                        return CommandResult(args=command, returncode=0, stdout="2026.11.24.232653\n", stderr="")
                    return CommandResult(args=command, returncode=0, stdout="2026.10.26\n", stderr="")
                if len([c for c in seen_commands if c[-1] != "--version"]) == 1:
                    return CommandResult(
                        args=command,
                        returncode=1,
                        stdout="",
                        stderr="ERROR: [youtube] hlWzmtyr55Q: Signature solving failed: TypeError: a.addOnDisposeCallback is not a function",
                    )
                (out_dir / "video.mp4").write_bytes(b"mp4-ok")
                return CommandResult(args=command, returncode=0, stdout="", stderr="")

            with patch(
                "video_orchestrator.runtime.execution.find_newer_global_ytdlp",
                return_value={
                    "executable": str(fake_global),
                    "version": "2026.11.24.232653",
                    "current_version": "2026.10.26",
                    "source": "global_ytdlp_newer_than_venv",
                },
            ):
                receipt = execute_manifest_core(
                    store=store,
                    manifest=manifest,
                    artifact_base_dir=out_dir,
                    manifest_path=out_dir / "manifest.json",
                    run_command_func=fake_run,
                    probe_media_files_func=lambda _files: [],
                )

            self.assertEqual(receipt["status"], "finished")
            self.assertEqual(receipt["attempts"][-1]["returncode"], 0)
            self.assertEqual(len(receipt["attempts"]), 2)
            self.assertEqual(receipt["attempts"][0]["fallback_decision"]["reason"], "newer_global_ytdlp_available")
            self.assertEqual(receipt["attempts"][1]["fallback_decision"]["status"], "not_needed")
            self.assertEqual(receipt["attempts"][1]["fallback_decision"]["reason"], "fallback_succeeded")
            self.assertEqual(receipt["attempts"][1]["command"][0], str(fake_global))

    def test_execute_manifest_degrades_subtitle_http_429_and_completes_main_video(self) -> None:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            tmp_path = Path(tmp)
            out_dir = tmp_path / "out"
            out_dir.mkdir()
            manifest = plan_download(
                "https://www.youtube.com/watch?v=fJwhaC_Fn-8",
                output_dir=out_dir,
                backend="yt-dlp",
            )
            store = TaskStore(tmp_path / "tasks.db")
            seen_commands: list[list[str]] = []

            def fake_run(command: list[str], **_kwargs) -> CommandResult:
                seen_commands.append(list(command))
                if len(seen_commands) == 1:
                    return CommandResult(
                        args=command,
                        returncode=1,
                        stdout="",
                        stderr="ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests",
                    )
                (out_dir / "main.mp4").write_bytes(b"mp4-ok")
                return CommandResult(args=command, returncode=0, stdout="", stderr="")

            receipt = execute_manifest_core(
                store=store,
                manifest=manifest,
                artifact_base_dir=out_dir,
                manifest_path=out_dir / "manifest.json",
                run_command_func=fake_run,
                probe_media_files_func=lambda _files: [],
            )

            self.assertEqual(receipt["status"], "finished")
            self.assertEqual(receipt["attempts"][-1]["returncode"], 0)
            self.assertEqual(len(receipt["attempts"]), 2)
            self.assertEqual(receipt["attempts"][0]["fallback_decision"]["status"], "retry_without_subtitles")
            self.assertIn("--no-write-subs", seen_commands[1])
            self.assertIn("--no-write-auto-subs", seen_commands[1])
            self.assertEqual(receipt["attempts"][1]["fallback_decision"]["status"], "not_needed")
            self.assertTrue(any("429" in w for w in receipt.get("warnings", [])))

    def test_find_newer_global_ytdlp_rejects_older_or_equal_candidates(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cand_old = tmp_path / "old" / "yt-dlp.exe"
            cand_new = tmp_path / "new" / "yt-dlp.exe"
            cand_old.parent.mkdir()
            cand_new.parent.mkdir()
            cand_old.write_bytes(b"fake")
            cand_new.write_bytes(b"fake")

            def fake_run(command: list[str], **_kwargs) -> CommandResult:
                exe = command[0]
                if exe == str(cand_old):
                    return CommandResult(args=command, returncode=0, stdout="2026.10.26\n", stderr="")
                if exe == str(cand_new):
                    return CommandResult(args=command, returncode=0, stdout="2026.11.24.232653\n", stderr="")
                return CommandResult(args=command, returncode=0, stdout="2026.10.26\n", stderr="")

            found = find_newer_global_ytdlp(
                current_backend="yt-dlp",
                current_command=["venv-yt-dlp"],
                run_command_func=fake_run,
                candidates=[cand_old, cand_new],
            )
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(found["executable"], str(cand_new))
            self.assertEqual(found["version"], "2026.11.24.232653")


if __name__ == "__main__":
    unittest.main()
