"""Display the actual acquisition status without conflating a gate, absence and identity."""
from collections import defaultdict
import json
from urllib.parse import urlsplit

from litgraph.providers import norm_title,normalize_doi
from litgraph.download_reason import FILE_PROVIDERS, failure_code
from litgraph.repository_download import scitepress_reader, scitepress_record


def blocking_reason(row):
    if row.get("status")!="failed":
        return None
    if row.get("error")=="abstract_collection":
        return {"kind":"repository","code":"abstract_collection","message":"来源仅提供整本会议摘要集，尚未取得这篇的独立全文"}
    if row.get("error")=="report_cover_unreadable":
        return {"kind":"repository","code":"report_cover_unreadable","message":"技术报告封面无法核实，需要检查文件完整性或重新获取"}
    issue=row.get("institution_issue")
    if issue and issue!="browser_connection_required":
        reason={
            "publisher_verification_required":"出版商要求本人验证，已停止自动访问该站",
            "publisher_access_required":"出版商未允许读取全文，请核实机构登录和这篇论文的访问权限",
            "publisher_redirect_requires_user":"已跳转到出版商以外的页面，请在校园浏览器确认登录状态",
            "publisher_pdf_link_absent":"已核对论文页面，但页面未提供可识别的正文 PDF 入口",
            "paper_identity_mismatch":"出版商页面与论文标识不一致，已停止读取",
            "publisher_pdf_not_returned":"出版商返回了网页，未取得 PDF，请确认访问权限",
            "publisher_link_changed":"出版商页面或文件链接已变化，请核对题录后复查",
            "publisher_transfer_timeout":"出版商传输超时，请稍后复查",
            "publisher_transfer_failed":"出版商的 PDF 传输未完成，请核对访问权限和网络",
            "rate_limited":"出版商正在限流，请稍后复查",
        }.get(issue)
        if reason:
            return {"kind":"institution","code":issue,"message":reason}
    for attempt in row.get("attempts") or []:
        if attempt.get("provider") not in FILE_PROVIDERS:
            continue
        for event in reversed(attempt.get("events") or []):
            code=event.get("status_code")
            if code not in (401,403,404,405,410,429) and not (type(code) is int and 500<=code<=599):
                continue
            try:
                host=urlsplit(event.get("url") or "").hostname
            except ValueError:
                continue
            if not host:
                continue
            label={401:"来源要求验证访问权限",403:"来源拒绝自动读取",404:"公开文件地址未找到",
                   405:"来源不接受当前下载请求",410:"公开文件地址已失效",
                   429:"来源正在限流"}.get(code,"来源暂时不可用")
            if code==503 and event.get("error")=="rate_limited":
                label="来源暂时不可用，要求稍后再试"
            extra="。校园浏览器未连接，尚未核实机构权限" if issue=="browser_connection_required" else ""
            return {"http_status":code,"host":host,"message":f"{host} · {label}（HTTP {code}）"+extra}
    for attempt in row.get("attempts") or []:
        if attempt.get("provider") not in {"scansci-pdf:repository","scansci-pdf:indexed_open_copy","scansci-pdf:arxiv_editions","repository"}:
            continue
        error=attempt.get("error")
        reason={"repository_pdf_not_listed":"来源返回了网页，未找到明确的正文 PDF 链接",
                "arxiv_edition_not_found":"新版题名已变化，尚未找到与原题名匹配的历史版",
                "repository_multiple_files":"来源列出多个文件，未能唯一确认正文",
                "repository_doi_conflict":"来源记录的 DOI 与所选论文不符",
                "repository_record_mismatch":"来源记录的题名或编号与所选论文不符",
                "timeout":"读取来源页面超时，可稍后复查",
                "publisher_verification_required":"来源要求本人验证，程序已停止自动访问该站"}.get(error)
        if reason:
            return {"kind":"repository","code":error,"message":reason}
    if issue=="browser_connection_required":
        return {"kind":"institution","code":issue,"message":"未找到可核验的公开全文。校园浏览器未连接，尚未核实机构权限"}
    probes=[a for a in row.get('attempts',[]) if a.get('provider','').startswith('scansci-pdf:')]
    if probes and all(a.get("error") in {"not_found","rate_limited","network_error","timeout",
                                         "no_matching_file","source_temporarily_unavailable"} for a in probes):
        if any(a.get('error') in {"network_error","timeout","source_temporarily_unavailable"} for a in probes):
            message="部分来源暂时无法连接，尚未取得可核验的正文"
        elif any(a.get("error")=="rate_limited" for a in probes):
            message="已响应的来源未提供可核验的公开全文，部分索引正在限流"
        else:
            message="已查来源未找到可核验的公开全文，需核对原站访问权限"
        return {"message":message,"kind":"no_open_copy"}
    return None


def _names(record):
    names=record.get("contributors") or []
    if isinstance(names,str):
        try:
            names=json.loads(names)
        except ValueError:
            return []
    return [norm_title(n).replace(" ","") for n in names if isinstance(n,str) and n.strip()]


