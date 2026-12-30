"""Offline regression of rechecking only failed, approved expansion downloads."""
import pymupdf
import pytest
import requests

from litgraph.downloads import DownloadAdapter
from litgraph.open_version import catalog_record, verify_version, version_urls
from litgraph.repository_download import fetch_repository, ssrn_landing
from litreader.expansion_results import retry_context, blocking_reason
from test_open_version_recovery import PAPER, WORK, TITLE, example


def failure(p, code=403):
    return {"paper_id":p["id"],"status":"unavailable","error":"source_access_blocked",
            "attempts":[{"provider":"scansci-pdf:indexed_open_copy","error":"access_required",
                         "events":[{"url":"https://fixture.university.edu/file","status_code":code}]}]}


def test_recheck_retains_per_paper_refusals_without_permanently_blocking_transient_outages():
    f=failure(PAPER)
    previous=[{'previous_results':{PAPER['id']:f},'repair':{PAPER['id']:{'blocked_hosts':['still.blocked']}}}]
    assert retry_context(failure(PAPER,503),previous,PAPER['id'])=={'blocked_hosts':['fixture.university.edu','still.blocked']}
    assert retry_context(failure(PAPER,503),previous,'other')=={'blocked_hosts':[]}
    assert blocking_reason({'status':'failed','institution_issue':'browser_connection_required'})['kind']=='institution'


def test_recheck_does_not_launch_browser_or_call_unofficial_fallback(tmp_path,monkeypatch):
    adapter=DownloadAdapter(tmp_path,{"download":{"browser":{"enabled":True},"sources":["direct_url","browser","openalex_oa"]}})
    monkeypatch.setattr(adapter,"_skill_worker",lambda *a,**kw:pytest.fail("no fallback"))
    monkeypatch.setattr(adapter,"_browser",lambda:pytest.fail("no browser"))
    monkeypatch.setattr(adapter,"browser_status",lambda:{"status":"disconnected"})
    calls=[]
    def worker(p,source,output,**kwargs):
        calls.append(source)
        return {"success":False,"error":"not_found"}
    monkeypatch.setattr(adapter,"_worker",worker)
    p={**PAPER,"urls":{"pdf":"https://fixture.university.edu/file"}}
    result=adapter.download(p,tmp_path/"out",repair=retry_context(failure(p)))
    assert result["institution_issue"]=="browser_connection_required"
    assert "direct_url" not in calls and "openalex_oa" in calls and result['status']=='unavailable'


def test_aaai_uses_exact_record_and_rejects_preprint_or_other_galley(tmp_path):
    doi='10.1609/aaai.v40i8.12345'
    parent='https://ojs.aaai.org/index.php/AAAI/article/'
    url=parent+'download/12345/67890'
    p={**PAPER,'id':'doi:'+doi,'doi':doi,'year':2026}
    loc={'id':'pmh:oai:ojs.aaai.org:article/12345','pdf_url':url,'landing_page_url':parent+'view/12345',
         'is_oa':True,'is_published':True,'source':{'type':'repository'},'version':'publishedVersion'}
    work={**WORK,'doi':'https://doi.org/'+doi,'locations':[loc]}
    record=catalog_record(p,work)
    assert version_urls(p,record)==[url]
    path=tmp_path/'proceedings.pdf'
    with pymupdf.open() as doc:
        doc.new_page().insert_text((32,70),TITLE+'\nJie Pan, Jingwei Huang\nAAAI Conference on Artificial Intelligence 2026')
        doc.new_page().insert_text((32,70),'Synthetic research.')
        doc.save(path)
    assert verify_version(path,p,record,url)['identity_evidence']['kind']=='aaai_proceedings'
    assert not verify_version(path,p,record,url+'8')
    assert not verify_version(path,{**p,'year':2025},record,url)
    for bad in ({'id':'other'},{'landing_page_url':parent+'view/123'},{'is_oa':False},
                {'version':'submittedVersion'},{'pdf_url':parent+'download/111/67890'}):
        assert not catalog_record(p,{**work,'locations':[{**loc,**bad}]})
    assert not verify_version(example(tmp_path/'preprint.pdf',extra='AAAI-2026'),p,record,url)


def responses(monkeypatch,lookup):
    calls=[]
    def get(session,url,**kwargs):
        calls.append(url)
        item=lookup[url]
        if isinstance(item,Exception):
            raise item
        ultimate,body=item
        r=requests.Response()
        r.status_code=body if isinstance(body,int) else 200
        r.url=ultimate
        r._content_consumed=True
        r._content=body.encode() if isinstance(body,str) else body
        r.headers["Content-Type"]="text/html" if isinstance(body,str) else "application/pdf"
        return r
    monkeypatch.setattr(requests.Session,"get",get)
    return calls


