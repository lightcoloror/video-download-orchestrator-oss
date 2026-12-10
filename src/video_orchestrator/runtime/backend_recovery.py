from __future__ import annotations

from typing import Any

from video_orchestrator.runtime.site_adapters import match_site_adapter


SESSION_BLOCKING_ERROR_TYPES = {
    "browser_session_required",
    "browser_cookie_decryption_unavailable",
    "chrome_cookie_database_locked",
}


def backend_fallback_decision(
    *,
    url: str,
    error_info: dict[str, Any] | None,
    remaining_backends: list[str],
    returncode: int | None = None,
    fallback_used: bool = False,
    newer_global_ytdlp: dict[str, Any] | None = None,
    retry_without_subtitles: bool = False,
) -> dict[str, Any]:
    """Decide whether another backend attempt can add useful information.

    Cookie/session failures are environmental, not extractor-selection failures.
    Repeating the same browser state through another yt-dlp wrapper only adds
    noise and can trigger another DPAPI/database error.
    """

    adapter = match_site_adapter(url)
    site_adapter_name = adapter.name if adapter is not None else None
    if returncode == 0:
        return {
            "continue": False,
            "status": "not_needed",
            "reason": "fallback_succeeded" if fallback_used else "primary_succeeded",
            "error_type": None,
            "skipped_backends": [],
            "site_adapter": site_adapter_name,
            "next_action": None,
        }

    error_info = error_info or {}
    error_type = str(error_info.get("error_type") or "")
    if retry_without_subtitles and error_type == "subtitle_download_rate_limited":
        return {
            "continue": True,
            "status": "retry_without_subtitles",
            "reason": "subtitle_http_429_downgrade_to_no_subs",
            "error_type": error_type,
            "skipped_backends": [],
            "site_adapter": site_adapter_name,
            "next_action": error_info.get("next_action")
            or "已降级跳过字幕重试主视频下载（--no-write-subs --no-write-auto-subs）。",
        }
    if error_type == "youtube_js_solver_unavailable" and newer_global_ytdlp:
        return {
            "continue": True,
            "status": "fallback_available",
            "reason": "newer_global_ytdlp_available",
            "error_type": error_type,
            "skipped_backends": [],
            "site_adapter": site_adapter_name,
            "next_action": (
                f"Retrying with newer global yt-dlp ({newer_global_ytdlp['version']}) "
                f"at {newer_global_ytdlp['executable']}."
            ),
            "fallback_executable": newer_global_ytdlp["executable"],
            "fallback_version": newer_global_ytdlp["version"],
            "current_version": newer_global_ytdlp.get("current_version"),
        }
    if error_type in {"youtube_js_solver_unavailable", "youtube_requires_login_or_cookies"}:
        return {
            "continue": False,
            "status": "manual_action_required",
            "reason": "youtube_environment_or_authorization_required",
            "error_type": error_type,
            "skipped_backends": list(remaining_backends),
            "site_adapter": site_adapter_name,
            "next_action": error_info.get("next_action"),
        }
    if error_type == "http_precondition_failed" and adapter is not None and adapter.kind == "bilibili-page":
        return {
            "continue": False,
            "status": "retry_later",
            "reason": "bilibili_412_same_family_circuit_breaker",
            "error_type": error_type,
            "skipped_backends": list(remaining_backends),
            "site_adapter": adapter.name,
            "next_action": "B站返回 412，已停止本次同站重试。稍后重试或通过已授权浏览器捕获。",
        }
    if error_type in SESSION_BLOCKING_ERROR_TYPES:
        return {
            "continue": False,
            "status": "needs_browser_sniffing",
            "reason": "browser_session_state_unavailable",
            "error_type": error_type,
            "skipped_backends": list(remaining_backends),
            "site_adapter": site_adapter_name,
            "next_action": error_info.get("next_action")
            or "请在当前浏览器会话中播放视频，并通过 browser-sniffer 捕获新的媒体请求。",
        }
    return {
        "continue": bool(remaining_backends),
        "status": "fallback_available" if remaining_backends else "exhausted",
        "reason": "backend_failure_can_try_fallback" if remaining_backends else "no_fallback_remaining",
        "error_type": error_type or None,
        "skipped_backends": [],
        "site_adapter": site_adapter_name,
        "next_action": None,
    }
