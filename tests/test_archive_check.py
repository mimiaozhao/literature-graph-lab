"""Only a prior, real program receipt plus a matching archive catalogue can restore an unstamped file."""
import hashlib
import pytest, pymupdf
from litgraph.downloads import DownloadAdapter,validate_pdf
from litgraph.open_version import _authors
from test_open_version_recovery import TITLE, PAPER, URL, WORK, LOC


def prior(tmp_path,page_extra=""):
    out=tmp_path/'downloads'
    stage=out/'.unverified'
    stage.mkdir(parents=True)
    path=stage/'original.pdf'
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((25,65),TITLE+'\nJie Pan, Jingwei Huang\n'+page_extra)
        pdf.new_page().insert_text((25,65),'Second page of a synthetic document')
        pdf.save(path)
    provider="scansci-pdf:openalex_oa"
    return dict(id="file_test",paper_id=PAPER["id"],path=str(path),provider=provider,
                source_url=URL,status='identity_unverified',sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                attempts=[dict(provider=provider,events=[dict(url=URL,status_code=200,content_type="application/pdf")])])


def test_official_receipt_requires_catalogue_bytes_and_transport(tmp_path):
    r=prior(tmp_path)
    p={**PAPER,"open_version_catalog":WORK}
    out=tmp_path/'downloads'
    a=DownloadAdapter(tmp_path/'state')
    assert not a.recover_staged(PAPER,out,[r])
    for change in ({"sha256":"0"*64},{"attempts":[]},{"provider":"user_import"},{"source_url":URL+"1"},
                   {"paper_id":"other"},{"attempts":[{"provider":r["provider"],"events":[{"url":URL,"status_code":403}]}]}):
        assert not a.recover_staged(p,out,[{**r,**change}])
    for loc in ({'is_oa':False},{'version':'publishedVersion'},{'id':'incorrect'}):
        assert not a.recover_staged({**p,'open_version_catalog':{**WORK,'locations':[{**LOC,**loc}]}},out,[r])
    verified=a.recover_staged(p,out,[r])
    assert verified["status"]=="success"
    assert verified["identity_evidence"]["kind"]=="arxiv_deposit_receipt"
    assert verified["identity_evidence"]["download_receipt"]==r['id']
    assert (out/'.unverified'/'original.pdf').is_file()
    assert a.import_pdf(r["path"],p,out)['status']=='identity_unverified'


def test_conflicting_printed_doi_never_reuses_receipt(tmp_path):
    r=prior(tmp_path,"doi:10.1234/other")
    urls=[]
    a=DownloadAdapter(tmp_path/'state')
    assert not a.recover_staged({**PAPER,"open_version_catalog":WORK},tmp_path/'downloads',[r],reusable=urls)
    assert not urls


def test_previous_http_file_is_not_repeated_when_content_verified_but_unidentified(tmp_path,monkeypatch):
    a=DownloadAdapter(tmp_path/'state',{"download":{"sources":["direct_url","openalex_oa"]}})
    r=prior(tmp_path)
    urls=[]
    assert not a.recover_staged(PAPER,tmp_path/'downloads',[r],reusable=urls)
    assert urls==[URL]
    def worker(p,src,d,**kwargs):
        assert src=='openalex_oa' and URL in p['_attempted_pdf_urls']
        return {"error":"not_found"}
    monkeypatch.setattr(a,"_worker",worker)
    res=a.download({**PAPER,"urls":{"pdf":URL}},tmp_path/'downloads',repair={"historical":True,"reused_urls":urls})
    assert res['status']=='identity_unverified'
    assert res['attempts'][0]['provider']=='local_recheck'


def test_missing_middle_name_requires_two_other_exact_names():
    authors=['Alpha Lucas Tester','Beta Adams','Gamma Perry']
    paper={'authors':authors}
    work={'authorships':[{'author':{'display_name':n}} for n in authors]}
    assert _authors(paper,work,'Alpha Tester, Beta Adams, Gamma Perry')
    assert not _authors(paper,work,'Alpha Tester, Beta Adams')
    assert not _authors(paper,work,'Alpha Other Tester, Beta Adams, Gamma Perry')
    assert not _authors(paper,work,'A. Tester, Beta Adams, Gamma Perry')

