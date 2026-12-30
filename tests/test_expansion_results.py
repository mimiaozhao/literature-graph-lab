from litreader.expansion_results import annotate,blocking_reason


def test_link_a_nearly_identical_companion_without_biasing_download_counts():
    title="Automatic generation of high quality computational meshes with a lightweight model"
    failed={"paper_id":"article","doi":"10.1234/pub","title":title,"year":2025,"status":"failed"}
    peer={"paper_id":"pre","doi":"10.48550/arxiv.2501.12345","title":title,"year":2025,
          "status":"success","pdf_url":"/api/v1/files/v1"}
    papers={name:{"contributors":["Ali Doe","Jay Smith"]} for name in ["article","pre"]}
    abstract=" ".join("token"+str(i) for i in range(90))
    candidates={"article":{"abstract":abstract},"pre":{"abstract":abstract+" additional"}}
    annotate([failed,peer],papers,candidates)
    assert failed['related_version']=={"paper_id":"pre","doi":peer["doi"],"pdf_url":peer["pdf_url"],"kind":"preprint"}
    assert failed["status"]=="failed" and "file_id" not in failed and "pdf_url" not in failed
    failed.pop("related_version")
    annotate([failed,peer],papers,{"article":{"abstract":"similar title alone"}})
    assert "related_version" not in failed
    annotate([failed,peer],{**papers,"article":{"contributors":["Alex Doe","Jay Smith"]}},candidates)
    assert "related_version" not in failed


def test_http_error_reports_only_host_and_status_for_the_file_source():
    row={"status":"failed","attempts":[{"provider":"scansci-pdf:openalex_oa","events":[{"status_code":429,"url":"https://api.openalex.org/"}]}]}
    assert blocking_reason(row) is None
    row["attempts"].append({"provider":"scansci-pdf:indexed_open_copy","events":[{"status_code":405,
                             "url":"https://archive.example/paper.pdf?signature=secret"}]})
    issue=blocking_reason(row)
    assert issue["http_status"]==405 and issue["host"]=="archive.example"
    assert "secret" not in str(issue)
    assert blocking_reason({**row,"status":"success"}) is None


def test_a_metadata_rate_limit_cannot_establish_missing_campus_access():
    row={"status":"failed","attempts":[{"provider":"scansci-pdf:openalex_oa","error":"not_found"},
        {"provider":"scansci-pdf:semantic_scholar","error":"rate_limited"}]}
    result=blocking_reason(row)
    assert result["kind"]=="no_open_copy" and "限流" in result["message"]
    assert "无权限" not in result["message"]
