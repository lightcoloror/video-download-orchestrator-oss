import shlex
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from video_orchestrator.runtime.download_environment import aria2_ca_arguments, select_firefox_profile
from video_orchestrator.runtime.quality import classify_backend_error
from video_orchestrator.runtime.backend_recovery import backend_fallback_decision
from video_orchestrator.services import _append_ytdlp_options


class FeedbackTests(unittest.TestCase):
    def test_existing_cookie_failures_stop_fallback(self):
        for message, kind in [
            ("Failed to decrypt with DPAPI", "browser_cookie_decryption_unavailable"),
            ("Could not copy Chrome cookie database", "chrome_cookie_database_locked"),
            ("Sign in to confirm you're not a bot", "youtube_requires_login_or_cookies"),
            ("TypeError: a.addOnDisposeCallback is not a function", "youtube_js_solver_unavailable"),
            ("EJS solver failed", "youtube_js_solver_unavailable"),
        ]:
            with self.subTest(kind=kind):
                info = classify_backend_error(message)
                self.assertEqual(info["error_type"], kind)
                decision = backend_fallback_decision(url="https://www.youtube.com/watch?v=fixture",
                    error_info=info, remaining_backends=["yt-dlp"])
                self.assertFalse(decision["continue"])

    def test_profile_metadata_only(self):
        metadata = "[Profile0]\nPath=old\nDefault=1\n[Profile1]\nPath=current\n[InstallABC]\nDefault=current\n"
        self.assertEqual(select_firefox_profile(metadata, {"old", "current"})["profile"], "current")
        self.assertEqual(select_firefox_profile(metadata, {"old"})["reason"], "profile_missing")
        self.assertEqual(select_firefox_profile(metadata + "[InstallDEF]\nDefault=other\n", {"current", "other"})["status"], "review_required")
        self.assertEqual(select_firefox_profile("invalid", set())["status"], "review_required")

    def test_ca_with_spaces_and_actual_ytdlp_parser(self):
        from yt_dlp.options import parseOpts
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "CA bundle.pem"
            path.write_text("synthetic, not a trust anchor", encoding="ascii")
            value = aria2_ca_arguments(str(path))
            self.assertIn("--ca-certificate=" + path.as_posix(), shlex.split(value.split(":", 1)[1]))
            with patch("certifi.where", return_value=str(path)):
                command = _append_ytdlp_options(["yt-dlp", "https://example.invalid/video"], {"external_downloader": "aria2c"})
            _, options, _ = parseOpts(["--ignore-config", *command[1:]])
            self.assertIn("--ca-certificate=" + path.as_posix(), options.external_downloader_args["aria2c"])
            self.assertIn("--check-certificate=true", options.external_downloader_args["aria2c"])

    def test_no_implicit_aria2_or_cookie_selection(self):
        command = ["yt-dlp", "https://example.invalid/video"]
        self.assertEqual(_append_ytdlp_options(command, {}), command)
        with self.assertRaises(ValueError):
            aria2_ca_arguments("missing-fixture-ca.pem")


if __name__ == "__main__":
    unittest.main()
