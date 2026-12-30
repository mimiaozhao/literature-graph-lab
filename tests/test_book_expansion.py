"""Books, chapters and theses in the normal expansion and download paths."""
import json
from pathlib import Path
import time
from urllib.parse import quote

import pymupdf
import pytest
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator

from litgraph.api import create_app
from litgraph.books import book_isbns, isbn13, isbns, work_kind
from litgraph.downloads import DownloadAdapter, validate_pdf
from litgraph.providers import ProviderClient, _paper
from litgraph.service import LiteratureLab
from litgraph.zotero_import import mapped_paper
from litreader.expansion import ExpansionService
from litreader.expansion_models import ScreeningResult
from litreader.service import ReaderService
from litreader.structured_output import screen_wire_schema
from test_repository_download import RECORD, FILE, HTML, sample_pdf, mock_worker, simulated_browser

ISBN = "9781003218654"
TITLE = "Applied Methods for Structural Mechanics"
DOI = "10.5555/mechanics"
CHAPTER = "Theory of Cellular Materials"
BOOK = {"title":TITLE, "id":"doi:"+DOI, "doi":DOI, "type":"monograph",
        "authors":["Alice Miller"], "year":2022, "edition":"1", "isbns":[ISBN],
        "urls":{"landing":"https://press.example/books/mechanics"}}
CROSSREF = {"title":[TITLE],"DOI":DOI,"type":"monograph","published":{"date-parts":[[2022]]},
            "author":[{"given":"Alice","family":"Miller"}],"ISBN":["978-1-003-21865-4"],
            "edition-number":"1","publisher":"Example Press","resource":{"primary":{"URL":BOOK["urls"]["landing"]}}}


def volume(doi=DOI, number=ISBN, edition="First", last=12, text="", pages=16):
    with pymupdf.open() as doc:
        for _ in range(4):
            doc.new_page()
        doc[2].insert_text((40,80), TITLE+"\nA. Miller\n"+text)
        copyright_page = f"{edition} edition published 2022\nISBN: {number}"
        if doi:
            copyright_page += f"\nDOI: {doi}"
        doc.new_page().insert_text((40,80), copyright_page)
        doc.new_page().insert_text((40,80),f"Contents\nChapter 1 .... 1\nChapter 2 .... 5\nIndex .... {last}")
        for i in range(pages - 6):
            doc.new_page().insert_textbox((40,80,450,730),"This is synthetic text to test the presence of the main body. "*4)
        return doc.tobytes()


def test_isbn_and_publication_types():
    assert isbn13("ISBN-10: 0-306-40615-2") == "9780306406157"
    assert isbn13("ISBN 978-1-003-21865-4") == ISBN
    assert not isbn13("9781003218653")
    assert isbns("0-306-40615-2, 9780306406157, 978-1-003-21865-4 (epub)") == ["9780306406157",ISBN]
    assert work_kind({"type":"book-review"}) == "other"
    assert work_kind({"type":"bookSection"}) == "chapter"
    assert work_kind({"type":"edited-book"}) == "book"
    assert work_kind({"type":"thesis"}) == "thesis"
    assert work_kind({"type":"Monograph"}) == "book"
    assert book_isbns({"type":"book","doi":"10.1007/978-3-030-72192-3"}) == ["9783030721923"]
    assert not book_isbns({"type":"book-chapter","doi":"10.1007/978-3-030-72192-3_1"})


def test_chinese_imprint_author_and_edition():
    from litgraph.book_identity import _edition
    from litgraph.repository_download import _author_match
    assert _edition("工程力学 第二版") == _edition("第 2 版") == 2
    assert _author_match("李明", "工程力学\n李 明 主编\n出版社")
    assert _author_match("李明", "李明著")
    assert not _author_match("李明", "张李明 著")
    assert not _author_match("李明", "李明远 著")


def test_book_platform_is_separate_from_journal_login():
    from litreader.platform_access import PLATFORMS, classify, login_entry
    for url, platform in [(RECORD, "white_rose"),
                          ("https://www.taylorfrancis.com/books/9781003218654", "taylor_francis_books")]:
        assert classify({"urls":{"landing":url}}) == (platform, "published_url")
        assert not login_entry(PLATFORMS[platform], {})["login_url"]
    assert classify({"doi":"10.1201/9781003218654-3"}) == ("taylor_francis_books", "doi_prefix")
    assert classify({"doi":"10.1080/example"}) == ("taylor_francis", "doi_prefix")


