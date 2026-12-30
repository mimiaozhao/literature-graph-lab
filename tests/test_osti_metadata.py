"""No authorization by title alone, even on a matching report series."""
import hashlib
import json
import pymupdf
import pytest
import requests

from litgraph.downloads import DownloadAdapter,validate_pdf
from litgraph.osti_metadata import metadata

LINK="https://www.osti.gov/servlets/purl/12345"
TITLE="Mechanical Analysis Model 4.83 User Manual"
PAPER={"type":"report","doi":"10.2172/12345","id":"doi:10.2172/12345","title":TITLE,"year":2024,
       "authors":["Ada Hunter","Joe Song"],"urls":{"pdf":LINK}}
META={"title":TITLE,"publication_date":"2024-07-04T00:00:00Z","osti_id":"12345","doi":PAPER["doi"],
      "authors":["Hunter, Ada [Laboratory of Mechanical Systems (US)]","Song, Joe [Laboratory of Mechanical Systems (US)]"],
      "report_number":"TEST2024-9999","links":[{"rel":"fulltext","href":LINK}],"pdf":LINK}


@pytest.mark.parametrize('case',['exact','team','wrong_number','mismatched_source','wrong_edition','wrong_issuer',
                                 'wrong_date','wrong_doi','wrong_bytes','blank','different_title'])
def test_report_id_receipt_author_and_year(tmp_path,case):
    out=tmp_path/'out'
    stage=out/'.unverified'
    stage.mkdir(parents=True)
    f=stage/'source.pdf'
    heading=TITLE if case=='exact' else 'Mechanical Analysis Model 4.83 Research Guide'
    if case=='wrong_edition':heading=heading.replace('4.83','4.82')
    if case=='different_title':heading='Distinct Publication for Unrelated Science'
    text=heading+'\nLaboratory of Mechanical Systems\nPublished July 4, 2024\nTEST2024-9999\n'
    text+=('Ada Hunter' if case=='exact' else 'Computer Model Team')+'\nPublic report on mechanical systems.'
    if case=='wrong_number':text=text.replace('TEST2024-9999','TEST2024-0009')
    if case=='wrong_issuer':text=text.replace('Laboratory of Mechanical Systems','Other Lab')
    if case=='wrong_date':text=text.replace('July 4','July 2')
    with pymupdf.open() as doc:
        page=doc.new_page()
        if case!='blank':page.insert_text((32,52),text)
        doc.new_page()
        doc.save(f)
    provider='scansci-pdf:direct_url'
    row={'sha256':hashlib.sha256(f.read_bytes()).hexdigest(),'path':str(f),'provider':provider,"paper_id":PAPER["id"],
         'id':'test_receipt','status':'identity_unverified','source_url':LINK,
         'attempts':[{'provider':provider,'events':[{'url':LINK,'status_code':200,'content_type':'application/pdf'}]}]}
    if case=='wrong_bytes':row['sha256']='0'*64
    if case=='mismatched_source':row['source_url']=LINK+'5'
    record={**META}
    if case=='wrong_doi':record['doi']='10.2172/67890'
    a=DownloadAdapter(tmp_path/'cache')
    assert not validate_pdf(f,PAPER)['valid']
    if case=='blank':
        assert validate_pdf(f,PAPER)['error']=='report_cover_unreadable'
    v=a.recover_staged(PAPER,out,[row],publication=record)
    if case in {'exact','team'}:
        assert v['identity_evidence']['kind']=='osti_report'
        assert v['identity_evidence']['exact_cover_title']==(case=='exact')
    else:
        assert v is None


def test_osti_record_query_gets_only_authoritative_metadata(monkeypatch):
    calls=[]
    def fake(self,url,**kwargs):
        calls.append(url)
        assert not kwargs["allow_redirects"] and not self.trust_env
        response=requests.Response()
        response.status_code=200
        response._content=json.dumps([META]).encode()
        response.headers['Content-Type']='application/json'
        response._content_consumed=True
        return response
    monkeypatch.setattr(requests.Session,'get',fake)
    assert not metadata(PAPER,{},[])['success']
    assert metadata({**PAPER,'_repair':{'historical':True}}, {}, [])['publication']['pdf']==LINK
    assert calls==['https://www.osti.gov/api/v1/records/12345']
