"""Cache successful source verification; any declared-file change invalidates it."""
from collections import OrderedDict
from pathlib import Path
import hashlib
import json
import threading
from .validation import validate_source
from .parser import sha_file

_cache=OrderedDict();_lock=threading.RLock()
_certificates=OrderedDict()
_HOT_LIMIT=32
_CERT_LIMIT=1536
def signature(root,source):
    paths={root/'source_map.json',root/'knowledge.json'}
    declared=[source['paper'].get('source_path','source/original.pdf'),source.get('raw_layout_path')]
    declared += [p.get('image_path') for p in source.get('pages',[])]
    declared += [n.get('asset_path') for n in source.get('nodes',[])]
    for value in filter(None,declared):
        path=(root/value).resolve()
        if not path.is_relative_to(root):raise ValueError('PACKAGE_PATH_INVALID')
        paths.add(path)
    rows=[]
    for p in sorted(paths):
        st=p.stat()
        rows.append((str(p),st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_ino))
    return tuple(rows)

def verified_source(root):
    root=Path(root).resolve();key=str(root)
    with _lock:
        previous=_cache.get(key)
        certificate=_certificates.get(key)
    # Keep a small proof of validation for manuscripts citing more than 32
    # papers. No parsed layout or PDF is retained in this second tier. Only
    # the same source bytes and an unchanged inventory can reuse a proof.
    blob=(root/'source_map.json').read_bytes()
    digest=hashlib.sha256(blob).digest()
    raw=previous[1] if previous and previous[0]==digest else json.loads(blob.decode('utf-8-sig'))
    before=signature(root,raw)
    if certificate==(digest,before):
        pdf=(root/raw['paper'].get('source_path','source/original.pdf')).resolve()
        if not pdf.is_relative_to(root) or sha_file(pdf)!=raw['paper']['sha256']:
            raise ValueError('SOURCE_SHA_MISMATCH: PDF differs from source_map')
        source=raw
    else:source=validate_source(root)
    after=signature(root,source)
    if after!=before or hashlib.sha256((root/'source_map.json').read_bytes()).digest()!=digest:
        raise ValueError('SOURCE_CHANGED_DURING_VERIFICATION')
    with _lock:
        _cache[key]=(digest,source);_cache.move_to_end(key)
        _certificates[key]=(digest,after);_certificates.move_to_end(key)
        while len(_cache)>_HOT_LIMIT:_cache.popitem(last=False)
        while len(_certificates)>_CERT_LIMIT:_certificates.popitem(last=False)
    return source