def test_crossref_and_zotero_preserve_edition_without_collapsing_chapters(tmp_path):
    book = _paper(CROSSREF, "crossref")
    assert (book["publisher"],book["edition"],book["isbns"]) == ("Example Press","1",[ISBN])
    assert book["urls"]["landing"] == BOOK["urls"]["landing"]
    chapter = _paper({**CROSSREF,"DOI":DOI+"-1","type":"book-chapter",
                      "container-title":[TITLE],"title":[CHAPTER]},"crossref")
    assert chapter["book_title"] == TITLE
    zotero = mapped_paper({"key":"BOOK0001","itemType":"book","title":TITLE,
                           "ISBN":ISBN,"publisher":"Example Press","edition":"1"}, "zotero:personal")
    lab = LiteratureLab(tmp_path)
    try:
        first = lab.store.upsert_paper(book)
        assert lab.store.upsert_paper(zotero)["id"] == first["id"]
        second = lab.store.upsert_paper(chapter)
        third = lab.store.upsert_paper({**chapter,"id":"doi:"+DOI+"-2","doi":DOI+"-2","ids":{"doi":DOI+"-2"}})
        edition = {**BOOK,"id":"book-edition-2","doi":"","isbns":["9780306406157"],"edition":"2"}
        fourth = lab.store.upsert_paper(edition)
        assert len({row["id"] for row in (first,second,third,fourth)}) == 4
    finally:
        lab.close()


@pytest.mark.parametrize("kwargs, expected", [
    ({"text":"Sample chapter"}, "book_preview"),
    ({"last":432}, "book_incomplete"),
    ({"doi":"10.5555/different"}, "doi_mismatch"),
    ({"number":"9780306406157"}, "book_isbn_mismatch"),
    ({"edition":"Third"}, "book_edition_mismatch"),
    ({"pages":6}, "book_preview"),
])
def test_wrong_or_incomplete_books_are_not_credited(tmp_path,kwargs,expected):
    path=tmp_path/"book.pdf"
    path.write_bytes(volume(**kwargs))
    check=validate_pdf(path,BOOK)
    assert check["error"]==expected and not check["valid"]


def test_book_on_late_copyright_page_and_isbn_only(tmp_path):
    path=tmp_path/"book.pdf"
    path.write_bytes(volume())
    check=validate_pdf(path,BOOK)
    assert check["valid"] and check["identity_evidence"]["pages"]==[3,5]
    assert check["identity_evidence"]["kind"]=="book_doi"
    assert not validate_pdf(path,BOOK, source_url="https://example.org/toc/book.pdf")["valid"]
    path.write_bytes(volume(doi=""))
    book={**BOOK,"id":"isbn:"+ISBN,"doi":None}
    result=validate_pdf(path,book)
    assert result["valid"] and result["identity_evidence"]["kind"]=="book_isbn"
    assert not validate_pdf(path,{**book,"authors":["James Doe"]})["valid"]
    assert not validate_pdf(path,{**book,"isbns":[]})["valid"]


def test_chapter_requires_own_identity(tmp_path):
    path=tmp_path/"part.pdf"
    chapter={**BOOK,"type":"book-chapter","title":CHAPTER,"doi":DOI+"-4","book_title":TITLE}
    path.write_bytes(volume())
    assert not validate_pdf(path,chapter)["valid"]
    def write(doi):
        with pymupdf.open() as doc:
            doc.new_page().insert_text((30,50),f"Chapter 4\n{CHAPTER}\nAlice Miller\nDOI: {doi}\nISBN: {ISBN}")
            doc.new_page().insert_text((30,50),"Text of this section.")
            doc.save(path)
    write(DOI)
    assert not validate_pdf(path,chapter)["valid"]
    write(DOI+"-4")
    assert validate_pdf(path,chapter)["identity_evidence"]["kind"]=="chapter_doi"
    assert not validate_pdf(path,{**BOOK,"title":CHAPTER})["valid"]


