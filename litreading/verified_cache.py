"""Cache successful source verification; any declared-file change invalidates it."""
from collections import OrderedDict
from pathlib import Path
import threading
from .validation import validate_source

_cache=OrderedDict();_lock=threading.RLock()
def signature(root,source):
    paths={root/'source_map.json',root/'knowledge.json'}
    declared=[source['paper'].get('source_path','source/original.pdf'),source.get('raw_layout_path')]
    declared += [p.get('image_path') for p in source.get('pages',[])]
    declared += [n.get('asset_path') for n in source.get('nodes',[])]
    for value in filter(None,declared):
        path=(root/value).resolve()
        if not path.is_relative_to(root):raise ValueError('PACKAGE_PATH_INVALID')
        paths.add(path)
    return tuple((str(p),p.stat().st_size,p.stat().st_mtime_ns,p.stat().st_ctime_ns) for p in sorted(paths))

def verified_source(root):
    root=Path(root).resolve();key=str(root)
    with _lock:
        previous=_cache.get(key)
        if previous and signature(root,previous[1])==previous[0]:
            _cache.move_to_end(key);return previous[1]
    import json
    raw=json.loads((root/'source_map.json').read_text(encoding='utf-8-sig'))
    before=signature(root,raw);source=validate_source(root)
    after=signature(root,source)
    if after!=before:raise ValueError('SOURCE_CHANGED_DURING_VERIFICATION')
    with _lock:
        _cache[key]=(after,source)
        while len(_cache)>32:_cache.popitem(last=False)
    return source
