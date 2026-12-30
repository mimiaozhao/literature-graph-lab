"""Offline repository fixtures. No private library or remote service is needed."""
import hashlib
from pathlib import Path

import pymupdf
import pytest
import requests
from fastapi.testclient import TestClient

from litgraph.api import create_app
from litgraph.downloads import DownloadAdapter, validate_pdf
from litgraph.repository_download import eprint_record_url, fetch_repository, parse_record
from litgraph.service import LiteratureLab
from litreader.service import ReaderService

HOST = "https://etheses.whiterose.ac.uk"
RECORD = HOST + "/id/eprint/13667/"
FILE = RECORD + "1/HBASHAR_Thesis_FinalCopy26072016.pdf"
OLD = FILE.replace("/id/eprint/", "/")
TITLE = "Meta-Modelling of Intensive Computational Models"
PAPER = {"id":"openalex:W2549705556", "ids":{"openalex":"W2549705556"},
         "doi":None, "title":TITLE, "authors":["Hasanain Bashar"], "year":2016,
         "type":"dissertation", "urls":{"landing":OLD.replace("https:", "http:"), "pdf":OLD}}
HTML = f"""
<html><head>
<meta name="eprints.eprintid" content="13667">
<meta name="eprints.type" content="thesis">
<meta name="eprints.creators_name" content="Bashar, Hasanain">
<meta name="eprints.title" content="{TITLE}">
<meta name="eprints.date" content="2016-02-01">
<meta name="eprints.institution" content="University of Sheffield">
<meta name="DC.identifier" content="{FILE}">
</head><body>
<a href="1/HBASHAR_Thesis_FinalCopy26072016.pdf">CLICK TO DOWNLOAD</a>
<a href="/id/eprint/98765/1/other.pdf">related</a>
<a href="2/appendix.pdf">Appendix</a>
<a href="https://external.invalid/file.pdf">external</a>
</body></html>
"""


def sample_pdf(*, author="H. A. Bashar", title=TITLE, year="2016", extra="", pages=3):
    with pymupdf.open() as doc:
        cover = doc.new_page()
        cover.insert_text((50, 90), "\n".join([author, title.replace(" Models", "\nModels"),
                          "A thesis submitted for the degree of Doctor of Philosophy", "February "+year, extra]))
        for n in range(pages - 1):
            doc.new_page().insert_text((50, 90), f"Example text from synthetic page {n+2}.")
        return doc.tobytes()


def mock_worker(monkeypatch, responses):
    calls = []
    def get(session, url, **kwargs):
        assert kwargs["stream"] and not session.trust_env
        calls.append(url)
        response = requests.Response()
        value = responses[url]
        response.status_code = value if isinstance(value, int) else 200
        response.url = url
        response._content = b"" if isinstance(value, int) else value.encode() if isinstance(value, str) else value
        response._content_consumed = True
        response.headers["content-type"] = "text/html" if isinstance(value, str) else "application/pdf"
        return response
    monkeypatch.setattr(requests.Session, "get", get)
    def run(self, paper, source, output, **kwargs):
        assert source in {"repository", "repository_record"}
        return fetch_repository(paper, output if source == "repository" else None,
                                {"read_timeout": 10, "max_pdf_bytes": 1000000}, [])
    monkeypatch.setattr(DownloadAdapter, "_worker", run)
    return calls


def simulated_browser(lab,calls,files):
    # Isolated Windows Downloads fixture. No real publisher, profile or personal folder.
    dest=lab.root/'下载 目录'
    dest.mkdir(exist_ok=True)
    lab.regular_inbox.directory=lambda browser:dest
    def launch(url,browser):
        assert browser=='default'
        calls.append(url)
        (dest/f'fixture-{len(calls)}.pdf').write_bytes(files[url])
    lab.regular_inbox.launch=launch


def test_legacy_eprint_file_is_bound_to_one_repository_record():
    for url in (RECORD, RECORD.rstrip("/"), FILE, OLD, HOST + "/13667/", OLD.replace("https:", "http:")):
        assert eprint_record_url(url) == RECORD
    for url in ("file:///id/eprint/13667/", "https://user:password@example.org/id/eprint/13667/",
                "https://other.example/13667/1/file.pdf", HOST + ":8443/id/eprint/13667/"):
        assert not eprint_record_url(url)
    metadata = parse_record(HTML, RECORD)
    assert metadata["urls"] == {"landing":RECORD, "pdf":FILE}
    assert metadata["authors"] == PAPER["authors"] and metadata["year"] == 2016
    with pytest.raises(ValueError, match="record_mismatch"):
        parse_record(HTML.replace('content="13667"', 'content="13668"'), RECORD)
    with pytest.raises(ValueError, match="multiple_files"):
        parse_record(HTML+'<a href="3/revised.pdf">Revised thesis</a>', RECORD)


