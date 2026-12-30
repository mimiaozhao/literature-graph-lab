"""Keep publisher/file failures separate from incidental bibliographic API limits."""

FILE_PROVIDERS=frozenset({"scansci-pdf:direct_url","scansci-pdf:indexed_open_copy","scansci-pdf:arxiv_editions",
                          "scansci-pdf:repository","repository"})


def failure_code(attempts,institution_issue=None):
    """Prefer verification, the actual file response, then the available route."""
    errors=[a.get("error") for a in attempts if a.get("error")]
    direct=[a.get("error") for a in attempts if a.get("provider") in FILE_PROVIDERS and a.get("error")]
    if institution_issue in {"publisher_verification_required","publisher_access_required",
                             "publisher_redirect_requires_user","paper_identity_mismatch"}:
        return institution_issue
    if any(e in {"access_required","browser_action_required","source_access_blocked"} for e in direct):
        return "source_access_blocked"
    for e in direct:
        if e not in {"not_found","no_matching_file","prior_source_blocked"}:
            return e
    if institution_issue:
        return institution_issue
    if errors and all(e=="rate_limited" for e in errors):
        return "rate_limited"
    if any(e in ("access_required","browser_action_required") for e in errors):
        return "source_access_blocked"
    return "no_verified_pdf_available"