def test_chapter_from_local_volume_uses_only_exact_verified_pages(service,monkeypatch,tmp_path):
    lab,api=service
    parent=lab.store.upsert_paper(BOOK)
    path=tmp_path/"volume.pdf"
    with pymupdf.open(stream=volume(),filetype="pdf") as doc:
        doc[10].insert_text((40,40),f"Chapter 2 {CHAPTER}\nDOI: {DOI}-2")
        doc.set_toc([[1,"Chapter 1 Background",7], [1,"Chapter 2 "+CHAPTER,11],
                     [2,"2.1 Detail",12], [1,"Index",15]])
        doc.set_page_labels([{"startpage":0,"style":"r","firstpagenum":1},
                             {"startpage":6,"style":"D","firstpagenum":1}])
        doc.save(path)
    record=lab.import_pdf(path,parent["id"])
    assert record["status"]=="success"
    chapter=lab.store.upsert_paper({**BOOK,"id":"doi:"+DOI+"-2","type":"book-chapter",
                                    "title":CHAPTER,"doi":DOI+"-2","book_title":TITLE,"pages":"5–8"})
    for wrong in ({"pages":"5-9"},{"pages":"6-9"},{"doi":DOI},{"doi":""},{"title":"Chapter 1 Background"},
                  {"book_title":"Different book"},{"isbns":["9780306406157"]}):
        assert lab._chapter_from_library({**chapter,**wrong}) is None
    monkeypatch.setattr(lab.downloader,"download",lambda *a,**kw:pytest.fail("must reuse local volume"))
    result=lab.download(chapter["id"],wait=True,enqueue_reading=False)["result"]["results"][0]
    assert result["provider"]=="local_book" and not result["attempts"]
    assert result["page_count"]==4 and result["path"]!=record["path"]
    proof=result["identity_evidence"]["parent_book"]
    assert proof=={"pdf_start":11,"pdf_end":14,"printed_start":5,"printed_end":8,
                   "paper_id":parent["id"],"file_id":record["id"],"sha256":record["sha256"],"isbn":ISBN}
    row=lab.reader.expansion.public_results({chapter["id"]:result})[0]
    assert row["parent_pdf_url"].endswith(record["id"]+"#page=11")
    with pymupdf.open(result["path"]) as part, pymupdf.open(path) as source:
        assert [p.get_label() for p in part]==["5","6","7","8"]
        assert all(p.get_text()==source[10+i].get_text() for i,p in enumerate(part))
    assert api.get(row["parent_pdf_url"]).content==path.read_bytes()
    assert lab.download(chapter["id"],wait=True,enqueue_reading=False)["result"]["results"][0]["status"]=="cached"
    assert not lab.reading.list()
    Path(record["path"]).write_bytes(b"modified in test")
    assert lab._chapter_from_library(chapter) is None
    assert "parent_pdf_url" not in lab.reader.expansion.public_results({chapter["id"]:result})[0]


def test_book_preview_source_is_skipped_before_network(tmp_path, monkeypatch):
    adapter=DownloadAdapter(tmp_path/"worker",{"download":{"sources":["direct_url"]}})
    monkeypatch.setattr(adapter, "_worker",lambda *a,**kw:pytest.fail("preview submitted"))
    p={**BOOK,"urls":{"pdf":"https://api.taylorfrancis.com/content/books/mono/download?type=googlepdf"}}
    result=adapter.download(p,tmp_path/"downloads")
    assert result["error"]=="book_preview" and not adapter._cache_index()


def test_isbn_lookup_scopes_each_source_and_checks_matching_identifier(tmp_path,monkeypatch):
    providers=ProviderClient(tmp_path)
    calls=[]
    def response(source,endpoint,params):
        calls.append(params)
        if source=="crossref":
            return {"message":{"items":[CROSSREF,{**CROSSREF,"type":"book-chapter"},
                                       {**CROSSREF,"ISBN":["9780306406157"]}]}}
        if source=="openalex":
            return {"results":[{"id":"W1","title":TITLE,"type":"book"}]}
        return {"data":[{"paperId":"s1","title":TITLE,"publicationTypes":["Book"]}]}
    monkeypatch.setattr(providers,"_request",response)
    r=providers.resolve("ISBN: 9781003218654")
    assert r["status"]=="resolved" and r["paper"]["title"]==TITLE
    assert "isbn:"+ISBN in calls[-1]["filter"] and "type:monograph" in calls[-1]["filter"]
    assert providers.search_topic_page("mechanics","openalex",document_scope="book")["candidates"]
    assert "type:book" in calls[-1]["filter"]
    assert providers.search_topic_page("mechanics","semantic_scholar",document_scope="book")["candidates"]
    assert calls[-1]["publicationTypes"]=="Book"


