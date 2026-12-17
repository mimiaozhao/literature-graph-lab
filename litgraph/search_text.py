"""Shared normalization for finding a publication, independent of full-text ranking."""
import re
import unicodedata
from urllib.parse import unquote


def fold(value):
    text = unicodedata.normalize("NFKC", str(value or "")).casefold()
    text = re.sub("[\u00ad\u200b\ufeff]", "", text)
    return re.sub("[‐‑‒–—−]", "-", text).strip()


def doi_query(value):
    """Recognize a standalone DOI or resolver link, not prose containing a DOI."""
    text = fold(value)
    if len(text) >= 2 and (text[0], text[-1]) in [
            ('"', '"'), ("“", "”"), ("<", ">"), ("(", ")"), ("[", "]")]:
        text = text[1:-1].strip()
    text = re.sub(r'^doi\s*:\s*', '', text)
    resolver = re.match(r'^(?:https?://)?(?:dx\.)?doi\.org/', text)
    if resolver:
        text = re.split(r'[?#]', text[resolver.end():], 1)[0]
    text = fold(unquote(text)).rstrip('.,;。')
    if text.endswith(")") and text.count(")") > text.count("("):
        text = text[:-1]
    return text if re.fullmatch(r"10\.\d{4,9}/\S+", text) else None


def words(text):
    clean = unicodedata.normalize("NFKD", fold(text))
    clean = ''.join(c for c in clean if not unicodedata.combining(c))
    return re.sub(r'[\W_]+', ' ', clean).strip()


def authors_of(values):
    if not isinstance(values, list):
        values = [values]
    for author in values:
        if isinstance(author, dict):
            author = (author.get('display_name') or author.get('name')
                      or ' '.join(str(author.get(k) or '') for k in ('firstName','lastName')))
        name = words(author)
        if name:
            yield name


def author_matches(terms, name):
    # Never combine the first name of one author with the surname of another.
    parts = name.split()
    return bool(terms) and all(term in parts or
                               (len(term) == 1 and any(word.startswith(term) for word in parts)) or
                               (re.search(r'[\u3400-\u9fff]',term) and term in name)
                               for term in terms)
