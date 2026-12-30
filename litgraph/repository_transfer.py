"""Resumable repository downloads without trusting unbound files or storing signed links."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import time

from .public_pdf import partial_dir, _validator
from .scansci_worker import public_url


def key(paper):
    return paper.get("doi") or paper.get("id") or ""


def _digest(value):
    return hashlib.sha256(value.encode('utf8')).hexdigest()


class Checkpoint:
    def __init__(self,state,paper,url,limit):
        self.limit=limit
        folder=partial_dir(state,key(paper))
        if folder.resolve()!=folder.absolute():
            raise ValueError("invalid_download_path")
        folder.mkdir(exist_ok=True,parents=True)
        token="repo-"+_digest(url)
        self.file=folder/(token+".part")
        self.marker=folder/(token+".json")
        if any(p.is_symlink() or p.resolve().parent!=folder.resolve() for p in (self.file,self.marker)):
            raise ValueError("invalid_download_path")
        self.saved={}
        self.offset=0
        if self.file.is_file() and self.marker.is_file():
            try:
                info=json.loads(self.marker.read_text("utf8"))
                stat=self.file.stat()
                if (isinstance(info,dict) and time.time()-stat.st_mtime<86400
                        and 8192<stat.st_size<info["total"]<=limit and isinstance(info.get("validator"),str)
                        and re.fullmatch(r"[\x20-\x7e]{1,300}",info["validator"])):
                    self.offset=stat.st_size
                    self.saved=info
            except (OSError,KeyError,ValueError,TypeError):
                pass
        self.start=max(0,self.offset-8192)

    def headers(self):
        headers={"Accept-Encoding":"identity"}
        if self.offset:
            headers.update({"Range":f"bytes={self.start}-","If-Range":self.saved["validator"]})
        return headers

    def reject(self,code):
        self.file.unlink(missing_ok=True)
        self.marker.unlink(missing_ok=True)
        raise ValueError(code)

    def receive(self,response,head,blocks,dest,events):
        value=response.headers.get("Content-Length","")
        length=int(value) if value.isdigit() else None
        source=_digest(public_url(response.url))
        tag=_validator(response.headers)
        encoding=response.headers.get("Content-Encoding","identity").casefold()
        existing=response.status_code==206
        if existing:
            match=re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)",response.headers.get("Content-Range",""))
            if not self.offset or not match or encoding!="identity":
                self.reject("partial_download")
            begin,end,total=map(int,match.groups())
            if (begin!=self.start or not self.offset<=end<total or total!=self.saved.get("total")
                    or not tag or tag!=self.saved.get("validator") or self.saved.get("source")!=source
                    or (length is not None and length!=end-begin+1)):
                self.reject("partial_download")
            with self.file.open("rb") as f:
                f.seek(self.start)
                overlap=f.read(8193)
            if len(overlap)!=8192:
                self.reject("partial_download")
            expected=end+1
            events.append({"repository_lookup":"repository_resume","offset":self.offset,"total":total})
        else:
            if not head.startswith(b"%PDF-"):
                self.reject("not_a_pdf")
            if encoding!="identity":
                length=None
            if length and length>self.limit:
                self.reject("file_too_large")
            self.file.unlink(missing_ok=True)
            self.marker.unlink(missing_ok=True)
            expected=total=length
            overlap=b""
            if tag and total:
                self.marker.write_text(json.dumps({"source":source,"total":total,"validator":tag}),encoding="utf8")
            events.append({"repository_lookup":"repository_document","total":total,"resumable":bool(tag and total)})
        from itertools import chain
        problem=None
        with self.file.open("ab" if existing else "wb") as f:
            for chunk in chain([head],blocks):
                if overlap:
                    n=min(len(overlap),len(chunk))
                    if overlap[:n]!=chunk[:n]:
                        problem="partial_download"
                        break
                    overlap,chunk=overlap[n:],chunk[n:]
                if f.tell()+len(chunk)>self.limit:
                    problem="file_too_large"
                    break
                f.write(chunk)
            size=f.tell()
        if problem or overlap or (expected is not None and size>expected):
            self.reject(problem or "partial_download")
        if total and size<total:
            raise ValueError("partial_download")
        with self.file.open("rb") as f:
            valid=f.read(5)==b"%PDF-"
            f.seek(max(0,size-2048))
            complete=b"%%EOF" in f.read()
        if not valid or not complete:
            self.reject("partial_download")
        self.file.replace(dest)
        self.marker.unlink(missing_ok=True)