PDF=b'%PDF-1.7\nunit-test-only\n%%EOF'
CFG={"read_timeout":5,"max_pdf_bytes":99999}
META='<meta name="citation_title" content="'+TITLE+'"><meta name="citation_author" content="Jie Pan">'


def test_ssrn_resolves_timeout_only_to_same_abstract_and_offered_download(tmp_path,monkeypatch):
    doi="10.2139/ssrn.123456"
    p={**PAPER,'doi':doi}
    start="https://doi.org/"+doi
    landing=ssrn_landing(p)
    url="https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=123456"
    html=META+'<a href="'+url+'">Download PDF</a>'
    calls=responses(monkeypatch,{start:requests.Timeout(),landing:(landing,html),url:(url,PDF)})
    result=fetch_repository(p,tmp_path/'fake.pdf',CFG,[])
    assert result['success'] and calls==[start,landing,url]
    prior=retry_context({"attempts":[{"provider":"scansci-pdf:repository","error":"timeout"}]})
    calls.clear()
    assert fetch_repository({**p,"_repair":prior},tmp_path/"second.pdf",CFG,[])["success"]
    assert calls==[landing,url]
    calls.clear()
    denied={"blocked_hosts":["www.ssrn.com"],"record_timeout":True}
    assert not fetch_repository({**p,"_repair":denied},tmp_path/"unused.pdf",CFG,[])["success"] and not calls
    for value in ((landing,403),requests.exceptions.SSLError()):
        calls=responses(monkeypatch,{start:value})
        assert not fetch_repository(p,tmp_path/'unused.pdf',CFG,[])['success'] and calls==[start]
    for other in (url+'5',url+'&abstract_id=555','https://elsewhere.invalid/paper.pdf'):
        bad=META+'<meta name="citation_pdf_url" content="'+other+'">'
        calls=responses(monkeypatch,{start:(landing,bad)})
        assert not fetch_repository(p,tmp_path/'unused.pdf',CFG,[])['success'] and calls==[start]


def test_scitepress_official_links_require_bound_doi_ignore_html_and_unrelated_papers(tmp_path,monkeypatch):
    doi='10.5220/0001234500000123'
    p={**PAPER,'doi':doi}
    start='https://doi.org/'+doi
    page='https://www.scitepress.org/Papers/fixture'
    pdf=page+'/paper.pdf'
    meta=META+'<meta name="citation_doi" content="'+doi+'">'
    html='<a href="/reading/index.html">Read PDF</a><aside><a href="/other.pdf">PDF</a></aside>'
    for tag in ('<meta name="citation_pdf_url" content="'+pdf+'">','<a href="'+pdf+'">Download Paper</a>',
                '<link rel="alternate" type="application/pdf" href="'+pdf+'">'):
        calls=responses(monkeypatch,{start:(page,meta+html+tag),pdf:(pdf,PDF)})
        assert fetch_repository(p,tmp_path/'file.pdf',CFG,[])['success'] and calls==[start,pdf]
    for origin,content in ((page,meta+html),(page,meta+'<a href="https://invalid.example/pub.pdf">PDF</a>'),
                           (page,meta.replace(doi,doi+'7')+'<a href="'+pdf+'">PDF</a>'),
                           ('https://www.scitepress.org.example/record',meta+'<a href="'+pdf+'">PDF</a>')):
        calls=responses(monkeypatch,{start:(origin,content)})
        assert not fetch_repository(p,tmp_path/'bad.pdf',CFG,[])['success'] and calls==[start]


@pytest.mark.parametrize("repair",[None,{"blocked_hosts":[]}])
def test_connected_gate_does_not_retry_same_publisher_or_block_independent_open_copy(tmp_path,monkeypatch,repair):
    adapter=DownloadAdapter(tmp_path,{"download":{"browser":{"enabled":True},"strategy":"campus_then_scihub",
        "sources":["browser","direct_url","openalex_oa","scihub"]}})
    monkeypatch.setattr(adapter,"_skill_worker",lambda *a,**kw:pytest.fail("verification cannot start a fallback"))
    calls=[]
    class Connected:
        def status(self):
            return {"status":"connected"}
        def download(self,p,path,timeout):
            calls.append("browser")
            return {"status":"unavailable","error":"publisher_verification_required"}
    adapter._browser_client=Connected()
    p={**PAPER,"doi":"10.1007/s11111","id":"doi:10.1007/s11111","urls":{"pdf":"https://link.springer.com/content/pdf/10.1007/s11111.pdf"}}
    def worker(paper,source,output,**kwargs):
        calls.append(source)
        assert "link.springer.com" in paper["_repair"]["blocked_hosts"]
        return {"success":False,"error":"not_found"}
    monkeypatch.setattr(adapter,"_worker",worker)
    r=adapter.download(p,tmp_path/"papers",repair=repair)
    assert r["status"]=="unavailable" and r["needs_user_access"]
    assert blocking_reason({**r,"status":"failed"})["code"]=="publisher_verification_required"
    assert calls==["browser","openalex_oa"]

