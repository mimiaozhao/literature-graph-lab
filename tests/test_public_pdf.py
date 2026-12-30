"""Exercise the real public transfer and selection logic with synthetic HTTP replies."""
import json
import sys
from types import SimpleNamespace

import pytest
import requests

from litgraph.public_pdf import download_public,partial_dir
from litgraph.open_copies import try_locations
from litgraph.open_version import catalog_record
from test_open_version_recovery import WORK, LOC, URL, PAPER, example


class Reply:
    def __init__(self,data,status=200,*,headers=None,failure=None,url=URL):
        self.status_code=status
        self.data=data
        self.headers={'Content-Type':'application/pdf','Content-Length':str(len(data)),**(headers or {})}
        self.failure=failure
        self.url=url
    def iter_content(self,chunk_size):
        for pos in range(0,len(self.data),317):
            yield self.data[pos:pos+317]
        if self.failure:
            raise self.failure
    def __enter__(self):return self
    def __exit__(self,*args):return False


@pytest.fixture
def server(monkeypatch,tmp_path):
    calls=[]
    replies=[]
    def get(session,url,**kwargs):
        assert session.trust_env is False and kwargs['stream']
        calls.append(kwargs['headers'])
        v=replies.pop(0)
        if isinstance(v,Exception):raise v
        return v
    monkeypatch.setattr(requests.Session,'get',get)
    monkeypatch.setattr('litgraph.public_pdf.time.sleep',lambda seconds:None)
    return dict(state_dir=str(tmp_path/'state'),read_timeout=3,max_pdf_bytes=100000),calls,replies


def test_interrupted_stream_rejoins_exact_range_with_overlap(server,tmp_path):
    cfg,calls,replies=server
    data=b'%PDF-1.7\n'+b'test'*7600+b'%%EOF\n'
    offset=14000
    start=offset-8192
    replies.extend([Reply(data[:offset],headers={'ETag':'"A"','Content-Length':str(len(data))},
                          failure=requests.exceptions.ChunkedEncodingError()),
                    Reply(data[start:],206,headers={'ETag':'"A"','Content-Range':f'bytes {start}-{len(data)-1}/{len(data)}'})])
    result=download_public(URL,tmp_path/'x.pdf',PAPER,cfg,[])
    assert result["success"] and (tmp_path/'x.pdf').read_bytes()==data
    assert len(calls)==2 and calls[1]['Range']==f'bytes={start}-' and calls[1]['If-Range']=='"A"'
    assert not list(partial_dir(cfg["state_dir"],PAPER["doi"]).glob("*.part"))


@pytest.mark.parametrize('wrong',["version","range","bytes"])
def test_conflicting_or_changed_ranges_fail_closed(server,tmp_path,wrong):
    cfg,calls,replies=server
    data=b'%PDF-1.7\n'+b'test'*4000+b'%%EOF\n'
    offset=12288;start=offset-8192
    part=data[start:]
    replies.extend([Reply(data[:offset],headers={'ETag':'"A"','Content-Length':str(len(data))}),
                    Reply(part if wrong!="bytes" else b'X'+part[1:],206,
                        headers={'ETag':'"B"' if wrong=="version" else '"A"',
                        'Content-Range':f'bytes {start+(wrong=="range")}-{len(data)-1}/{len(data)}'})])
    assert download_public(URL,tmp_path/'x.pdf',PAPER,cfg,[])['error_type']=='partial_download'
    assert not (tmp_path/'x.pdf').exists()


@pytest.mark.parametrize('code',[401,403,404,429,503])
def test_no_blind_retries_on_http_gates(server,tmp_path,code):
    cfg,calls,replies=server
    replies.append(Reply(b'not a PDF',code))
    assert not download_public(URL,tmp_path/'x.pdf',PAPER,cfg,[])['success']
    assert len(calls)==1 and not (tmp_path/'x.pdf').exists()


def test_restart_resumes_partial_without_mixing_papers(server,tmp_path):
    cfg,calls,replies=server
    data=b'%PDF-1.7\n'+b'test'*6000+b'%%EOF\n'
    replies.extend([Reply(data[:16000],headers={'Content-Length':str(len(data))}),
                    requests.Timeout(),requests.Timeout()])
    assert download_public(URL,tmp_path/'x.pdf',PAPER,cfg,[])['error_type']=='timeout'
    assert not (tmp_path/'x.pdf').exists()
    different=dict(PAPER,doi="10.1007/other")
    replies.append(Reply(data))
    assert download_public(URL,tmp_path/'y.pdf',different,cfg,[])["success"]
    assert 'Range' not in calls[-1]
    replies.append(Reply(data))
    assert download_public(URL,tmp_path/'x.pdf',PAPER,cfg,[])["success"]
    assert 'Range' in calls[-1] and (tmp_path/'x.pdf').read_bytes()==data


