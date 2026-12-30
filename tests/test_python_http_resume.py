"""Exercise download_http without a network or external media."""
from __future__ import annotations

import pytest
import requests

from video_orchestrator.backends import python_http


class Reply:
    def __init__(self, status, *chunks, **headers):
        self.status_code = status
        self.headers = requests.structures.CaseInsensitiveDict(headers)
        self.chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, chunk_size):
        for chunk in self.chunks:
            if isinstance(chunk, Exception):
                raise chunk
            yield chunk

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code))


def interrupted(tmp_path, monkeypatch, *responses, etag='"same"'):
    first = Reply(200, b'abc', requests.ConnectionError('cut'),
                  **{'Content-Length': '6', 'ETag': etag})
    replies = iter((first, *responses))
    calls = []

    def get(url, *, headers, **kwargs):
        calls.append(dict(headers))
        return next(replies)

    monkeypatch.setattr(python_http.requests, 'get', get)
    with pytest.raises(requests.ConnectionError):
        python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert (tmp_path / 'download.mp4.part').read_bytes() == b'abc'
    return calls


def complete():
    return Reply(200, b'abcdef', **{'Content-Length': '6', 'ETag': '"same"'})


@pytest.mark.parametrize('reply', [
    Reply(416, **{'Content-Range': 'bytes */2'}),
    Reply(206, b'bcdef', **{'Content-Range': 'bytes 1-5/6', 'ETag': '"same"'}),
    Reply(206, b'xxx', **{'Content-Range': 'bytes 3-5/6', 'ETag': '"different"'}),
    Reply(206, b'def', **{'Content-Range': 'bytes 3-5/9', 'ETag': '"same"'}),
    Reply(206, b'def', **{'ETag': '"same"'}),
])
def test_range_conflict_restarts_instead_of_publishing_a_mixed_file(tmp_path, monkeypatch, reply):
    calls = interrupted(tmp_path, monkeypatch, reply, complete())
    python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert (tmp_path / 'download.mp4').read_bytes() == b'abcdef'
    assert calls[1]['Range'] == 'bytes=3-' and calls[1]['If-Range'] == '"same"'
    assert len(calls) == 3 and 'Range' not in calls[-1]
    assert [p.name for p in tmp_path.iterdir()] == ['download.mp4']


@pytest.mark.parametrize('damage', ['same_size', 'different_source', 'weak_etag', 'torn_metadata'])
def test_unverifiable_part_is_never_appended(tmp_path, monkeypatch, damage):
    calls = interrupted(tmp_path, monkeypatch, complete(),
                        etag='W/"same"' if damage == 'weak_etag' else '"same"')
    if damage == 'same_size':
        (tmp_path / 'download.mp4.part').write_bytes(b'xyz')
    if damage == 'torn_metadata':
        (tmp_path / 'download.mp4.part.json').write_bytes(b'{')
    source = 'two' if damage == 'different_source' else 'one'
    python_http.download_http('https://fixture.invalid/' + source, tmp_path)
    assert 'Range' not in calls[-1]
    assert (tmp_path / 'download.mp4').read_bytes() == b'abcdef'
    assert [p.name for p in tmp_path.iterdir()] == ['download.mp4']


def test_range_reuses_only_verified_bytes_and_discards_uncommitted_tail(tmp_path, monkeypatch):
    calls = interrupted(tmp_path, monkeypatch,
                        Reply(206, b'def', **{'Content-Range': 'bytes 3-5/6', 'ETag': '"same"'}))
    with (tmp_path / 'download.mp4.part').open('ab') as stream:
        stream.write(b'X')
    python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert calls[-1]['Range'] == 'bytes=3-'
    assert (tmp_path / 'download.mp4').read_bytes() == b'abcdef'
    assert [p.name for p in tmp_path.iterdir()] == ['download.mp4']


def test_short_read_keeps_previous_published_file(tmp_path, monkeypatch):
    target = tmp_path / 'download.mp4'
    target.write_bytes(b'old')
    monkeypatch.setattr(python_http.requests, 'get', lambda *a, **kw: Reply(
        200, b'abc', **{'Content-Length': '6', 'ETag': '"same"'}))
    with pytest.raises(OSError):
        python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert target.read_bytes() == b'old'


def test_fresh_request_cannot_publish_a_partial_response(tmp_path, monkeypatch):
    monkeypatch.setattr(python_http.requests, 'get', lambda *a, **kw: Reply(
        206, b'abc', **{'Content-Range': 'bytes 0-2/6', 'ETag': '"same"'}))
    with pytest.raises(OSError):
        python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert not (tmp_path / 'download.mp4').exists()


def test_validated_range_with_wrong_body_length_is_not_published(tmp_path, monkeypatch):
    interrupted(tmp_path, monkeypatch, Reply(
        206, b'de', **{'Content-Range': 'bytes 3-5/6', 'Content-Length': '2', 'ETag': '"same"'}))
    with pytest.raises(OSError):
        python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert not (tmp_path / 'download.mp4').exists()


def test_stale_part_link_is_never_truncated(tmp_path):
    import os
    previous = tmp_path / 'unrelated'
    previous.write_bytes(b'keep')
    os.link(previous, tmp_path / 'download.mp4.part')
    with pytest.raises(OSError, match='Unsafe partial'):
        python_http.download_http('https://fixture.invalid/one', tmp_path)
    assert previous.read_bytes() == b'keep'