def test_normal_entry_and_reuse_legacy_record_without_new_paper(tmp_path, monkeypatch):
    pdf = sample_pdf()
    calls = mock_worker(monkeypatch, {RECORD:HTML, FILE:pdf})
    lab = LiteratureLab(tmp_path)
    lab._reader = ReaderService(lab, start_worker=False)
    lab.store.upsert_paper(PAPER)
    simulated_browser(lab,calls,{FILE:pdf})
    with TestClient(create_app(lab=lab)) as api:
        matched = api.post("/api/v1/papers/resolve", json={"identifier":RECORD}).json()
        assert matched["paper"]["id"] == PAPER["id"] and not calls
        body = {"paper_ids":[PAPER["id"]],"enqueue_reading":False}
        job = api.post("/api/v1/downloads", json=body).json()
        done = lab.wait(job["id"], timeout=10)
        row = done["result"]["results"][0]
        assert row["status"] == "success" and row["identity_status"] == "verified"
        assert row["page_count"] == 3 and row["source_url"] == FILE
        assert row["identity_evidence"]["kind"] == "repository_cover"
        assert row["identity_evidence"]["verified_sha256"] == hashlib.sha256(pdf).hexdigest()
        assert api.get("/api/v1/files/"+row["file_id"]).content == pdf
        assert calls == [RECORD,FILE]
        assert not lab.reading.list()
        assert not lab.paper(PAPER["id"]).get("doi")
        assert lab.reader.selection_preview([PAPER["id"]])["eligible"] == [PAPER["id"]]


def test_paste_page_in_empty_library_and_resolve_metadata(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:HTML, FILE:sample_pdf()})
    lab = LiteratureLab(tmp_path)
    try:
        simulated_browser(lab,calls,{FILE:sample_pdf()})
        p = lab.resolve(RECORD)["paper"]
        assert p["type"] == "dissertation" and p["title"] == TITLE and p["urls"]["pdf"] == FILE
        assert lab.resolve(OLD)["paper"]["id"] == p["id"]
        assert calls == [RECORD]
        result = lab.download([p["id"]], enqueue_reading=False, wait=True)
        assert result["result"]["downloaded"] == 1
        assert lab.primary_file(p["id"])["identity_status"] == "verified"
    finally:
        lab.close()


@pytest.mark.parametrize("change,reason", [
    ({"author":"A. J. Brown"}, "repository_author_mismatch"),
    ({"title":"A different PhD topic"}, "title_mismatch"),
    ({"year":"2015"}, "repository_year_mismatch"),
    ({"extra":"doi:10.5555/wrong"}, "repository_doi_conflict"),
    ({"pages":1}, "suspicious_pdf"),
])
def test_foreign_or_incomplete_cover_never_enters_verified_cache(tmp_path, monkeypatch, change, reason):
    mock_worker(monkeypatch, {RECORD:HTML, FILE:sample_pdf(**change)})
    adapter = DownloadAdapter(tmp_path/"state")
    result = adapter.download(PAPER, tmp_path/"downloads")
    assert result["error"] == reason
    assert result["identity_status"] != "verified"
    assert Path(result["path"]).parent.name == ".unverified"
    assert not adapter._cache_index()


@pytest.mark.parametrize("body,reason", [
    (403,"source_access_blocked"), (429,"rate_limited"), (404,"repository_http_error"),
    (b"%PDF-1.4\nincomplete", "partial_download"), ("<html>Sign in</html>", "repository_pdf_not_listed"),
])
def test_failures_report_the_actual_stage(tmp_path, monkeypatch, body, reason):
    mock_worker(monkeypatch, {RECORD:HTML, FILE:body})
    adapter = DownloadAdapter(tmp_path/"state", {"download":{"strategy":"campus_then_scihub"}})
    adapter._skill_worker = lambda *a:pytest.fail("A repository result may not be replaced by a title lookup")
    result = adapter.download(PAPER, tmp_path/"downloads")
    assert result["error"] == reason and not result["path"]
    assert not list((tmp_path/"downloads").rglob("*.part"))