def test_catalog_only_screen_is_limited_to_long_form_records():
    row={**BOOK,"paper_id":BOOK["id"],"abstract":"","catalog_only":True}
    inputs={"candidates":[row]}
    decision={"classification":"direct","reason":"书名明确匹配主题","matched_conditions":[],"metadata_quotes":["title"]}
    schema=screen_wire_schema(ScreeningResult.model_json_schema(),inputs,"expansion_screen")
    assert not list(Draft202012Validator(schema).iter_errors({"decisions":{row["paper_id"]:decision}}))
    task={"stage":"expansion_screen","inputs":inputs}
    actual={**decision,"paper_id":row["paper_id"],"metadata_quotes":[TITLE]}
    result={"decisions":[actual]}
    assert ExpansionService.validate_task(None,task,result)==result
    with pytest.raises(ValueError,match="TITLE_REQUIRED"):
        ExpansionService.validate_task(None,task,{"decisions":[{**actual,"metadata_quotes":["Applied"]}]})
    row["type"]="article"
    with pytest.raises(ValueError,match="ABSTRACT_REQUIRED"):
        ExpansionService.validate_task(None,task,result)


@pytest.fixture
def service(tmp_path):
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    with TestClient(create_app(lab=lab)) as client:
        yield lab,client


def test_isbn_expansion_full_path_and_existing_record(service,monkeypatch):
    lab,client=service
    flow=lab.reader.expansion
    requests=[]
    def source(provider,endpoint,params):
        requests.append((provider,params))
        return {"message":{"items":[CROSSREF]}}
    monkeypatch.setattr(flow.providers,"_request",source)
    monkeypatch.setattr(flow,"generate",lambda *a:pytest.fail("No model needed for ISBN"))
    url=BOOK["urls"]["landing"]
    pdf="https://cdn.example/book.pdf"
    landing=f'<meta name="citation_pdf_url" content="{pdf}"><meta name="citation_doi" content="{DOI}"><meta name="citation_title" content="{TITLE}">'
    calls=mock_worker(monkeypatch,{url:landing,pdf:volume()})
    simulated_browser(lab,calls,{pdf:volume()})
    route="/api/v1/reader/expansions"
    bad=client.post(route,json={"prompt":"ISBN 9781003218653"})
    assert bad.status_code==422
    for i in range(2):
        initial=client.post(route,json={"prompt":"ISBN "+ISBN,"target_count":20,"request_id":str(i)}).json()
        assert initial["phase"]=="strategy_review" and initial["strategy"]["document_scope"]=="book"
        assert initial["target_count"]==1 and len(calls)==2*i
        sid=initial["id"]
        detail=route+"/"+sid
        client.post(detail+"/confirm",json={"expected_revision":initial["revision"]}).raise_for_status()
        for _ in range(10):
            current=flow.get(sid)
            if current["phase"]=="access_review":break
            flow.step(current)
        s=client.get(detail+"?kind=book").json()
        assert s["phase"]=="access_review" and s["filtered_total"]==1 and s["kind_counts"]=={"book":1}
        assert client.get(detail+"?kind=chapter").json()["filtered_total"]==0
        assert all(provider=="crossref" and "isbn:"+ISBN in args["filter"] for provider,args in requests)
        select={"expected_revision":s["revision"],"access_snapshot":s["access_snapshot"],
                "platform_ids":[s["platforms"][0]["id"]],"request_id":"choose"}
        client.post(detail+"/platforms/select",json=select).raise_for_status()
        for _ in range(120):
            s=flow.get(sid)
            if s["phase"] in ("completed","round_review"):break
            flow.step(s)
            time.sleep(.01)
        output=client.get(detail).json()
        assert output["counts"]["existing" if i else "success"]==1,output["results"]
        assert output["results"][0]["work_kind"]=="book"
        assert not lab.reading.list()
    assert calls==[url,pdf]


