"""Restore metadata excerpts to exact source slices, without fuzzy scientific matching."""
import re
from litreading.validation import _matches


# Only grammatical words may change their initial letter when an excerpt is
# lifted out of a sentence. Do not case-fold units, variables or the full quote.
_INITIAL_WORDS = {"the", "this", "these", "those", "that", "there", "their", "they",
                  "we", "our", "here", "however", "furthermore"}


def align_metadata_quotes(paper, quotes):
    """Return exact quotes and an audit of unique, conservative corrections.

    Exact source excerpts retain the previous contract. A non-exact excerpt may
    only differ in whitespace or the first letter of a whitelisted initial word;
    a single match across this paper's two fields is required for a correction.
    """
    fields = {"abstract": paper.get("abstract") or "", "title": paper.get("title") or ""}
    aligned, repairs = [], []
    for index, quote in enumerate(quotes):
        if quote.strip() and any(quote in text for text in fields.values()):
            aligned.append(quote)
            continue
        candidate = quote.strip()
        variants = [(candidate, "whitespace")]
        first = re.match(r"([A-Za-z]+)\s", candidate)
        if first and first[1].lower() in _INITIAL_WORDS:
            variants.append((candidate[0].swapcase()+candidate[1:], "initial_word_case"))
        found = {}
        for variant, method in variants:
            for field, text in fields.items():
                for start, end in _matches(text, variant, whitespace=True):
                    if method == "initial_word_case" and start and text[start-1].isalnum():
                        continue
                    found.setdefault((field, start, end), method)
        if len(found) != 1:
            raise ValueError(
                f"METADATA_QUOTE_MISMATCH: paper_id={paper['paper_id']}; quote_index={index}; "
                f"source_matches={len(found)}; quote={quote[:200]!r}. "
                "请从该篇标题或摘要逐字复制，保留大小写、数字、单位和标点；不要改写或跨论文引用。")
        (field, start, end), method = next(iter(found.items()))
        exact = fields[field][start:end]
        aligned.append(exact)
        repairs.append({"paper_id": paper["paper_id"], "quote_index": index, "field": field,
                        "start": start, "end": end, "method": method, "before": quote, "after": exact})
    return aligned, repairs