def test_repository_conflict_stops_before_reading_unrelated_file(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:HTML.replace(TITLE, "A Different Paper")})
    result = DownloadAdapter(tmp_path/"state").download(PAPER, tmp_path/"out")
    assert result["error"] == "repository_record_mismatch" and calls == [RECORD]


def test_retired_record_uses_only_the_declared_file_in_the_same_deposit(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:404, OLD:sample_pdf()})
    adapter = DownloadAdapter(tmp_path/"state")
    assert adapter.download(PAPER, tmp_path/"downloads")["status"] == "success"
    assert calls == [RECORD, OLD]
    other = {**PAPER, "urls":{"landing":RECORD, "pdf":OLD.replace("13667", "99999")}}
    assert adapter.download(other, tmp_path/"other")["error"] == "repository_http_error"
    assert calls == [RECORD, OLD, RECORD]


def test_declared_openalex_pdf_checks_identity_and_isolates_same_title_cache(tmp_path, monkeypatch):
    url = "https://vtechworks.lib.vt.edu/bitstreams/123/download"
    calls = mock_worker(monkeypatch, {url:sample_pdf()})
    paper = {**PAPER, "urls":{"pdf":url}}
    adapter = DownloadAdapter(tmp_path/"state", {"download":{"sources":["direct_url"]}})
    out = tmp_path/"out"
    row = adapter.download(paper, out)
    assert row["status"] == "success"
    assert adapter.download(paper, out)["status"] == "cached"
    assert adapter.download({**paper, "authors":["Ana Other"]}, out)["error"] == "repository_author_mismatch"
    assert calls == [url,url]
    assert not validate_pdf(row["path"], paper)["valid"]
    assert adapter.import_pdf(row["path"],paper,out)["status"] == "identity_unverified"
    locked = DownloadAdapter(tmp_path/"locked", {"download":{"sources":["browser"]}})
    assert locked.download(paper, out)["error"] == "doi_required_for_verified_download"
    assert len(calls) == 2


def test_repository_metadata_alone_does_not_weaken_doi_rules(tmp_path, monkeypatch):
    path = tmp_path/"copy.pdf"
    path.write_bytes(sample_pdf())
    assert not validate_pdf(path,{**PAPER,"doi":"10.1234/other"},
                            repository={"source_url":FILE,"record_url":RECORD})["valid"]
    with pytest.raises(ValueError, match="pdf_not_listed"):
        parse_record(HTML.replace(FILE,"https://example.org/other.pdf").replace("1/HBASHAR_Thesis_FinalCopy26072016.pdf","/id/eprint/123/3/other.pdf"), RECORD)


def test_indexed_landing_only_follows_same_site_metadata(tmp_path, monkeypatch):
    record = "https://repository.example.edu/paper/19"
    pdf = "https://repository.example.edu/bitstreams/9/download"
    html = f"""<head>
      <meta name="citation_title" content="{TITLE}">
      <meta name="citation_author" content="Bashar, Hasanain">
      <meta name="citation_date" content="2016/07/26">
      <meta name="citation_pdf_url" content="/bitstreams/9/download">
      </head>"""
    calls = mock_worker(monkeypatch, {record:html, pdf:sample_pdf()})
    paper = {**PAPER, "urls":{"landing":record}}
    adapter = DownloadAdapter(tmp_path/"state")
    result = adapter.download(paper, tmp_path/"downloads")
    assert result["status"] == "success" and result["source_url"] == pdf
    assert calls == [record,pdf] and result["identity_evidence"]["record"] == record


def test_reject_cross_record_pdf_and_wrong_record_declaration(tmp_path):
    pdf = tmp_path/"copy.pdf"
    pdf.write_bytes(sample_pdf())
    evidence = {"record_url":RECORD, "source_url":FILE.replace("13667", "13668")}
    assert validate_pdf(pdf, PAPER, repository=evidence)["error"] == "repository_record_mismatch"
    evidence["source_url"] = FILE
    different = {**PAPER, "urls":{"landing":RECORD.replace("13667", "13456")}}
    assert validate_pdf(pdf, different, repository=evidence)["error"] == "repository_record_mismatch"


