"""Alternate open versions, requested through the same restricted download worker."""
from __future__ import annotations

import re
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from .providers import normalize_doi
from .books import work_kind, preview_url

BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com/"


def pmc_record(kind, data, doi):
    """Only accept an identifier attached to the requested DOI by an OA source."""
    if not isinstance(data, dict):
        return None
    if kind == "openalex_oa" and normalize_doi(data.get("doi")) == doi:
        raw = (data.get("ids") or {}).get("pmcid") or ""
        if (data.get("open_access") or {}).get("is_oa") is True:
            match = re.fullmatch(r"(?:https?://(?:www\.ncbi\.nlm\.nih\.gov/pmc|pmc\.ncbi\.nlm\.nih\.gov)/articles/)?(?:PMC)?([1-9]\d{0,11})/?", str(raw))
            if match:
                return "PMC" + match[1]
    if kind == "europepmc":
        for hit in (data.get("resultList") or {}).get("result", []):
            if (isinstance(hit, dict) and normalize_doi(hit.get("doi")) == doi
                    and hit.get("isOpenAccess") == "Y" and re.fullmatch(r"PMC[1-9]\d{0,11}", str(hit.get("pmcid")))):
                return hit["pmcid"]
    if kind == "pmc":
        for hit in data.get("records") or []:
            if (isinstance(hit, dict) and normalize_doi(hit.get("doi")) == doi
                    and re.fullmatch(r"PMC[1-9]\d{0,11}", str(hit.get("pmcid")))):
                return hit["pmcid"]
    return None


def pmc_file(doi, pmcid, version, meta):
    """Match the latest listed OA object, not a guessed version or arbitrary target."""
    if (not isinstance(meta, dict) or meta.get("pmcid") != pmcid or meta.get("version") != version
            or not doi or normalize_doi(meta.get("doi")) != doi or meta.get("is_pmc_openaccess") is not True
            or meta.get("is_retracted") is not False or not re.fullmatch(r"PMC[1-9]\d{0,11}", pmcid)):
        return None
    name = pmcid + "." + str(version)
    key = name + "/" + name + ".pdf"
    uri = str(meta.get("pdf_url") or "")
    if uri.split("?")[0] != "s3://pmc-oa-opendata/" + key:
        return None
    checksum = parse_qs(urlsplit(uri).query).get("md5", [""])[0]
    if not re.fullmatch(r"[0-9a-fA-F]{32}", checksum):
        return None
    return BUCKET + key, checksum.lower()


def pmc_copy(pmcid, doi, output, config, events):
    from scansci_pdf.network import fetch, fetch_json
    from .pmc_transfer import receive
    from requests import RequestException
    try:
        listing = fetch(BUCKET + "?" + urlencode({"list-type": "2", "prefix": "metadata/" + pmcid + "."}), config)
        if not listing.ok or len(listing.content) > 2_000_000 or "<IsTruncated>true" in listing.text:
            return None
        versions = re.findall(r"<Key>metadata/" + re.escape(pmcid) + r"\.(\d{1,6})\.json</Key>", listing.text)
        if not versions:
            return None
        version = max(map(int, versions))
        meta = fetch_json(BUCKET + f"metadata/{pmcid}.{version}.json", config)
        entry = pmc_file(doi, pmcid, version, meta)
        if not entry:
            return None
        url, checksum = entry
        if not receive(fetch, url, checksum, output, config["state_dir"], doi, config, events):
            return None
        events.append({"url": url, "repository": "pmc_open_data", "pmcid": pmcid,
                       "version": version, "license": str(meta.get("license_code") or "")[:60]})
        return {"success": True, "file": str(output), "source": "PMC Open Data"}
    except (OSError, ValueError, RequestException):
        return None


