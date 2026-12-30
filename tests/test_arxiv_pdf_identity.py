"""Narrow equivalence between an arXiv DOI and its first-page arXiv stamp."""
import pymupdf as fitz
import pytest

from litgraph.downloads import validate_pdf
from litgraph.providers import extract_pdf_metadata

TITLE = "Energy-conserving equivariant GNN for elasticity of lattice architected metamaterials"
ARXIV_DOI = "10.48550/arxiv.2401.16914"
STAMP = "arXiv:2401.16914v2  [cs.LG]  20 Mar 2024"


def make_pdf(path, *, stamp=STAMP, stamp_position="margin", title=TITLE, extra=""):
    doc = fitz.open()
    page = doc.new_page(width=612, height=792)
    # Match the paper's line-end typesetting break; title normalization must
    # remove only the line-break hyphen while retaining the existing threshold.
    if title == TITLE:
        page.insert_text((70, 90), "Energy-conserving equivariant GNN for elas-", fontsize=14)
        page.insert_text((70, 108), "ticity of lattice architected metamaterials", fontsize=14)
    else:
        page.insert_text((70, 90), title, fontsize=14)
    if stamp:
        if stamp_position == "margin":
            page.insert_text((25, 560), stamp, rotate=90, fontsize=18)
        elif stamp_position == "body":
            page.insert_text((70, 160), stamp, fontsize=10)
        elif stamp_position == "references":
            page.insert_text((70, 160), "References", fontsize=12)
            page.insert_text((70, 180), stamp, fontsize=10)
    if extra:
        page.insert_text((70, 200), extra, fontsize=10)
    doc.save(path)
    doc.close()


def test_exact_arxiv_stamp_verifies_as_separate_equivalence_evidence(tmp_path):
    path = tmp_path / "arxiv.pdf"
    make_pdf(path)
    meta = extract_pdf_metadata(path)
    assert meta["doi_candidates"] == []
    assert meta["publication_dois"] == []
    assert meta["arxiv_stamps"] == [{
        "arxiv_id": "2401.16914", "version": 2, "page": 1,
        "bbox": meta["arxiv_stamps"][0]["bbox"], "text": STAMP,
    }]
    result = validate_pdf(path, {"doi": ARXIV_DOI, "title": TITLE})
    assert result["valid"] and result["identity_status"] == "verified"
    assert result["identity_evidence"]["kind"] == "arxiv_id_equivalence"
    assert result["identity_evidence"]["arxiv_id"] == "2401.16914"
    assert result["identity_evidence"]["version"] == 2


@pytest.mark.parametrize("stamp,position", [
    ("arXiv:2401.16915v2  [cs.LG]  20 Mar 2024", "margin"),
    ("arXiv:2401.16914  [cs.LG]  20 Mar 2024", "margin"),
    ("arXiv:2401.16914v0  [cs.LG]  20 Mar 2024", "margin"),
    (STAMP, "body"),
    (STAMP, "references"),
])
def test_wrong_or_non_stamp_arxiv_identifier_does_not_verify(tmp_path, stamp, position):
    path = tmp_path / "not-identity.pdf"
    make_pdf(path, stamp=stamp, stamp_position=position)
    result = validate_pdf(path, {"doi": ARXIV_DOI, "title": TITLE})
    assert not result["valid"]
    assert result["identity_status"] == "unverified"


def test_arxiv_stamp_does_not_verify_journal_doi(tmp_path):
    path = tmp_path / "journal-doi.pdf"
    make_pdf(path)
    result = validate_pdf(path, {"doi": "10.1234/journal.article", "title": TITLE})
    assert not result["valid"] and result["error"] == "doi_not_found_in_front_matter"


def test_arxiv_stamp_requires_expected_doi(tmp_path):
    path = tmp_path / "no-expected-doi.pdf"
    make_pdf(path)
    result = validate_pdf(path, {"doi": "", "title": TITLE})
    assert not result["valid"] and result["error"] == "expected_doi_required_for_automatic_verification"


