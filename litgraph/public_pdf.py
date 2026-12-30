"""Bounded streaming for public scholarly PDFs inside the restricted HTTP worker."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time
from urllib.parse import urlsplit

import requests

from .open_version import supported_url


def partial_dir(state, doi):
    key = hashlib.sha256(str(doi).casefold().encode()).hexdigest()
    return Path(state)/"public-transfers"/key


def partial_progress(folder):
    # Stale or unrelated partials must never extend another transfer's deadline.
    if not folder.is_dir() or folder.resolve()!=folder.absolute():
        return {}
    try:
        return {f.name:(stat.st_size,stat.st_mtime_ns) for f in folder.glob("*.part")
                if not f.is_symlink() and (stat:=f.stat())}
    except OSError:
        return {}


def _validator(headers):
    etag=headers.get("ETag","")
    return etag if etag and not etag.startswith("W/") else headers.get("Last-Modified","")


def download_public(url, output, paper, config, events):
    """Only exact archive URLs. Validate 206 ranges and overlap before appending."""
    if not supported_url(url):
        return {"success":False,"error_type":"unsupported_public_source"}
    maximum=int(config.get("max_pdf_bytes",200*1024*1024))
    timeout=max(2,min(45,float(config.get("read_timeout",20))))
    root=partial_dir(config["state_dir"],paper.get("doi"))
    if root.resolve()!=root.absolute():
        return {"success":False,"error_type":"invalid_download_path"}
    root.mkdir(parents=True,exist_ok=True)
    partial=root/(hashlib.sha256(url.encode()).hexdigest()+".part")
    metadata=partial.with_suffix(".json")
    if any(p.is_symlink() or p.resolve().parent!=root.resolve() for p in (partial,metadata)):
        return {"success":False,"error_type":"invalid_download_path"}

    def discard():
        partial.unlink(missing_ok=True)
        metadata.unlink(missing_ok=True)

    def failed(code, *, keep=False):
        if not keep:
            discard()
        events.append({"repository_lookup":"public_pdf","error":code})
        return {"success":False,"error_type":code}

    with requests.Session() as client:
        client.trust_env=False
        client.max_redirects=4
        from .epfl_public import resource,public_link
        if resource(url):
            try:
                url,error=public_link(client,url,events,timeout,maximum)
            except requests.RequestException:
                return failed((events[-1].get('error') if events else None) or 'network_error')
            if error:
                return failed(error)
        for attempt in range(3):
            offset=partial.stat().st_size if partial.exists() else 0
            try:
                saved=json.loads(metadata.read_text("utf8")) if metadata.exists() else {}
                if not isinstance(saved,dict):
                    saved={}
            except (OSError,ValueError):
                saved={}
            if offset and (not saved or offset>=maximum or partial.stat().st_mtime<time.time()-86400):
                discard()
                offset=0
            start=max(0,offset-8192)
            headers={"Accept-Encoding":"identity"}
            if offset:
                headers["Range"]=f"bytes={start}-"
                if saved.get("validator"):
                    headers["If-Range"]=saved["validator"]
            try:
                with client.get(url,headers=headers,timeout=(8,timeout),stream=True) as response:
                    status=response.status_code
                    if status not in (200,206):
                        code={401:"access_required",403:"access_required",404:"not_found",429:"rate_limited",
                              502:"source_temporarily_unavailable",503:"source_temporarily_unavailable",
                              504:"source_temporarily_unavailable"}.get(status,"source_temporarily_unavailable" if 500<=status<=599 else "repository_http_error")
                        return failed(code,keep=bool(offset and status in (429,502,503,504)))
                    if urlsplit(response.url).hostname!=urlsplit(url).hostname:
                        return failed("repository_record_mismatch")
                    if urlsplit(url).hostname=="arxiv.org":
                        expected_url=re.fullmatch(r"/pdf/(\d{4}\.\d{4,5})(v[1-9]\d*)?(?:\.pdf)?",urlsplit(url).path)
                        final_url=re.fullmatch(r"/pdf/(\d{4}\.\d{4,5})(v[1-9]\d*)?(?:\.pdf)?",urlsplit(response.url).path)
                        if (not expected_url or not final_url or expected_url[1]!=final_url[1]
                                or expected_url[2] and expected_url[2]!=final_url[2]):
                            return failed("repository_record_mismatch")
                    if "html" in response.headers.get("Content-Type","").lower():
                        return failed("repository_pdf_not_listed")
                    validation=_validator(response.headers)
                    length=response.headers.get("Content-Length","")
                    length=int(length) if length.isdigit() else None
                    if response.headers.get("Content-Encoding","identity").casefold()!="identity":
                        if status==206:
                            return failed("partial_download")
                        length=None
                    overlap=b""
                    if status==206:
                        value=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",response.headers.get("Content-Range",""))
                        if not value:
                            return failed("partial_download")
                        begin,end,total=map(int,value.groups())
                        if (begin!=start or not offset<=end<total or total>maximum
                                or (length is not None and length!=end-begin+1)
                                or (saved.get("total") and saved["total"]!=total)
                                or (saved.get("validator") and saved["validator"]!=validation)):
                            events.append({"repository_lookup":"range_check","reason":"range_or_version_conflict",
                                           "offset":offset,"received_start":begin,"received_end":end,"size":total})
                            return failed("partial_download")
                        if offset:
                            with partial.open("rb") as prior:
                                prior.seek(start)
                                overlap=prior.read()
                            if not overlap or len(overlap)!=offset-start:
                                return failed("partial_download")
                        elif length is None or begin!=0 or (end+1<total and end+1<8192):
                            return failed("partial_download")
                        else:
                            # Some repositories cap the initial response and
                            # serve the file from byte zero as a valid range.
                            events.append({"repository_lookup":"initial_public_range","bytes":end+1,"size":total})
                        expected=end+1
                    else:
                        # A server may ignore Range or the file may have changed.
                        # In both cases begin with a clean file.
                        offset=0
                        expected=total=length
                    if total is not None and total>maximum:
                        return failed("file_too_large")
                    metadata.write_text(json.dumps({"validator":validation,"total":total}),encoding="utf8")
                    problem=None
                    with partial.open("ab" if offset else "wb") as stream:
                        for chunk in response.iter_content(chunk_size=65536):
                            if overlap:
                                n=min(len(overlap),len(chunk))
                                if overlap[:n]!=chunk[:n]:
                                    problem="partial_download"
                                    break
                                overlap,chunk=overlap[n:],chunk[n:]
                            if chunk:
                                if stream.tell()+len(chunk)>maximum:
                                    problem="file_too_large"
                                    break
                                stream.write(chunk)
                        size=stream.tell()
                    if problem:
                        return failed(problem)
                    if overlap or (expected is not None and size>expected) or (status==206 and size!=expected):
                        return failed("partial_download")
                    if total is not None and size<total:
                        if attempt==2:
                            return failed("partial_download",keep=True)
                        continue
                    with partial.open("rb") as f:
                        valid=f.read(5)==b"%PDF-"
                        f.seek(max(0,size-2048))
                        complete=b"%%EOF" in f.read()
                    if not valid or not complete:
                        return failed("partial_download" if valid else "not_a_pdf")
                    partial.replace(output)
                    metadata.unlink(missing_ok=True)
                    return {"success":True,"url":url,"checked_source":url,"received_bytes":size}
            except (requests.exceptions.SSLError,requests.exceptions.TooManyRedirects):
                return failed("network_error")
            except (requests.ConnectionError,requests.Timeout,requests.exceptions.ChunkedEncodingError) as exc:
                # No retries on an actual HTTP access/rate-limit response.
                if attempt==2:
                    return failed("timeout" if isinstance(exc,requests.Timeout) else "network_error",keep=True)
                time.sleep(1+attempt)
            except requests.RequestException:
                return failed((events[-1].get("error") if events else None) or "network_error",keep=True)
    return failed("partial_download",keep=True)
