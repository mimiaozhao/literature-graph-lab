"""Official earlier-version checks with synthetic HTTP responses only."""
import hashlib
import pymupdf
import pytest
from litgraph.arxiv_editions import declared_file,earlier,prior_version
from litgraph.downloads import validate_pdf
from test_failed_recheck import responses
from test_open_version_recovery import TITLE,PAPER,AX,URL

P={**PAPER,"doi":"10.48550/arxiv."+AX,"id":"doi:10.48550/arxiv."+AX,"urls":{"pdf":URL}}
EDITION=URL+"v1"
RECORD="https://arxiv.org/abs/"+AX+"v1"
META=('<meta name="citation_arxiv_id" content="'+AX+'"><meta name="citation_title" content="'+TITLE+'">'
      '<meta name="citation_author" content="Pan, Jie"><meta name="citation_author" content="Jing-Wei Huang">'
      '<a class="download-pdf" href="'+EDITION+'">PDF</a>')


def pdf(version,title=TITLE):
    with pymupdf.open() as d:
        first=d.new_page()
        first.insert_text((54,74),title+"\nJie Pan, Jing-Wei Huang")
        first.insert_text((25,600),'arXiv:'+AX+'v'+str(version)+' [cs.CV] 11 Feb 2025',rotate=90,fontsize=17)
        d.new_page()
        return d.tobytes()


def test_version_evidence_requires_actual_stamped_title_mismatch(tmp_path):
    stage=tmp_path/'.unverified';stage.mkdir()
    path=stage/'copy.pdf'
    path.write_bytes(pdf(2,'Totally different title for testing a revised version'))
    row=validate_pdf(path,P)
    assert row['error']=='title_mismatch'
    provider="scansci-pdf:direct_url"
    r={**row,"provider":provider,"status":"identity_mismatch","source_url":URL,"paper_id":P['id'],"path":str(path),
       "attempts":[{"provider":provider,"events":[{"url":URL,"status_code":200,"content_type":"application/pdf"}]}]}
    assert prior_version(P,tmp_path,[r])==2
    for change in ({'sha256':'0'*64},{'provider':'user_import'},{'paper_id':'different'},{'attempts':[]}):
        assert not prior_version(P,tmp_path,[{**r,**change}])
    assert not prior_version({**P,'doi':'10.1234/other'},tmp_path,[r])


@pytest.mark.parametrize('bad',[('Jie','Hao'),(TITLE,'unrelated'),(EDITION,URL),(EDITION,EDITION+'2'),
                                (EDITION,'https://other.invalid/article.pdf'),(AX,AX+'4')])
def test_no_guessing_historical_pdfs(bad):
    assert declared_file(META,RECORD,P,1)==EDITION
    assert not declared_file(META.replace(*bad),RECORD,P,1)
    assert not declared_file('<h1>Verify you are human</h1>'+META,RECORD,P,1)


@pytest.mark.parametrize('mode',["correct","changed","gate","other_title"])
def test_earlier_archive_file_rechecked_by_version_and_title(tmp_path,monkeypatch,mode):
    payload=pdf(2 if mode=="changed" else 1,"Unrelated sample" if mode=="other_title" else TITLE)
    calls=responses(monkeypatch,{RECORD:(RECORD,403 if mode=='gate' else META),EDITION:(EDITION,payload)})
    dest=tmp_path/'checked.pdf'
    cfg={"read_timeout":5,"state_dir":str(tmp_path/'state'),"max_pdf_bytes":200000}
    r=earlier({**P,"_repair":{"replaced_version":2}},dest,cfg,[])
    assert calls==([RECORD] if mode=='gate' else [RECORD,EDITION])
    assert r["success"]==(mode=='correct')
    assert dest.is_file()==(mode=="correct")
    if r["success"]:
        assert validate_pdf(dest,P)["identity_evidence"]["version"]==1
