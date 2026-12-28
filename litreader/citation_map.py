"""Citation layers over published reading packages and the graph's directed edges.

All local inputs are read-only. The derived reference index can be discarded.
Only an explicit expansion or download request persists new literature records.
"""
from __future__ import annotations
from collections import Counter, defaultdict, deque
from contextlib import closing
from pathlib import Path
import hashlib
import json
import re
import sqlite3
import threading
import time
import unicodedata

from litgraph.providers import DOI_RE, norm_title, normalize_doi
from litgraph.store import dumps
from review_writing.store import digest

VERSION=2
MATCH_VERSION=1
JOURNALS='reader_journal_factors'

_HEADING=re.compile(r"(?im)^[ \t]*(?:references|bibliography|参考文献)[ \t]*[:：]?[ \t]*$")
_ENTRY=re.compile(r"(?m)^[ \t]*(?:\[(\d{1,3})\]|(\d{1,3})\.)[ \t]*(?=\s|[A-Za-z\u3400-\u9fff])")
_SUPPLEMENT=re.compile(r"(?i)^(?:the )?(?:(?:electronic )?supplement(?:ary|al)|supporting) (?:materials?|information|data|files?)\.?$")


def reference_entries(nodes):
    """Split merged bibliography blocks, retaining the exact package node and page.

    Some two-column layouts store numbered references under 'paragraph', out
    of reading order. A numbered paragraph alone is insufficient evidence.
    """
    in_refs=False
    for node in nodes:
        raw=(node.get('content') or '').strip()
        if not raw:continue
        typed=node.get('node_type')=='reference'
        if not typed and node.get('node_type') not in ('paragraph','heading','section','section_heading'):continue
        heading=_HEADING.search(raw)
        if heading:
            in_refs=True
            raw=raw[heading.end():].strip()
        if not raw or not (typed or in_refs):continue
        matches=list(_ENTRY.finditer(raw))
        if not typed and (not matches or matches[0].start()>2):continue
        page=next((v['pdf_page'] for v in node.get('source_locations',[]) if v.get('pdf_page')),None)
        starts=[0]
        if matches and matches[0].start()<=2:
            previous=int(matches[0][1] or matches[0][2])
            for m in matches[1:]:
                number=int(m[1] or m[2])
                if number==previous+1:
                    starts.append(m.start());previous=number
        for a,b in zip(starts,starts[1:]+[len(raw)]):
            part=raw[a:b].strip()
            if not typed and (len(part)<40 or not re.search(r"\b(?:18|19|20)\d{2}[a-z]?\b|10\.\d{4,9}/",part)):continue
            yield [node['node_id'],page,part]


def title_words(t):
    text=unicodedata.normalize('NFKC',str(t or '')).replace('\u00ad','')
    text=re.sub(r'(?<=\w)-[ \t]*\r?\n(?=\w)', '',text)
    return norm_title(text).replace('_',' ').split()


def index_titles(rows):
    """Index long complete titles, with a second key for ambiguous typesetting hyphens."""
    titles=defaultdict(set);prefixes=defaultdict(set)
    for pid,paper in rows.items():
        title=paper['title']
        if paper['stub'] or len(title)<12:continue
        for words in (title_words(title),joined_words(title)):
            if len(words)<2:continue
            titles[tuple(words)].add(pid)
            if len(words)>=4 and len(title)>23:prefixes[tuple(words[:4])].add(len(words))
    return titles,prefixes


def joined_words(text):
    return title_words(re.sub(r'(?<=\w)[-‐‑–]\s*(?=\w)','',text))


def matching_titles(text,dois,rows,titles,prefixes):
    """Require unique identity across both tokenizations and any printed DOI."""
    found=set()
    variants=[title_words(text)]
    if re.search(r'[-‐‑–]\s*\n',text):
        variants.append(joined_words(text))
    for w in variants:
        for i in range(len(w)-3):
            for length in prefixes.get(tuple(w[i:i+4]),()):
                if len(w)-i<length:continue
                for pid in titles.get(tuple(w[i:i+length]),()):
                    if not dois or rows[pid]['doi'] in dois:found.add(pid)
    # For short titles require a complete, punctuation-delimited title,
    # the first author's surname and the publication year in the same entry.
    for part in re.split(r'\.\s+',text)[1:]:
        if not 11<=len(part)<=80:continue
        for pid in titles.get(tuple(title_words(part)),()):
            p=rows[pid]
            if dois and p['doi'] not in dois:continue
            name=title_words(str(p.get('author') or '').split(',')[0])
            if not name or len(name[-1])<4 or name[-1] not in title_words(text[:95]):continue
            if p.get('year') and str(p['year']) in title_words(text):found.add(pid)
    return found


