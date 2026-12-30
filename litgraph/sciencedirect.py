"""ScienceDirect handoff to a user's regular, unmanaged browser."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from urllib.parse import quote, urlsplit
import uuid

from .providers import normalize_doi


_PII = re.compile(r"/(?:science/article/(?:abs/)?|retrieve/)pii/(S[A-Z0-9]{16}|[0-9]{15}[0-9X])(?:/|$)", re.I)


def publisher_host(value):
    try:
        host = (urlsplit(value).hostname or "").lower().rstrip(".")
    except (ValueError, TypeError):
        return False
    return any(host == domain or host.endswith("."+domain) for domain in
               ("sciencedirect.com", "sciencedirectassets.com", "elsevier.com"))


def article_url(paper):
    """Construct one canonical entry from stored metadata, never a challenge or signed PDF URL."""
    for value in ((paper.get("urls") or {}).get("landing"), paper.get("url")):
        if not isinstance(value,str):
            continue
        try:
            url = urlsplit(value)
            if (url.scheme not in {"http","https"} or url.username or url.password or url.port not in {None,443}
                    or url.hostname not in {"sciencedirect.com","www.sciencedirect.com","linkinghub.elsevier.com"}):
                continue
        except ValueError:
            continue
        match = _PII.match(url.path)
        if match:
            return "https://www.sciencedirect.com/science/article/pii/" + match[1].upper()
    doi = normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
    if doi.startswith("10.1016/") and len(doi) < 1024:
        return "https://doi.org/" + quote(doi,safe="/.()-_")
    return ""


def open_regular(paper, browser):
    """Explicit local user action. No profile, debugging, session or cookie access."""
    url = article_url(paper)
    if not url:
        raise ValueError("没有可核实的 ScienceDirect 论文链接。")
    return _launch_regular(url,browser)


def open_publication(paper,browser):
    """Open an approved bibliographic DOI, never a URL from the HTTP request."""
    doi=normalize_doi(paper.get("doi"))
    if not doi or len(doi)>1024:
        raise ValueError("没有可核实的 DOI。")
    return _launch_regular("https://doi.org/"+quote(doi,safe="/.()-_"),browser)


def _launch_regular(url,browser):
    from .browser_options import installed_browser
    try:
        if browser == "default":
            os.startfile(url)
        elif browser in {"edge","chrome","brave","chromium","vivaldi","opera"}:
            executable = installed_browser(browser)
            if not executable:
                raise ValueError("未找到所选浏览器，请选择系统默认浏览器。")
            subprocess.Popen([str(executable),url],stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        else:
            raise ValueError("请选择日常使用的浏览器。")
    except (OSError, AttributeError) as exc:
        raise ValueError("无法启动日常浏览器，请复制论文链接后手动打开。") from exc
    return {"status":"opened", "browser":browser, "url":url}


def save_mode(lab, mode):
    if mode not in {"auto","manual","connected"}:
        raise ValueError("未知的 ScienceDirect 打开方式。")
    with lab._lock:
        config_file = Path(lab.root) / "config.local.json"
        config = json.loads(config_file.read_text(encoding="utf-8-sig")) if config_file.is_file() else {}
        config.setdefault("download", {})["sciencedirect_mode"] = mode
        temporary = config_file.with_suffix("."+uuid.uuid4().hex+".tmp")
        try:
            temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2),encoding="utf-8")
            temporary.replace(config_file)
        finally:
            temporary.unlink(missing_ok=True)
        lab.config.setdefault("download", {})["sciencedirect_mode"] = mode
        lab.downloader.settings["sciencedirect_mode"] = mode
        return {"mode":mode, "manual":lab.downloader.manual_sciencedirect}