def test_legacy_http_link_only_uses_guarded_https(tmp_path,monkeypatch):
    from litgraph.open_copies import pdf_urls
    a=DownloadAdapter(tmp_path/'state',{"download":{"sources":["direct_url"]}})
    calls=[]
    def worker(paper,source,target,**kwargs):
        calls.append(paper["urls"]["pdf"])
        return {"error":"not_found"}
    monkeypatch.setattr(a,"_worker",worker)
    links=['http://repository.example/paper.pdf#page=2','http://user:password@example.com/p.pdf','http://example.com:9000/p.pdf']
    for addr in links:
        a.download({**PAPER,"urls":{"pdf":addr}},tmp_path/'out',repair={'historical':True})
    assert calls==['https://repository.example/paper.pdf']
    payload={'doi':PAPER['doi'],'locations':[{'is_oa':True,'pdf_url':u} for u in links]}
    assert pdf_urls('openalex_oa',PAPER,payload)==calls

@pytest.mark.parametrize('change',["valid","year","journal","author","source","hash","pages","conflict","identifier","missing_receipt","retracted"])
def test_published_file_requires_verified_doi_registration_and_issue(tmp_path,change):
    from litgraph.archive_check import published_location
    doi=PAPER['doi']
    link='https://example.edu/publisher/document.pdf'
    journal='Journal of Mechanical Research'
    p={**PAPER,'year':2025,'urls':{'pdf':link}}
    loc={'pdf_url':link,'landing_page_url':'https://doi.org/'+doi,'id':'doi:'+doi,'is_oa':True,
         'version':'publishedVersion','is_published':True,'source':{'id':'https://openalex.org/S12345678',
                                                                     'type':'journal','display_name':journal}}
    w={**WORK,'publication_year':2025,'locations':[loc],'biblio':{'first_page':'9','last_page':'10'}}
    if change=='identifier':loc['id']='doi:10.1109/another'
    if change=='retracted':w['is_retracted']=True
    if change=='pages':w['biblio']['last_page']='20'
    if change=='source':loc['version']='submittedVersion'
    if change=='journal':loc['source']['display_name']='A different journal'
    if change=='author':p['authors']=['Other Contributor','Jingwei Huang']
    claim=published_location(p,w)
    row=prior(tmp_path,journal+(' 2021' if change=='year' else ' 2025')+
              (' doi:10.1234/elsewhere' if change=='conflict' else ''))
    row['source_url']=link
    row['attempts'][0]['events'][0]['url']=link
    if change=='hash':row['sha256']='0'*64
    if change=='missing_receipt':row['attempts']=[]
    a=DownloadAdapter(tmp_path/'state')
    assert not a.recover_staged(p,tmp_path/'downloads',[row])
    r=a.recover_staged(p,tmp_path/'downloads',[row],publication=claim)
    if change=='valid':
        assert r['identity_evidence']['kind']=='indexed_journal_receipt' and r['status']=='success'
    else:
        assert r is None

def test_original_byline_requires_two_full_ordered_names_and_same_work(tmp_path):
    from litgraph.open_version import _printed_byline,catalog_record,verify_version
    from test_open_version_recovery import example
    p={**PAPER,'authors':['Alice Smith','B. Huang']}
    actual={'authorships':[{'author':{'display_name':'Alice Green-Smith'},'raw_author_name':'Alice Smith'},
                           {'author':{'display_name':'Ben Huang'},'raw_author_name':'Ben Huang'}]}
    w=catalog_record(p,{**WORK,**actual})
    text='Alice Smith, Ben Huang'
    assert _printed_byline(p,w,text)
    assert not _printed_byline(p,w,'Ben Huang, Alice Smith')
    assert not _printed_byline(p,w,'Alice Smith, B. Huang')
    assert not _printed_byline({**p,'authors':['Another Smith','B. Huang']},w,text)
    assert not _printed_byline(p,WORK,text)
    path=example(tmp_path/'proof.pdf',authors=text)
    verified=verify_version(path,p,w,URL)
    assert verified['identity_evidence']['kind']=='indexed_arxiv_preprint'
    assert not verify_version(path,p,w,URL+'7')

@pytest.mark.parametrize("reverse",[False,True])
def test_unbound_same_bytes_do_not_shadow_original_receipt(tmp_path,reverse):
    old=prior(tmp_path)
    weak={**old,"id":"manual-copy","provider":"user_import","source_url":"","attempts":[]}
    records=[old,weak] if reverse else [weak,old]
    a=DownloadAdapter(tmp_path/"state")
    p={**PAPER,"open_version_catalog":WORK}
    r=a.recover_staged(p,tmp_path/"downloads",records)
    assert r["status"]=="success"
    assert r["rechecked_file_id"]==old["id"]
    assert r["identity_evidence"]["download_receipt"]==old["id"]
    assert r["sha256"]==old["sha256"]

