import json
from pathlib import Path
import pymupdf
import pytest
from litgraph.downloads import validate_pdf,DownloadAdapter
from litgraph.open_version import verify_version
from litgraph.service import LiteratureLab
from litreader.expansion import ExpansionService
from litreader.service import ReaderService

DOI='10.1109/example.2026.12345'
ID='doi:'+DOI
AX='2502.11233'
TITLE='Efficient triangular mesh generation from sparse points'
URL='https://arxiv.org/pdf/'+AX
PAPER={'id':ID,'doi':DOI,'title':TITLE,'authors':['Jie Pan','Jing-Wei Huang'],'ids':{'openalex':'W123456'},'type':'article'}
LOC={'id':'pmh:oai:arXiv.org:'+AX,'landing_page_url':'http://arxiv.org/abs/'+AX,'pdf_url':URL,'is_oa':True,'source':{'type':'repository'},'version':'submittedVersion'}
WORK={'id':'https://openalex.org/W123456','doi':'https://doi.org/'+DOI,'title':TITLE,'locations':[LOC],
      'authorships':[{'author':{'display_name':a}} for a in PAPER['authors']]}

def example(path,stamp=AX,authors='Jie Pan, Jingwei Huang',extra=''):
    with pymupdf.open() as d:
        p=d.new_page()
        p.insert_text((45,70),TITLE+'\n'+authors+'\n'+extra)
        p.insert_text((22,640),'arXiv:'+stamp+'v2  [cs.CV]  11 Feb 2025',rotate=90,fontsize=18)
        d.new_page().insert_text((45,80),'Second page.')
        d.save(path)
    return path

def test_strict_link_and_no_general_doi_relaxation(tmp_path):
    path=example(tmp_path/'a.pdf')
    assert not validate_pdf(path,PAPER)['valid']
    assert verify_version(path,PAPER,WORK,URL)['identity_evidence']['version_doi']=='10.48550/arxiv.'+AX
    for changed in ({'is_oa':False},{'version':'publishedVersion'},{'id':'pmh:other'},{'pdf_url':'https://example.org/a.pdf'}):
        assert not verify_version(path,PAPER,{**WORK,'locations':[{**LOC,**changed}]},URL)
    for changed in ({'title':'Completely unrelated manuscript'},{'doi':'10.1109/other'},{'id':'https://openalex.org/W1234'}):
        assert not verify_version(path,PAPER,{**WORK,**changed},URL)
    for i,options in enumerate([{'authors':'Jie Pan, Other Author'},{'stamp':'2412.22222'},{'extra':'https://doi.org/10.1109/wrong'}]):
        assert not verify_version(example(tmp_path/f'bad{i}.pdf',**options),PAPER,WORK,URL)


def test_program_tries_catalogued_preprint_after_primary_denial(tmp_path,monkeypatch):
    from litgraph.providers import _paper
    record={**WORK,"type":"article","display_name":TITLE,"publication_year":2026,
            "best_oa_location":{"pdf_url":"https://publisher.example/article.pdf"}}
    p=_paper(record,"openalex")
    assert p['open_version_catalog']['locations'][0]['pdf_url']==URL
    a=DownloadAdapter(tmp_path/"state",{"download":{"sources":["direct_url","openalex_oa"]}})
    calls=[]
    def auto(paper,source,output,**kwargs):
        link=paper["urls"]["pdf"]
        calls.append((source,link))
        if len(calls)==1:
            return {"success":False,"error":"access_required"}
        example(output)
        return {"success":True,"source_url":link}
    monkeypatch.setattr(a,"_worker",auto)
    result=a.download(p,tmp_path/"downloads")
    assert calls==[("direct_url","https://publisher.example/article.pdf"),("direct_url",URL)]
    assert result["status"]=="success"
    assert result["identity_evidence"]["kind"]=="indexed_arxiv_preprint"
    assert result["identity_evidence"]["doi"]==DOI
    assert result["identity_evidence"]["version_doi"]=="10.48550/arxiv."+AX
    assert result["record_url"].endswith(AX+"v2")
    assert a.download(p,tmp_path/"downloads")["status"]=="cached" and len(calls)==2