def jname(value):
    return ' '.join(title_words(value))


def explicit_dois(text):
    for found in DOI_RE.finditer(unicodedata.normalize('NFKC',text)):
        value=found[0].rstrip('.,;:，。、；]}')
        while value.endswith(')') and value.count(')')>value.count('('):value=value[:-1]
        doi=normalize_doi(value)
        if doi and len(doi)<250:yield doi


def factor_key(issn,title):
    issn=re.sub(r'[^0-9X]','',str(issn or '').upper())
    if len(issn)==8:return 'issn:'+issn
    return 'journal:'+jname(title) if title else ''


def citation_count(paper):
    metrics=paper.get('metrics') or {}
    for provider in ('openalex','semantic_scholar','crossref'):
        m=metrics.get(provider) or {}
        val=m.get('citation_count')
        if type(val) is int and val>=0:return val,provider,m.get('fetched_at','')
    return None,'',''


def layers(seed,neighbors,depth=0):
    """Shortest directed chain. Every paper appears once, even with loops and diamonds."""
    seen={seed:0};q=deque([seed]);parents=defaultdict(list);more=False
    while q:
        parent=q.popleft();level=seen[parent]+1
        for pid in sorted(neighbors.get(parent,())):
            if depth and level>depth:
                if pid not in seen:more=True
                continue
            if pid not in seen:
                seen[pid]=level
                q.append(pid)
            if level==seen[pid]:parents[pid].append(parent)
    return seen,parents,more