def test_spelling_equivalence_requires_stamp_and_same_catalogued_authors(tmp_path):
    from litgraph.downloads import validate_pdf
    doi="10.48550/arxiv.2502.11233"
    title="Deep learning for surrogate modelling of 2D mantle convection"
    path=tmp_path/'article.pdf'
    with pymupdf.open() as pdf:
        page=pdf.new_page()
        page.insert_text((45,65),"Deep learning for surrogate modeling of two-dimensional mantle convection\nJie Pan, Jingwei Huang")
        page.insert_text((22,640),'arXiv:2502.11233v2  [cs.CV]  11 Feb 2025',rotate=90,fontsize=18)
        pdf.new_page()
        pdf.save(path)
    p={**PAPER,'doi':doi,'title':title}
    cat={**WORK,'title':title,'doi':doi}
    enriched={**p,"open_version_catalog":cat}
    assert validate_pdf(path,enriched)['identity_evidence']['title_match']=='verified_spelling_variant'
    for wrong in (p,{**enriched,'authors':['Fake Author','Jingwei Huang']},
                  {**enriched,'doi':doi+'1'},{**enriched,'title':title.replace('2D','3D')},
                  {**enriched,'open_version_catalog':{**cat,'doi':'10.1234/unrelated'}}):
        assert not validate_pdf(path,wrong)['valid']

@pytest.mark.parametrize("change",["yes","other_id","abbreviation","other_middle","other_year","secondary","missing_byline","journal"])
def test_single_author_exact_deposit_uses_printed_submission_name(tmp_path,change):
    doi="10.48550/arxiv.2502.11233"
    if change=="journal":doi="10.1109/other"
    if change=="other_id":doi="10.48550/arxiv.2502.11299"
    p={**PAPER,"doi":doi,"id":"doi:"+doi,"authors":["Alice Beth Green"],"year":2025}
    if change=="other_year":p["year"]=2024
    if change=="secondary":p["authors"].append("Bruce Smith")
    raw="Green, Alice B."
    if change=="abbreviation":raw="Green, A. B."
    if change=="other_middle":raw="Green, Alice C."
    w={**WORK,"doi":doi,"authorships":[{"author":{"display_name":"Alice Beth Green"},"raw_author_name":raw}]}
    row=prior(tmp_path)
    row["paper_id"]=p["id"]
    path=tmp_path/'downloads'/'.unverified'/'original.pdf'
    with pymupdf.open() as pdf:
        pdf.new_page().insert_text((40,60),TITLE+'\n'+("Someone Else" if change=="missing_byline" else "Alice B. Green"))
        pdf.new_page()
        path.write_bytes(pdf.tobytes())
    row['sha256']=hashlib.sha256(path.read_bytes()).hexdigest()
    a=DownloadAdapter(tmp_path/"state")
    assert bool(a.recover_staged({**p,"open_version_catalog":w},tmp_path/'downloads',[row],preview=True))==(change=='yes')

@pytest.mark.parametrize("mode",["current","old","single","wrong","mismatched","wrong_title","year","date","author","reference","explicit"])
def test_only_correct_science_advances_publication_footers_can_confirm_article(tmp_path,mode):
    path=tmp_path/"j.pdf"
    doi="10.1126/sciadv.abc1234"
    target={**PAPER,"doi":doi,"year":2022,"authors":["Alex Smith","First Author"]}
    with pymupdf.open() as pdf:
        for i in range(2):
            p=pdf.new_page(width=612,height=792)
            if not i:
                p.insert_text((50,70),TITLE if mode!="wrong_title" else "Some entirely different title")
                if mode=="explicit":
                    p.insert_text((50,100),"doi:10.1234/other")
            if i==1 and mode=="single":
                continue
            footer="Smith et al., Sci. Adv. 8, eabc1234 (2022) 7 May 2022"
            if mode=="old":
                footer=f"Smith et al., Sci. Adv. 2022;8:eabc1234 7 May 2022 {i+1} of 2"
            if mode=="author":footer=footer.replace("Smith","Green")
            if mode=="year":footer=footer.replace("2022","2021")
            if mode=="date" and i:footer=footer.replace("7 May","8 May")
            if mode=="wrong" or mode=="mismatched" and i:footer=footer.replace("1234","9999")
            p.insert_text((50,310 if mode=="reference" else 755),footer,fontsize=9)
        pdf.save(path)
    result=validate_pdf(path,target)
    assert result['valid']==(mode in {'old','current'})
    if result["valid"]:assert result['identity_evidence']["pages"]==[1,2]