def test_direct_copy_can_be_verified_by_a_later_metadata_response(tmp_path,monkeypatch):
    from litgraph.open_version import catalog_record
    a=DownloadAdapter(tmp_path/"state",{"download":{"sources":["direct_url","openalex_oa"]}})
    def worker(paper,source,path,**kwargs):
        if source=="direct_url":
            example(path)
            return {"success":True,"source_url":URL}
        assert URL in paper["_attempted_pdf_urls"]
        return {"success":False,"error":"not_found","open_version_catalog":catalog_record(paper,WORK)}
    monkeypatch.setattr(a,"_worker",worker)
    result=a.download({**PAPER,"urls":{"pdf":URL}},tmp_path/"out")
    assert result["status"]=="success" and result["identity_evidence"]["arxiv_version"]==2


def test_legacy_expansion_loads_cached_metadata_only_for_selected(tmp_path,monkeypatch):
    from litreader.open_recovery import supplement_versions
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    try:
        flow=lab.reader.expansion
        lab.store.upsert_paper(PAPER)
        sid=flow.create(DOI,access_review=True)['id']
        s=flow.get(sid)
        s.update(source_log=[{"provider":"openalex","round":1,"query":"fixture","cursor":None,"status":"ok"}])
        key=flow.providers.openalex_cache_key("/works",{"search":"fixture","page":1,"per_page":50})
        with flow.providers._db() as db:
            db.execute("INSERT INTO cache VALUES(?,?,?,?,?)",(key,'openalex',json.dumps({'results':[WORK]}),1,2))
        monkeypatch.setattr(flow.providers,'openalex_cursor_available',lambda:False)
        monkeypatch.setattr(flow.providers,'_request',lambda *a:pytest.fail("must not fetch"))
        supplement_versions(flow,s,[])
        assert "open_version_catalog" not in lab.store.paper(ID)
        supplement_versions(flow,s,[ID])
        record=lab.store.paper(ID)
        assert record['open_version_catalog']['id']==WORK['id']
        assert record['doi']==DOI and record['title']==TITLE
    finally:
        lab.close()


def test_only_unverified_input_cannot_assert_a_version(tmp_path,monkeypatch):
    a=DownloadAdapter(tmp_path/'state',{'download':{'sources':['direct_url']}})
    p={**PAPER,'open_version_catalog':WORK,'urls':{'pdf':URL}}
    doc=example(tmp_path/'arxiv.pdf')
    assert a.import_pdf(doc,p,tmp_path/'out')['status']=='identity_unverified'
    monkeypatch.setattr(a,'_worker',lambda paper,src,target,**kw: (
        example(target,stamp='2405.88888') and {'success':True,'source_url':URL}))
    assert a.download(p,tmp_path/'out')['status']=='identity_unverified'

@pytest.mark.parametrize('position,expected',[(25,True),(50,False)])
def test_authentic_stamp_on_narrow_proceedings_page(tmp_path,position,expected):
    path=tmp_path/'narrow.pdf'
    with pymupdf.open() as doc:
        page=doc.new_page(width=408,height=618)
        page.insert_text((45,70),TITLE,fontsize=8)
        page.insert_text((position,470),'arXiv:2502.11233v3  [cs.CV]  5 Aug 2025',rotate=90,fontsize=20)
        doc.save(path)
    assert validate_pdf(path,{'title':TITLE,'doi':'10.48550/arxiv.'+AX})['valid']==expected
    assert not validate_pdf(path,PAPER)['valid']


def test_neurips_requires_exact_proceedings_id_title_authors_and_year(tmp_path):
    filename='a'*32
    parent='https://proceedings.neurips.cc/paper_files/paper/2024/'
    url=parent+'file/'+filename+'-Paper-Datasets_and_Benchmarks_Track.pdf'
    landing=parent+'hash/'+filename+'-Abstract-Datasets_and_Benchmarks_Track.html'
    loc={'id':'pmh:oai:proceedings.neurips.cc:2024/'+filename,'pdf_url':url,'landing_page_url':landing,
         'is_oa':True,'is_published':True,'version':'publishedVersion'}
    p={**PAPER,'year':2024}
    f=tmp_path/'paper.pdf'
    with pymupdf.open() as doc:
        doc.new_page().insert_text((45,60),TITLE+'\nJie Pan, Jingwei Huang\nNeurIPS 2024, conference track.')
        doc.new_page().insert_text((40,80),'Page 2')
        doc.save(f)
    assert verify_version(f,p,{**WORK,'locations':[loc]},url)['identity_evidence']['kind']=='neurips_proceedings'
    for change in ({'id':'a different paper'},{'landing_page_url':landing+'mismatch'},{'is_published':False}):
        assert not verify_version(f,p,{**WORK,'locations':[{**loc,**change}]},url)
    assert not verify_version(f,{**p,'year':2023},{**WORK,'locations':[loc]},url)


