"""Verified PDF downloads. Optional R12 fallback runs outside the campus/ScanSci clients."""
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
from .publication_identity import exact_title_layout
from .repository_download import eprint_record_url, https_url, repository_urls, verify_cover, ssrn_record, ssrn_landing, scitepress_record
from .books import work_kind, book_isbns, preview_url
from .book_identity import validate_book, extract_chapter
from .sciencedirect import article_url as sciencedirect_url, publisher_host


def browser_publisher(paper):
    if work_kind(paper) == "book":
        return None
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
    if doi.startswith("10.1109/") and work_kind(paper)!="chapter": return "ieee"
    if doi.startswith("10.1007/") and not doi.startswith("10.1007/978") and work_kind(paper)!="chapter": return "springer"
    try:
        landing = urlparse(paper.get("urls", {}).get("landing", ""))
        if (landing.scheme == "https" and not landing.username and not landing.password
                and landing.hostname in {"www.sciencedirect.com", "sciencedirect.com"}):
            return "sciencedirect"
    except ValueError: pass
    return None


def _typeset_title_matches(title, first_page):
    # Some TeX fonts expose a separate spacing accent before its base letter.
    # Keep exact word order and require the complete title on the first page.
    import unicodedata
    def fold(value):
        raw = re.sub(r"[ˆ´ˇ¨˘˙˚˜](?=[A-Za-z])", "", value)
        return norm_title("".join(ch for ch in unicodedata.normalize("NFD",raw)
                                  if unicodedata.category(ch)!="Mn"))
    if len(title)<25 or not re.search(r"[ˆ´ˇ¨˘˙˚˜](?=[A-Za-z])",first_page[:950]):
        return False
    return " "+fold(title)+" " in " "+fold(first_page[:950])+" "


def validate_pdf(path: str | Path, paper: dict, *, repository=None, source_url="") -> dict:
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
    if work_kind(paper) in {"book", "chapter"}:
        try:
            check = validate_book(path, paper, info, source_url)
        except (OSError, RuntimeError, ValueError):
            return {**base, "error": "unreadable_pdf"}
        if check.get("valid"):
            check["identity_evidence"]["verified_sha256"] = base["sha256"]
        return {**base, **check}
    expected = normalize_doi(paper.get("doi") or paper.get("ids", {}).get("doi"))
    if not expected and repository:
        proof = verify_cover(paper, info, repository["source_url"], repository["record_url"],path=path)
        if proof.get("valid"):
            proof["identity_evidence"]["verified_sha256"] = base["sha256"]
        return {**base, **proof}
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
        if not info["doi_candidates"] and work_kind(paper)=="article":
            from .publication_identity import article_title_page
            evidence=article_title_page(path,paper,expected,info)
            if evidence:
                return {**base,"valid":True,"error":"","identity_status":"verified",
                        "identity_evidence":{**evidence,"verified_sha256":base["sha256"]}}
        if expected.startswith("10.1126/sciadv.") and not info["doi_candidates"]:
            from .publication_identity import science_advances_footer
            evidence=science_advances_footer(path,paper,expected,info)
            if evidence:
                return {**base,"valid":True,"error":"","identity_status":"verified",
                        "identity_evidence":{**evidence,"verified_sha256":base["sha256"]}}
        if paper.get("type")=="report" and not info["first_page_text"].strip() and not info["doi_candidates"]:
            return {**base,"error":"report_cover_unreadable"}
        if not arxiv_equivalence:
            status = "mismatch" if info["doi_candidates"] else "unverified"
            return {**base, "identity_status": status, "error": "doi_mismatch" if status == "mismatch" else "doi_not_found_in_front_matter"}
    if expected and info.get("publication_dois") and info["publication_dois"] != [expected]:
        return {**base, "error": "conflicting_publication_doi"}
    if info.get("publication_proofs") and info.get("printed_dois") and expected not in info["printed_dois"]:
        return {**base, "error": "conflicting_publication_doi"}
    if not expected:
        return {**base, "error": "expected_doi_required_for_automatic_verification"}
    title = norm_title(paper.get("title") or "")
    # A line-end hyphen used only for typesetting should not split a title
    # token (e.g. ELAS- / TICITY on the arXiv first page).
    title_text = re.sub(r"(?<=\w)-\s*\n\s*(?=\w)", "", info["front_text"])
    exact=bool(title and (title in norm_title(info["front_text"]) or title in norm_title(title_text)
                         or exact_title_layout(title, norm_title(info["first_page_text"]))
                         or _typeset_title_matches(title,info["first_page_text"])
                         or title_similarity(paper.get("title", ""), info["title"]) >= .9))
    if not exact and arxiv_equivalence:
        from .open_version import stamp_title_variant
        exact=stamp_title_variant(path,paper,arxiv_equivalence)
        if exact:
            arxiv_equivalence["title_match"]="verified_spelling_variant"
    if not exact:
        return {**base, "identity_status": "mismatch", "error": "title_mismatch"}
    result = {**base, "valid": True, "identity_status": "verified", "error": ""}
    if arxiv_equivalence:
        result["identity_evidence"] = arxiv_equivalence
    elif info.get("publication_proofs"):
        result["identity_evidence"] = info["publication_proofs"][0]
    return result


