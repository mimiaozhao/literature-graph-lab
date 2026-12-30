"""Isolated, hash-pinned ScanSci HTTP worker. Called by DownloadAdapter only.

Deliberately bypass package aggregation __init__ (which mutates certificates and
imports browser/grey-source orchestration). Import only audited HTTP modules.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.abc
import importlib.machinery
import importlib.metadata
import io
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import sys
import time
import types
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode

PINNED_VERSION = "1.18.0"
AUDITED_HASHES = {
    "config.py": "613495c96a9ef29ed66cbb710c280ec951f1961c98219a90ac720a59f9e4927e",
    "network.py": "15874feb41a927b4d4c73a8df2274c894aa823adc15bd51a4b4ff181d324bd63",
    "pdf_utils.py": "3686b07d421e0598f9a34898c4c3a32c1ea0d23370de642d3a7debfae1a5d51d",
    "identifiers.py": "9f6af3f57e6c6b54d51cb7d5cd75a40d95f60bc957b2b669f5259bcaa3feba68",
    "log.py": "e650bc8301e3a2a526aa917805f371831af794562522dff118864c00ae5343d6",
    "sources/unpaywall.py": "2f71a1bf4751b57e56547adc1892f31848ef4993033fa65dc733f92a2d356135",
    "sources/openalex.py": "f28edaf02f1e83b460ab4815dff271dd4878d0c7c3928866ce5032042c610829",
    "sources/europepmc.py": "e1bf0b237c4cc6e0cbcc212271c4e1f1b88459349e89fbddd98d1a0b58b387ee",
    "sources/semantic_scholar.py": "57719512321705c851e1984ee8ed31d18cc84ebebe685f6dd5749a6373f51f13",
    "sources/elsevier_api.py": "1440040f79d0eb79f4f309e4a660e3b4343b55a5e8892e2abdc8374132226c1b",
}
SOURCES = {
    "unpaywall": ("unpaywall", "try_unpaywall"),
    "openalex_oa": ("openalex", "try_openalex_oa"),
    "semantic_scholar": ("semantic_scholar", "try_semanticscholar"),
    "europepmc": ("europepmc", "try_europepmc"),
    "pmc": ("europepmc", "try_pmc"),
}


def public_url(url: str) -> str:
    p = urlparse(str(url))
    safe_query = [(k, v) for k, v in parse_qsl(p.query) if k.lower() in {"type", "format", "view"} or (k.lower() in {"id", "doi"} and v.startswith("10."))]
    return urlunparse((p.scheme, p.hostname or "", p.path, "", urlencode(safe_query), ""))


def validate_public_url(url: str, *, allow_fake_ip_dns: bool = False) -> None:
    p = urlparse(url)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
        raise ValueError("https_public_url_required")
    host = p.hostname.casefold()
    if any(x in host for x in ("sci-hub", "scihub", "libgen", "bban.top", "annas-archive", "annasarchive")):
        raise ValueError("source_outside_allowlist")
    try:
        addresses = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("dns_unavailable") from None
    def acceptable(address):
        ip = ipaddress.ip_address(address)
        return ip.is_global or (allow_fake_ip_dns and ip.version == 4 and ip in ipaddress.ip_network("198.18.0.0/15"))
    if not addresses or any(not acceptable(a[4][0]) for a in addresses):
        raise ValueError("non_public_destination")


def load_audited_scansci() -> Path:
    dist = importlib.metadata.distribution("scansci-pdf")
    if dist.version != PINNED_VERSION:
        raise RuntimeError("scansci_version_requires_audit")
    root = Path(dist.locate_file("scansci_pdf")).resolve()
    for rel, expected in AUDITED_HASHES.items():
        if hashlib.sha256((root / rel).read_bytes()).hexdigest() != expected:
            raise RuntimeError("scansci_source_hash_requires_audit")
    allowed = {"scansci_pdf." + p[:-3].replace("/", ".") for p in AUDITED_HASHES}
    allowed.add("scansci_pdf.sources")

    class WhitelistFinder(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname.startswith("scansci_pdf.") and fullname not in allowed:
                raise ImportError("ScanSci module is outside the audited HTTP allowlist")
            if fullname.split(".")[0] in {"playwright", "patchright", "cloakbrowser", "camoufox", "browser_cookie3"}:
                raise ImportError("Browser access is disabled in the download worker")
            return None

    sys.meta_path.insert(0, WhitelistFinder())
    for name, path in (("scansci_pdf", root), ("scansci_pdf.sources", root / "sources")):
        package = types.ModuleType(name)
        package.__path__ = [str(path)]
        package.__package__ = name
        package.__spec__ = importlib.machinery.ModuleSpec(name, loader=None, is_package=True)
        package.__spec__.submodule_search_locations = [str(path)]
        sys.modules[name] = package
    return root


def _secure_redirect(response,location,seen,events):
    """Upgrade legacy locations from a publisher or DOI/Handle record.

    No HTTP request is sent. The new origin must pass the same DNS and TLS
    checks in guarded_send and is subject to the same denial list and limits.
    """
    if not location or not str(location).casefold().startswith("http://"):
        return location
    prior=urlparse(response.url or "")
    dest=urlparse(location)
    resolver=((prior.hostname in {"doi.org","dx.doi.org"} and re.fullmatch(r"/10\.\d{4,9}/[^?#]+",prior.path,re.I))
              or (prior.hostname=="hdl.handle.net" and re.fullmatch(r"/\d+(?:\.\d+)?/[^?#]+",prior.path)))
    if (prior.scheme!="https" or (prior.hostname!=dest.hostname and not resolver) or dest.username is not None
            or dest.password is not None or dest.port is not None or prior.port not in (None,443)
            or "\\" in location or any(ord(c)<32 for c in location)
            or (prior.hostname,prior.path,prior.query)==(dest.hostname,dest.path,dest.query)):
        return location
    secure=dest._replace(scheme="https",fragment="").geturl()
    if secure in seen or len(seen)>=3:
        return location
    seen.add(secure)
    events.append({"repository_lookup":"secure_redirect","url":public_url(secure)})
    return secure


def install_http_guard(state_dir: Path, config: dict, events: list) -> None:
    import requests
    database = state_dir / "download_network.sqlite3"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE IF NOT EXISTS rate(host TEXT PRIMARY KEY, next_at REAL, blocked_until REAL)")
    original_send = requests.sessions.Session.send
    proxy = config.get("network_proxy") or ""
    timeout = max(1, min(float(config.get("read_timeout", 20)), 60))

    def guarded_send(session, request, **kwargs):
        if (urlparse(request.url).hostname or "").casefold() in config.get("denied_sources",()):
            events.append({"error":"prior_source_blocked"})
            raise requests.RequestException("prior_source_blocked")
        if config.get("sciencedirect_public_only"):
            from .sciencedirect import publisher_host
            if publisher_host(request.url):
                events.append({"error":"sciencedirect_manual_mode"})
                raise requests.RequestException("sciencedirect_manual_mode")
        try:
            validate_public_url(request.url, allow_fake_ip_dns=bool(config.get("allow_fake_ip_dns")))
        except ValueError as exc:
            events.append({"url": public_url(request.url), "error": str(exc)})
            raise
        host = urlparse(request.url).hostname.casefold()
        # Never forward a publisher API credential across a redirect boundary.
        if host != "api.elsevier.com":
            for header in ("X-ELS-APIKey", "X-ELS-InstToken", "X-ELS-Insttoken"):
                request.headers.pop(header, None)
        request.headers.pop("Authorization", None)
        session.trust_env = False
        if not hasattr(session,"_library_upgrades"):
            original_redirect=session.get_redirect_target
            session._library_upgrades=set()
            session.get_redirect_target=lambda response: _secure_redirect(
                response,original_redirect(response),session._library_upgrades,events)
        kwargs["verify"] = True
        kwargs["proxies"] = {"http": proxy, "https": proxy} if proxy else {}
        kwargs["timeout"] = (min(8, timeout), timeout)
        now = time.time()
        with sqlite3.connect(database, timeout=30) as db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute("SELECT next_at,blocked_until FROM rate WHERE host=?", (host,)).fetchone() or (0, 0)
            if prior[1] > now:
                events.append({"url": public_url(request.url), "error": "rate_limited", "blocked_until": prior[1]})
                raise requests.RequestException("rate_limited")
            slot = max(now, prior[0])
            interval=3.0 if host in {"arxiv.org","export.arxiv.org"} else 1.0
            db.execute("INSERT INTO rate VALUES(?,?,0) ON CONFLICT(host) DO UPDATE SET next_at=excluded.next_at", (host, slot + interval))
        if slot > now:
            time.sleep(min(slot - now, 10))
            # Another transfer may have encountered a Retry-After while
            # this one was waiting for its allotted slot.
            with sqlite3.connect(database,timeout=30) as db:
                blocked=db.execute("SELECT blocked_until FROM rate WHERE host=?",(host,)).fetchone()
            if blocked and blocked[0]>time.time():
                events.append({"url":public_url(request.url),"error":"rate_limited","blocked_until":blocked[0]})
                raise requests.RequestException("rate_limited")
        try:
            response = original_send(session, request, **kwargs)
        except requests.RequestException:
            events.append({"url": public_url(request.url), "error": "network_error"})
            raise
        event = {"url": public_url(request.url), "status_code": response.status_code, "content_type": response.headers.get("Content-Type", "").split(";")[0]}
        if response.status_code == 429 or (response.status_code == 503 and response.headers.get("Retry-After")):
            value = response.headers.get("Retry-After", "60")
            try:
                delay = float(value)
            except (ValueError, TypeError):
                try:
                    delay = parsedate_to_datetime(value).timestamp() - time.time()
                except (ValueError, TypeError, OverflowError):
                    delay = 60
            until = time.time() + max(1, delay)
            with sqlite3.connect(database) as db:
                db.execute("UPDATE rate SET blocked_until=? WHERE host=?", (until, host))
            event.update(error="rate_limited", blocked_until=until)
        elif response.status_code in (401, 403):
            event["error"] = "access_required"
        events.append(event)
        return response

    requests.sessions.Session.send = guarded_send


def run_job(job: dict) -> dict:
    state = Path(job["state_dir"]).resolve()
    state.mkdir(parents=True, exist_ok=True)
    os.environ["SCANSCI_PDF_DATA_DIR"] = str(state / "scansci")
    os.environ.pop("SCANSCI_PDF_PROXY", None)
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "TOR_PROXY"):
        os.environ.pop(key, None)
    load_audited_scansci()
    logging.disable(logging.CRITICAL)
    supplied = job.get("config", {})
    config = {"output_dir": str(Path(job["output_path"]).parent), "cache_dir": str(state / "scansci" / "cache"), "download_strategy": "legal_only", "scihub_enabled": False, "use_tor_for_scihub": False, "vpnsci_enabled": False, "carsi_enabled": False, "ezproxy_enabled": False, "auto_relogin": False, "progress_bar_auto": False, "email": supplied.get("email", ""), "openalex_api_key": supplied.get("openalex_api_key", ""), "network_proxy": supplied.get("proxy", ""), "connect_timeout": 8, "read_timeout": supplied.get("timeout", 20), "download_deadline_seconds": supplied.get("timeout", 20), "json_probe_cache_seconds": 3600, "min_pdf_size_bytes": 1000, "allow_fake_ip_dns": bool(supplied.get("allow_fake_ip_dns", False))}
    # A network read timeout only bounds a stall. The parent monitors file
    # growth and honours cancellation throughout an active transfer.
    config["download_deadline_seconds"] = min(1200, max(config["read_timeout"],
        float(supplied.get("transfer_timeout", 720 if "total_timeout" not in supplied else 0))))
    events = []
    config["sciencedirect_public_only"] = supplied.get("sciencedirect_public_only") is True
    config["denied_sources"] = supplied.get("denied_sources",[])
    config["repository_checkpoints"]=supplied.get("repository_checkpoints") is True
    config["state_dir"]=str(state)
    config["max_pdf_bytes"]=int(supplied.get("max_pdf_bytes",200*1024*1024))
    install_http_guard(state, config, events)
    paper, output, source = job["paper"], Path(job["output_path"]), job["source"]
    result = None
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        if source=="osti_metadata":
            from .osti_metadata import metadata
            return metadata(paper,config,events)
        if source=="arxiv_editions":
            from .arxiv_editions import earlier
            return earlier(paper,output,config,events)
        if source=="openaire":
            from .openaire import lookup
            return lookup(paper,output,config,events)
        if source in {"repository", "repository_record"}:
            from .repository_download import fetch_repository
            config["max_pdf_bytes"] = int(supplied.get("max_pdf_bytes", 200 * 1024 * 1024))
            return fetch_repository(paper, output if source == "repository" else None, config, events)
        if source == "direct_url":
            from scansci_pdf.pdf_utils import download_pdf
            url = (paper.get("urls") or {}).get("pdf", "")
            if not url:
                return {"success": False, "error": "no_direct_url", "events": []}
            from .open_version import supported_url
            if supported_url(url):
                from .public_pdf import download_public
                result=download_public(url,output,paper,config,events)
            else:
                result = download_pdf(url, output, config, "ScanSci:DirectHTTP", require_pdf_like_url=False)
        elif source == "elsevier_api":
            from scansci_pdf.sources.elsevier_api import fetch_pdf
            key = supplied.get("elsevier_api_key")
            if not key:
                return {"success": False, "error": "elsevier_api_key_required", "events": []}
            payload = fetch_pdf(paper["doi"], key, supplied.get("elsevier_insttoken", ""), config=config)
            if payload:
                output.write_bytes(payload)
                result = {"success": True, "file": str(output), "source": "ScanSci:ElsevierAPI"}
        elif source in {"openalex_oa", "europepmc", "pmc"}:
            from .open_copies import try_locations
            config["state_dir"] = str(state)
            config["max_pdf_bytes"] = supplied.get("max_pdf_bytes", 200 * 1024 * 1024)
            config["pmc_enabled"] = supplied.get("sources") is None or "pmc" in supplied["sources"]
            result = try_locations(source, paper, output, config, events, public_url)
        elif source in SOURCES:
            module_name, function_name = SOURCES[source]
            fn = getattr(importlib.import_module("scansci_pdf.sources." + module_name), function_name)
            result = fn(paper["doi"], output, config)
        else:
            return {"success": False, "error": "source_outside_allowlist", "events": []}
    if result and result.get("success") and output.is_file():
        link=result.get("checked_source") or next((e["url"] for e in reversed(events) if e.get("url")), "")
        return {"success": True, "file": str(output), "provider": "scansci-pdf:" + source, "source_url": public_url(link),
                "events": events, "version": PINNED_VERSION,
                **({"open_version_catalog":result["open_version_catalog"]} if result.get("open_version_catalog") else {})}
    if source == "direct_url" and events and events[-1].get("status_code") == 200 and "html" in events[-1].get("content_type", ""):
        events[-1]["error"] = "browser_action_required"
    errors = [e.get("error") for e in events if e.get("error")]
    return {"success": False, "error": errors[-1] if errors else (result or {}).get("error_type", "not_found"), "events": events, "provider": "scansci-pdf:" + source, "version": PINNED_VERSION,
            **({"open_version_catalog":result["open_version_catalog"]} if (result or {}).get("open_version_catalog") else {})}


def main():
    try:
        result = run_job(json.load(sys.stdin))
    except importlib.metadata.PackageNotFoundError:
        result = {"success": False, "error": "scansci_not_installed"}
    except Exception as exc:
        message = str(exc)
        allowed = {"scansci_version_requires_audit", "scansci_source_hash_requires_audit", "https_public_url_required", "non_public_destination", "source_outside_allowlist", "dns_unavailable"}
        result = {"success": False, "error": message if message in allowed else "worker_error", "error_class": type(exc).__name__}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