def test_automatic_catalog_fallback_uses_verified_public_version_only(server,tmp_path,monkeypatch):
    cfg,calls,replies=server
    p={**PAPER,"_attempted_pdf_urls":["https://publisher.example/original.pdf"]}
    for name,fn in [('network',SimpleNamespace(fetch_json=lambda *a:WORK)),
                    ('pdf_utils',SimpleNamespace(download_pdf=lambda *a:pytest.fail("unbound transfer")))]:
        monkeypatch.setitem(sys.modules,'scansci_pdf.'+name,fn)
    file=example(tmp_path/'source.pdf')
    replies.append(Reply(file.read_bytes()))
    result=try_locations("openalex_oa",p,tmp_path/'target.pdf',cfg,[],lambda url:url)
    assert result['success'] and result['checked_source']==URL and len(calls)==1
    assert result['open_version_catalog']==catalog_record(p,WORK)


def test_publisher_response_must_never_be_saved_as_a_pdf(server,tmp_path):
    cfg,calls,replies=server
    replies.extend([requests.ConnectionError(),Reply(b'<html>please verify</html>',headers={'Content-Type':'text/html'})])
    result=download_public(URL,tmp_path/'x.pdf',PAPER,cfg,[])
    assert result['error_type']=='repository_pdf_not_listed'
    assert len(calls)==2 and not (tmp_path/'x.pdf').exists()

@pytest.mark.parametrize("response_status,expected",[(200,True),(401,False),(403,False),(429,False)])
def test_epfl_bitstream_follows_only_public_content_link(tmp_path,monkeypatch,response_status,expected):
    key='11111111-2222-3333-4444-555555555555'
    url='https://infoscience.epfl.ch/bitstreams/'+key+'/download'
    endpoint='https://infoscience.epfl.ch/server/api/core/bitstreams/'+key
    pub=endpoint+'/content'
    metadata={"uuid":key,"type":"bitstream","name":"Document.pdf","_links":{"content":{"href":pub}}}
    calls=[]
    def get(session,request,**kwargs):
        assert 'Authorization' not in session.headers and not session.trust_env
        assert 'LiteratureGraphLab/' in session.headers["User-Agent"]
        calls.append(request)
        if request==endpoint:
            return Reply(json.dumps(metadata).encode(),headers={'Content-Type':'application/hal+json'},
                         url=request,status=response_status)
        assert request==pub
        return Reply(b'%PDF-1.5\ntest data\n%%EOF',url=pub)
    monkeypatch.setattr(requests.Session,"get",get)
    events=[]
    result=download_public(url,tmp_path/'file.pdf',PAPER,{'state_dir':str(tmp_path/'state')},events)
    assert result['success']==expected and (tmp_path/'file.pdf').is_file()==expected
    assert calls==([endpoint,pub] if expected else [endpoint])
    assert events[0]['repository_lookup']=='epfl_bitstream'
    if expected:
        metadata["_links"]["content"]["href"]="https://example.org/different.pdf"
        assert download_public(url,tmp_path/'other.pdf',PAPER,{'state_dir':str(tmp_path/'state')},[])['error_type']=='repository_record_mismatch'


def test_repository_migration_cannot_loop_or_replay_access_denial():
    from litreader.open_recovery import new_repository_route
    url='https://infoscience.epfl.ch/bitstreams/11111111-2222-3333-4444-555555555555/download'
    response={"url":url,"status_code":405}
    def route(*events):
        return new_repository_route({"attempts":[{"events":[response,*events]}]})
    assert route()==url
    assert route({"repository_lookup":"epfl_bitstream"}) is None
    assert route({"url":url,"status_code":429}) is None
    assert route({"url":url,"status_code":403}) is None

def test_explicit_initial_range_can_continue_with_overlap(server,tmp_path):
    cfg,calls,replies=server
    data=b'%PDF-1.7\n'+b'test'*7600+b'%%EOF\n'
    size=len(data)
    first=14000
    replies.extend([Reply(data[:first],206,headers={'Content-Range':f'bytes 0-{first-1}/{size}','ETag':'"a"'}),
                    Reply(data[first-8192:],206,headers={'Content-Range':f'bytes {first-8192}-{size-1}/{size}','ETag':'"a"'})])
    dest=tmp_path/'verified.pdf'
    events=[]
    assert download_public(URL,dest,PAPER,cfg,events)['success'] and dest.read_bytes()==data
    assert events[0]['repository_lookup']=='initial_public_range'
    assert calls[1]['Range']==f'bytes={first-8192}-'


