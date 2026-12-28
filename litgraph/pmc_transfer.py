"""Bounded, resumable transfer for a versioned PDF in the NLM Open Data dataset."""
from __future__ import annotations

import hashlib
from pathlib import Path
import re
import shutil


def cache_file(state, doi):
    key = hashlib.sha256(str(doi).casefold().encode("utf8")).hexdigest()
    return Path(state) / "pmc-open-data" / (key + ".partial")


def _complete(path, checksum):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        if stream.read(5) != b"%PDF-":
            return False
        stream.seek(0)
        # Only for comparing the checksum distributed in the NLM manifest.
        return hashlib.file_digest(stream, lambda: hashlib.md5(usedforsecurity=False)).hexdigest() == checksum


def receive(fetch, url, checksum, output, state, doi, config, events):
    if (not re.fullmatch(r"https://pmc-oa-opendata\.s3\.amazonaws\.com/(PMC[1-9]\d*\.\d+)/\1\.pdf", url)
            or not re.fullmatch(r"[0-9a-f]{32}", checksum)):
        return False
    path = cache_file(state, doi)
    path.parent.mkdir(parents=True, exist_ok=True)
    tag = path.with_suffix(".version")
    if path.is_symlink() or tag.is_symlink() or not path.resolve().is_relative_to(Path(state).resolve()):
        return False
    limit = int(config.get("max_pdf_bytes", 200 * 1024 * 1024))
    if not tag.exists() or tag.read_text("ascii") != checksum or (path.exists() and path.stat().st_size > limit):
        path.unlink(missing_ok=True)
        tag.write_text(checksum, encoding="ascii")
    if not _complete(path, checksum):
        offset = path.stat().st_size if path.exists() else 0
        headers = {"Accept-Encoding": "identity"}
        if offset:
            headers["Range"] = f"bytes={offset}-"
        with fetch(url, config, headers=headers, stream=True) as response:
            if response.status_code == 206:
                match = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("Content-Range", ""))
                if not match or int(match[1]) != offset or int(match[2]) < offset or int(match[2]) >= int(match[3]):
                    events.append({"url": url, "error": "repository_range_mismatch"})
                    return False
                total = int(match[3])
                events.append({"url": url, "resume_bytes": offset})
            elif response.status_code == 200:
                offset = 0  # A server ignoring Range supplied a fresh complete response.
                total = int(response.headers.get("Content-Length") or 0)
            else:
                if response.status_code == 416:
                    path.unlink(missing_ok=True)
                return False
            if total > limit:
                events.append({"url": url, "error": "file_too_large"})
                return False
            chunks = response.iter_content(chunk_size=8192)
            first = next(chunks, b"")
            if not first or (not offset and not first.startswith(b"%PDF-")):
                events.append({"url": url, "error": "not_pdf"})
                return False
            with path.open("ab" if offset else "wb") as stream:
                if stream.tell() != offset:
                    return False
                stream.write(first)
                for block in chunks:
                    if stream.tell() + len(block) > limit:
                        events.append({"url": url, "error": "file_too_large"})
                        return False
                    stream.write(block)
            if total and path.stat().st_size < total:
                events.append({"url": url, "error": "partial_download", "received_bytes": path.stat().st_size})
                return False
        if not _complete(path, checksum):
            events.append({"url": url, "error": "repository_checksum_mismatch"})
            path.unlink(missing_ok=True)
            return False
    # Cross-device copies are possible on Windows. Do not remove the cache
    # until the staging copy is complete. The caller still verifies identity.
    shutil.copyfile(path, output)
    path.unlink(missing_ok=True)
    tag.unlink(missing_ok=True)
    return True
