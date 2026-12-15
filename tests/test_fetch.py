"""Downloads resume after a dropped connection and stop at a refusal."""

import io
import urllib.error

import pytest

from isometric_bonn import fetch

BODY = bytes(range(256)) * 8


class _Answer(io.BytesIO):
    def __init__(self, body, status, stall=False):
        super().__init__(body)
        self.status, self.stall = status, stall

    def read(self, n=-1):
        chunk = super().read(n)
        if not chunk and self.stall:
            raise TimeoutError("The read operation timed out")
        return chunk


def _quiet(monkeypatch):
    waits = []
    monkeypatch.setattr(fetch, "check_robots", lambda url: None)
    monkeypatch.setattr(fetch.time, "sleep", waits.append)
    return waits


def test_a_stalled_download_resumes_where_it_stopped(tmp_path, monkeypatch):
    waits, ranges = _quiet(monkeypatch), []

    def urlopen(req, timeout):
        ranges.append(req.get_header("Range"))
        if len(ranges) == 1:
            return _Answer(BODY[:700], 200, stall=True)
        return _Answer(BODY[700:], 206)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", urlopen)
    out = fetch.download("https://example.org/a.tif", tmp_path / "a.tif", len(BODY))
    assert out.read_bytes() == BODY
    assert ranges == [None, "bytes=700-"] and waits == [fetch.RETRY_WAITS[0]]


def test_a_refusal_is_final(tmp_path, monkeypatch):
    waits, calls = _quiet(monkeypatch), []

    def urlopen(req, timeout):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(fetch.urllib.request, "urlopen", urlopen)
    with pytest.raises(urllib.error.HTTPError):
        fetch.download("https://example.org/a.tif", tmp_path / "a.tif", 10)
    assert len(calls) == 1 and waits == []
