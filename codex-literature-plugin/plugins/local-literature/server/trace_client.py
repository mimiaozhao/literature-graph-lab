"""Short, loopback-only HTTP calls to the existing reader background queue."""
import json
import os
from pathlib import Path
import re
import urllib.error
import urllib.parse
import urllib.request


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None


def reader_url(root):
    override=os.environ.get("LITERATURE_READER_URL")
    if override:
        base=override.rstrip("/")
    else:
        try:port=int(json.loads((root/".state/server.json").read_text(encoding="utf-8-sig"))["port"])
        except (OSError,KeyError,ValueError):port=8766
        base=f"http://127.0.0.1:{port}"
    url=urllib.parse.urlsplit(base)
    if url.scheme!="http" or url.hostname not in {"127.0.0.1","localhost","::1"} or url.username or url.password or url.path or url.query or url.fragment:
        raise ValueError("READER_URL_MUST_BE_LOOPBACK")
    return base


def _json(base,path,body=None):
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    data=json.dumps(body,ensure_ascii=False).encode() if body is not None else None
    req=urllib.request.Request(base+path,data=data,headers={"Content-Type":"application/json"})
    with opener.open(req,timeout=55) as response:
        return json.load(response)


def call(root,path,body=None):
    base=reader_url(root)
    try:
        health=_json(base,"/api/v1/health")
        if health.get("status")!="ok" or not health.get("root") or Path(health["root"]).resolve()!=root.resolve():
            raise ValueError("READER_LIBRARY_MISMATCH")
        out=_json(base,"/api/v1/reader/evidence-traces"+path,body)
    except urllib.error.HTTPError as error:
        detail=error.read(4096).decode("utf-8","replace")
        raise ValueError(f"阅读器 HTTP {error.code}。{detail}") from error
    except (OSError,urllib.error.URLError) as error:
        raise ValueError("阅读器后台未连接。请打开文献库后重试深度追查。") from error
    out["reader_url"]=base+"/reader/?view=trace&task="+urllib.parse.quote(out["id"],safe="")
    for row in out.get("items",[]):
        if isinstance(row.get("url"),str) and row["url"].startswith("/api/v1/"):
            row["url"]=base+row["url"]
    if out.get("markdown"):
        out["markdown"]=out["markdown"].replace("](/api/v1/","]("+base+"/api/v1/")
    return out


def task_path(task_id):
    if not re.fullmatch(r"reader_evidence_traces_[0-9a-f]{24}",task_id):
        raise ValueError("INVALID_TRACE_ID")
    return "/"+task_id