class CitationMap:
    def __init__(self,service):
        self.service=service;self.store=service.lab.store
        self.base=service.root/'.state/reader/citation-map'
        self._lock=threading.RLock()
        self._snapshot=None;self._stamp=None;self._at=0.

    def invalidate(self):
        with self._lock:self._snapshot=None

    def references(self,packages,rows,aliases):
        """Keep the expensive title join only for the exact catalog and source-map revision."""
        if not packages:return
        self.base.mkdir(parents=True,exist_ok=True)
        base=(self.service.root/'readings').resolve()
        catalog=digest([MATCH_VERSION,aliases,[(pid,p['title'],p['doi'],p['author'],p['year'],p['stub'])
                                             for pid,p in sorted(rows.items())]])
        titles=None
        with closing(sqlite3.connect(self.base/'references.sqlite3',timeout=30)) as cache:
            cache.execute("create table if not exists refs(rid text primary key, stamp text, body text)")
            cache.execute("create table if not exists matches(rid text primary key, stamp text, body text)")
            previous={rid:(key,data) for rid,key,data in cache.execute('select rid,stamp,body from matches')}
            for pid,p in packages.items():
                try:
                    if pid not in rows:continue
                    path=Path(p['package_path'])/'source_map.json'
                    if not path.resolve().is_relative_to(base):continue
                    stat=path.stat()
                    stamp=digest([VERSION,p['source_map_sha256'],stat.st_size,stat.st_mtime_ns,stat.st_ctime_ns])
                    tag=digest([pid,catalog,stamp])
                    saved=previous.get(p['id'])
                    if saved and saved[0]==tag:
                        try:
                            hits,missing=json.loads(saved[1])
                        except (ValueError,TypeError):
                            pass
                        else:
                            yield pid,hits,missing
                            continue
                    old=cache.execute('select body from refs where rid=? and stamp=?',(p['id'],stamp)).fetchone()
                    if old:items=json.loads(old[0])
                    else:
                        raw=path.read_bytes()
                        if hashlib.sha256(raw).hexdigest()!=p['source_map_sha256']:continue
                        items=list(reference_entries(json.loads(raw)['nodes']))
                        cache.execute('insert or replace into refs values(?,?,?)',(p['id'],stamp,dumps(items)))
                    if titles is None:titles=index_titles(rows)
                    hits=[];missing=0
                    for nid,page,text in items:
                        dois=set(explicit_dois(text))
                        alias='doi:'+next(iter(dois)) if len(dois)==1 else ''
                        resolved=aliases.get(alias,alias)
                        if alias and resolved in rows:
                            target=resolved;kind='doi'
                        else:
                            found=matching_titles(text,dois,rows,*titles)
                            if len(found)!=1 or pid in found:
                                missing+=1;continue
                            target=next(iter(found));kind='title'
                        if target==pid:continue
                        hits.append([target,{'source':'reference','reading_id':p['id'],'node_id':nid,'page':page,
                                             'reference':' '.join(text.split())[:480],'match':kind}])
                    cache.execute('insert or replace into matches values(?,?,?)',(p['id'],tag,dumps([hits,missing])))
                    yield pid,hits,missing
                except (OSError,KeyError,ValueError,TypeError):continue
            cache.commit()

    def snapshot(self,refresh=False):
        with self._lock:
            with self.store.tx() as db:
                stamp=(db.execute('select count(*),max(rowid) from graph_edges').fetchone()[:],
                       db.execute('select count(*),max(rowid) from aliases').fetchone()[:],
                       db.execute('select count(*),max(rowid) from papers').fetchone()[:],
                       db.execute("select count(*),max(rowid) from records where kind in ('files','readings','primary_pdfs',?)",(JOURNALS,)).fetchone()[:])
                if not refresh and self._snapshot and stamp==self._stamp and time.monotonic()-self._at<90:
                    return self._snapshot
                aliases=dict(db.execute('select alias,paper_id from aliases'))
                papers={k:json.loads(raw) for k,raw in db.execute('select id,data from papers')}
                edges=[json.loads(row[0]) for row in db.execute('select data from graph_edges')]
                files=db.execute("""select json_extract(f.data,'$.paper_id'),json_extract(f.data,'$.path')
                   from records f left join records p on p.kind='primary_pdfs' and p.id=json_extract(f.data,'$.paper_id')
                   where f.kind='files' and json_extract(f.data,'$.identity_status')='verified'
                   and json_extract(f.data,'$.status') in ('success','cached','downloaded','open_access_downloaded','already_downloaded','imported')
                   and (json_extract(f.data,'$.primary_eligible') is not 0 or json_extract(p.data,'$.file_id')=f.id)""")
                ready=set()
                for k,filename in files:
                    if not filename or aliases.get(k,k) in ready:continue
                    try:
                        path=Path(filename)
                        if path.is_relative_to(self.service.root/'downloads') and path.is_file():ready.add(aliases.get(k,k))
                    except (OSError,ValueError):continue
            packages={}
            with self.service.knowledge.db() as knowledge:
                published={row['reading_id'] for row in knowledge.execute('select reading_id from publications')}
            for row in self.store.project('readings',('id','paper_id','status','source_map_sha256','package_path')):
                if row['id'] in published and row['status']=='ready':
                    packages[aliases.get(row['paper_id'],row['paper_id'])]=row
            rows={}
            for pid,p in papers.items():
                title=p.get('title') or pid
                doi=normalize_doi(p.get('doi') or (p.get('ids') or {}).get('doi'))
                year=p.get('year')
                year=int(year) if str(year).isdigit() and 1000<=int(year)<=2999 else None
                score,provider,fetched=citation_count(p)
                venue=p.get('venue') or p.get('journal') or ''
                if isinstance(venue,dict):venue=venue.get('display_name') or venue.get('name') or ''
                issn=p.get('issn') or []
                if not isinstance(issn,list):issn=[issn]
                authors=p.get('authors') or ['']
                first=authors[0] if isinstance(authors,list) else authors
                author=first.get('name') or first.get('display_name') or '' if isinstance(first,dict) else str(first)
                rows[pid]={'id':pid,'title':title,'doi':doi,'year':year,'venue':str(venue),
                           'author':author,
                           'issn':issn,'citations':score,'metric_source':provider,'metric_date':fetched,
                           'reading_id':packages.get(pid,{}).get('id'),'available':pid in ready or pid in packages,
                           'stub':p.get('metadata_status') in ('reference_stub','unresolved_reference')}
            def lookup(pid):return aliases.get(pid,pid)
            links=defaultdict(list);outgoing=defaultdict(set);incoming=defaultdict(set)
            def add(src,dst,details):
                a=lookup(src);b=lookup(dst)
                if a==b or a not in rows or b not in rows:return
                if any(not rows[k]['doi'] and _SUPPLEMENT.fullmatch(rows[k]['title'].strip()) for k in (a,b)):return
                outgoing[a].add(b);incoming[b].add(a)
                if details not in links[a,b]:links[a,b].append(details)
            for edge in edges:
                if edge.get('kind')=='citation':
                    add(edge['source'],edge['target'],{'source':edge.get('provider') or 'graph'})
            unresolved=Counter()
            for src,refs,missing in self.references(packages,rows,aliases):
                unresolved[src]=missing
                for target,detail in refs:add(src,target,detail)
            self._snapshot=(rows,outgoing,incoming,links,aliases,unresolved)
            self._stamp=stamp;self._at=time.monotonic()
            return self._snapshot

    def build(self,seed,direction,depth,refresh=False):
        rows,refs,cites,links,aliases,unresolved=self.snapshot(refresh)
        seed=aliases.get(seed,seed)
        if seed not in rows:raise ValueError('未找到起点论文')
        # Search each direction independently. Switching direction mid-path
        # would include siblings that neither cite the seed nor precede it.
        searches={k:layers(seed,graph,depth) for k,graph in (('references',refs),('citations',cites))
                  if direction==k or direction=='both'}
        more=any(result[2] for result in searches.values())
        seen={};via={}
        for name,(dist,_,_) in searches.items():
            for pid,n in dist.items():
                if pid not in seen or n<seen[pid]:
                    seen[pid]=n;via[pid]=name
        factors=self.factors()
        result=[]
        for pid,n in seen.items():
            p=rows[pid]
            keys=[factor_key(v,'') for v in p['issn']]+[factor_key(None,p['venue'])]
            factor=next((factors[k] for k in keys if k in factors),None)
            travel=via[pid]
            path=searches[travel][1][pid]
            def has_text(parent):
                edge=(parent,pid) if travel=='references' else (pid,parent)
                return any(s.get('reading_id') for s in links.get(edge,()))
            path=sorted(path,key=lambda prev:not has_text(prev))
            parent=path[0] if path else None
            pair=(parent,pid) if travel=='references' else (pid,parent)
            routes={k:dist[1][pid] for k,dist in searches.items() if pid in dist[0]} if direction=='both' else {}
            if routes:routes[travel]=path
            result.append({**p,'round':n,'via':travel,'parents':path,'routes':routes,
                          'reference_verified':bool(parent and has_text(parent)),
                          'linked_by':len(cites.get(pid,set()).intersection(seen)),
                          'local_in':len(cites.get(pid,())),'local_out':len(refs.get(pid,())),
                          'source':links.get(pair,[]),'jif':factor['value'] if factor else None,
                          'jif_year':factor['year'] if factor else None})
        result.sort(key=lambda p:(p['round'],-(p['citations'] or 0),-p['linked_by'],p['id']))
        return {'seed':seed,'direction':direction,'depth':depth,'further':more,'papers':result,
                'max_round':max(seen.values()),'unmatched':unresolved[seed],
                'loaded_edges':len(links),'snapshot':digest([seed,direction,depth,
                    sorted((p['id'],p['round'],p['via'],p['parents'],p['doi'],p['title']) for p in result)]),
                'factor_count':len({id(v) for v in factors.values()})}

    def factors(self):
        try:values=self.store.get(JOURNALS,'local')['rows']
        except KeyError:return {}
        factors={}
        for row in values:
            for key in [factor_key(row.get('issn'),''),factor_key(None,row.get('journal'))]:
                if key and (key not in factors or factors[key]['year']<row['year']):factors[key]=row
        return factors