@pytest.mark.parametrize("entry",[
    '<meta http-equiv="refresh" content="0; URL=PaperInformation.aspx?paperID=x+y%3d">',
    '<script>window.location.replace("PaperInformation.aspx?paperID=x+y%3d");</script>',
    '<a href="PaperInformation.aspx?paperID=x+y%3d">View article</a>',
])
def test_scitepress_one_declared_link_to_record_no_gate_following(tmp_path,monkeypatch,entry):
    doi='10.5220/0001234500000123'
    p={**PAPER,'doi':doi}
    start='https://doi.org/'+doi
    root='https://www.scitepress.org/'
    landing=root+'Link.aspx?doi='+doi
    page=root+'PaperInformation.aspx?paperID=x+y%3d'
    pdf=root+'fixture.pdf'
    meta=META+'<meta name="citation_doi" content="'+doi+'"><a href="/fixture.pdf">PDF</a>'
    calls=responses(monkeypatch,{start:(landing,entry),page:(page,meta),pdf:(pdf,PDF)})
    events=[]
    assert fetch_repository(p,tmp_path/'fixture.pdf',CFG,events)['success']
    assert calls==[start,page,pdf] and 'x+y' not in str(events)
    for html in ('<h1>Verify you are human</h1>'+entry,entry.replace('PaperInformation.aspx','https://example.invalid/PaperInformation.aspx'),
                 entry.replace('PaperInformation.aspx','/login'),entry+'<a href="PaperInformation.aspx?paperID=other">Other</a>'):
        calls=responses(monkeypatch,{start:(landing,html)})
        r=fetch_repository(p,tmp_path/'unused.pdf',CFG,[])
        assert not r['success'] and calls==[start]
        if html.startswith('<h1>'):
            assert r['error']=='publisher_verification_required'


def test_diagnostics_preserve_file_response_even_when_an_index_is_throttled():
    from litgraph.download_reason import failure_code
    from litreader.expansion_results import annotate
    metadata={'provider':'scansci-pdf:semantic_scholar','error':'rate_limited',
              'events':[{'status_code':429,'url':'https://api.semanticscholar.org/'}]}
    for code in (503,520,524):
        direct={'provider':'scansci-pdf:indexed_open_copy','error':'repository_http_error',
                'events':[{'status_code':code,'url':'https://university.example/doc?signature=secret'}]}
        row={'status':'failed','attempts':[direct,metadata],'error':'rate_limited','title':TITLE,
             'institution_issue':'browser_connection_required'}
        annotate([row],{}, {})
        assert row['error']=='repository_http_error' and row['source_issue']['http_status']==code
        assert '未连接' in row['source_issue']['message'] and 'secret' not in str(row['source_issue'])
    assert failure_code([metadata])=='rate_limited'
    assert failure_code([metadata,{'provider':'scansci-pdf:repository','error':'timeout'}])=='timeout'
    assert failure_code([metadata,{'provider':'scansci-pdf:openalex_oa','error':'not_found'}])=='no_verified_pdf_available'