def test_no_partial_when_cancelled_or_oversized(tmp_path, monkeypatch):
    calls = mock_worker(monkeypatch, {RECORD:HTML, FILE:sample_pdf()})
    adapter = DownloadAdapter(tmp_path/"state")
    result = adapter.download(PAPER, tmp_path/"downloads", stop_requested=lambda:True)
    assert result["status"] == "interrupted" and not calls
    output = tmp_path/"test.pdf"
    result = fetch_repository(PAPER, output, {"read_timeout":10,"max_pdf_bytes":200}, [])
    assert result["error"] == "file_too_large"
    assert not output.exists() and not (tmp_path/"test.pdf.part").exists()

@pytest.mark.parametrize("full,line,ok",[
    ("Patrick Kendall","Patrick Roy Kendall",True),
    ("Patrick Alan E. Jones","Patrick Alan Elliot Jones",True),
    ("Patrick Alan E. Jones","Patrick Alan Victor Jones",False),
    ("Patrick Alan Elliot Jones","Patrick Alan Ernest Jones",False),
    ("Paul Kendall","Patrick Roy Kendall",False),
    ("Patrick Kendall","Patrick and Kendall",False),
    ("Patrick Kendall","Patrick Roy Other",False),
    ("Patrick Kendall","Patrick Roy Other and Maria Kendall",False),
    ("Yongsheng Chen","Y. S. Chen1,2 – B. Wu3",True),
    ("Yongsheng Chen","X. S. Chen1,2 – B. Wu3",False),
    ("Gaweł Kuś","G. Kus",True),
    ("Joep de Krijger","J. de Krijger",True),
    ("Joep de Krijger","J. van Krijger",False),
    ("Brian P. Gearing","Brian P Gearing",True),
    ("Chen, Yang","Y. Yang",False),
])
def test_repository_author_variations(full,line,ok):
    from litgraph.repository_download import _author_match
    assert _author_match(full,line) is ok


def test_repository_recheck_stays_bound_to_prior_http_receipt(tmp_path):
    target='https://campus.example.edu/file.pdf'
    page='https://campus.example.edu/item'
    p={**PAPER,"urls":{"landing":page},"authors":["Hasanain Bashar"]}
    staging=tmp_path/'downloads'/'.unverified'
    staging.mkdir(parents=True)
    doc=staging/'original.pdf'
    doc.write_bytes(sample_pdf(author="Hasanain Allen Bashar"))
    events=[{"url":page,"status_code":200,"content_type":"text/html"},
            {"url":target,"status_code":200,"content_type":"application/pdf"}]
    prior={"id":"file-test","paper_id":p["id"],"provider":"repository","source_url":target,
           "status":"identity_unverified","sha256":hashlib.sha256(doc.read_bytes()).hexdigest(),"path":str(doc),
           "attempts":[{"provider":"repository","source_url":target,"events":events}]}
    a=DownloadAdapter(tmp_path/'state')
    for change in ({"record_url":"https://invalid.example/item"},{"source_url":"https://invalid.example/doc.pdf"},
                   {"attempts":[]},{"provider":"user_import"},{"sha256":"1"*64},
                   {"attempts":[{**prior['attempts'][0],"events":events[1:]}]}):
        assert not a.recover_staged(p,tmp_path/'downloads',[{**prior,**change}])
    assert a.recover_staged(p,tmp_path/'downloads',[prior],preview=True)['valid']
    result=a.recover_staged(p,tmp_path/'downloads',[prior])
    assert result["status"]=="success" and result["identity_evidence"]["record"]==page
    assert result["identity_evidence"]["source_url"]==target and doc.is_file()