@pytest.mark.parametrize("mode",["published","deposited","wrong_author","wrong_doi","other_year",
                                 "no_degree","preview","wrong_url","unlisted","different_title","short"])
def test_bound_doctoral_thesis_needs_actual_cover_and_exact_download(tmp_path,mode):
    from litgraph.archive_check import dissertation_location
    link="https://repository.example/bitstream/1/complete.pdf"
    doi=PAPER["doi"]
    p={**PAPER,"type":"dissertation","authors":["Jie Pan"],"year":2022,"urls":{"pdf":link}}
    loc={"id":"doi:"+doi,"version":"publishedVersion","is_published":True,"is_oa":True,
         "pdf_url":link,"landing_page_url":"https://doi.org/"+doi}
    if mode=="deposited":
        loc.update(id="pmh:oai:repository.example:1",version="submittedVersion",is_published=False,
                   source={"type":"repository"},landing_page_url="https://hdl.handle.net/1234/1")
    elif mode=="unlisted":loc["is_oa"]=False
    elif mode=="wrong_doi":loc["id"]="doi:10.1234/other"
    elif mode=="wrong_url":loc["pdf_url"]=link.replace("1/","2/")
    w={**WORK,"type":"dissertation","publication_year":2022,"locations":[loc]}
    claim=dissertation_location(p,w)
    row=prior(tmp_path)
    path=tmp_path/'downloads'/'.unverified'/'original.pdf'
    with pymupdf.open() as doc:
        title=TITLE if mode!="different_title" else 'Some other thesis'
        byline='Jie Pan' if mode!='wrong_author' else 'Jie Smith'
        year='2022' if mode!='other_year' else '2023'
        doc.new_page().insert_text((26,56),title+'\n'+byline+'\n'+year)
        doc.new_page().insert_text((26,70),'Study' if mode=='no_degree' else 'A thesis submitted to Example University')
        for _ in range(3 if mode=='short' else 15):doc.new_page()
        path.write_bytes(doc.tobytes())
    row.update(sha256=hashlib.sha256(path.read_bytes()).hexdigest(),source_url=link)
    row["attempts"][0]["events"][0]["url"]=link
    if mode=='preview':row['attempts']=[]
    adapter=DownloadAdapter(tmp_path/"state")
    checked=adapter.recover_staged(p,tmp_path/'downloads',[row],publication=claim)
    if mode in ('published','deposited'):
        assert checked['identity_evidence']['kind']=='thesis_deposit_receipt'
        assert checked['identity_evidence']['pages']==[1,2]
    else:
        assert not checked

@pytest.mark.parametrize("mode",["ok","wrong_author","wrong_doi","references","wrong_title","missing_cover","wrong_year"])
def test_doi_on_second_title_page_requires_repeated_record(tmp_path,mode):
    path=tmp_path/"extra-cover.pdf"
    with pymupdf.open() as d:
        heading=TITLE+'\nJie Pan, Jingwei Huang\nJournal of Mechanical Research, Volume 8, 2025'
        right=heading
        if mode=='wrong_author':right=right.replace("Jingwei","Else")
        if mode=='wrong_title':right=right.replace('triangular','hexagonal')
        if mode=='wrong_year':right=right.replace('2025','2024')
        if mode=='references':right="References\n"+right
        d.new_page().insert_text((40,80),heading if mode!='missing_cover' else "Front matter only")
        d.new_page().insert_text((40,80),right+'\nReceived May 2024, accepted October 2024\ndoi:'
                                 +('10.9999/wrong' if mode=='wrong_doi' else PAPER['doi'])+'\nAbstract')
        d.new_page()
        d.save(path)
    checked=validate_pdf(path,{**PAPER,"year":2025})
    assert checked["valid"]==(mode=="ok")
    if checked['valid']:assert checked['identity_evidence']['pages']==[1,2]


@pytest.mark.parametrize("hostname",["www.doi.org","www.doi.org.invalid","www-doi.org"])
def test_www_resolver_requires_exact_host(tmp_path,hostname):
    path=tmp_path/"doi.pdf"
    with pymupdf.open() as d:
        d.new_page().insert_text((40,60),TITLE+'\nDOI : https://'+hostname+'/'+PAPER['doi'])
        d.save(path)
    assert validate_pdf(path,PAPER)["valid"]==(hostname=="www.doi.org")