def test_typeset_accents_are_strictly_attached_to_the_full_title():
    from litgraph.downloads import _typeset_title_matches
    from litgraph.providers import norm_title
    target=norm_title('A Papier-Mâché Approach to Testing Large Surface Representations')
    assert _typeset_title_matches(target,'A Papier-Mˆach´e Approach to Testing Large Surface Representations')
    assert not _typeset_title_matches(target,'A Papier-Mˆach´e Approach to Rendering Large Surface Representations')


def test_hal_identity_needs_a_doi_in_the_deposit_citation(tmp_path):
    url="https://inria.hal.science/hal-12345678v1/file/paper.pdf"
    loc={**LOC,'id':'pmh:oai:HAL:hal-12345678v1','pdf_url':url,'landing_page_url':'https://inria.hal.science/hal-12345678'}
    for i,doi in enumerate((DOI,'10.1234/incorrect')):
        path=tmp_path/f'hal{i}.pdf'
        with pymupdf.open() as doc:
            doc.new_page().insert_text((45,65),"HAL Id: hal-12345678\nhttps://inria.hal.science/hal-12345678v1\n"+
                                       TITLE+'\nJie Pan, Jingwei Huang\nTo cite this version:\n'+doi)
            doc.new_page().insert_text((40,80),'Page 2')
            doc.save(path)
        assert bool(verify_version(path,PAPER,{**WORK,'locations':[loc]},url))==(i==0)

def test_ordinary_expansion_queue_repairs_a_failure_without_manual_staging(tmp_path,monkeypatch):
    from litgraph.open_version import catalog_record
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    flow=lab.reader.expansion
    p=lab.store.upsert_paper({**PAPER,"urls":{"pdf":"https://publisher.example/blocked.pdf"},"open_version_catalog":catalog_record(PAPER,WORK)})
    initial=flow.create(DOI,access_review=True)
    sid=initial["id"]
    s=flow.get(sid)
    previous={"paper_id":ID,"status":"failed","job_id":"prior","error":"no_verified_pdf_available",
              "attempts":[{"provider":"scansci-pdf:direct_url","error":"access_required",
                           "events":[{"url":p['urls']['pdf'],"status_code":403}]}]}
    s.update(phase='discovering',execution_status='queued',confirmed_revision=1,round=1,
        candidates={ID:{'paper_id':ID,'title':TITLE,'doi':DOI,'classification':'direct','platform_id':'ieee','score':1}},
        receipts=[{'request_id':'old','job_id':'prior','done':True,'paper_ids':[ID]}],
        ledger={ID:previous},access_selection={'platform_ids':['ieee']})
    flow.store.put('reader_expansions',s)
    calls=[]
    incoming=tmp_path/'browser_downloads'
    incoming.mkdir()
    def automatic(url,browser):
        assert url==URL and browser=='default'
        calls.append('direct_url')
        example(incoming/'official-copy.pdf')
    lab.regular_inbox.directory=lambda _:incoming
    lab.regular_inbox.launch=automatic
    monkeypatch.setattr(lab.downloader,'_browser',lambda:pytest.fail('No dedicated browser on a public retry'))
    try:
        import time
        for _ in range(180):
            s=flow.get(sid)
            if s['phase'] in {'completed','round_review','waiting_user'}:
                break
            flow.step(s)
            time.sleep(.01)
        assert s['phase']=='completed',s.get('error')
        assert calls==['direct_url']
        assert flow.counts(s)['success']==1 and len(s['receipts'])==2
        assert s['receipts'][-1]['previous_results'][ID]==previous
        assert s['ledger'][ID]['public_retry'] is True
        assert s['ledger'][ID]['identity_evidence']['kind']=='indexed_arxiv_preprint'
        assert not lab.reading.list()
    finally:
        lab.close()