@pytest.mark.parametrize("case",["ok","changed","corrupt","redirect","wrong_size","other_paper","fresh","forbidden"])
def test_no_doi_resume_revalidates_prior_response_identity(tmp_path,monkeypatch,case):
    from test_public_pdf import Reply
    from litgraph.repository_transfer import Checkpoint
    data=b"%PDF-1.7\n"+b"x"*40000+b"%%EOF\n"
    url="https://repository.example.edu/files/12.pdf"
    p={**PAPER,"urls":{"pdf":url}}
    settings={"state_dir":str(tmp_path/"state"),"read_timeout":5,"max_pdf_bytes":500000,"repository_checkpoints":True}
    calls=[]
    cut=18500
    start=cut-8192
    def get(self,addr,**kwargs):
        assert addr==url
        calls.append(kwargs['headers'])
        if len(calls)==1:
            return Reply(data[:cut],200,headers={"ETag":'"item1"',"Content-Length":str(len(data))},
                         failure=requests.exceptions.ChunkedEncodingError(),url=url)
        if case=="fresh" or case=="other_paper":
            return Reply(data,200,headers={"ETag":'"item2"'},url=url)
        if case=="forbidden":
            return Reply(b"Denied",403,url=url)
        m=len(data)+int(case=="wrong_size")
        header={"Content-Range":f"bytes {start}-{len(data)-1}/{m}","ETag":'"item1"' if case!="changed" else '"item2"'}
        block=data[start:] if case!="corrupt" else b"y"+data[start+1:]
        return Reply(block,206,headers=header,url=url if case!="redirect" else url+'-other')
    monkeypatch.setattr(requests.Session,"get",get)
    dest=tmp_path/'paper.pdf'
    assert not fetch_repository(p,dest,settings,[])["success"]
    assert not dest.exists() and "Range" not in calls[0]
    cp=Checkpoint(settings['state_dir'],p,url,500000)
    assert cp.offset==cut and url not in cp.marker.read_text()
    if case=='other_paper':
        p={**p,'id':'openalex:W111'}
    result=fetch_repository(p,dest,settings,[])
    if case=='other_paper':
        assert 'Range' not in calls[1]
    else:
        assert calls[1]['Range']==f'bytes={start}-' and calls[1]['If-Range']=='"item1"'
    if case in ('ok','fresh','other_paper'):
        assert result['success'] and dest.read_bytes()==data
    else:
        assert not result['success'] and not dest.exists()
    assert len(calls)==2

def test_trailing_doi_resolver_treated_as_annotation_only_with_both_authors():
    from litgraph.repository_download import verify_cover
    p={**PAPER,'type':'article','authors':['Alice James','Beth Evans'],
       'title':TITLE+': https://doi.org/10.1234/deposit1'}
    info={'first_page_text':TITLE+'\nAlice James\nBeth Evans\n2016','doi_candidates':[],'page_count':10}
    r=verify_cover(p,info,FILE,RECORD)
    assert r["valid"] and "second_author" in r["identity_evidence"]["matched"]
    assert 'doi' not in r["identity_evidence"]
    for key,value in [('authors',['Alice James']),('authors',['Alice James','Different Person']),
                      ('title',TITLE+': Different subtitle'),('title',TITLE+': https://example.invalid/10.1234/deposit1')]:
        assert not verify_cover({**p,key:value},info,FILE,RECORD).get('valid')
    assert verify_cover(p,{**info,'doi_candidates':['10.1234/other']},FILE,RECORD)['error']=='repository_doi_conflict'

def test_credential_suffix_is_not_a_second_author():
    from litgraph.repository_download import _author_match
    assert _author_match("Alice Miller","Alice Jane Miller (MSc, BSc)")
    assert not _author_match("Alice Miller","Alice Jane Miller (with Bob Jones)")
    assert not _author_match("Alice Miller","Angela Jane Miller (MSc)")


def test_neurips_record_without_index_id_requires_same_track_public_pdf(tmp_path,monkeypatch):
    from litgraph.repository_download import repository_urls,verify_cover
    identifier="c"*32
    parent="https://proceedings.neurips.cc/paper_files/paper/2020/"
    record=parent+"hash/"+identifier+"-Abstract-Datasets.html"
    pdf=parent+"file/"+identifier+"-Paper-Datasets.pdf"
    p={**PAPER,"id":"source:test","ids":{},"urls":{"landing":record},"type":"conference-paper",
       "year":2020,"authors":["Alex Morgan","Mary Smith"]}
    html=f'<meta name="citation_title" content="{TITLE}"><a href="{pdf}">Paper</a>'
    cover={"first_page_text":TITLE+"\nAlex Morgan, Mary Smith\nNeurIPS 2020","page_count":11,"doi_candidates":[]}
    assert repository_urls(p)==[record]
    assert not repository_urls({**p,"year":2024}) and not repository_urls({**p,"urls":{"landing":record.replace("cc/","cc.invalid/")}})
    assert parse_record(html,record)["urls"]["pdf"]==pdf
    with pytest.raises(ValueError,match="pdf_not_listed"):
        parse_record(html.replace("-Paper-Datasets","-Paper"),record)
    with pytest.raises(ValueError,match="pdf_not_listed"):
        parse_record(html.replace(identifier,"d"*32),record)
    assert verify_cover(p,cover,pdf,record)["valid"]
    assert not verify_cover(p,cover,pdf.replace(identifier,"a"*32),record).get("valid")
    assert not verify_cover(p,{**cover,"first_page_text":cover["first_page_text"].replace("Mary","Fred")},pdf,record).get("valid")
    calls=mock_worker(monkeypatch,{record:html,pdf:sample_pdf(author="Alex Morgan, Mary Smith",year="2020")})
    adapter=DownloadAdapter(tmp_path/"state")
    result=adapter.download(p,tmp_path/"out")
    assert result["status"]=="success" and calls==[record,pdf]


