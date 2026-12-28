"""Exact scoped matches in validated material, kept separate from semantic recall."""
from collections import defaultdict
import json,re
from litgraph.search_text import fold
from litreading.rag_engine import search_terms
from review_writing.store import digest

FIELDS={'card':'card','layer':'layer','source':'source','content':None}
def norm(text):
    return re.sub(r'\s+',' ',fold(text)).replace('µ','μ').replace('‐','-')


def terms(query):
    return list(dict.fromkeys(norm(a or b) for a,b in re.findall(r'"([^"]+)"|([^\s"]+)',query.replace('“','"').replace('”','"')) if (a or b).strip()))


def snippet(text,parts):
    sample=norm(text)
    start=min((sample.find(w) for w in parts if w in sample),default=0)
    start=max(0,start-90)
    return ('…' if start else '')+text[start:start+460]+('…' if len(text)>start+460 else '')


def scoped(search,query,field,operator,offset,limit):
    parts=terms(query)
    kind=FIELDS[field]
    if not parts or len(parts)>100:raise ValueError('请提供 1–100 个检索词')
    overall=all if operator=='all' else any
    required=[]
    for part in parts:
        ts=list(dict.fromkeys(search_terms(part)))
        # Indexed Chinese bigrams are interleaved with single characters. Filter
        # candidates first, then verify the literal words against display text.
        if not ts:required.append(None);continue
        if re.fullmatch('[a-z0-9]+',part) and len(part)>=3:
            required.append('"'+part+'"*')
        else:
            tokens=sorted(ts,key=len,reverse=True)[:4]
            required.append('('+' AND '.join('"'+w+'"' for w in tokens)+')')
    if None in required and operator=='any':required=[]
    expression=(' AND ' if operator=='all' else ' OR ').join(x for x in required if x)
    with search._db() as db:
        db.execute('BEGIN')
        generation=db.execute("SELECT value FROM settings WHERE key='updated'").fetchone()
        key=('scope',field,operator,query,generation[0] if generation else None)
        cached=search._query_cache.get(key)
        if cached is None:
            params=[]
            sql='SELECT c.id,c.paper_id,c.kind,c.payload FROM chunks c '
            clauses=[]
            if expression:
                sql+='JOIN chunks_fts ON chunks_fts.id=c.id '
                clauses.append('chunks_fts MATCH ?');params.append(expression)
            if kind:clauses.append('c.kind=?');params.append(kind)
            if clauses:sql+='WHERE '+' AND '.join(clauses)
            if expression:sql+=' ORDER BY rank'
            by_paper=defaultdict(list)
            for row in db.execute(sql,params):
                pid=row['paper_id']
                if len(by_paper.get(pid,[]))>=3:continue
                payload=json.loads(row['payload'])
                kinds=payload.get('node_types') or []
                if kinds and all(t=='reference' for t in kinds):continue
                text=search._readable_text(payload['text'],row['kind'])
                value=norm(text)
                if overall(part in value for part in parts):
                    by_paper[pid].append({**payload,'text':snippet(text,parts),'source_kind':'published_reading'})
            cached=list(by_paper.items())
            search._query_cache[key]=cached
            while len(search._query_cache)>32:search._query_cache.popitem(last=False)
        rows=[search._publication(db.execute('SELECT * FROM papers WHERE paper_id=?',(pid,)).fetchone(),matches)
              for pid,matches in cached[offset:offset+limit]]
    return {'total':len(cached),'results':rows,'search_mode':field,'offset':offset,'limit':limit,
            'page_key':digest(key),'index_refreshing':search._refreshing,'screened_out':[],'screened_out_total':0}