def test_rechecked_article_local_attach_uses_selected_doi_not_user_filename(tmp_path,monkeypatch):
    from fastapi.testclient import TestClient
    from litgraph.api import create_app
    from litgraph.service import LiteratureLab
    from litreader.service import ReaderService
    from test_sciencedirect_handoff import content
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    flow=lab.reader.expansion
    pid=PAPER['id']
    lab.store.upsert_paper(PAPER)
    session=flow.create(PAPER['doi'],3,access_review=True)
    state=flow.get(session['id'])
    # Single-DOI creation normally caps the target at 1. Model a larger
    # approved batch so an import must leave the round boundary intact.
    state.update(phase='round_review',execution_status='waiting_user',confirmed_revision=state['revision'],round=2,target_count=3,
                 access_selection={'platform_ids':['ieee']},candidates={pid:{**PAPER,"paper_id":pid,"score":1,
                    "platform_id":"ieee","classification":"direct","sources":[]}},
                 ledger={pid:{"paper_id":pid,"status":"failed","verified_recheck":True,"job_id":"old"}})
    flow.store.put("reader_expansions",state)
    with TestClient(create_app(lab=lab)) as client:
        route="/api/v1/reader/expansions/"+state["id"]
        assert client.get(route).json()["results"][0]["can_attach_pdf"]
        from litgraph import sciencedirect
        launched=[]
        monkeypatch.setattr(sciencedirect,"_launch_regular",lambda url,browser:launched.append((url,browser)) or {"status":"opened"})
        entry=route+"/open-publication"
        request={"expected_revision":state["revision"],"paper_id":pid,"browser":"edge"}
        assert client.post(entry,json=request,headers={"Origin":"https://other.invalid"}).status_code==403
        for change in ({"url":"https://other.invalid"},{"expected_revision":999},{"browser":"unknown"},{"paper_id":"other"}):
            assert client.post(entry,json={**request,**change}).status_code in (404,422)
        assert not launched
        assert client.post(entry,json=request).status_code==200
        assert launched==[("https://doi.org/"+PAPER["doi"],"edge")]
        assert flow.get(state["id"])["phase"]=="round_review"
        def upload(doi):
            return client.post(route+"/manual-pdf",data={'paper_id':pid,'expected_revision':state['revision']},
                               files={'file':("copy.pdf",content(doi,TITLE),"application/pdf")})
        assert upload("10.1234/different").status_code==422
        assert not lab.primary_file(pid)
        for _ in range(2):
            r=upload(PAPER["doi"])
            assert r.status_code==200,r.text
            assert r.json()['counts']['success']==1 and r.json()["phase"]=="round_review"
        assert flow.get(state["id"])["round"]==2
        assert client.post(entry,json=request).status_code==422
        assert len(launched)==1

@pytest.mark.parametrize("mode",["same","other","gate","explicit","url_handler","external","postback"])
def test_reader_link_is_not_a_pdf_and_binds_to_selected_work(tmp_path,monkeypatch,mode):
    from litreader.expansion_results import annotate
    doi="10.5220/0001234500000123"
    p={**PAPER,'doi':doi,'year':2025,"_repair":{"blocked_hosts":[]}}
    start="https://doi.org/"+doi
    root="https://www.scitepress.org/"
    landing=root+"Link.aspx?doi="+doi
    link=root+"publishedPapers/2025/12345/pdf/index.html"
    html=META+"<p>DOI "+doi+"</p>"
    edition="<h1>"+TITLE+"</h1><p>Jie Pan, Jingwei Huang</p>"
    if mode=="other":
        edition=edition.replace(TITLE,"Completely different work")
    elif mode=="gate":
        edition="<title>Verify you are human</title>"+edition
    elif mode=="explicit":
        html+='<a href="'+link+'?visitor=private">Read</a>'
    elif mode=="external":
        html+='<a href="https://invalid.example/reader.html">Read</a>'
        edition=403
    elif mode=="url_handler":
        html+='<button onclick="window.open(\''+link+'\')">Read</button>'
    elif mode=="postback":
        html+='<a href="javascript:__doPostBack(\'file\',\'\')">Read PDF</a>'
        edition=503
    calls=responses(monkeypatch,{start:(landing,html),link:(link,edition)})
    target=tmp_path/"unused.pdf"
    result=fetch_repository(p,target,CFG,[])
    assert not result["success"] and not target.exists()
    assert calls==([start] if mode in {"explicit","url_handler"} else [start,link])
    output={**p,"paper_id":p["id"],"status":"failed","attempts":[{"provider":"scansci-pdf:repository",**result}]}
    annotate([output],{}, {})
    assert output.get("online_reader")== (link if mode in {"same","explicit","url_handler"} else None)
    assert "visitor" not in str(result) and not output.get("pdf_url") and output["status"]=="failed"

@pytest.mark.parametrize("doi",["10.2139/ssrn.121245","10.5220/0000005000010023"])
def test_resolver_mislabelled_as_pdf_is_not_requested_twice(tmp_path,monkeypatch,doi):
    url='https://doi.org/'+doi
    p={**PAPER,"id":"doi:"+doi,"doi":doi,"urls":{"pdf":url,"landing":url}}
    a=DownloadAdapter(tmp_path/"state",{"download":{"sources":["repository","openalex_oa","direct_url"]}})
    calls=[]
    def worker(paper,source,out,**opts):
        calls.append(source)
        if source=="openalex_oa":
            assert url in paper["_attempted_pdf_urls"]
        return {"success":False,"error":"not_found"}
    monkeypatch.setattr(a,"_worker",worker)
    a.download(p,tmp_path/"downloads",repair={"record_timeout":True})
    assert calls==["repository","openalex_oa"]
    a.settings["sources"]=["direct_url"]
    calls.clear()
    a.download(p,tmp_path/"downloads",repair={})
    assert calls==["direct_url"]