def test_legacy_catalog_selection_is_explicit_scoped_and_ends_at_original_boundary(service,monkeypatch):
    lab,api=service
    flow=lab.reader.expansion
    data=lab.store.upsert_paper(BOOK)
    sid=flow.create("ISBN "+ISBN,access_review=True)["id"]
    s=flow.get(sid)
    # An older, mixed-topic session has no type, ISBN or author on the candidate itself.
    s["strategy"].pop("document_scope")
    s["strategy"]["queries"][0]["query_en"]="structural mechanics"
    row=dict(paper_id=data["id"],title=TITLE,doi=DOI,year=2022,classification="uncertain",
             abstract="",sources=[],score=1,platform_id="unknown")
    other=lab.store.upsert_paper({"id":"openalex:W99","type":"book","authors":["A Miller"],"title":"Unselected book","year":2022})
    excluded={**row,"paper_id":other["id"],"title":other["title"],"doi":None,"platform_id":"nature"}
    s.update(phase="round_review",execution_status="waiting_user",target_count=5,confirmed_revision=1,
             candidates={data["id"]:row,other["id"]:excluded},access_selection={"platform_ids":["unknown"]})
    s["limits"]["attempts"]=15
    lab.store.put("reader_expansions",s)
    base="/api/v1/reader/expansions/"+sid
    loaded=api.get(base+"?kind=book&limit=1").json()
    assert loaded["filtered_total"]==2 and loaded["candidates"][0]["isbns"]==[ISBN]
    assert loaded["candidates"][0]["catalog_download_available"]
    assert "catalog_download_available" not in api.get(base+"?kind=book&offset=1").json()["candidates"][0]
    assert not lab.jobs() and "work_kind" not in flow.get(sid)["candidates"][data["id"]]
    action=base+"/catalog-downloads"
    request={"expected_revision":s["revision"],"paper_ids":[data["id"]],"request_id":"attempt-1"}
    assert api.post(action,json={**request,"paper_ids":[other["id"]]}).status_code==422
    calls=mock_worker(monkeypatch,{BOOK["urls"]["landing"]:volume()})
    simulated_browser(lab,calls,{BOOK["urls"]["landing"]:volume()})
    assert api.post(action,json=request).status_code==200
    assert api.post(action,json=request).status_code==200
    for _ in range(100):
        s=flow.get(sid)
        if s["phase"]=="round_review":break
        flow.step(s)
        time.sleep(.01)
    assert s["phase"]=="round_review" and s["execution_status"]=="waiting_user"
    assert flow.counts(s)["success"]==1 and calls==[BOOK["urls"]["landing"]]*2
    assert s["candidates"][data["id"]]["classification"]=="uncertain"
    assert len(s["receipts"])==1 and s["used"]["attempts"]==1 and not lab.reading.list()
    assert api.post(action,json=request).json()["counts"]["success"]==1
    assert api.post(action,json={**request,"request_id":"new"}).status_code==422


def test_legacy_chapter_lookup_is_local_until_selected_and_checks_full_title(service,monkeypatch):
    lab,api=service
    flow=lab.reader.expansion
    provider=flow.providers
    full_title=CHAPTER+": Engineering methods"
    raw={**CROSSREF,"title":[CHAPTER],"type":"book-chapter","container-title":[TITLE],
         "subtitle":["Engineering methods"],"DOI":DOI+"-1","page":"25-63"}
    paper=lab.store.upsert_paper({"id":"doi:"+raw["DOI"],"doi":raw["DOI"],"title":full_title,
                                  "type":"book-chapter","year":2022,"sources":[{"provider":"crossref"}]})
    pid=paper["id"]
    sid=flow.create("ISBN "+ISBN)["id"]
    state=flow.get(sid)
    state["candidates"]={pid:{"title":full_title,"paper_id":pid,"doi":raw["DOI"],
                              "year":2022,"abstract":"","score":1,"work_kind":"chapter"}}
    lab.store.put("reader_expansions",state)
    key=provider._request_key("crossref","/works/"+quote(raw["DOI"],safe=""),{}, {})
    with provider._db() as db:
        db.execute("INSERT INTO cache VALUES (?,?,?,?,?)",(key,"crossref",json.dumps({"message":raw}),1,2))
    calls=[]
    def request(source,path,params=None):
        calls.append((source,path))
        provider.request_count+=1
        return {"message":raw}
    monkeypatch.setattr(provider,"_request",request)
    candidate=api.get("/api/v1/reader/expansions/"+sid+"?kind=chapter").json()["candidates"][0]
    assert candidate["book_title"]==TITLE and candidate["isbns"]==[ISBN] and candidate["pages"]=="25-63"
    assert not calls and "isbns" not in lab.store.paper(pid)
    assert not provider.cached_book_fields({pid:{**paper,"title":CHAPTER+": other subtitle"}})
    assert not provider.cached_book_fields({pid:{**paper,"isbns":["9780306406157"]}})
    flow.supplement_selected_books(state,[pid])
    updated=lab.store.paper(pid)
    assert updated["title"]==full_title and updated["pages"]=="25-63" and not updated.get("urls")
    assert not calls and not lab.jobs()
    other=lab.store.upsert_paper({**paper,"id":"doi:"+DOI+"-2","doi":DOI+"-2"})
    raw["DOI"]=other["doi"]
    state["limits"]["requests"]=0
    flow.supplement_selected_books(state,[other["id"]])
    assert not calls
    state["limits"]["requests"]=1
    flow.supplement_selected_books(state,[other["id"]])
    assert len(calls)==1 and state["used"]["requests"]==1
    assert lab.store.paper(other["id"])["isbns"]==[ISBN]