def test_tu_delft_only_official_thesis_record_permitted_without_index():
    from litgraph.repository_download import repository_urls
    url="https://repository.tudelft.nl/record/uuid:1abcdefa-0000-1111-2222-abcdef987654"
    p={**PAPER,"id":"source:thesis","ids":{},"urls":{"landing":url}}
    assert repository_urls(p)==[url]
    assert not repository_urls({**p,"urls":{"landing":url.replace(".nl/",".nl.invalid/")}})
    assert not repository_urls({**p,"urls":{"landing":url.replace("uuid:", "download/")}})

@pytest.mark.parametrize("body",[401,403,407,429,"<title>Verify you are human</title><a href='/data.pdf'>Download</a>"])
def test_repository_terminal_gate_does_not_try_a_second_same_site_link(tmp_path,monkeypatch,body):
    page="https://repository.example.edu/record/123"
    file=page+"/file.pdf"
    p={**PAPER,"urls":{"landing":page,"pdf":file}}
    calls=mock_worker(monkeypatch,{file:body})
    result=fetch_repository(p,tmp_path/'unused.pdf',{"read_timeout":3,"max_pdf_bytes":500000},[])
    assert calls==[file] and not result["success"]
    assert result["error"] in {"source_access_blocked","publisher_verification_required","rate_limited"}


@pytest.mark.parametrize("control",[
    '<link href="/files/paper.pdf" type="application/pdf" rel="alternate">',
    '<a href="/files/paper.pdf">Download PDF</a>',
    '<meta name="bepress_citation_pdf_url" content="/files/paper.pdf">'])
def test_strict_full_text_controls_exclude_sidebar_and_supplement(tmp_path,monkeypatch,control):
    host="https://repository.example.edu"
    page=host+"/record/123"
    p={**PAPER,"urls":{"landing":page}}
    html=f'<meta name="dcterms.title" content="{TITLE}"><meta name="dcterms.creator" content="Bashar, Hasanain">'
    html+='<meta name="dcterms.issued" content="2016"><aside><a href="/other.pdf">Download PDF</a></aside>'
    html+='<a href="https://other.invalid/untrusted.pdf">Download</a><a href="/files/supplement.pdf">Download PDF</a>'
    calls=mock_worker(monkeypatch,{page:html+control,host+"/files/paper.pdf":sample_pdf()})
    r=fetch_repository(p,tmp_path/'paper.pdf',{"read_timeout":3,"max_pdf_bytes":500000},[])
    assert r["success"] and calls==[page,host+"/files/paper.pdf"]

def test_missing_repository_byline_still_needs_exact_thesis_author(tmp_path,monkeypatch):
    key="uuid:1abcdefa-0000-1111-2222-abcdef987654"
    url="https://repository.tudelft.nl/record/"+key
    pdf="https://repository.tudelft.nl/file/fictional.pdf"
    p={**PAPER,"urls":{"landing":url}}
    html=(f'<meta name="citation_title" content="{TITLE}"><meta name="citation_author" content="None, None">'
          f'<meta name="citation_publication_date" content="2016"><meta name="citation_pdf_url" content="{pdf}">')
    from litgraph.repository_download import _check_record, _author_match,verify_cover
    for link in (url,"https://resolver.tudelft.nl/"+key):
        _check_record({**p,"urls":{"landing":link}},parse_record(html,url))
    for other in (html.replace("None, None","Smith, Bob"),html.replace("2016","2014"),html.replace(pdf,"https://other.example/file.pdf")):
        with pytest.raises(ValueError):
            _check_record(p,parse_record(other,url))
    with pytest.raises(ValueError):
        _check_record(p,parse_record(html,url.replace("1abc","2abc")))
    assert _author_match('Jilu Liu','Ji-Lu Liu') and not _author_match('Jilu Liu','Ji-Lu Lin')
    assert _author_match('P.J. van Linden','Peter Jacob van Linden')
    assert not _author_match('P.J. van Linden','Peter Allan van Linden')
    calls=mock_worker(monkeypatch,{url:html,pdf:sample_pdf(author="Wrong Person")})
    adapter=DownloadAdapter(tmp_path/'state')
    result=adapter.download(p,tmp_path/'out')
    assert calls==[url,pdf] and result["error"]=="repository_author_mismatch"