def test_retry_never_overrides_a_source_limit_or_access_challenge():
    from litgraph.open_version import retry_links, catalog_record
    p={**PAPER,"urls":{"pdf":URL},"open_version_catalog":catalog_record(PAPER,WORK)}
    for error in ['rate_limited','access_required','captcha','doi_mismatch','publisher_verification_required']:
        failure={'status':'failed','attempts':[{'provider':'scansci-pdf:direct_url','error':error,'source_url':URL}]}
        assert retry_links(p,failure)==[]
    failure={'status':'failed','attempts':[{'provider':'scansci-pdf:direct_url','error':'network_error','source_url':URL}]}
    assert retry_links(p,failure)==[URL]
    assert retry_links(p,failure,['browser'])==[]
    assert retry_links(p,{**failure,'status':'success'})==[]

def test_screening_network_failure_gets_only_two_retries(tmp_path,monkeypatch):
    from litreader.codex_executor import CodexExecutionError
    lab=LiteratureLab(tmp_path)
    lab._reader=ReaderService(lab,start_worker=False)
    flow=lab.reader.expansion
    try:
        sid=flow.create(DOI,access_review=True)['id']
        s=flow.get(sid)
        s.update(phase='screening',execution_status='queued',confirmed_revision=1,round=1,
                 pending_screen=[ID])
        flow.store.put('reader_expansions',s)
        events=[]
        def fail(record):
            events.append(record['pending_screen'])
            raise CodexExecutionError('CODEX_EXEC_FAILED','Reconnecting... waiting for network')
        monkeypatch.setattr(flow,'_step',fail)
        for attempt in (1,2):
            flow.step(flow.get(sid))
            state=flow.get(sid)
            assert state['phase']=='screening' and state['network_retry']['failures']==attempt
            assert all(row['id']!=sid for row in flow.runnable())
            flow.step(state)
            assert len(events)==attempt
            state['network_retry']['after']=0
            flow.store.put('reader_expansions',state)
        flow.step(flow.get(sid))
        state=flow.get(sid)
        assert state['phase']=='waiting_user' and len(events)==3 and state['pending_screen']==[ID]
        assert state['network_retry'] is None
    finally:
        lab.close()

def test_record_handle_can_only_bind_its_own_institutional_file():
    from litgraph.open_version import version_urls, supported_url
    link='https://iris.uniroma1.it/bitstream/11573/1234/3/sample.pdf'
    loc={**LOC,"id":"pmh:oai:iris.uniroma1.it:11573/1234",
         "landing_page_url":"https://hdl.handle.net/11573/1234","pdf_url":link}
    assert version_urls(PAPER,{**WORK,'locations':[loc]})==[link]
    assert not version_urls(PAPER,{**WORK,'locations':[dict(loc,landing_page_url="https://hdl.handle.net/11573/7654")]})
    assert not supported_url('https://iris.uniroma1.it/bitstream/11573/1234/../file.pdf')

@pytest.mark.parametrize("strategy",["legal_only","campus_then_scihub"])
def test_configured_sciencedirect_uses_bound_copy_before_any_browser(tmp_path,monkeypatch,strategy):
    from litgraph.open_version import catalog_record
    doi="10.1016/j.example.2026.001"
    target={**PAPER,'doi':doi,'id':'doi:'+doi,'urls':{'pdf':URL}}
    target['open_version_catalog']=catalog_record(target,{**WORK,'doi':doi})
    adapter=DownloadAdapter(tmp_path/'state',{'download':{
        'strategy':strategy,'browser':{'enabled':True},'sources':['browser','direct_url','openalex_oa','scihub']}})
    calls=[]
    def worker(paper,source,output,**kwargs):
        calls.append(source)
        assert paper['_sd_public_only'] and paper['urls']['pdf']==URL
        example(output)
        return {'success':True,'source_url':URL}
    monkeypatch.setattr(adapter,'_browser',lambda:pytest.fail("must not open a publisher for a verified alternative"))
    monkeypatch.setattr(adapter,'_skill_worker',lambda *a:pytest.fail("must not invoke another source"))
    monkeypatch.setattr(adapter,'_worker',worker)
    result=adapter.download(target,tmp_path/'downloads')
    assert result['status']=='success' and result['identity_evidence']['kind']=='indexed_arxiv_preprint'
    assert calls==['direct_url']
    assert adapter.download(target,tmp_path/'downloads')['status']=='cached'
    assert len(calls)==1