def test_arxiv_stamp_does_not_override_wrong_title(tmp_path):
    path = tmp_path / "wrong-title.pdf"
    make_pdf(path, title="An entirely unrelated paper")
    result = validate_pdf(path, {"doi": ARXIV_DOI, "title": TITLE})
    assert not result["valid"] and result["error"] == "title_mismatch"


def test_arxiv_stamp_does_not_override_conflicting_explicit_doi(tmp_path):
    path = tmp_path / "conflicting-doi.pdf"
    make_pdf(path, extra="doi:10.9999/other.article")
    result = validate_pdf(path, {"doi": ARXIV_DOI, "title": TITLE})
    assert not result["valid"] and result["error"] == "doi_mismatch"


def test_arxiv_stamp_does_not_override_conflicting_publication_badge(tmp_path):
    path = tmp_path / "conflicting-publication-badge.pdf"
    make_pdf(path)
    doc = fitz.open(path)
    doc[0].insert_link({
        "kind": fitz.LINK_URI,
        "from": fitz.Rect(70, 200, 90, 220),
        "uri": "https://crossmark.crossref.org/dialog/?doi=10.9999%2Fother.article&domain=pdf",
    })
    doc.saveIncr()
    doc.close()
    result = validate_pdf(path, {"doi": ARXIV_DOI, "title": TITLE})
    assert not result["valid"]


def test_u064_style_pdf_without_arxiv_stamp_remains_unverified(tmp_path):
    path = tmp_path / "no-arxiv-stamp.pdf"
    make_pdf(path, stamp=None)
    result = validate_pdf(path, {"doi": "10.48550/arxiv.2607.22019", "title": TITLE})
    assert not result["valid"] and result["error"] == "doi_not_found_in_front_matter"


def test_import_preserves_identifier_equivalence_provenance(tmp_path):
    from litgraph.downloads import DownloadAdapter
    path=tmp_path/'source.pdf';make_pdf(path)
    adapter=DownloadAdapter(tmp_path/'adapter')
    result=adapter.import_pdf(path,{'id':'doi:'+ARXIV_DOI,'doi':ARXIV_DOI,'title':TITLE},tmp_path/'downloads')
    assert result['status']=='success'
    assert result['identity_evidence']['kind']=='arxiv_id_equivalence'
    assert result['identity_evidence']['version']==2
    assert path.exists()


def test_real_compound_hyphen_at_line_end_remains_accepted(tmp_path):
    path=tmp_path/'compound-title.pdf'
    doc=fitz.open();page=doc.new_page()
    page.insert_text((70,90),'Energy-',fontsize=12)
    page.insert_text((70,108),'conserving equivariant GNN for elasticity of lattice architected metamaterials',fontsize=10)
    page.insert_text((70,200),'doi:'+ARXIV_DOI,fontsize=10)
    doc.set_metadata({'title':'Deliberately irrelevant metadata title'})
    doc.save(path);doc.close()
    assert validate_pdf(path,{'doi':ARXIV_DOI,'title':TITLE})['valid']

@pytest.mark.parametrize("left,width,height,shift,size,ok",[
    (58,612,792,0,20,True),(40,544,743,0,20,True),
    (70,612,792,0,20,False),(58,612,792,80,20,False),
    (58,612,792,0,17,False),(50,408,618,0,20,False)])
def test_shifted_arxiv_stamp_must_have_full_signature(tmp_path,left,width,height,shift,size,ok):
    path=tmp_path/'margin.pdf'
    with fitz.open() as d:
        page=d.new_page(width=width,height=height)
        page.insert_text((68,95),TITLE,fontsize=8)
        length=fitz.get_text_length(STAMP,fontsize=size)
        page.insert_text((left,(height+length)/2+shift),STAMP,rotate=90,fontsize=size)
        d.save(path)
    assert validate_pdf(path,{"title":TITLE,"doi":ARXIV_DOI})["valid"] is ok
    assert not validate_pdf(path,{"title":TITLE,"doi":"10.48550/arxiv.2401.16915"})["valid"]