def test_abstract_book_never_counts_as_individual_conference_paper():
    from litgraph.repository_download import verify_cover
    info={'first_page_text':'Conference proceedings\nBook of Abstracts\n'+TITLE+'\nHasanain Bashar\n2016',
          'page_count':99,'doi_candidates':[]}
    assert verify_cover({**PAPER,"type":"conference-paper"},info,FILE,RECORD)['error']=='abstract_collection'

@pytest.mark.parametrize("mode",["correct","wrong","wrong_title","no_author","references","year","other_record"])
def test_delft_two_title_pages_require_same_work_and_degree(tmp_path,mode):
    key="uuid:1abcdefa-0000-1111-2222-abcdef987654"
    link="https://repository.tudelft.nl/record/"+key
    pdf="https://repository.tudelft.nl/file/File_1abcdefa-0000-1111-2222-abcdef987654"
    p={**PAPER,"urls":{"landing":link},"authors":["P.J. van Linden"]}
    cover='Delft University of Technology\n'+' '.join(TITLE.upper())+'\nP.J. van Linden'
    path=tmp_path/'delft.pdf'
    with pymupdf.open() as doc:
        doc.new_page().insert_text((30,60),cover,fontsize=8)
        doc.new_page()
        text=cover+'\nMaster of Science\nThesis committee\n2016'
        if mode=='wrong_title':text=text.replace('M E T A','O T H E R')
        if mode=='no_author':text=text.replace('P.J. van Linden','Other Author')
        if mode=='references':text='References\n'+text
        if mode=='year':text=text.replace('2016','2024')
        doc.new_page().insert_text((30,70),text,fontsize=8)
        for _ in range(11):doc.new_page()
        doc.save(path)
    if mode=='wrong':pdf="https://example.invalid/file.pdf"
    if mode=='other_record':link=link.replace('1abc','2abc')
    r=validate_pdf(path,p,repository={'source_url':pdf,'record_url':link})
    assert r['valid']==(mode=='correct')
    if r['valid']:assert r['identity_evidence']['pages']==[1,3]


@pytest.mark.parametrize("header,ok",[
    ("University of Test\nMaster’s in Bioengineering\nSupervisor: Name",True),
    ("Universit`A di Test\nMaster's degree in mathematics\nSupervisor:",True),
    ("Master's degree in mathematics",False),
    ("University of Test\nMaster's in Physics\nSupervisor: Name\nResearch Proposal",False),
    ("DOKTOR-INGENIEUR",True)])
def test_thesis_declaration_needs_corroboration(header,ok):
    from litgraph.repository_download import verify_cover
    info={'first_page_text':TITLE+'\nHasanain Bashar\n2016\n'+header,'page_count':77,'doi_candidates':[]}
    assert bool(verify_cover(PAPER,info,FILE,RECORD).get('valid'))==ok


def test_only_completed_resumption_satisfies_old_repository_receipt(tmp_path):
    from litgraph.archive_check import repository_receipt
    path=tmp_path/'bytes.pdf';path.write_bytes(b'X'*20000)
    p={**PAPER,"urls":{"pdf":"https://papers.example/official.pdf"}}
    link=p["urls"]["pdf"]
    events=[{"url":link,"status_code":206,"content_type":"application/pdf"}]
    r={"paper_id":p["id"],"provider":"repository","status":"identity_unverified","source_url":link,
       "record_url":link,"path":str(path),"attempts":[{"provider":"repository","source_url":link,"events":events}]}
    assert not repository_receipt(p,r)
    events.append({'repository_lookup':'repository_resume','offset':12345,'total':20001})
    assert not repository_receipt(p,r)
    events[-1]['total']=20000
    assert repository_receipt(p,r)['record_url']==link
    events[-1]['offset']=20000
    assert not repository_receipt(p,r)
