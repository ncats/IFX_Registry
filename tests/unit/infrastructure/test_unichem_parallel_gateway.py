"""Verified HTTPS range transfer mechanics on a local range-speaking server."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from ifx_registry.domain.errors import SourceAcquisitionError
from ifx_registry.infrastructure.http import HttpMetadata, RequestsHttpGateway
from ifx_registry.infrastructure.sources.unichem_parallel_gateway import UnichemParallelGateway

_PAYLOAD = b"UniChem gzip fixture" * 100_000
_MODIFIED = "Sat, 07 Nov 2026 22:26:07 GMT"
_ETAG = '"fixture-v1"'


class RangeHandler(BaseHTTPRequestHandler):
    changed = False

    def do_GET(self):
        unit, bounds = self.headers.get("Range", "").split("=", 1)
        assert unit == "bytes"
        start, end = (int(value) for value in bounds.split("-"))
        chunk = _PAYLOAD[start : end + 1]
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(_PAYLOAD)}")
        self.send_header("Content-Length", str(len(chunk)))
        self.send_header("ETag", '"changed"' if self.changed else _ETAG)
        self.send_header("Last-Modified", _MODIFIED)
        self.end_headers()
        try:
            self.wfile.write(chunk)
        except BrokenPipeError:
            pass

    def log_message(self, format, *args):
        pass


@pytest.fixture
def range_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/structure.tsv.gz"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def _metadata(url):
    return HttpMetadata(
        url,
        {"ETag": _ETAG, "Last-Modified": _MODIFIED, "Content-Length": str(len(_PAYLOAD))},
    )


def test_parallel_ranges_reconstruct_exact_bytes(range_url, tmp_path):
    gateway = UnichemParallelGateway(RequestsHttpGateway(), workers=4)
    destination = tmp_path / "structure.tsv.gz"
    result = gateway._parallel_download(
        range_url, destination, _metadata(range_url), expected_size=len(_PAYLOAD), timeout=10
    )
    assert result.path.read_bytes() == _PAYLOAD
    assert result.metadata.header("ETag") == _ETAG


def test_parallel_ranges_reject_changed_etag(range_url, tmp_path):
    RangeHandler.changed = True
    try:
        gateway = UnichemParallelGateway(RequestsHttpGateway(), workers=4)
        destination = tmp_path / "structure.tsv.gz"
        with pytest.raises(SourceAcquisitionError, match="changed during ranged download"):
            gateway._parallel_download(
                range_url,
                destination,
                _metadata(range_url),
                expected_size=len(_PAYLOAD),
                timeout=10,
            )
        assert not destination.exists()
    finally:
        RangeHandler.changed = False