def test_cache_first_does_not_retry_the_same_url_or_hide_a_human_gate(tmp_path,monkeypatch):
    from litgraph.open_version import catalog_record
    from types import SimpleNamespace
    doi="10.1016/j.example.2026.555"
    target={**PAPER,"id":"doi:"+doi,"doi":doi,"urls":{"pdf":URL}}
    target["open_version_catalog"]=catalog_record(target,{**WORK,'doi':doi})
    adapter=DownloadAdapter(tmp_path/'state',{'download':{'browser':{'enabled':True},
        'sources':['direct_url','openalex_oa','browser']}})
    adapter._browser_client=SimpleNamespace(status=lambda:{'status':'connected'},
        download=lambda *a,**kw:{'status':'waiting_user','error':'publisher_verification_required'})
    seen=[]
    def no_access(*args,**kw):
        seen.append(args[1])
        return {'success':False,'error':'access_required'}
    monkeypatch.setattr(adapter,'_worker',no_access)
    result=adapter.download(target,tmp_path/'downloads')
    assert result['status']=='waiting_user' and result["error"]=="publisher_verification_required"
    assert seen==['direct_url'] and len(result['attempts'])==2
    assert result['next_action']['url'].startswith('https://doi.org/10.1016/')

def test_ssrn_route_is_publisher_declared_and_bound_to_exact_doi(tmp_path,monkeypatch):
    from litgraph.repository_download import repository_urls, fetch_repository
    import requests
    doi="10.2139/ssrn.74261"
    p={**PAPER,"doi":doi,"id":"doi:"+doi,"type":"posted-content","urls":{"landing":"https://doi.org/"+doi}}
    page="https://papers.ssrn.com/sol3/papers.cfm?abstract_id=74261"
    source="https://papers.ssrn.com/sol3/Delivery.cfm?abstractid=74261"
    html=f'<meta name="citation_title" content="{TITLE}"><meta name="citation_doi" content="{doi}"><meta name="citation_pdf_url" content="{source}">'
    def contents(number):
        with pymupdf.open() as d:
            for _ in range(2):
                page=d.new_page()
                page.insert_text((35,65),TITLE+'\nJie Pan, Jingwei Huang')
                page.insert_text((35,800),"Electronic copy available at: https://ssrn.com/abstract="+number)
            return d.tobytes()
    pdf=contents('74261')
    calls=[]
    def get(self,url,**kwargs):
        calls.append(url)
        r=requests.Response()
        r.status_code=200
        r.url=page if len(calls)==1 else source
        r._content=html.encode() if len(calls)==1 else pdf
        r._content_consumed=True
        r.headers["Content-Type"]="text/html" if len(calls)==1 else "application/pdf"
        return r
    monkeypatch.setattr(requests.Session,'get',get)
    a=DownloadAdapter(tmp_path/'state',{'download':{'sources':['repository']}})
    def worker(paper,method,target,**kwargs):
        assert method=='repository'
        return fetch_repository(paper,target,{"read_timeout":3,"max_pdf_bytes":100000},[])
    monkeypatch.setattr(a,"_worker",worker)
    assert repository_urls(p)==["https://doi.org/"+doi]
    result=a.download(p,tmp_path/'books')
    assert result['status']=='success',result
    assert result['identity_evidence']['kind']=='ssrn_footer'
    assert calls==['https://doi.org/'+doi,source]
    # No generic acceptance of an offsite download or a different record.
    for other in [html.replace('papers.ssrn.com','elsewhere.invalid'),html.replace(doi,'10.2139/ssrn.99999')]:
        calls.clear()
        html=other
        bad=worker(p,'repository',tmp_path/'bad.pdf')
        assert not bad['success'] and len(calls)==1
    from litgraph.open_version import ssrn_footer
    f=tmp_path/'wrong.pdf';f.write_bytes(contents('86372'))
    assert ssrn_footer(f,p,source,validate_pdf(f,p)) is None
    assert not validate_pdf(Path(result['path']),p)['valid']
