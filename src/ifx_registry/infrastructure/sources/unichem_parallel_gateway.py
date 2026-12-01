"""HTTPS range acquisition for UniChem's very large immutable table dumps."""

from __future__ import annotations

import math
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from time import sleep

import requests

from ifx_registry.domain.errors import SourceAcquisitionError
from ifx_registry.infrastructure.http import (
    DEFAULT_USER_AGENT,
    DownloadedResource,
    HttpGateway,
    HttpMetadata,
    HttpText,
)

_RANGE = re.compile(r"bytes (\d+)-(\d+)/(\d+)")
_PARALLEL_MINIMUM = 64 * 1024 * 1024


class UnichemParallelGateway(HttpGateway):
    """Keep the shared snapshot workflow while fetching large UniChem files in ranges."""

    def __init__(self, upstream: HttpGateway, *, workers: int = 16, attempts: int = 5):
        if workers < 2 or attempts < 1:
            raise ValueError("UniChem range workers and attempts must be positive")
        self._upstream = upstream
        self._workers = workers
        self._attempts = attempts

    def get_text(self, url: str, *, timeout: float) -> HttpText:
        return self._upstream.get_text(url, timeout=timeout)

    def head(self, url: str, *, timeout: float) -> HttpMetadata:
        return self._upstream.head(url, timeout=timeout)

    def download(self, url: str, destination: Path, *, timeout: float) -> DownloadedResource:
        return self._upstream.download(url, destination, timeout=timeout)

    def download_resumable(
        self, url: str, destination: Path, *, timeout: float, expected_size: int
    ) -> DownloadedResource:
        if expected_size < _PARALLEL_MINIMUM:
            return self._upstream.download_resumable(
                url, destination, timeout=timeout, expected_size=expected_size
            )
        if not url.startswith("https://"):
            raise SourceAcquisitionError("UniChem parallel download requires HTTPS")
        metadata = self._upstream.head(url, timeout=timeout)
        etag = metadata.header("ETag")
        modified = metadata.header("Last-Modified")
        size = metadata.header("Content-Length")
        if not etag or etag.startswith("W/") or not modified or size != str(expected_size):
            raise SourceAcquisitionError(
                f"UniChem {url} lacks stable ETag, Last-Modified, or expected size"
            )
        return self._parallel_download(
            url, destination, metadata, expected_size=expected_size, timeout=timeout
        )

    def _parallel_download(
        self,
        url: str,
        destination: Path,
        metadata: HttpMetadata,
        *,
        expected_size: int,
        timeout: float,
    ) -> DownloadedResource:
        etag = metadata.header("ETag")
        modified = metadata.header("Last-Modified")
        assert etag and modified
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        partial = destination.with_name(destination.name + ".part")
        partial.unlink(missing_ok=True)
        with partial.open("wb") as handle:
            handle.truncate(expected_size)
        chunk_size = math.ceil(expected_size / self._workers)
        ranges = [
            (start, min(start + chunk_size - 1, expected_size - 1))
            for start in range(0, expected_size, chunk_size)
        ]

        def fetch(bounds: tuple[int, int]) -> None:
            start, end = bounds
            offset = start
            last_error: BaseException | None = None
            with requests.Session() as session:
                session.headers["User-Agent"] = DEFAULT_USER_AGENT
                for attempt in range(1, self._attempts + 1):
                    try:
                        with session.get(
                            url,
                            headers={"Range": f"bytes={offset}-{end}", "If-Range": etag},
                            stream=True,
                            timeout=timeout,
                        ) as response:
                            response.raise_for_status()
                            observed_range = response.headers.get("Content-Range", "")
                            match = _RANGE.fullmatch(observed_range)
                            if (
                                response.status_code != 206
                                or match is None
                                or tuple(map(int, match.groups())) != (offset, end, expected_size)
                            ):
                                raise SourceAcquisitionError(
                                    f"UniChem {url} returned invalid range {observed_range!r} "
                                    f"for bytes {offset}-{end}/{expected_size}"
                                )
                            if (
                                response.headers.get("ETag") != etag
                                or response.headers.get("Last-Modified") != modified
                            ):
                                raise SourceAcquisitionError(
                                    f"UniChem {url} changed during ranged download"
                                )
                            with partial.open("r+b", buffering=0) as handle:
                                handle.seek(offset)
                                for chunk in response.iter_content(chunk_size=1024 * 1024):
                                    if chunk:
                                        if offset + len(chunk) > end + 1:
                                            raise SourceAcquisitionError(
                                                f"UniChem {url} sent bytes past requested range"
                                            )
                                        handle.write(chunk)
                                        offset += len(chunk)
                        if offset == end + 1:
                            return
                        last_error = SourceAcquisitionError(
                            f"UniChem {url} range {start}-{end} stopped at byte {offset}"
                        )
                    except (requests.ConnectionError, requests.Timeout, OSError) as error:
                        last_error = error
                    except requests.HTTPError as error:
                        raise SourceAcquisitionError(
                            f"UniChem {url} range {start}-{end} returned HTTP error: {error}"
                        ) from error
                    if attempt < self._attempts:
                        sleep(min(2**attempt, 15))
            raise SourceAcquisitionError(
                f"UniChem {url} range {start}-{end} failed after {self._attempts} "
                f"attempts: {last_error}"
            ) from last_error

        try:
            with ThreadPoolExecutor(max_workers=self._workers) as executor:
                list(executor.map(fetch, ranges))
            partial.replace(destination)
            return DownloadedResource(destination, metadata)
        except BaseException:
            partial.unlink(missing_ok=True)
            raise