def test_extra_window_only_for_live_advancing_history_body(tmp_path):
    from litgraph.transfer import _window
    (tmp_path/"proof.json").write_text(json.dumps({"total":200000}),encoding="utf8")
    job={'config':{},'paper':{'_repair':{'historical':True}}}
    def value(n,params=job):
        return _window(params,tmp_path,{"proof.part":(99999,1)},{"proof.part":(n,2)},720,300000)
    assert value(100000)==1440
    assert value(99999)==720 and value(0)==720 and value(200001)==720
    assert value(150000,{'paper':{}})==720
    assert value(150000,{**job,'config':{'total_timeout':120}})==720
    assert value(150000,{**job,'config':{'transfer_timeout':12}})==720
    (tmp_path/"proof.json").write_text('not metadata',encoding="utf8")
    assert value(150000)==720


@pytest.mark.parametrize('mode', ['wrong_id','missing_range','wrong_start','incomplete','bad_length','wrong_version'])
def test_reject_ambiguous_initial_range_or_paper_change(server,tmp_path,mode):
    cfg,calls,replies=server
    data=b'%PDF-1.7\n'+b'test'*2600+b'%%EOF\n'
    headers={'Content-Range':f'bytes 0-{len(data)-1}/{len(data)}'}
    if mode=='missing_range':headers.clear()
    if mode=='wrong_start':headers.update({'Content-Range':f'bytes 1-{len(data)}/{len(data)+1}'})
    if mode=='incomplete':data=data[:-10]
    if mode=='bad_length':headers['Content-Length']='2'
    u=URL+'v1' if mode=='wrong_version' else URL
    reply_url=URL+'4' if mode=='wrong_id' else URL+'v2' if mode=='wrong_version' else URL
    replies.append(Reply(data,206,headers=headers,url=reply_url))
    dest=tmp_path/'bad.pdf'
    assert not download_public(u,dest,PAPER,cfg,[])['success'] and not dest.exists()

def test_only_same_host_redirect_can_upgrade_scheme():
    from litgraph.scansci_worker import _secure_redirect
    source=SimpleNamespace(url="https://repository.example/study/record")
    seen=set()
    events=[]
    relative="http://repository.example/study/printed.pdf"
    assert _secure_redirect(source,relative,seen,events)=="https://repository.example/study/printed.pdf"
    for other in (relative, "http://repository.example/study/record", "http://other.invalid/file",
                  "http://private@repository.example/study","http://repository.example:80/f",
                  "http://repository.example:444/path","https://repository.example/new","/pdf/file"):
        assert _secure_redirect(source,other,seen,events)==other
    assert len(events)==1


def test_respect_new_cooldown_while_waiting_for_a_slot(tmp_path,monkeypatch):
    import requests,sqlite3,time
    from litgraph.scansci_worker import install_http_guard
    events=[]
    monkeypatch.setattr(requests.sessions.Session,"send",lambda *a,**kw:pytest.fail("must not send after new limit"))
    monkeypatch.setattr("socket.getaddrinfo",lambda *a,**kw:[(None,None,None,None,("8.8.8.8",443))])
    install_http_guard(tmp_path,{},events)
    table=tmp_path/"download_network.sqlite3"
    with sqlite3.connect(table) as db:
        db.execute("insert into rate values(?,?,0)",("repository.example",time.time()+1))
    def rate_limit(_):
        with sqlite3.connect(table) as db:
            db.execute("update rate set blocked_until=?",(time.time()+120,))
    monkeypatch.setattr(time,"sleep",rate_limit)
    with pytest.raises(requests.RequestException,match="rate_limited"):
        requests.Session().get("https://repository.example/paper")
    assert events[-1]["error"]=="rate_limited"

@pytest.mark.parametrize("source,ok",[
    ("https://doi.org/10.1234/record",True),("https://hdl.handle.net/1212.3/abc",True),
    ("https://doi.org/login/test",False),("https://doi.org.example/10.1234/record",False),
    ("http://hdl.handle.net/1212.3/abc",False),("https://doi.org/",False)])
def test_only_record_level_redirects_from_doi_and_handle_can_use_secure_target(source,ok):
    from litgraph.scansci_worker import _secure_redirect
    link="http://academic.example/published.pdf"
    result=_secure_redirect(SimpleNamespace(url=source),link,set(),[])
    assert result==(link.replace("http:","https:") if ok else link)