class DownloadAdapter:
    def __init__(self, state_dir: Path, config: dict | None = None):
        self.state_dir = Path(state_dir).resolve()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.config = config or {}
        self.settings = self.config.get("download", {})
        self.browser_settings = self.settings.get("browser", {})
        self.daily = False
        self._browser_client = None
        self._browser_choice = None
        self._browser_lock = threading.RLock()
        self._download_lock = threading.RLock()
        self._stop_transfer = None
        self.active_transfer = None

    def _progress(self, paper_id, source, size):
        self.active_transfer = {"paper_id": paper_id, "source": source, "received_bytes": size}

    def _browser(self):
        with self._browser_lock:
            if self._browser_client is None:
                from .browser_downloads import BrowserDownloadClient
                self._browser_client = BrowserDownloadClient(self.browser_settings)
            return self._browser_client

    @property
    def manual_sciencedirect(self):
        if self.daily: return True
        mode = self.settings.get("sciencedirect_mode", "auto")
        if mode != "auto":
            return mode == "manual"
        # An app-created debug profile is separate from the regular browser.
        # Preserve a user's existing, explicitly configured campus connection.
        return (self._browser_choice not in (None, "configured")
                or not self.settings.get("browser", {}).get("enabled"))

    def browser_options(self):
        from .browser_downloads import node_binary
        from .browser_options import browser_options
        return {**browser_options(self.settings, self._browser_choice, bool(node_binary(self.browser_settings))),
                "sciencedirect_mode":self.settings.get("sciencedirect_mode","auto"),
                "sciencedirect_manual":self.manual_sciencedirect}

    def _browser_view(self, state):
        if not self._browser_choice:
            return state
        from .browser_options import browser_label
        return {**{k: v for k, v in state.items() if k != "endpoint"},
                "browser": self._browser_choice,
                "browser_label": browser_label(self._browser_choice, self.browser_settings)}

    def browser_status(self):
        if self.daily:
            return {"status":"regular","daily":True,"browser":self.settings.get("daily_browser","default")}
        with self._browser_lock:
            if not self.browser_settings.get("enabled"):
                return {"status": "disabled"}
            if not self._browser_client:
                return {"status": "disconnected"}
            return self._browser_view(self._browser_client.status())

    def inspect_browser_paper(self, paper):
        with self._browser_lock:
            if not self.browser_settings.get('enabled'):
                return {'status': 'disabled', 'tabs': []}
            client = self._browser_client
        if client is None:
            return {'status': 'disconnected', 'error': 'browser_connection_required', 'tabs': []}
        return client.inspect_paper(paper)

    def connect_browser(self, browser=None):
        if self.daily:
            from .browser_options import BROWSERS
            self.settings['daily_browser']=browser if browser in BROWSERS else 'default'
            return self.browser_status()
        from .browser_downloads import node_binary
        from .browser_options import BROWSERS, launch_browser
        with self._browser_lock:
            configured = self.settings.get("browser", {})
            if not browser and not self._browser_choice:
                if not configured.get("enabled"):
                    return {"status": "disabled", "error": "browser_not_enabled"}
                return self._browser().connect()
            browser = browser or self._browser_choice
            if browser not in BROWSERS and not (browser == "configured" and configured.get("enabled")):
                raise ValueError("请选择已安装的受支持浏览器。")
            if self._browser_client:
                state = self.browser_status()
                if state.get("busy") or state["status"] in {"connected", "connecting"}:
                    if browser != (self._browser_choice or "configured"):
                        return {"status": "configuration_required", "error": "browser_busy"}
                    return state
            if not node_binary(configured):
                return {"status": "configuration_required", "error": "node_runtime_not_found"}
            settings = configured
            if browser != "configured":
                try:
                    endpoint = launch_browser(browser, self.state_dir)
                except ValueError as exc:
                    return {"status": "configuration_required", "error": str(exc)}
                # A dedicated window has its own ephemeral port, independent
                # of any configured personal browser or active-port file.
                settings = {**configured, "enabled": True, "endpoint": endpoint, "active_port_file": None}
            self.disconnect_browser()
            self._browser_choice = browser
            self.browser_settings = settings
            result = self._browser_view(self._browser().connect())
            if result["status"] not in {"connecting", "connected"}:
                self.disconnect_browser()
            return result

    def open_library(self,platform_id,request_id):
        if self.daily:
            return {"status":"not_required","entry_kind":"manual"}
        if platform_id == "elsevier" and self.manual_sciencedirect:
            return {"status":"not_required","entry_kind":"manual"}
        with self._browser_lock:
            if not self.browser_settings.get("enabled"):
                return {"status": "disabled"}
            client = self._browser_client
        if client is None:
            return {"status": "disconnected", "error": "browser_connection_required"}
        return client.open_library(platform_id, request_id)

    def inspect_library_login(self,platform_id,request_id):
        client = self._browser_client
        if client is None:
            return {"status": "disconnected"}
        return client.inspect_library_login(platform_id, request_id)

    def disconnect_browser(self):
        with self._browser_lock:
            if self._browser_client:
                self._browser_client.close()
            self._browser_client = None
            self._browser_choice = None
            self.browser_settings = self.settings.get("browser", {})
            return {"status": "disconnected"}

    def close(self):
        self.disconnect_browser()

    def _cache_key(self, paper, out_dir):
        doi = normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
        key = str(Path(out_dir).resolve()) + "|" + doi + "|" + norm_title(paper.get("title", ""))
        if work_kind(paper) in {"book", "chapter"}:
            key += "|" + json.dumps([work_kind(paper), sorted(book_isbns(paper)), paper.get("edition")])
        if not doi:
            # A title alone cannot identify two same-named theses or editions.
            key += "|" + json.dumps([paper.get("id"), paper.get("year"), paper.get("authors"),
                                     paper.get("type"), repository_urls(paper)], sort_keys=True)
        return hashlib.sha256(key.encode()).hexdigest()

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

    @property
    def scihub_enabled(self):
        permitted=self.settings.get("sources")
        return (self.settings.get("strategy","scihub_then_browser" if self.daily else "legal_only") in ("campus_then_scihub","scihub_then_browser")
                and (permitted is None or "scihub" in permitted))

    def download(self, paper: dict, out_dir: Path, *, phase="auto", stop_requested=None, public_retry=None, repair=None) -> dict:
        started = time.perf_counter()
        with self._download_lock:
            cached = self._cached(paper, out_dir)
            self._stop_transfer = stop_requested
            try:
                public_attempts=[]
                # Even a configured campus session can receive an interactive
                # gate. Try known, authorized public repositories first in Auto.
                if (not cached and public_retry is None and repair is None and phase=="auto"
                        and self.settings.get("sciencedirect_mode","auto")=="auto"
                        and not self.manual_sciencedirect and sciencedirect_url(paper)
                        and paper.get("open_version_catalog")):
                    from .open_version import retry_links
                    links=retry_links(paper,{"status":"failed"},self.settings.get("sources"))
                    if links:
                        public=self._download({**paper,"_sd_public_only":True,"_public_retry":links},
                                              out_dir,phase="oa",stop_requested=stop_requested)
                        if public["status"] in {"success","interrupted"}:
                            public["elapsed_ms"]=round((time.perf_counter()-started)*1000)
                            self._remember(paper,out_dir,public)
                            return public
                        public_attempts=public.get("attempts",[])
                        paper={**paper,"_prior_oa_urls":links}
                if cached:
                    result=cached
                elif self.daily and public_retry is not None:
                    from .open_version import retry_links
                    permitted=set(retry_links(paper,{"status":"failed"},self.settings.get("sources")))
                    url=next((v for v in public_retry if v in permitted),None)
                    result={**self._base(paper),"regular_handoff":bool(url),"regular_copy":url,
                            "error":"regular_browser_required" if url else "no_eligible_public_version"}
                elif self.daily and not (repair or {}).get('local_only'):
                    # A browser handoff is owned by the durable job, never a debug window.
                    if self.scihub_enabled and work_kind(paper) not in {"book","chapter","thesis"} and not any(eprint_record_url(v) for v in repository_urls(paper)):
                        result=self._with_fallback(paper,out_dir,"priority",stop_requested)
                    else:
                        result={**self._base(paper),"error":"regular_browser_required"}
                    if result.get('status') not in {'success','interrupted','cancelled','paused'}:
                        result['regular_handoff']=True
                elif repair is not None:
                    # Repair jobs use the approved publisher session and normal
                    # open sources only. A login on one site cannot stall the batch.
                    sd=bool(self.manual_sciencedirect and sciencedirect_url(paper))
                    result=self._download({**paper,"_sd_public_only":sd,"_repair":repair},
                                          out_dir,phase="oa" if sd else "repair",stop_requested=stop_requested)
                    if result.get("status")=="waiting_user":
                        result={**result,"status":"unavailable","retryable":False,"needs_user_access":True}
                        result.pop("resume_stage",None)
                elif public_retry is not None:
                    result=self._download({**paper,"_public_retry":list(public_retry),
                                           "_sd_public_only":bool(self.manual_sciencedirect and sciencedirect_url(paper))},
                                          out_dir,phase="oa",stop_requested=stop_requested)
                elif self.manual_sciencedirect and sciencedirect_url(paper):
                    # A resumed checkpoint may still say "browser". The manual
                    # setting takes precedence, including after an upgrade.
                    result = self._download({**paper,"_sd_public_only":True}, out_dir, phase="oa",
                                            stop_requested=stop_requested)
                    if result.get("status") not in {"success","interrupted"}:
                        result["manual_pdf"] = True
                        result["next_action"] = {"kind":"regular_browser", "url":sciencedirect_url(paper),
                            "message":"未找到可核验的公开全文。可在日常浏览器中下载有权访问的 PDF，再导入本篇。"}
                elif self.scihub_enabled and work_kind(paper) not in {"book", "chapter"}:
                    result=self._with_fallback(paper, out_dir, phase, stop_requested)
                else:
                    result=self._download(paper, out_dir, phase=phase, stop_requested=stop_requested)
            finally:
                self.active_transfer = None
                self._stop_transfer = None
            if public_attempts:
                result["attempts"]=public_attempts+result.get("attempts",[])
            result["elapsed_ms"] = round((time.perf_counter() - started) * 1000)
            if not cached:
                self._remember(paper, out_dir, result)
            return result

    def download_browser(self, paper: dict, out_dir: Path) -> dict:
        return self.download(paper, out_dir, phase="browser")

    @property
    def interruptible(self):
        return getattr(self.download, "__func__", None) is DownloadAdapter.download

    def recover_staged(self, paper, out_dir, prior, *, preview=False,reusable=None,publication=None):
        """Recheck unchanged quarantined PDFs for this request. Keep the original receipt and file intact."""
        out = Path(out_dir).resolve()
        staging = (out / ".unverified").resolve()
        if staging != out / ".unverified" or not staging.is_dir():
            return None
        from .archive_check import receipt_url,repository_receipt
        seen = set()
        for row in prior:
            sha = row.get("sha256")
            # The same bytes can have an unbound import and a genuine
            # archive receipt. A newer, weaker record must not hide it.
            repository=repository_receipt(paper,row)
            receipt_key=(sha,receipt_url(row),(repository or {}).get("record_url"),(repository or {}).get("source_url"))
            if (row.get("status") not in {"identity_mismatch", "identity_unverified"}
                    or row.get("paper_id") != paper.get("id") or not row.get("id")
                    or row.get("primary_eligible") is False or row.get("provider") == "zotero"
                    or not row.get("path") or not sha or receipt_key in seen):
                continue
            try:
                source = Path(row["path"]).resolve(strict=True)
                if source.parent != staging or source.suffix.lower() != ".pdf" or not source.is_file():
                    continue
                with source.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != sha:
                        continue
                seen.add(receipt_key)
                check = validate_pdf(source,paper,source_url=row.get("source_url") or "",repository=repository)
                catalog=paper.get("open_version_catalog")
                if catalog and check.get("error")=="doi_not_found_in_front_matter" and work_kind(paper) not in {"book","chapter"}:
                    from .open_version import verify_version
                    check=verify_version(source,paper,catalog,row.get("source_url") or "",check) or check
                    if check.get("error")=="doi_not_found_in_front_matter":
                        from .archive_check import official_archive_check
                        check=official_archive_check(source,paper,catalog,row,check) or check
                if publication and check.get("error")=="doi_not_found_in_front_matter" and work_kind(paper)=="article":
                    from .archive_check import journal_archive_check
                    check=journal_archive_check(source,paper,publication,row,check) or check
                if publication and check.get("error")=="doi_not_found_in_front_matter" and paper.get("type")=="report":
                    from .osti_metadata import verify
                    check=verify(source,paper,publication,row,check) or check
                if publication and check.get("error")=="doi_not_found_in_front_matter" and work_kind(paper)=="thesis":
                    from .archive_check import dissertation_archive_check
                    check=dissertation_archive_check(source,paper,publication,row,check) or check
                if not check["valid"] or check["sha256"] != sha:
                    if (reusable is not None and check.get("sha256")==sha
                            and check.get("error")=="doi_not_found_in_front_matter"
                            and check.get("page_count",0)>=2):
                        link=receipt_key[1]
                        if link and link not in reusable:
                            reusable.append(link)
                    continue
                if preview:
                    return check
                # Verify the copied bytes once more before accepting. Never move an earlier user's file.
                candidate = staging / (uuid.uuid4().hex + ".pdf")
                try:
                    shutil.copyfile(source, candidate)
                    with candidate.open("rb") as f:
                        if hashlib.file_digest(f, "sha256").hexdigest() != sha:
                            continue
                    record = {**self._base(paper), "provider": "local_recheck",
                              "rechecked_file_id": row["id"], "prior_provider": row.get("provider"),
                              "attempts": [{"provider": "local_recheck", "status": "success", "error": ""}]}
                    if catalog or publication:
                        record["source_url"]=row.get("source_url") or ""
                    if repository:
                        record.update(repository)
                    result = self._accept(candidate,paper,out,record,catalog=catalog,archived=row,publication=publication,repository=repository)
                    if result["status"] == "success":
                        return result
                finally:
                    candidate.unlink(missing_ok=True)
            except (OSError, ValueError, RuntimeError):
                continue
        return None

    def _skill_worker(self, paper, candidate, timeout):
        # Never reuse the browser, ScanSci job, API keys, proxy settings or ambient login.
        job={"output_path":str(candidate), "timeout":timeout,
             "allow_fake_ip_dns":self.settings.get("allow_fake_ip_dns") is True}
        if paper["doi"]:
            job["doi"]=paper["doi"]
        else:
            job.update(title=paper.get("title") or "", year=paper.get("year"))
        env={k:v for k,v in os.environ.items() if k.upper() in {
            "SYSTEMROOT","WINDIR","TEMP","TMP","SYSTEMDRIVE","PATH","PATHEXT","LOCALAPPDATA"}}
        env.update(PYTHONIOENCODING="utf-8",PYTHONNOUSERSITE="1")
        try:
            proc=subprocess.run([sys.executable,"-X","utf8","-B","-m","litgraph.scihub_skill"],
                                cwd=Path(__file__).resolve().parents[1], env=env, timeout=timeout+1,
                                input=json.dumps(job,ensure_ascii=True), text=True, encoding="utf8",
                                capture_output=True,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
            result=json.loads(proc.stdout) if proc.returncode==0 else None
            if isinstance(result,dict):return result
        except subprocess.TimeoutExpired:
            return {"success":False,"error":"timeout"}
        except (OSError,ValueError):
            pass
        return {"success":False,"error":"worker_unavailable"}

    def _with_fallback(self,paper,out_dir,phase,stop_requested):
        doi=normalize_doi(paper.get("doi") or (paper.get("ids") or {}).get("doi"))
        paper={**paper,"doi":doi}
        if phase=="priority":
            return self._skill_attempt(paper,out_dir,stop_requested,doi,self._base(paper),False)
        allowed=self.settings.get('sources')
        publisher=browser_publisher(paper)
        browser=(self.browser_settings.get('enabled') and publisher
                 and (publisher not in {'ieee','springer'} or self.browser_status().get('status')=='connected')
                 and (allowed is None or 'browser' in allowed))
        # Where there is no supported campus publisher, keep the existing OA
        # combination as the primary route. Give the skill its own time budget.
        if stop_requested and stop_requested():return {"status":"interrupted"}
        if browser and publisher in {"ieee","springer"}:
            # Only a previously connected institution session. Keep the
            # remaining public routes, even if this publisher prompts for access.
            return self._download(paper,out_dir,phase="auto",stop_requested=stop_requested)
        campus_first = browser or (phase=="browser" and (allowed is None or "browser" in allowed))
        if campus_first:
            if self._browser_client is None:
                first={**self._base(paper),"error":"browser_connection_required","attempts":[
                    {"provider":"authorized_browser:"+(browser_publisher(paper) or "unsupported"),
                     "status":"unavailable","error":"browser_connection_required","elapsed_ms":0}]}
            else:
                first=self._download(paper,out_dir,phase="browser")
        else:
            first=self._download(paper,out_dir,phase="auto",budget=36,stop_requested=stop_requested)
        if first.get("status") in ("success","cancelled","paused","interrupted"):return first
        if first.get("error") == "publisher_verification_required":
            # Never turn an interactive verification stop into a failed paper.
            return first
        if first.get("provider") == "repository":
            # A title-only fallback could silently substitute a journal article for a thesis.
            return first
        if stop_requested and stop_requested():return {"status":"interrupted"}
        return self._skill_attempt(paper,out_dir,stop_requested,doi,first,campus_first)

    def _skill_attempt(self,paper,out_dir,stop_requested,doi,first,campus_first):
        if stop_requested and stop_requested():return {"status":"interrupted"}
        out=Path(out_dir).resolve()
        staging=out/".unverified"
        staging.mkdir(parents=True,exist_ok=True)
        candidate=staging/(uuid.uuid4().hex+".pdf")
        attempts=list(first.get('attempts',[]))
        if not attempts and not self.daily:
            attempts.append({"provider":"primary","status":first["status"],"error":first.get("error") or "no_verified_pdf_available"})
        started=time.perf_counter()
        timeout=min(45,max(1,float(self.settings.get('scihub_timeout',24))))
        try:
            try:
                result=self._skill_worker(paper,candidate,timeout)
            except (TimeoutError,subprocess.TimeoutExpired):
                result={"success":False,"error":"timeout"}
            except (OSError,RuntimeError,ValueError):
                result={"success":False,"error":"worker_unavailable"}
            event={"provider":"sci-hub-search-skill","status":"unavailable",
                   "error":result.get("error") or "not_found","events":result.get("events",[]),
                   "source_url":result.get("source_url",""),"query_type":result.get("query_type","doi" if doi else "title"),
                   "elapsed_ms":round((time.perf_counter()-started)*1000)}
            attempts.append(event)
            if result.get("success") and candidate.is_file():
                resolved=normalize_doi(result.get("resolved_doi") or doi)
                if not resolved or doi and resolved!=doi:
                    event.update(status="identity_mismatch",error="doi_mismatch")
                else:
                    record={**self._base(paper),"provider":event['provider'],"attempts":attempts,
                            "source_url":event['source_url'],"resolved_doi":resolved}
                    accepted=self._accept(candidate,{**paper,"doi":resolved},out,record)
                    event.update(status=accepted["status"],error=accepted["error"])
                    if accepted["status"]=="success":return accepted
            elif result.get("success"):
                event["error"]="empty_file"
            # Campus-only attempts used to skip OA entirely, even when a verified
            # public repository copy was available. Don't repeat an OA-first pass.
            if campus_first and doi and self.settings.get("oa_recovery") is True:
                if stop_requested and stop_requested():
                    return {"status": "interrupted"}
                recovery = self._download(paper, out, phase="oa", budget=36, stop_requested=stop_requested)
                if recovery.get("status") == "interrupted":
                    return recovery
                attempts.extend(recovery.get("attempts", []))
                if recovery.get("status") == "success":
                    return {**recovery, "attempts": attempts, "oa_recovered": True}
            return {**self._base(paper),"attempts":attempts,"provider":event['provider'],
                    **({"institution_issue":first["institution_issue"]} if first.get("institution_issue") else {}),
                    "error":"no_verified_pdf_after_fallback","skipped":True,"round_invalid":True,
                    "message":"本轮未取得核验通过的 PDF，保留题录并继续下一篇。"}
        finally:
            candidate.unlink(missing_ok=True)

    def _base(self, paper: dict) -> dict:
        return {"status": "unavailable", "paper_id": paper.get("id", ""), "path": None, "provider": "", "source_url": "", "sha256": "", "error": "", "retryable": False, "identity_status": "unverified", "attempts": []}

    def _worker(self, paper: dict, source: str, output: Path, timeout_override: float | None = None) -> dict:
        providers = self.config.get("providers", {})
        settings = dict(self.settings)
        if paper.get("_repair") is not None:
            settings["denied_sources"]=paper["_repair"].get("blocked_hosts",[])
            if paper["_repair"].get("historical") and source=="repository" and not paper.get("doi"):
                settings["repository_checkpoints"]=True
        if paper.get("_sd_public_only"):
            settings["sciencedirect_public_only"] = True
        for key in ("email", "openalex_api_key", "elsevier_api_key", "elsevier_insttoken"):
            settings.setdefault(key, self.config.get(key) or providers.get(key) or "")
        settings["elsevier_api_key"] = settings.get("elsevier_api_key") or os.getenv("ELSEVIER_API_KEY", "")
        settings["elsevier_insttoken"] = settings.get("elsevier_insttoken") or os.getenv("ELSEVIER_INSTTOKEN", "")
        settings["proxy"] = settings.get("proxy") or self.config.get("network_proxy") or ""
        settings["email"] = settings.get("email") or providers.get("crossref_mailto") or ""
        if source in {"repository", "repository_record", "openaire", "arxiv_editions", "osti_metadata"}:
            settings = {k: settings[k] for k in ("proxy", "timeout", "transfer_timeout", "total_timeout", "sciencedirect_public_only","denied_sources","repository_checkpoints",
                                                "max_pdf_bytes", "allow_fake_ip_dns") if k in settings}
        job = {"paper": paper, "source": source, "output_path": str(output), "state_dir": str(self.state_dir), "config": settings}
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        env["SCANSCI_PDF_DATA_DIR"] = str(self.state_dir / "scansci")
        for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "TOR_PROXY", "SCANSCI_PDF_PROXY"):
            env.pop(key, None)
        try:
            from .transfer import run_transfer
            return run_transfer([sys.executable, "-m", "litgraph.scansci_worker"], job, env,
                                Path(__file__).resolve().parent.parent,
                                timeout_override or float(self.settings.get("worker_timeout", 30)),
                                None if source in {"repository_record","osti_metadata"} else self._stop_transfer,
                                None if source in {"repository_record","osti_metadata"} else self._progress)
        except subprocess.TimeoutExpired:
            return {"success": False, "error": "timeout"}
        except (OSError, ValueError):
            return {"success": False, "error": "worker_unavailable"}
        finally:
            if source != "repository_record":
                self.active_transfer = None

    def _accept(self, candidate: Path, paper: dict, out_dir: Path, base: dict, *, verify_repository=False, prior_receipts=(), repository=None, catalog=None, archived=None,publication=None) -> dict:
        check = validate_pdf(candidate, paper, repository=repository, source_url=base.get("source_url") or "")
        if ssrn_record(paper) and base.get("provider")=="scansci-pdf:repository":
            from .open_version import ssrn_footer
            proof=ssrn_footer(candidate,paper,base.get("source_url") or "",check)
            if proof:
                check.update(valid=True,error="",identity_status="verified",identity_evidence=proof)
                base={**base,"version":proof["version_note"],"record_url":proof["record"]}
        if catalog and check.get("error")=="doi_not_found_in_front_matter" and work_kind(paper) not in {"book","chapter"}:
            from .open_version import verify_version
            checked=verify_version(candidate,paper,catalog,base.get("source_url"),check)
            if not checked and archived:
                from .archive_check import official_archive_check
                checked=official_archive_check(candidate,paper,catalog,archived,check)
            if checked:
                check=checked
                evidence=check["identity_evidence"]
                base={**base,"version":evidence["version_note"],"record_url":evidence["record"]}
        if archived and publication and check.get("error")=="doi_not_found_in_front_matter":
            checked=None
            if work_kind(paper)=="article":
                from .archive_check import journal_archive_check
                checked=journal_archive_check(candidate,paper,publication,archived,check)
            elif paper.get("type")=="report":
                from .osti_metadata import verify
                checked=verify(candidate,paper,publication,archived,check)
            elif work_kind(paper)=="thesis":
                from .archive_check import dissertation_archive_check
                checked=dissertation_archive_check(candidate,paper,publication,archived,check)
            if checked:
                check=checked
                evidence=check["identity_evidence"]
                base={**base,"version":evidence["version_note"],"record_url":evidence["record"]}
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
        return self._publish_verified(candidate, paper, out_dir, base, check)

    @staticmethod
    def _publish_verified(candidate, paper, out_dir, base, check):
        if not check.get("valid") or check.get("identity_status")!="verified" or not check.get("sha256"):
            raise ValueError("unverified_publication")
        name = hashlib.sha256((paper.get("id") or paper.get("doi") or check["sha256"]).encode()).hexdigest()[:20] + ".pdf"
        target = out_dir / name
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() != check["sha256"]:
            target = out_dir / (target.stem + "_" + check["sha256"][:8] + ".pdf")
        candidate.replace(target)
        return {**base, "status": "success", "path": str(target), "sha256": check["sha256"], "identity_status": "verified", "error": "", "retryable": False, "page_count": check["page_count"], **({"identity_evidence": check["identity_evidence"]} if check.get("identity_evidence") else {})}

    def recover_chapter(self, paper, out_dir, book, file, path):
        """Use a verified, local copy only. Never fetch a whole book for a chapter request."""
        if work_kind(paper) != "chapter" or work_kind(book) != "book":
            return None
        if normalize_doi(paper.get("doi")) == normalize_doi(book.get("doi")):
            return None
        check = validate_pdf(path, book, source_url=file.get("source_url") or "")
        if not check["valid"] or check["sha256"] != file["sha256"]:
            return None
        proof = check.get("identity_evidence") or {}
        matches = sorted(set(book_isbns(paper)).intersection(proof.get("verified_isbns", [])))
        if not matches:
            return None
        stage = out_dir / ".unverified"
        stage.mkdir(parents=True, exist_ok=True)
        candidate = stage / (uuid.uuid4().hex + ".pdf")
        try:
            span = extract_chapter(path, paper, candidate)
            if not span:
                return None
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != file["sha256"]:
                    return None
            result = self._accept(candidate, paper, out_dir, {**self._base(paper), "provider":"local_book"})
            if result["status"] != "success":
                return None
            result["identity_evidence"]["parent_book"] = {
                **span, "paper_id":book["id"], "file_id":file["id"],
                "sha256":file["sha256"], "isbn":matches[0],
            }
            return result
        except (OSError, ValueError, RuntimeError, IndexError, OverflowError):
            # Malformed bookmarks or an inaccessible parent must not stop the batch.
            return None
        finally:
            candidate.unlink(missing_ok=True)

    def resolve_repository(self, url):
        """Resolve an EPrints landing page through the same isolated worker as downloads."""
        record = eprint_record_url(url)
        if not record:
            raise ValueError("无效的机构库记录地址。")
        request = {"urls": {"landing": record}}
        result = self._worker(request, "repository_record", self.state_dir / (uuid.uuid4().hex + ".pdf"))
        if not result.get("success"):
            return {"status": "unresolved", "paper": None, "candidates": [],
                    "warnings": [result.get("error") or "repository_metadata_incomplete"]}
        paper = result["paper"]
        key = record.removeprefix("https://").rstrip("/")
        paper.update(id="eprints:" + key, ids={"eprints": key}, sources=[{"provider":"eprints", "url":record}])
        return {"status":"resolved", "paper":paper, "candidates":[], "warnings":[]}

    def _download_repository(self, paper, out, staging, base, timeout):
        candidate = staging / (uuid.uuid4().hex + ".pdf")
        started = time.perf_counter()
        result = self._worker(paper, "repository", candidate, timeout_override=timeout)
        if result.get("status") == "interrupted":
            candidate.unlink(missing_ok=True)
            return {"status":"interrupted"}
        error = result.get("error") or "repository_pdf_not_listed"
        source = result.get("source_url", "")
        attempt = {"provider": "repository", "source_url": source, "events": result.get("events", []),
                   "elapsed_ms": round((time.perf_counter()-started)*1000)}
        if result.get("received_bytes"):
            attempt["received_bytes"]=result["received_bytes"]
        base.update(provider="repository", source_url=source, attempts=[attempt])
        if result.get("success") and candidate.is_file() and source and result.get("record_url"):
            base["record_url"]=result["record_url"]
            row = self._accept(candidate, paper, out, base, repository=result)
        else:
            candidate.unlink(missing_ok=True)
            retryable = error in {"timeout", "rate_limited", "network_error", "dns_unavailable",
                                  "worker_unavailable", "partial_download", "repository_http_error"}
            row = {**base, "error": error, "retryable": retryable}
        attempt.update(status=row["status"], error=row["error"])
        return row

    def _download(self, paper: dict, out_dir: Path, *, phase="auto",budget=None,stop_requested=None) -> dict:
        paper = {**paper, "doi": normalize_doi(paper.get("doi") or paper.get("ids", {}).get("doi"))}
        out = Path(out_dir).resolve()
        out.mkdir(parents=True, exist_ok=True)
        staging = out / ".unverified"
        staging.mkdir(exist_ok=True)
        base = self._base(paper)
        if not paper["doi"]:
            permitted = self.settings.get("sources")
            if (phase != "browser" and (permitted is None or "direct_url" in permitted or "repository" in permitted)
                    and repository_urls(paper)):
                if stop_requested and stop_requested():
                    return {"status":"interrupted"}
                timeout = min(float(self.settings.get("worker_timeout", 30)),
                              float(self.settings.get("total_timeout", 90)))
                return self._download_repository(paper, out, staging, base, min(timeout, budget or timeout))
            return {**base, "error": "doi_required_for_verified_download"}
        providers = self.config.get("providers", {})
        sources = []
        volume = work_kind(paper) in {"book", "chapter"}
        if paper.get("urls", {}).get("pdf") and (volume or str(paper["urls"]["pdf"]).lower().startswith("http://")):
            urls = dict(paper["urls"])
            urls["pdf"] = https_url(urls["pdf"])
            paper = {**paper, "urls":urls}
        previous_oa=set(paper.get("_prior_oa_urls") or [])
        # Some feeds list the DOI resolver as both the PDF and the
        # publication page. Let the bound record parser own that request.
        record=ssrn_record(paper) or scitepress_record(paper)
        permitted=self.settings.get("sources")
        if record and (permitted is None or "repository" in permitted):
            previous_oa.add(record)
            previous_oa.add(record.replace("https://doi.org/","https://dx.doi.org/"))
            if ssrn_record(paper):
                previous_oa.add(ssrn_landing(paper))
        reused=(paper.get("_repair") or {}).get("reused_urls") or []
        previous_version=(paper.get("_repair") or {}).get("replaced_version")
        if previous_version:
            previous_oa.add(paper["urls"]["pdf"])
        if reused:
            previous_oa.update(reused)
            base["attempts"].append({"provider":"local_recheck","status":"identity_unverified",
                                     "error":"doi_not_found_in_front_matter","reused_files":len(reused)})
        if paper.get("urls", {}).get("pdf") and paper["urls"]["pdf"] not in previous_oa:
            sources.append("direct_url")
        if record:
            sources.append("repository")
        elif volume and paper.get("urls", {}).get("landing") and paper["urls"]["landing"] != paper["urls"].get("pdf"):
            sources.append("repository")
        if self.settings.get("elsevier_api_key") or self.config.get("elsevier_api_key") or os.getenv("ELSEVIER_API_KEY"):
            sources.append("elsevier_api")
        if self.settings.get("email") or self.config.get("email") or providers.get("crossref_mailto"):
            sources.append("unpaywall")
        sources += ["openalex_oa", "semantic_scholar", "europepmc", "pmc"]
        if phase in {"repair","oa"} and paper.get("_repair") is not None and not volume:
            sources.insert(sources.index("semantic_scholar"),"openaire")
        publisher = browser_publisher(paper)
        browser_supported = self.browser_settings.get("enabled") and publisher
        if browser_supported and phase not in {"browser", "oa"}:
            if self.browser_status().get("status") == "connected":
                sources.insert(0, "browser")
            elif publisher not in {"ieee","springer"} and self._browser_choice in (None, "configured") and phase!="repair":
                # Only a permanently configured campus route should prompt
                # for reconnection after a user closes an optional window.
                sources.append("browser")
        if phase == "browser":
            if not self.browser_settings.get("enabled"):
                return {**base, "status": "configuration_required", "error": "browser_not_enabled", "resume_stage": "browser"}
            sources = ["browser"]
        if paper.get("_sd_public_only"):
            sources = [s for s in sources if s not in {"browser","elsevier_api","repository"}
                       and not (s == "direct_url" and publisher_host(paper["urls"]["pdf"]))]
        permitted = self.settings.get("sources")
        if permitted is not None:
            sources = [s for s in sources if s in permitted]
        if previous_version and (permitted is None or "direct_url" in permitted):
            sources.insert(0,"arxiv_editions")
        # Try the indexed copies after the primary URL, even if the metadata
        # service is unavailable. The resolver attached only this work's record.
        from .open_version import version_urls
        links=[]
        if not volume and "openalex_oa" in sources:
            primary=(paper.get("urls") or {}).get("pdf") if "direct_url" in sources else ""
            links=[u for u in version_urls(paper,paper.get("open_version_catalog")) if u!=primary and u not in previous_oa]
            if links:
                pos=sources.index("openalex_oa")
                sources[pos:pos]=["indexed_open_copy"]*len(links)
        if "_public_retry" in paper:
            from .open_version import retry_links
            allowed=set(retry_links(paper,{"status":"failed"},permitted))
            links=[url for url in paper["_public_retry"] if url in allowed][:3]
            if not links:
                return {**base,"error":"no_eligible_public_version"}
            sources=["repository"] if ssrn_record(paper) else ["indexed_open_copy"]*len(links)
        context=paper.get("_repair") or {}
        restricted=set(context.get("blocked_hosts",[]))
        restricted.update(context.get("skip_hosts",[]))
        if context.get("historical"):
            endpoints={"pmc":"pmc.ncbi.nlm.nih.gov","semantic_scholar":"api.semanticscholar.org",
                       "europepmc":"www.ebi.ac.uk","openaire":"api.openaire.eu","arxiv_editions":"arxiv.org"}
            sources=[name for name in sources if endpoints.get(name) not in restricted]
        if context.get("new_sources_only"):
            # Restrict incremental checks to untried public sources. Reuse no
            # browser state or signed URLs. A newly supported metadata
            # interstitial can have one bounded resolution.
            skipped=set(context.get("tried_providers",[]))
            if scitepress_record(paper) and context.get("unresolved_interstitial"):
                skipped.discard("repository")
            sources=[name for name in sources if name not in skipped and name!="browser"]
            if "indexed_open_copy" not in sources:
                links=[]
        if restricted:
            if "direct_url" in sources and urlparse(paper["urls"]["pdf"]).hostname in restricted:
                sources.remove("direct_url")
                previous_oa.add(paper["urls"]["pdf"])
            allowed_links=[u for u in links if urlparse(u).hostname not in restricted]
            for _ in range(len(links)-len(allowed_links)):
                sources.remove("indexed_open_copy")
            links=allowed_links
        attempted_copies=set(previous_oa)
        last_unverified = None
        total=max(1, float(self.settings.get("total_timeout", 90)))
        deadline = time.monotonic() + (min(total,budget) if budget is not None else total)
        for position, source in enumerate(sources):
            if stop_requested and stop_requested():return {"status":"interrupted"}
            if source=="direct_url" and urlparse(paper["urls"]["pdf"]).hostname in restricted:
                continue
            if volume and source == "direct_url" and preview_url(paper["urls"]["pdf"]):
                base["attempts"].append({"provider":"scansci-pdf:direct_url", "status":"unavailable",
                                         "error":"book_preview", "elapsed_ms":0})
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                base["attempts"].append({"provider": "adapter", "status": "deferred", "error": "timeout", "source_url": "", "events": []})
                break
            candidate = staging / (uuid.uuid4().hex + ".pdf")
            attempt_started = time.perf_counter()
            if source == "browser":
                try:
                    result = self._browser().download(paper, candidate, timeout=min(remaining, float(self.browser_settings.get("timeout", 40))))
                except (TimeoutError,subprocess.TimeoutExpired):
                    result = {"status":"waiting_user","error":"browser_operation_timeout"}
                except (OSError,RuntimeError,ValueError):
                    result = {"status":"waiting_user","error":"browser_worker_unavailable"}
                result["success"] = result.get("status") == "success"
            else:
                # A stalled first server must not use the entire time reserved
                # for other providers. Return any unused time to the next one.
                later = len(sources) - position - 1
                available = remaining - min(remaining * .55, 4 * later)
                job_paper = paper
                if source=="indexed_open_copy":
                    link=links.pop(0)
                    attempted_copies.add(link)
                    job_paper={**paper,"urls":{**(paper.get("urls") or {}),"pdf":link}}
                if source == "repository":
                    job_paper = {**paper, "urls": {"landing":ssrn_record(paper) or scitepress_record(paper) or paper["urls"]["landing"]}}
                if source in {"openalex_oa", "europepmc", "pmc", "openaire"}:
                    pmc_tried = any(e.get("repository_lookup") == "pmc_open_data"
                                    for a in base["attempts"] for e in a.get("events", []))
                    if source == "pmc" and pmc_tried:
                        continue
                    seen = {e.get("url") for a in base["attempts"] for e in a.get("events", []) if e.get("url")}
                    seen.update(attempted_copies)
                    if source=="openaire":
                        seen.update(context.get("tried_urls",[]))
                    if any(a["provider"] == "scansci-pdf:direct_url" for a in base["attempts"]):
                        seen.add(paper["urls"]["pdf"].split("#")[0])
                    job_paper = {**paper, "_attempted_pdf_urls": sorted(seen), "_pmc_already_tried": pmc_tried}
                if restricted:
                    job_paper={**job_paper,"_repair":{**(paper.get("_repair") or {}),"blocked_hosts":sorted(restricted)}}
                result = self._worker(job_paper, "direct_url" if source=="indexed_open_copy" else source, candidate,
                                      timeout_override=min(available, float(self.settings.get("worker_timeout", 30))))
            attempt = {"provider": "authorized_browser:" + (publisher or "unsupported") if source == "browser" else "scansci-pdf:" + source,
                       "status": "downloaded" if result.get("success") else result.get("status", "unavailable"),
                       "error": result.get("error", ""), "source_url": result.get("source_url", ""),
                       "events": result.get("events", []), "elapsed_ms": round((time.perf_counter() - attempt_started) * 1000)}
            if result.get("status") == "interrupted":
                return {"status": "interrupted"}
            for key in ("timing", "connection_generation", "access_evidence", "diagnostics", "received_bytes"):
                if key in result:
                    attempt[key] = result[key]
            base["attempts"].append(attempt)
            if source == "browser" and result.get("diagnostics"):
                base["diagnostics"] = result["diagnostics"]
            if source=="browser" and publisher in {"ieee","springer"} and not result.get("success"):
                base["institution_issue"]=result.get("error","publisher_pdf_link_absent")
                if result.get("error") in {"publisher_verification_required","publisher_access_required","publisher_redirect_requires_user"}:
                    base["needs_user_access"]=True
                if base.get("needs_user_access") or result.get("error") in {"rate_limited","publisher_pdf_not_returned","paper_identity_mismatch"}:
                    restricted.add({"ieee":"ieeexplore.ieee.org","springer":"link.springer.com"}[publisher])
                continue
            if source=="openalex_oa" and result.get("open_version_catalog") and last_unverified:
                # The direct PDF can arrive before the work's supporting record.
                # Revalidate those same bytes instead of downloading a second time.
                previous=Path(last_unverified["path"])
                if previous.is_file() and previous.resolve().parent==staging.resolve():
                    from .open_version import verify_version
                    checked=verify_version(previous,paper,result["open_version_catalog"],last_unverified["source_url"])
                    if checked and checked["sha256"]==last_unverified["sha256"]:
                        verified=self._accept(previous,paper,out,{**base,"provider":last_unverified["provider"],
                                              "source_url":last_unverified["source_url"]},catalog=result["open_version_catalog"])
                        if verified["status"]=="success":
                            candidate.unlink(missing_ok=True)
                            return verified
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
                if error == "publisher_verification_required" and publisher == "sciencedirect":
                    message = ("ScienceDirect 正在进行人机验证，已停止自动重试。如果点击后仍陷入循环，"
                               "请关闭该验证页，改用日常浏览器下载 PDF 或仅查公开全文。")
                    base.update(provider=attempt["provider"], manual_pdf=True)
                return {**base, "status": "waiting_user", "error": result.get("error", "browser_action_required"),
                        "retryable": False, "resume_stage": "browser",
                        "next_action": {"kind": "browser", "url": (sciencedirect_url(paper) if base.get("manual_pdf") else None) or result.get("source_url") or paper.get("urls", {}).get("landing") or "https://doi.org/" + paper["doi"],
                                        "message": message}}
            if source == "browser" and result.get("status") == "unavailable" and (
                    result.get("error", "").startswith("pdf_fetch_http_") or result.get("error") in
                    {"pdf_document_not_ready", "pdf_document_changed", "pdf_fetch_timeout", "pdf_fetch_failed"}):
                return {**base, "error": result["error"], "provider": attempt["provider"],
                        "source_url": result.get("source_url", ""), "retryable": True}
            if result.get("success") and candidate.exists():
                catalog=None
                if source in {"direct_url","indexed_open_copy","openalex_oa"}:
                    catalog=result.get("open_version_catalog") or paper.get("open_version_catalog")
                accepted = self._accept(candidate, paper, out, {**base, "provider": attempt["provider"], "source_url": result.get("source_url", "")},catalog=catalog)
                attempt["status"] = accepted["status"]
                attempt["error"] = accepted["error"]
                if accepted["status"] == "success":
                    return accepted
                last_unverified = accepted
            error = result.get("error", "not_found")
            if error in ("scansci_not_installed", "scansci_version_requires_audit", "scansci_source_hash_requires_audit"):
                return {**base, "status": "configuration_required", "error": error}
        if (publisher in {"ieee","springer"} and "browser" not in sources and phase!="oa" and not context.get("new_sources_only")
                and (permitted is None or "browser" in permitted)):
            base["institution_issue"]="browser_connection_required"
        if last_unverified:
            return {**last_unverified, "attempts": base["attempts"]}
        if reused:
            return {**base,"status":"identity_unverified","error":"doi_not_found_in_front_matter","provider":"local_recheck"}
        if "browser" in sources and not any(a["provider"].startswith("authorized_browser:") for a in base["attempts"]):
            return {**base, "status": "waiting_user", "error": "browser_connection_required", "retryable": False,
                    "resume_stage": "browser", "next_action": {"kind": "browser", "url": paper.get("urls", {}).get("landing") or "https://doi.org/" + paper["doi"],
                    "message": "开放获取尝试已结束，校园浏览器尚未连接，尚未打开登录页面。请先连接校园浏览器，再继续原任务。"}}
        errors = [a["error"] for a in base["attempts"]]
        if volume and "book_preview" in errors:
            return {**base, "error":"book_preview"}
        from .download_reason import failure_code
        primary=failure_code(base["attempts"],base.get("institution_issue"))
        if primary=="source_access_blocked":
            # HTTP refusal from a source or metadata API does not establish an
            # article login/verification gate. Confirmed browser gates return above.
            landing = paper.get("urls", {}).get("landing") or "https://doi.org/" + paper["doi"]
            return {**base, "status": "unavailable", "error": "source_access_blocked", "retryable": True,
                    "next_action": {"kind": "alternative_source", "url": landing,
                    "message": "部分下载来源拒绝访问，暂未取得可核验全文，不能据此判断学校权限。可补充其他合法全文来源后重试；批量任务会继续处理其他候选。"}}
        retryable = any(e in ("timeout", "rate_limited", "worker_unavailable", "worker_error", "network_error", "dns_unavailable") for e in errors)
        return {**base, "error": primary, "retryable": retryable and not base.get("needs_user_access")}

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