def _same_study(a,b,papers,candidates):
    # Keep the actual DOIs, file records, counters and job outcomes separate.
    # A corroborated companion is only an extra reading link.
    x,y=normalize_doi(a.get("doi")),normalize_doi(b.get("doi"))
    if not x or not y or x.startswith("10.48550/arxiv.")==y.startswith("10.48550/arxiv."):
        return False
    if not isinstance(a.get("year"),int) or not isinstance(b.get("year"),int) or abs(a["year"]-b["year"])>2:
        return False
    left,right=a["paper_id"],b["paper_id"]
    names1,names2=_names(papers[left]),_names(papers[right])
    if min(len(names1),len(names2))<2 or names1[:2]!=names2[:2]:
        return False
    if len(set(names1)&set(names2))<.8*max(len(set(names1)),len(set(names2))):
        return False
    def phrases(pid):
        words=norm_title(candidates.get(pid,{}).get('abstract') or "").split()
        return set(zip(words,words[1:],words[2:]))
    sa,sb=phrases(left),phrases(right)
    return min(len(sa),len(sb))>=45 and len(sa&sb)>=.85*len(sa|sb)


def annotate(results,papers,candidates):
    available=defaultdict(list)
    for row in results:
        if row.get("status") in ("success","existing") and row.get("pdf_url"):
            available[norm_title(row["title"])].append(row)
    for row in results:
        if row.get("status")!="failed":
            continue
        # Saved tasks may predate per-provider failure reporting. Correct the
        # public explanation only, keeping the immutable job attempt history.
        if row.get("error")=="rate_limited" and row.get("attempts"):
            row["error"]=failure_code(row["attempts"],row.get("institution_issue"))
        if scitepress_record(row):
            readers={scitepress_reader(event.get("online_reader"))
                     for attempt in row.get("attempts") or [] if attempt.get("provider")=="scansci-pdf:repository"
                     for event in attempt.get("events") or []
                     if event.get("repository_lookup")=="scitepress_reading" and event.get("same_title") is True
                     and event.get("same_doi") is True and event.get("same_author") is True}
            readers.discard("")
            if len(readers)==1:
                row["online_reader"]=readers.pop()
        failure=blocking_reason(row)
        if failure:
            row["source_issue"]=failure
        title=norm_title(row["title"])
        if len(title)<35 or len(available[title])!=1:
            continue
        peer=available[title][0]
        if _same_study(row,peer,papers,candidates or {}):
            row["related_version"]={"paper_id":peer["paper_id"],"doi":peer["doi"],"pdf_url":peer["pdf_url"],
                "kind":"preprint" if normalize_doi(peer["doi"]).startswith("10.48550/arxiv.") else "publication"}

def retry_context(previous,receipts=(),pid=None,*,new_sources_only=False):
    """Never replay a blocked HTTP route or mistake a metadata index for a publisher."""
    blocked=set()
    history=[previous]
    if pid:
        for receipt in receipts:
            prior=receipt.get("previous_results",{}).get(pid)
            if prior:
                history.append(prior)
            blocked.update(receipt.get("repair",{}).get(pid,{}).get("blocked_hosts",[]))
    for attempt in (a for row in history for a in row.get("attempts") or []):
        for event in attempt.get("events") or []:
            if event.get("status_code") not in {401,403,405,407} and event.get("error") not in {'browser_action_required','access_required','publisher_verification_required'}:
                continue
            try:
                host=urlsplit(event.get("url") or "").hostname
            except ValueError:
                continue
            if host:
                blocked.add(host.casefold())
    context={"blocked_hosts":sorted(blocked)}
    if new_sources_only:
        attempts=[a for row in history for a in row.get("attempts") or [] if a.get("provider","").startswith("scansci-pdf:")]
        providers={a["provider"].split(":",1)[1] for a in attempts}
        tried=set()
        for a in attempts:
            for e in a.get("events") or []:
                raw=e.get("url")
                try:
                    u=urlsplit(raw or "")
                except ValueError:
                    continue
                if u.scheme=="https" and u.hostname and not u.username and not u.password and not u.query and not u.fragment:
                    tried.add(raw)
                if e.get("status_code") in (429,503,520) and u.hostname:
                    blocked.add(u.hostname.casefold())
        context.update(new_sources_only=True,tried_providers=sorted(providers),tried_urls=sorted(tried)[:50],
                       skip_hosts=sorted(blocked))
        if (any(a.get("provider")=="scansci-pdf:repository" and a.get("error")=="repository_pdf_not_listed"
                for a in attempts) and not any(e.get("repository_lookup")=="scitepress_reading"
                                              for a in attempts for e in a.get("events") or [])):
            context["unresolved_interstitial"]=True
    if any(a.get("provider")=="scansci-pdf:repository" and a.get("error")=="timeout"
           for a in previous.get("attempts") or []):
        context["record_timeout"]=True
    return context
