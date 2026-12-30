"""Read the canonical content link on an anonymous EPFL DSpace bitstream.

Contract: https://help-infoscience.epfl.ch/api.html (bundles and bitstreams).
Only verified public metadata is used. No session, token or login.
"""
from __future__ import annotations
import re
import json
from . import __version__


def resource(url):
    match=re.fullmatch(r'https://infoscience\.epfl\.ch/bitstreams/([a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12})/download',url)
    if not match:
        return None
    key=match[1]
    return key,"https://infoscience.epfl.ch/server/api/core/bitstreams/"+key


def public_link(client,url,events,timeout,limit):
    uuid,entry=resource(url)
    events.append({"repository_lookup":"epfl_bitstream","url":entry})
    client.headers["User-Agent"]=f"LiteratureGraphLab/{__version__} (+https://github.com/mimiaozhao/literature-graph-lab)"
    with client.get(entry,headers={"Accept":"application/hal+json"},timeout=(8,timeout),
                    stream=True,allow_redirects=False) as response:
        if response.status_code!=200:
            return None,{401:"access_required",403:"access_required",429:"rate_limited",
                         503:"source_temporarily_unavailable"}.get(response.status_code,"repository_http_error")
        if "json" not in response.headers.get("Content-Type","").lower():
            return None,"repository_metadata_incomplete"
        data=bytearray()
        for part in response.iter_content(chunk_size=16384):
            if len(data)+len(part)>500000:
                return None,"repository_page_too_large"
            data.extend(part)
        try:
            record=json.loads(data)
            link=record["_links"]["content"]["href"]
            if (record.get("uuid",record.get("id"))!=uuid or link!=entry+"/content" or
                    record.get("type","bitstream")!="bitstream" or record.get("withdrawn") or
                    not str(record.get("name","")).casefold().endswith(".pdf")):
                return None,"repository_record_mismatch"
            if int(record.get("sizeBytes") or 0)>limit:
                return None,"file_too_large"
        except (KeyError,TypeError,ValueError,AttributeError):
            return None,"repository_metadata_incomplete"
        return link,None
