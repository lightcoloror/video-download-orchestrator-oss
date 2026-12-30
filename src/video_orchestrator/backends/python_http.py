from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
from typing import Any

import requests

from video_orchestrator.runtime.redaction import redact_headers
from video_orchestrator.runtime.redaction import redact_url


def build_python_http_command(url: str, output_dir: Path, headers: dict[str, str] | None = None) -> list[str]:
    command = [
        "python",
        "-m",
        "video_orchestrator.backends.python_http",
        url,
        "--output-dir",
        output_dir.as_posix(),
    ]
    for name, value in (headers or {}).items():
        command.extend(["--header", f"{name}: {value}"])
    return command


_CHUNK = 1024 * 1024


def _strong_etag(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r'"[!#-~]{0,1024}"', value))


def _resume_prefix(part: Path, state: Path, identity: str):
    """Trust only a checked prefix of the same representation, never just file size."""
    try:
        if not part.is_file() or not state.is_file() or state.stat().st_size > 8192:
            return None
        saved = json.loads(state.read_text(encoding="utf-8"))
        if (not isinstance(saved, dict) or saved.get("source") != identity
                or not _strong_etag(saved.get("etag"))
                or type(saved.get("bytes")) is not int or type(saved.get("total")) is not int
                or not 0 < saved["bytes"] < saved["total"] or part.stat().st_size < saved["bytes"]):
            return None
        digest = hashlib.sha256()
        remaining = saved["bytes"]
        with part.open("rb") as stream:
            while remaining:
                block = stream.read(min(_CHUNK, remaining))
                if not block:
                    return None
                digest.update(block)
                remaining -= len(block)
        if digest.hexdigest() == saved.get("sha256"):
            return saved, digest
    except (FileNotFoundError, ValueError, RecursionError):
        pass
    return None


def _store_response(response, part: Path, state: Path, identity: str, prefix) -> None:
    etag = response.headers.get("ETag")
    encoded = response.headers.get("Content-Encoding", "identity").lower() != "identity"
    length = response.headers.get("Content-Length")
    total = int(length) if length is not None and not encoded else None
    offset, digest = 0, hashlib.sha256()
    if prefix:
        saved, digest = prefix
        offset = saved["bytes"]
        if total is not None and total != saved["total"] - offset:
            raise OSError("Inconsistent partial download length")
        total = saved["total"]
    else:
        state.unlink(missing_ok=True)
    resumable = _strong_etag(etag) and total is not None and not encoded
    pending = state.with_suffix(".tmp")
    with part.open("r+b" if prefix else "wb") as stream:
        if prefix:
            stream.seek(offset)
            stream.truncate()  # A crash can leave data beyond the last published checkpoint.
        for block in response.iter_content(chunk_size=_CHUNK):
            if not block:
                continue
            stream.write(block)
            if resumable:
                digest.update(block)
                stream.flush()
                data = dict(source=identity, etag=etag, bytes=stream.tell(), total=total,
                            sha256=digest.hexdigest())
                pending.write_text(json.dumps(data), encoding="utf-8")
                pending.replace(state)
        if not stream.tell() or (total is not None and stream.tell() != total):
            raise OSError("Incomplete HTTP download")


def download_http(
    url: str,
    output_dir: Path,
    *,
    headers: dict[str, str] | None = None,
    output_name: str = "download.mp4",
    timeout: tuple[int, int] = (30, 120),
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    output_file = output_dir / output_name
    part_file = output_file.with_suffix(output_file.suffix + ".part")
    state = part_file.with_suffix(".part.json")
    for private in (part_file, state, state.with_suffix(".tmp")):
        if private.is_symlink() or (private.exists() and (
                not private.is_file() or private.stat().st_nlink != 1)):
            raise OSError("Unsafe partial download destination")
    state.with_suffix(".tmp").unlink(missing_ok=True)
    identity = hashlib.sha256(url.encode()).hexdigest()
    prefix = _resume_prefix(part_file, state, identity)
    # A rejected Range gets one fresh request. A 416 alone says nothing about
    # the integrity of the bytes on this machine.
    while True:
        request_headers = {k: v for k, v in (headers or {}).items()
                           if k.lower() not in {"range", "if-range", "accept-encoding"}}
        request_headers["Accept-Encoding"] = "identity"
        if prefix:
            saved, _ = prefix
            request_headers.update({"Range": f"bytes={saved['bytes']}-", "If-Range": saved["etag"]})
        with requests.get(url, headers=request_headers, timeout=timeout, stream=True) as response:
            if prefix and response.status_code in (206, 416):
                expected = f"bytes {saved['bytes']}-{saved['total'] - 1}/{saved['total']}"
                if (response.status_code != 206 or response.headers.get("Content-Range") != expected
                        or response.headers.get("ETag") != saved["etag"]
                        or response.headers.get("Content-Encoding", "identity").lower() != "identity"):
                    prefix = None
                    continue
            else:
                response.raise_for_status()
                if response.status_code != 200:
                    raise OSError("Expected a complete HTTP representation")
                prefix = None
            _store_response(response, part_file, state, identity, prefix)
            state.unlink(missing_ok=True)
            part_file.replace(output_file)
            break

    return {
        "status": "finished",
        "backend": "python-http",
        "output_file": str(output_file),
        "bytes": output_file.stat().st_size,
        "redacted_url": redact_url(url),
        "request_headers": redact_headers(request_headers),
    }


def _parse_headers(values: list[str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for value in values:
        name, sep, header_value = value.partition(":")
        if not sep or not name.strip():
            raise ValueError(f"header must use 'Name: value' format: {value}")
        headers[name.strip()] = header_value.strip()
    return headers


def main() -> None:
    parser = argparse.ArgumentParser(description="Download a direct HTTP(S) URL with Python requests.")
    parser.add_argument("url")
    parser.add_argument("--output-dir", type=Path, default=Path("downloads"))
    parser.add_argument("--header", action="append", default=[])
    args = parser.parse_args()
    result = download_http(args.url, args.output_dir, headers=_parse_headers(args.header))
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
