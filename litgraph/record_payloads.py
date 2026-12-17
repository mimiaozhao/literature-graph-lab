"""Immutable large payloads kept outside frequently polled session records."""
import hashlib,json

def encode(value):return json.dumps(value,ensure_ascii=False,separators=(',',':'))

def freeze(db,value):
    raw=encode(value);key='payload_'+hashlib.sha256(raw.encode()).hexdigest()
    db.execute('INSERT OR IGNORE INTO record_payloads VALUES(?,?)',(key,raw))
    return {'payload_ref':key}

def compact_novelty(db,value):
    result=dict(value)
    result['storage_version']=1
    result['retrieval_cache']={k:freeze(db,v) if isinstance(v,list) and len(encode(v))>32768 else v
        for k,v in value.get('retrieval_cache',{}).items()}
    history=[]
    for entry in value.get('history',[]):
        if 'payload_ref' not in entry and len(encode(entry))>65536:
            summary={k:entry[k] for k in ('revision','proposition','updated_at','comparisons') if k in entry}
            summary.update(freeze(db,entry));history.append(summary)
        else:history.append(entry)
    result['history']=history
    return result