def test_title_only_book_screen_is_opt_in_and_checks_exclusions(service,monkeypatch):
    lab,_=service
    flow=lab.reader.expansion
    sid=flow.create("ISBN "+ISBN)["id"]
    state=flow.get(sid)
    state["strategy"]["queries"][0]["query_en"]="mechanics"
    p={**BOOK,"paper_id":BOOK["id"],"abstract":"","sources":[],"score":1}
    state.update(candidates={p["paper_id"]:p},pending_screen=[p["paper_id"]],phase="screening")
    lab.store.put("reader_expansions",state)
    calls=[]
    def screen(s,stage,inputs):
        assert stage=="expansion_screen"
        calls.append(inputs)
        assert inputs["candidates"][0]["catalog_only"]
        return {"decisions":[{"paper_id":p["paper_id"],"classification":"direct",
                              "reason":"仅按题名初筛","matched_conditions":[],"metadata_quotes":[TITLE]}]}
    monkeypatch.setattr(flow,"generate",screen)
    flow.screen(state)
    new=flow.get(sid)["candidates"][p["paper_id"]]
    assert new["screening_basis"]=="catalog" and new["classification"]=="direct"
    state["strategy"]["exclude_terms"]=["Mechanics"]
    flow.screen(state)
    assert flow.get(sid)["candidates"][p["paper_id"]]["classification"]=="irrelevant"
    state["strategy"]["exclude_terms"]=[]
    state["strategy"]["document_scope"]="all"
    flow.screen(state)
    assert flow.get(sid)["candidates"][p["paper_id"]]["classification"]=="uncertain"
    assert len(calls)==1


def test_direct_repository_link_uses_confirmation_and_downloads_once(service,monkeypatch):
    lab,api=service
    flow=lab.reader.expansion
    calls=mock_worker(monkeypatch,{RECORD:HTML,FILE:sample_pdf()})
    simulated_browser(lab,calls,{FILE:sample_pdf()})
    monkeypatch.setattr(flow,"generate",lambda *a:pytest.fail("identifier must not ask model to search"))
    s=api.post("/api/v1/reader/expansions",json={"prompt":RECORD,"document_scope":"thesis","access_review":False}).json()
    assert not calls and s["phase"]=="strategy_review"
    sid=s["id"]
    flow.confirm(sid,s["revision"])
    for _ in range(100):
        s=flow.get(sid)
        if s["phase"] in {"completed","partial","waiting_user"}:break
        flow.step(s)
        time.sleep(.01)
    assert s["phase"]=="completed",s.get("error")
    assert calls==[RECORD,RECORD,FILE]
    assert flow.public(s)["results"][0]["work_kind"]=="thesis"
    assert not lab.reading.list()

@pytest.mark.parametrize("mode",["match","title","conflict","once","author","body","references","preview","article"])
def test_alternating_running_chapter_identifier_needs_title_author_and_header_repetition(tmp_path,mode):
    heading="Principles of Cellular Materials for Structural Design"
    expected="10.1234/fixture.42"
    docfile=tmp_path/"chapter.pdf"
    with pymupdf.open() as doc:
        label="Article" if mode=="article" else "Chapter"
        author="Other Person" if mode=="author" else "Alice Miller"
        doc.new_page().insert_text((40,75),label+"\n"+heading+"\n"+author)
        for n in range(2,7):
            page=doc.new_page()
            if n==2 and mode=="references":
                page.insert_text((38,180),"References")
            if n in (3,5) and (n==3 or mode!="once"):
                title="Other Publication" if mode=="title" else "Principles of Cellular Materials for..."
                doi=expected+".2" if n==5 and mode=="conflict" else expected
                page.insert_text((42,275 if mode=="body" else 45),title+"\nDOI: http://dx.doi.org/"+doi,fontsize=10)
            if mode=="preview" and n==2:
                doc[0].insert_text((35,250),"Sample pages")
        doc.save(docfile)
    result=validate_pdf(docfile,{"doi":expected,"type":"book-chapter","authors":["Alice Miller"],"title":heading})
    if mode=="match":
        assert result['valid'] and result['identity_evidence']['pages']==[1,3,5]
    else:
        assert not result['valid']
