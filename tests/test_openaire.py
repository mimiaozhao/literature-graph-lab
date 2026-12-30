"""Anonymous additional repository records must be tied to the selected DOI."""
import json
from copy import deepcopy

import pytest
from litgraph.downloads import DownloadAdapter
from litgraph.openaire import ENDPOINT, locations, lookup
from litreader.expansion_results import retry_context
from test_failed_recheck import PAPER, TITLE, responses, CFG
from test_sciencedirect_handoff import content

LINK="https://university.example/accepted/paper.pdf"
DOI={"value":PAPER["doi"],"scheme":"doi"}
INSTANCE={"type":"Article","accessRight":{"label":"OPEN","code":"c_abf2"},"urls":[LINK],"pids":[DOI]}
PRODUCT={"mainTitle":TITLE,"type":"publication","pids":[DOI],"instances":[INSTANCE]}
PAYLOAD={"results":[PRODUCT]}


def test_openaire_only_exact_publication_and_public_instance():
    assert locations(PAYLOAD,PAPER)==[(0,LINK)]
    for change in ({"pids":[]},{"mainTitle":"Different study"},{"type":"software"},{"isRetracted":True}):
        assert not locations({"results":[{**PRODUCT,**change}]},PAPER)
    for change in ({"accessRight":{"label":"CLOSED","code":"c_abf2"}},{"accessRight":{"code":"bad"}},
                   {"pids":[{"value":"10.1109/wrong","scheme":"doi"}]},
                   {"urls":[LINK.replace("https","http"),LINK+'?secret=1',LINK.replace('paper','preview')]},
                   {"type":"Preprint"}):
        assert not locations({"results":[{**PRODUCT,"instances":[{**INSTANCE,**change}]}]},PAPER)


@pytest.mark.parametrize('wrong',[False,True])
def test_new_source_uses_guarded_worker_and_normal_pdf_check(tmp_path,monkeypatch,wrong):
    prior={"attempts":[{"provider":"scansci-pdf:"+k,"error":"rate_limited" if k=="semantic_scholar" else "not_found"}
                       for k in ("direct_url","openalex_oa","semantic_scholar","europepmc","pmc")]}
    prior["attempts"][0]["events"]=[{"url":"https://blocked.example/x.pdf","status_code":503}]
    repair=retry_context(prior,new_sources_only=True)
    assert set(repair['skip_hosts'])=={'blocked.example'}
    record={**PAPER,'urls':{'pdf':'https://blocked.example/x.pdf'}}
    payload=deepcopy(PAYLOAD)
    payload["results"][0]["instances"][0]["urls"].insert(0,'https://blocked.example/other.pdf')
    calls=responses(monkeypatch,{ENDPOINT:(ENDPOINT,json.dumps(payload)),
                                 LINK:(LINK,content('10.1234/other' if wrong else PAPER['doi'],TITLE))})
    adapter=DownloadAdapter(tmp_path,{"download":{"strategy":"campus_then_scihub"}})
    def worker(paper,provider,target,**kw):
        assert provider=='openaire'
        return lookup(paper,target,{**CFG,"denied_sources":paper["_repair"]["blocked_hosts"]},[])
    monkeypatch.setattr(adapter,"_worker",worker)
    monkeypatch.setattr(adapter,"_skill_worker",lambda *a,**kw:pytest.fail("fallback not allowed"))
    r=adapter.download(record,tmp_path/"files",repair=repair)
    assert calls==[ENDPOINT,LINK]
    assert (r['status']=='success')!=wrong
    assert (r['identity_status']=='verified')!=wrong
    if not wrong:
        assert r['provider']=='scansci-pdf:openaire'


def test_new_archive_does_not_seek_file_after_rate_limit_or_denied_source(tmp_path,monkeypatch):
    for body in (429,json.dumps(PAYLOAD),'<html>blocked</html>'):
        calls=responses(monkeypatch,{ENDPOINT:(ENDPOINT,body)})
        p={**PAPER,"_repair":{}}
        out=lookup(p,tmp_path/"no.pdf",{**CFG,"denied_sources":["university.example"]},[])
        assert not out['success'] and calls==[ENDPOINT] and not (tmp_path/"no.pdf").exists()
    calls=responses(monkeypatch,{})
    assert not lookup(PAPER,tmp_path/"no.pdf",CFG,[])["success"] and not calls