def pdf_urls(kind, paper, data):
    """Published or accepted locations. Preprints use the separate identity check below."""
    expected = normalize_doi(paper.get("doi"))
    if not expected or not isinstance(data, dict):
        return []
    found = []
    if kind == "openalex_oa":
        if normalize_doi(data.get("doi")) != expected:
            return []
        locations = list(data.get("locations") or [])
        for key in ("best_oa_location", "primary_location"):
            if data.get(key):
                locations.append(data[key])
        for loc in locations:
            if not isinstance(loc, dict) or loc.get("is_oa") is not True or not loc.get("pdf_url"):
                continue
            if loc.get("version") == "submittedVersion":
                continue
            alternate = normalize_doi(loc.get("id")) or normalize_doi(loc.get("landing_page_url"))
            if alternate and alternate != expected:
                continue
            rank = {"publishedVersion": 0, "acceptedVersion": 1}.get(loc.get("version"), 2)
            found.append((rank, loc["pdf_url"]))
        oa = data.get("open_access") or {}
        if not found and not locations and oa.get("is_oa") is True and oa.get("oa_url"):
            found.append((2, oa["oa_url"]))
    elif kind == "europepmc":
        for row in (data.get("resultList") or {}).get("result", []):
            if not isinstance(row, dict) or normalize_doi(row.get("doi")) != expected:
                continue
            links = (row.get("fullTextUrlList") or {}).get("fullTextUrl", [])
            for link in links if isinstance(links, list) else [links]:
                if (isinstance(link, dict) and str(link.get("documentStyle")).lower() == "pdf"
                        and link.get("availabilityCode") in {"OA", "F"}):
                    found.append((0 if link.get("site") == "Europe_PMC" else 1, link.get("url")))
    seen = set(paper.get("_attempted_pdf_urls") or [])
    urls = []
    for _, raw in sorted(found, key=lambda pair: pair[0]):
        if not isinstance(raw, str) or len(raw) > 4096:
            continue
        from .repository_download import https_url
        url = https_url(raw)
        if not url:
            continue
        if work_kind(paper) in {"book", "chapter"} and preview_url(url):
            continue
        try:
            u = urlsplit(url)
            if not u.hostname or u.scheme != "https" or u.username or u.password or u.port not in (None, 443):
                continue
        except ValueError:
            continue
        if url not in seen:
            seen.add(url)
            urls.append(url)
    return urls[:3]


def try_locations(kind, paper, output, config, events, redact):
    from scansci_pdf.network import fetch_json
    from scansci_pdf.pdf_utils import download_pdf
    from .downloads import validate_pdf
    doi = normalize_doi(paper["doi"])
    if kind == "openalex_oa":
        url = "https://api.openalex.org/works/doi:" + quote(doi, safe="")
        params = {"select": "id,doi,title,authorships,ids,open_access,locations,best_oa_location,primary_location"}
        if config.get("email"):
            params["mailto"] = config["email"]
        if config.get("openalex_api_key"):
            params["api_key"] = config["openalex_api_key"]
    elif kind == "pmc":
        url = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/"
        params = {"ids": doi, "idtype": "doi", "format": "json", "tool": "litreader"}
        if config.get("email"):
            params["email"] = config["email"]
    else:
        url = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
        params = {"query": 'DOI:"' + doi + '"', "format": "json", "pageSize": 3, "resultType": "core"}
    from .open_version import catalog_record, supported_url, verify_version, version_urls
    from .public_pdf import download_public
    catalog=catalog_record(paper,paper.get("open_version_catalog")) if kind=="openalex_oa" else None
    try:
        payload = fetch_json(url + "?" + urlencode(params), config)
    except (OSError,ValueError):
        if not catalog:
            raise
        payload={}
    if kind=="openalex_oa":
        catalog=catalog_record(paper,payload) or catalog
    pmcid = pmc_record(kind, payload, doi)
    if pmcid and config.get("pmc_enabled") and not paper.get("_pmc_already_tried"):
        events.append({"repository_lookup": "pmc_open_data", "pmcid": pmcid})
        result = pmc_copy(pmcid, doi, output, config, events)
        if result:
            return result
    urls = pdf_urls(kind, paper, payload)
    if catalog and work_kind(paper) not in {"book","chapter"}:
        tried=set(paper.get("_attempted_pdf_urls") or [])
        urls.extend(link for link in version_urls(paper,catalog) if link not in tried and link not in urls)
    excluded=set((paper.get("_repair") or {}).get("blocked_hosts",[]))
    if excluded:
        urls=[u for u in urls if urlsplit(u).hostname not in excluded]
    if config.get("sciencedirect_public_only"):
        from .sciencedirect import publisher_host
        urls=[u for u in urls if not publisher_host(u)]
    result = None
    for index, link in enumerate(urls[:6]):
        if supported_url(link):
            result=download_public(link,output,paper,config,events)
        else:
            result = download_pdf(link, output, config, kind, require_pdf_like_url=False)
        if not result or not result.get("success") or not output.is_file():
            continue
        # A mirror can serve a supplement or an older version. Check before
        # abandoning other eligible locations. The parent checks the final PDF.
        if catalog:
            result={**result,"open_version_catalog":catalog,"checked_source":result.get("checked_source",link)}
        if index == min(len(urls),6) - 1:
            return result
        check = validate_pdf(output, paper,source_url=link)
        if check["valid"]:
            return result
        if catalog and verify_version(output,paper,catalog,link,check):
            return result
        events.append({"url": redact(link), "error": check["error"]})
        output.unlink(missing_ok=True)
        result = None
    if catalog:
        return {**(result or {}),"open_version_catalog":catalog}
    return result
