"""Verified PDF downloads through a constrained ScanSci subprocess adapter."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import threading
import uuid
from pathlib import Path
from urllib.parse import urlparse, unquote

from .providers import extract_pdf_metadata, norm_title, normalize_doi, title_similarity


def browser_publisher(paper):
    doi = normalize_doi(paper.get("doi") or paper.get("ids", {}).get("doi")) or ""
    if not doi: return None
    for value in [*paper.get("urls", {}).values(), paper.get("url")]:
        if not isinstance(value, str): continue
        try: u = urlparse(value)
        except ValueError: continue
        if u.scheme != "https" or u.username or u.password: continue
        host = u.hostname or ""
        if host == "onlinelibrary.wiley.com" or host.endswith(".onlinelibrary.wiley.com"):
            match = re.fullmatch(r"/doi/(?:(?:abs|full|pdf|epdf|pdfdirect)/)?(10\.\d{4,9}/.+?)/?", unquote(u.path), re.I)
            if match and normalize_doi(match[1]) == doi: return "wiley"
    if doi.startswith(("10.1002/", "10.1111/")): return "wiley"
    if doi.startswith("10.1016/"): return "sciencedirect"
    try:
        landing = urlparse(paper.get("urls", {}).get("landing", ""))
        if (landing.scheme == "https" and not landing.username and not landing.password
                and landing.hostname in {"www.sciencedirect.com", "sciencedirect.com"}):
            return "sciencedirect"
    except ValueError: pass
    return None


def validate_pdf(path: str | Path, paper: dict) -> dict:
    path = Path(path)
    base = {"valid": False, "identity_status": "unverified", "error": "", "page_count": 0, "sha256": ""}
    try:
        with path.open("rb") as fh:
            if fh.read(5) != b"%PDF-":
                return {**base, "error": "not_a_pdf"}
        with path.open("rb") as fh:
            base["sha256"] = hashlib.file_digest(fh, "sha256").hexdigest()
        info = extract_pdf_metadata(path)
    except Exception:
        return {**base, "error": "unreadable_pdf"}
    base["page_count"] = info["page_count"]
    expected = normalize_doi(paper.get("doi") or paper.get("ids", {}).get("doi"))
    arxiv_equivalence = None
    arxiv_target = re.fullmatch(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", expected, re.I)
    if (expected and expected not in info["doi_candidates"] and arxiv_target
            and not info["doi_candidates"] and not info.get("publication_dois")):
        arxiv_id = arxiv_target.group(1)
        stamps = info.get("arxiv_stamps", [])
        if (len(stamps) == 1 and stamps[0].get("arxiv_id") == arxiv_id
                and isinstance(stamps[0].get("version"), int) and stamps[0]["version"] >= 1):
            arxiv_equivalence = {"kind": "arxiv_id_equivalence", "doi": expected, **stamps[0]}
    if expected and expected not in info["doi_candidates"]:
        if not arxiv_equivalence:
            status = "mismatch" if info["doi_candidates"] else "unverified"
            return {**base, "identity_status": status, "error": "doi_mismatch" if status == "mismatch" else "doi_not_found_in_front_matter"}
    if expected and info.get("publication_dois") and info["publication_dois"] != [expected]:
        return {**base, "error": "conflicting_publication_doi"}
    if not expected:
        return {**base, "error": "expected_doi_required_for_automatic_verification"}
    title = norm_title(paper.get("title") or "")
    # A line-end hyphen used only for typesetting should not split a title
    # token (e.g. ELAS- / TICITY on the arXiv first page).
    title_text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", info["front_text"])
    if not title or not (title in norm_title(info["front_text"]) or title in norm_title(title_text) or title_similarity(paper.get("title", ""), info["title"]) >= .9):
        return {**base, "identity_status": "mismatch", "error": "title_mismatch"}
    result = {**base, "valid": True, "identity_status": "verified", "error": ""}
    if arxiv_equivalence:
        result["identity_evidence"] = arxiv_equivalence
    return result


class DownloadAdapter:
    def __init__(self, state_dir: Path, config: dict | None = None):
        self.state_dir = Path(state_dir).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config = config or {}
        self.settings = self.config.get("download", {})
        self.browser_settings = self.settings.get("browser", {})
        self._browser_client = None
        self._browser_lock = threading.RLock()
        self._download_lock = threading.RLock()

    def _browser(self):
        with self._browser_lock:
            if self._browser_client is None:
                from .browser_downloads import BrowserDownloadClient
                self._browser_client = BrowserDownloadClient(self.browser_settings)
            return self._browser_client

    def browser_status(self):
        if not self.browser_settings.get("enabled"):
            return {"status": "disabled"}
        return self._browser_client.status() if self._browser_client else {"status": "disconnected"}

    def inspect_browser_paper(self, paper):
        if not self.browser_settings.get('enabled'):
            return {'status': 'disabled', 'tabs': []}
        if self._browser_client is None:
            return {'status': 'disconnected', 'error': 'browser_connection_required', 'tabs': []}
        return self._browser_client.inspect_paper(paper)

    def connect_browser(self):
        if not self.browser_settings.get("enabled"):
            return {"status": "disabled", "error": "browser_not_enabled"}
        return self._browser().connect()

    def open_library(self,platform_id,request_id):
        if not self.browser_settings.get('enabled'):return {'status':'disabled'}
        if self._browser_client is None:return {'status':'disconnected','error':'browser_connection_required'}
        return self._browser_client.open_library(platform_id,request_id)

    def inspect_library_login(self,platform_id,request_id):
        if self._browser_client is None:return {'status':'disconnected'}
        return self._browser_client.inspect_library_login(platform_id,request_id)

    def disconnect_browser(self):
        if self._browser_client:
            self._browser_client.close()
        return {"status": "disconnected"}

    def close(self):
        self.disconnect_browser()

    def _cache_key(self, paper, out_dir):
        return hashlib.sha256((str(Path(out_dir).resolve()) + "|" + (normalize_doi(paper.get("doi")) or "")
            + "|" + norm_title(paper.get("title", ""))).encode()).hexdigest()

    def _cache_index(self):
        try:
            return json.loads((self.state_dir / "download_index.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _cached(self, paper, out_dir):
        entry = self._cache_index().get(self._cache_key(paper, out_dir))
        if not entry or entry.get("identity_status") != "verified":
            return None
        path = Path(entry.get("path", "")).resolve()
        if not path.is_relative_to(Path(out_dir).resolve()) or not path.is_file():
            return None
        try:
            with path.open("rb") as fh:
                if hashlib.file_digest(fh, "sha256").hexdigest() != entry.get("sha256"):
                    return None
        except OSError:
            return None
        return {**entry, "paper_id": paper.get("id", ""), "status": "cached", "attempts": [], "cache_hit": True}

    def _remember(self, paper, out_dir, result):
        if result.get("status") != "success" or result.get("identity_status") != "verified":
            return
        index = self._cache_index()
        index[self._cache_key(paper, out_dir)] = result
        tmp = self.state_dir / (uuid.uuid4().hex + ".index.tmp")
        tmp.write_text(json.dumps(index, ensure_ascii=False), encoding="utf-8")
        tmp.replace(self.state_dir / "download_index.json")

    def download(self, paper: dict, out_dir: Path, *, phase="auto") -> dict:
        started = time.perf_counter()
        with self._download_lock:
            cached = self._cached(paper, out_dir)
            result = cached or self._download(paper, out_dir, phase=phase)
            result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
            if not cached:
                self._remember(paper, out_dir, result)
            return result

    def download_browser(self, paper: dict, out_dir: Path) -> dict:
        return self.download(paper, out_dir, phase="browser")

    def _base(self, paper: dict) -> dict:
        return {"status": "unavailable", "paper_id": paper.get("id", ""), "path": None, "provider": "", "source_url": "", "sha256": "", "error": "", "retryable": False, "identity_status": "unverified", "attempts": []}

    def _worker(self, paper: dict, source: str, output: Path, timeout_override: float | None = None) -> dict:
        providers = self.config.get("providers", {})
        settings = dict(self.settings)
        for key in ("email", "openalex_api_key", "elsevier_api_key", "elsevier_insttoken"):
            settings.setdefault(key, self.config.get(key) or providers.get(key) or "")
        settings["elsevier_api_key"] = settings.get("elsevier_api_key") or os.getenv("ELSEVIER_API_KEY", "")
        settings["elsevier_insttoken"] = settings.get("elsevier_insttoken") or os.getenv("ELSEVIER_INSTTOKEN", "")
        settings["proxy"] = settings.get("proxy") or self.config.get("network_proxy") or ""
        settings["email"] = settings.get("email") or providers.get("crossref_mailto") or ""
        job = {"paper": paper, "source": source, "output_path": str(output), "state_dir": str(self.state_dir), "config": settings}
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["SCANSCI_PDF_DATA_DIR"] = str(self.state_dir / "scansci")
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "TOR_PROXY", "SCANSCI_PDF_PROXY"):
            env.pop(key, None)
        try:
            result = subprocess.run([sys.executable, "-m", "litgraph.scansci_worker"], input=json.dumps(job, ensure_ascii=False), text=True, encoding="utf-8", capture_output=True, cwd=Path(__file__).resolve().parent.parent, env=env, timeout=timeout_override or float(self.settings.get("worker_timeout", 30)))
            if result.returncode:
                return {"success": False, "error": "worker_failed"}
            return json.loads(result.stdout)
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "timeout"}
        except (OSError, ValueError):
            return {"success": False, "error": "worker_unavailable"}

    def _accept(self, candidate: Path, paper: dict, out_dir: Path, base: dict, *, verify_repository=False, prior_receipts=()) -> dict:
        check = validate_pdf(candidate, paper)
        if verify_repository and check.get('error') == 'doi_not_found_in_front_matter':
            from .repository_identity import verify_repository_copy
            from requests import RequestException
            try:
                proof = verify_repository_copy(candidate, paper, check, allow_fake=bool(self.settings.get('allow_fake_ip_dns')), prior_receipts=prior_receipts)
            except (RequestException,ValueError,OSError):
                proof = None
                check['error'] = 'repository_verification_unavailable'
            if proof:
                check.update(valid=True, identity_status='verified', error='', identity_evidence=proof)
                base = {**base, 'provider':'verified_repository', 'source_url':proof['source_url']}
        if not check["valid"]:
            return {**base, "status": "identity_mismatch" if check["identity_status"] == "mismatch" else "identity_unverified", "path": str(candidate), "sha256": check["sha256"], "identity_status": check["identity_status"], "error": check["error"], "retryable": False, "page_count": check["page_count"]}
        name = hashlib.sha256((paper.get("id") or paper.get("doi") or check["sha256"]).encode()).hexdigest()[:20] + ".pdf"
        target = out_dir / name
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != check["sha256"]:
            target = out_dir / (target.stem + "_" + check["sha256"][:8] + ".pdf")
        candidate.replace(target)
        return {**base, "status": "success", "path": str(target), "sha256": check["sha256"], "identity_status": "verified", "error": "", "retryable": False, "page_count": check["page_count"], **({"identity_evidence": check["identity_evidence"]} if check.get("identity_evidence") else {})}

    def _download(self, paper: dict, out_dir: Path, *, phase="auto") -> dict:
        paper = {**paper, "doi": normalize_doi(paper.get("doi") or paper.get("ids", {}).get("doi"))}
        out = Path(out_dir).resolve()
        out.mkdir(parents=True, exist_ok=True)
        staging = out / ".unverified"
        staging.mkdir(exist_ok=True)
        base = self._base(paper)
        if not normalize_doi(paper.get("doi")):
            return {**base, "error": "doi_required_for_verified_download"}
        providers = self.config.get("providers", {})
        sources = []
        if paper.get("urls", {}).get("pdf"):
            sources.append("direct_url")
        if self.settings.get("elsevier_api_key") or self.config.get("elsevier_api_key") or os.getenv("ELSEVIER_API_KEY"):
            sources.append("elsevier_api")
        if self.settings.get("email") or self.config.get("email") or providers.get("crossref_mailto"):
            sources.append("unpaywall")
        sources += ["openalex_oa", "semantic_scholar", "europepmc", "pmc"]
        publisher = browser_publisher(paper)
        browser_supported = self.browser_settings.get("enabled") and publisher
        if browser_supported:
            if self.browser_status().get("status") == "connected":
                sources.insert(0, "browser")
            else:
                sources.append("browser")
        if phase == "browser":
            if not self.browser_settings.get("enabled"):
                return {**base, "status": "configuration_required", "error": "browser_not_enabled", "resume_stage": "browser"}
            sources = ["browser"]
        permitted = self.settings.get("sources")
        if permitted is not None:
            sources = [s for s in sources if s in permitted]
        last_unverified = None
        deadline = time.monotonic() + max(1, float(self.settings.get("total_timeout", 90)))
        for source in sources:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                base["attempts"].append({"provider": "adapter", "status": "deferred", "error": "timeout", "source_url": "", "events": []})
                break
            candidate = staging / (uuid.uuid4().hex + ".pdf")
            attempt_started = time.perf_counter()
            if source == "browser":
                result = self._browser().download(paper, candidate, timeout=min(remaining, float(self.browser_settings.get("timeout", 40))))
                result["success"] = result.get("status") == "success"
            else:
                result = self._worker(paper, source, candidate, timeout_override=min(remaining, float(self.settings.get("worker_timeout", 30))))
            attempt = {"provider": "authorized_browser:" + (publisher or "unsupported") if source == "browser" else "scansci-pdf:" + source,
                       "status": "downloaded" if result.get("success") else result.get("status", "unavailable"),
                       "error": result.get("error", ""), "source_url": result.get("source_url", ""),
                       "events": result.get("events", []), "elapsed_ms": round((time.perf_counter() - attempt_started) * 1000)}
            for key in ("timing", "connection_generation", "access_evidence", "diagnostics"):
                if key in result:
                    attempt[key] = result[key]
            base["attempts"].append(attempt)
            if source == "browser" and result.get("diagnostics"):
                base["diagnostics"] = result["diagnostics"]
            if source == "browser" and result.get("error") == "library_no_permission":
                # A confirmed article access denial is terminal for this paper.
                # Do not turn it back into a login prompt or repeat slow fallbacks.
                attempt["status"] = "unavailable"
                return {**base, "status": "unavailable", "error": "library_no_permission",
                        "provider": attempt["provider"], "source_url": result.get("source_url", ""),
                        "retryable": False, "access_evidence": result.get("access_evidence", {})}
            if source == "browser" and result.get("status") == "waiting_user":
                error = result.get("error", "browser_action_required")
                connection_errors = {"browser_connection_required", "browser_disconnected", "browser_connection_failed", "browser_connection_timeout", "browser_worker_unavailable", "browser_operation_timeout"}
                message = ("校园浏览器连接尚未建立，程序尚未打开登录页面。请点击“连接校园浏览器”，连接成功后继续原任务。"
                           if error in connection_errors else "浏览器已连接，但论文页面需要机构登录或网站验证。请查看出版商页面，完成后继续原任务。")
                return {**base, "status": "waiting_user", "error": result.get("error", "browser_action_required"),
                        "retryable": False, "resume_stage": "browser",
                        "next_action": {"kind": "browser", "url": result.get("source_url") or paper.get("urls", {}).get("landing") or "https://doi.org/" + paper["doi"],
                                        "message": message}}
            if source == "browser" and result.get("status") == "unavailable" and (
                    result.get("error", "").startswith("pdf_fetch_http_") or result.get("error") in
                    {"pdf_document_not_ready", "pdf_document_changed", "pdf_fetch_timeout", "pdf_fetch_failed"}):
                return {**base, "error": result["error"], "provider": attempt["provider"],
                        "source_url": result.get("source_url", ""), "retryable": True}
            if result.get("success") and candidate.exists():
                accepted = self._accept(candidate, paper, out, {**base, "provider": attempt["provider"], "source_url": result.get("source_url", "")})
                attempt["status"] = accepted["status"]
                attempt["error"] = accepted["error"]
                if accepted["status"] == "success":
                    return accepted
                last_unverified = accepted
            error = result.get("error", "not_found")
            if error in ("scansci_not_installed", "scansci_version_requires_audit", "scansci_source_hash_requires_audit"):
                return {**base, "status": "configuration_required", "error": error}
        if last_unverified:
            return {**last_unverified, "attempts": base["attempts"]}
        if "browser" in sources and not any(a["provider"].startswith("authorized_browser:") for a in base["attempts"]):
            return {**base, "status": "waiting_user", "error": "browser_connection_required", "retryable": False,
                    "resume_stage": "browser", "next_action": {"kind": "browser", "url": paper.get("urls", {}).get("landing") or "https://doi.org/" + paper["doi"],
                    "message": "开放获取尝试已结束，校园浏览器尚未连接，尚未打开登录页面。请先连接校园浏览器，再继续原任务。"}}
        errors = [a["error"] for a in base["attempts"]]
        if any(e in ("access_required", "browser_action_required") for e in errors):
            # HTTP refusal from a source or metadata API does not establish an
            # article login/verification gate. Confirmed browser gates return above.
            landing = paper.get("urls", {}).get("landing") or "https://doi.org/" + paper["doi"]
            return {**base, "status": "unavailable", "error": "source_access_blocked", "retryable": True,
                    "next_action": {"kind": "alternative_source", "url": landing,
                    "message": "部分下载来源拒绝访问，暂未取得可核验全文，不能据此判断学校权限。可补充其他合法全文来源后重试；批量任务会继续处理其他候选。"}}
        retryable = any(e in ("timeout", "rate_limited", "worker_unavailable", "worker_error", "network_error", "dns_unavailable") for e in errors)
        return {**base, "error": "rate_limited" if "rate_limited" in errors else "no_verified_pdf_available", "retryable": retryable}

    def import_pdf(self, path: str | Path, paper: dict, out_dir: Path, *, verify_repository=False, prior_receipts=()) -> dict:
        out = Path(out_dir).resolve()
        out.mkdir(parents=True, exist_ok=True)
        stage = out / ".unverified"
        stage.mkdir(exist_ok=True)
        base = {**self._base(paper), "provider": "user_import"}
        source = Path(path).resolve()
        if not source.is_file():
            return {**base, "error": "import_file_missing"}
        candidate = stage / (uuid.uuid4().hex + ".pdf")
        shutil.copyfile(source, candidate)
        return self._accept(candidate, paper, out, base, verify_repository=verify_repository, prior_receipts=prior_receipts)


def import_pdf(path: str | Path, paper: dict, out_dir: Path) -> dict:
    """Convenience import when no adapter instance is held by the caller."""
    return DownloadAdapter(Path(out_dir) / ".adapter_state").import_pdf(path, paper, out_dir)
