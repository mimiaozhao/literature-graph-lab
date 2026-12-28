"""Shared library organization and version-bound cross-paper evidence network.

Citation edges, model comparisons and user judgements retain separate provenance.
No textual similarity is promoted into a scientific support relationship.
"""
from contextlib import contextmanager
import json,sqlite3,uuid
from pathlib import Path
from litgraph.store import now
from litreading.publication import publication_key

def dump(v):return json.dumps(v,ensure_ascii=False,separators=(',',':'))

class KnowledgeLibrary:
    def __init__(self,service):
        self.service=service;self.lab=service.lab;self.path=service.root/'.state/reader/knowledge.sqlite3'
        from .reading_labels import ReadingLabelProjection
        self.reading_labels=ReadingLabelProjection(self)
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db:db.executescript('''
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS publications(paper_id TEXT PRIMARY KEY,reading_id TEXT,stamp TEXT,metadata TEXT);
            CREATE TABLE IF NOT EXISTS cards(id TEXT PRIMARY KEY,paper_id TEXT,reading_id TEXT,card_id TEXT,data TEXT);
            CREATE INDEX IF NOT EXISTS cards_paper ON cards(paper_id);
            CREATE TABLE IF NOT EXISTS topics(id TEXT PRIMARY KEY,parent_id TEXT,title TEXT,description TEXT,origin TEXT,revision INTEGER);
            CREATE TABLE IF NOT EXISTS topic_attributes(id TEXT PRIMARY KEY,node_type TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS members(topic_id TEXT,paper_id TEXT,origin TEXT,PRIMARY KEY(topic_id,paper_id,origin));
            CREATE TABLE IF NOT EXISTS member_versions(topic_id TEXT,paper_id TEXT,reading_id TEXT,origin TEXT,PRIMARY KEY(topic_id,paper_id,reading_id,origin));
            CREATE TABLE IF NOT EXISTS notes(paper_id TEXT PRIMARY KEY,revision INTEGER,data TEXT,updated_at TEXT);
            CREATE TABLE IF NOT EXISTS relations(id TEXT PRIMARY KEY,source TEXT,target TEXT,kind TEXT,data TEXT);
            CREATE TABLE IF NOT EXISTS context_stamps(id TEXT PRIMARY KEY,stamp TEXT);
        ''')
        from .organization import LibraryOrganization
        self.organization=LibraryOrganization(self)

    @contextmanager
    def db(self):
        db=sqlite3.connect(self.path,timeout=30);db.row_factory=sqlite3.Row
        try:yield db;db.commit()
        except BaseException:db.rollback();raise
        finally:db.close()

    def sync_publications(self,selected):
        """Called after the corpus validator accepts a publication snapshot."""
        with self.db() as db:
            old={r['paper_id']:dict(r) for r in db.execute('SELECT * FROM publications')}
            for pid,(record,metadata,stamp) in selected.items():
                if pid in old and old[pid]['reading_id']==record['id'] and old[pid]['stamp']==stamp:continue
                package=Path(record['package_path'])
                knowledge=json.loads((package/'knowledge.json').read_text(encoding='utf-8-sig'))
                source=json.loads((package/'source_map.json').read_text(encoding='utf-8-sig'))
                nodes={n['node_id']:n for n in source['nodes']}
                db.execute('INSERT OR REPLACE INTO publications VALUES(?,?,?,?)',(pid,record['id'],stamp,dump(metadata)))
                for card in knowledge.get('cards',[]):
                    evidence=[]
                    for item in card.get('evidence',[]):
                        node=nodes.get(item.get('node_id'))
                        if node is None:continue
                        loc=(node.get('source_locations') or [{}])[0]
                        evidence.append({**item,'page':item.get('page') or loc.get('pdf_page'),'bbox':loc.get('bbox'),
                            'reading_id':record['id'],'source_version_id':record['source_version_id']})
                    value={**card,'card_id':card['id'],'evidence':evidence,'reading_id':record['id'],'paper_id':pid,
                        'knowledge_sha256':record.get('knowledge_sha256'),'source_version_id':record['source_version_id']}
                    key=record['id']+':'+card['id']
                    db.execute('INSERT OR REPLACE INTO cards VALUES(?,?,?,?,?)',(key,pid,record['id'],card['id'],dump(value)))
            for pid in set(old)-set(selected):db.execute('DELETE FROM publications WHERE paper_id=?',(pid,))
        self.sync_contexts()
        self.organization.invalidate()

    def sync_zotero(self):
        """Show newly imported folders even before the first reading is published."""
        with self.lab.store.tx() as source_db:aliases=dict(source_db.execute('SELECT alias,paper_id FROM aliases'))
        canonical=lambda pid:aliases.get(pid,pid)
        with self.db() as db:
            for col in self.lab.store.list('zotero_collections'):
                source=str(col.get('source_id',''));key='zotero:'+source+':'+col['key']
                parent='zotero:'+source+':'+col['parentCollection'] if col.get('parentCollection') else None
                db.execute('INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,1)',(key,parent,col.get('name',key),'Zotero 分类','zotero'))
            db.execute("DELETE FROM members WHERE origin='zotero'")
            for item in self.lab.store.list('zotero_items'):
                if not item.get('paper_id') or item.get('status')=='identity_conflict':continue
                for key in item.get('collections',[]):
                    db.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',('zotero:'+str(item.get('source_id',''))+':'+key,canonical(item['paper_id']),'zotero'))
        self.organization.invalidate()

    def sync_contexts(self):
        """Reuse existing classifications and confirmed session relationships."""
        self.sync_zotero()
        with self.lab.store.tx() as source_db:aliases=dict(source_db.execute('SELECT alias,paper_id FROM aliases'))
        canonical=lambda pid:aliases.get(pid,pid)
        with self.db() as db:
            sessions={s['id']:s for s in self.lab.store.list('reader_reviews')}
            for section in self.lab.store.list('reader_sections'):
                key='section:'+section['id'];requirement=section.get('requirement',{});sid=section.get('session_id','unknown')
                session=sessions.get(sid,{});active_sections=(session.get('research') or {}).get('sections')
                historical=active_sections is not None and section['id'] not in active_sections.values()
                parent=('review-history:' if historical else 'review:')+sid
                title=('历史目录 · ' if historical else '综述 · ')+(session.get('topic') or '已保存研究目录')
                db.execute('INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,1)',(parent,None,title,'目录与选文来自已保存的研究会话；历史目录保留其原阅读版本。','review'))
                ancestry=requirement.get('ancestors',[]);leaf={}
                for node in ancestry:
                    if node['id']==section.get('node_id'):leaf=node;continue
                    branch='review-branch:'+sid+':'+(section['id']+':' if historical else '')+node['id']
                    db.execute('INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,1)',(branch,parent,node['title'],node.get('question') or node.get('summary',''),'review'))
                    parent=branch
                db.execute('INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,?)',(key,parent,leaf.get('title') or section.get('title') or section.get('node_id',key),
                    leaf.get('question') or leaf.get('summary',''),'review',section.get('revision',1)))
                db.execute('DELETE FROM members WHERE topic_id=?',(key,))
                db.execute("DELETE FROM member_versions WHERE topic_id=? AND origin='review'",(key,))
                for rid in section.get('selected',[]):
                    try:pid=self.lab.canonical_paper_id(self.lab.reading.get(rid)['paper_id'])
                    except KeyError:continue
                    db.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(key,pid,'review'))
                    db.execute('INSERT OR IGNORE INTO member_versions VALUES(?,?,?,?)',(key,pid,rid,'review'))
            for header in self.lab.store.project('reader_novelty',('id','updated_at')):
                old=db.execute('SELECT stamp FROM context_stamps WHERE id=?',(header['id'],)).fetchone()
                if old and old[0]==header['updated_at']:continue
                s=self.service.novelty.get(header['id']);prefix='novelty:'+s['id']+':'
                db.execute('DELETE FROM relations WHERE id LIKE ?',(prefix+'%',))
                for aspect in (s.get('decomposition') or {}).get('aspects',[]):
                    key=prefix+aspect['id'];db.execute('INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,?)',
                        (key,None,aspect['title'],s['proposition'],'novelty',s['revision']))
                    db.execute('DELETE FROM members WHERE topic_id=?',(key,))
                for row in self.service.novelty.effective(s):
                    if row.get('excluded'):continue
                    try:pid=self.lab.canonical_paper_id(self.lab.reading.get(row['reading_id'])['paper_id'])
                    except KeyError:continue
                    topic=prefix+row['aspect_id'];db.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(topic,pid,'novelty'))
                    value={**row,'origin':'user_review' if row.get('human_annotation') else 'model_comparison',
                        'session_id':s['id'],'session_revision':s['revision'],'scientific_status':'requires_review'}
                    db.execute('INSERT OR REPLACE INTO relations VALUES(?,?,?,?,?)',(prefix+row['id'],topic,'paper:'+pid,
                        row.get('direction','untested'),dump(value)))
                db.execute('INSERT OR REPLACE INTO context_stamps VALUES(?,?)',(s['id'],header['updated_at']))

    def topics(self):
        with self.db() as db:
            topics=[dict(r) for r in db.execute('SELECT * FROM topics ORDER BY origin,title')]
            types=dict(db.execute('SELECT id,node_type FROM topic_attributes'))
            for topic in topics:topic['node_type']=types.get(topic['id'],'question' if topic['origin'] in {'review','novelty'} else 'topic')
            members={t['id']:set() for t in topics}
            for r in db.execute('SELECT topic_id,paper_id FROM members'):members.setdefault(r[0],set()).add(r[1])
        children={t['id']:[c['id'] for c in topics if c['parent_id']==t['id']] for t in topics}
        for topic in topics:
            todo=[topic['id']];seen=set();papers=set()
            while todo:
                key=todo.pop()
                if key in seen:continue
                seen.add(key);papers.update(members.get(key,()));todo.extend(children.get(key,()))
            topic['papers']=len(papers)
        return topics

    def save_topic(self,title,parent_id=None,description='',topic_id=None,expected_revision=0,node_type='topic'):
        if not str(title).strip() or len(title)>300:raise ValueError('TOPIC_TITLE_REQUIRED')
        if node_type not in {'topic','question','concept','method','condition'}:raise ValueError('INVALID_TOPIC_TYPE')
        with self.db() as db:
            key=topic_id or 'topic_'+uuid.uuid4().hex[:20];old=db.execute('SELECT * FROM topics WHERE id=?',(key,)).fetchone()
            if (old['revision'] if old else 0)!=expected_revision:raise ValueError('STALE_TOPIC_REVISION')
            if old and old['origin']!='user':raise ValueError('EDIT_TOPIC_AT_ITS_SOURCE')
            ancestor=parent_id;seen={key}
            while ancestor:
                if ancestor in seen:raise ValueError('TOPIC_CYCLE')
                seen.add(ancestor);row=db.execute('SELECT parent_id FROM topics WHERE id=?',(ancestor,)).fetchone()
                if row is None:raise ValueError('UNKNOWN_PARENT_TOPIC')
                ancestor=row[0]
            db.execute('INSERT OR REPLACE INTO topics VALUES(?,?,?,?,?,?)',(key,parent_id,title.strip(),description,'user',expected_revision+1))
            db.execute('INSERT OR REPLACE INTO topic_attributes VALUES(?,?)',(key,node_type))
        self.organization.invalidate()
        return {'id':key,'revision':expected_revision+1}

    def annotate(self,paper_id,data,expected_revision=0):
        pid=self.lab.paper(paper_id)['id']
        allowed={'tags','note','reading_state','starred','comparison','topic_ids','evidence'}
        if set(data)-allowed:raise ValueError('INVALID_ANNOTATION_FIELDS')
        for field in ('tags','topic_ids'):
            value=data.get(field,[])
            if not isinstance(value,list) or len(value)>200 or any(not isinstance(v,str) or len(v)>300 for v in value):raise ValueError('INVALID_ANNOTATION_LIST')
        if not isinstance(data.get('note',''),str) or type(data.get('starred',False)) is not bool:raise ValueError('INVALID_NOTE')
        fields={'material','structure','energy_mode','loading','method','finding','limitation'}
        compare=data.get('comparison',{})
        if not isinstance(compare,dict) or set(compare)-fields or any(not isinstance(v,str) for v in compare.values()):raise ValueError('INVALID_COMPARISON_FIELDS')
        if data.get('reading_state','unread') not in {'unread','reading','read'}:raise ValueError('INVALID_READING_STATE')
        if len(dump(data))>100000:raise ValueError('ANNOTATION_TOO_LARGE')
        for e in data.get('evidence',[]):
            r=self.lab.reading.get(e['reading_id'])
            if self.lab.canonical_paper_id(r['paper_id'])!=pid:raise ValueError('EVIDENCE_WRONG_PAPER')
            result=self.lab.reading.cards(r['id'],card_ids=[e['card_id']],limit=1)
            if not result['cards']:raise ValueError('UNKNOWN_EVIDENCE_CARD')
        with self.lab.store.tx() as source_db:
            paper_ids=self._paper_ids(source_db,pid)
        with self.db() as db:
            db.execute('BEGIN IMMEDIATE')
            old=db.execute("""SELECT revision FROM notes WHERE paper_id IN (SELECT value FROM json_each(?))
                              ORDER BY updated_at DESC,rowid DESC LIMIT 1""",(paper_ids,)).fetchone()
            if (old['revision'] if old else 0)!=expected_revision:raise ValueError('STALE_NOTE_REVISION')
            for key in data.get('topic_ids',[]):
                if not db.execute('SELECT 1 FROM topics WHERE id=?',(key,)).fetchone():raise ValueError('UNKNOWN_TOPIC')
            db.execute('INSERT OR REPLACE INTO notes VALUES(?,?,?,?)',(pid,expected_revision+1,dump(data),now()))
            db.execute("DELETE FROM members WHERE origin='user' AND paper_id IN (SELECT value FROM json_each(?))",(paper_ids,))
            for key in data.get('topic_ids',[]):db.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(key,pid,'user'))
        self.organization.invalidate()
        return self.detail(pid)

    @staticmethod
    def _paper_ids(source_db,pid):
        aliases=[r[0] for r in source_db.execute('SELECT alias FROM aliases WHERE paper_id=?',(pid,))]
        return json.dumps([pid,*aliases])

    def detail(self,paper_id):
        pid=self.lab.paper(paper_id)['id'];paper=self.lab.library_paper(pid)
        with self.lab.store.tx() as source_db:
            source_db.execute('BEGIN')
            paper_ids=self._paper_ids(source_db,pid)
            readings=[dict(row) for row in source_db.execute("""
                SELECT r.id, json_extract(r.data,'$.status') AS status,
                       json_extract(r.data,'$.created_at') AS created_at,
                       json_extract(r.data,'$.updated_at') AS updated_at,
                       json_extract(r.data,'$.processing_version') AS processing_version
                FROM records r WHERE r.kind='readings'
                  AND json_extract(r.data,'$.paper_id') IN (SELECT value FROM json_each(?))
                """,(paper_ids,))]
            source_notes=[json.loads(row[0]) for row in source_db.execute("""
                SELECT data FROM records WHERE kind='zotero_notes'
                  AND json_extract(data,'$.paper_id') IN (SELECT value FROM json_each(?)) ORDER BY rowid DESC
                """,(paper_ids,))]
        readings.sort(key=publication_key,reverse=True)
        ready=next((r for r in readings if r['status']=='ready'),None)
        with self.db() as db:
            related=[dict(r) for r in db.execute("""SELECT * FROM notes WHERE paper_id IN (SELECT value FROM json_each(?))
                                                ORDER BY updated_at DESC,rowid DESC""",(paper_ids,))]
            note=related[0] if related else None
            topic_ids=[r['topic_id'] for r in db.execute("SELECT DISTINCT topic_id FROM members WHERE origin='user' AND paper_id IN (SELECT value FROM json_each(?))",(paper_ids,))]
        return {'paper':paper,'reading_id':ready['id'] if ready else None,'versions':[
            {k:r.get(k) for k in ('id','status','created_at','processing_version')} for r in readings],
            'revision':note['revision'] if note else 0,'annotation':{**json.loads(note['data']),'topic_ids':topic_ids} if note else {'topic_ids':topic_ids,'tags':[],'note':'','reading_state':'unread','starred':False,'comparison':{}},
            'related_notes':[json.loads(n['data']) for n in related[1:]],
            'source_notes':[{**{k:n.get(k) for k in ('id','title','source_id')},
                'note':n.get('note') or (n.get('raw',{}).get('data') or n.get('raw',{})).get('note','')}
                for n in source_notes]}

    def library(self,q='',topic='',tag='',state='',starred=False,offset=0,limit=30,fulltext='available',processed_only=False,field='',batch=''):
        if offset<0 or not 1<=limit<=200:raise ValueError('INVALID_PAGINATION')
        with self.db() as db:
            notes={self.lab.canonical_paper_id(r['paper_id']):json.loads(r['data']) for r in db.execute('SELECT * FROM notes ORDER BY updated_at')}
            published={r['paper_id']:r['reading_id'] for r in db.execute('SELECT * FROM publications')}
            topics=self.topics();wanted={topic}
            unclassified=topic=='unclassified';assigned=set()
            if unclassified:
                assigned={r[0] for r in db.execute('SELECT DISTINCT paper_id FROM members')};members=None
            elif topic:
                for _ in topics:
                    previous=len(wanted);wanted.update(t['id'] for t in topics if t['parent_id'] in wanted)
                    if len(wanted)==previous:break
                members={self.lab.canonical_paper_id(r['paper_id']) for r in db.execute('SELECT topic_id,paper_id FROM members') if r['topic_id'] in wanted}
            else:members=None
        from .catalog import pdf_states
        availability=pdf_states(self.lab) if fulltext!='all' else {}
        rows=[];sources=self.lab._library_sources();classification_ids=None
        with self.lab.store.tx() as db:
            papers=[json.loads(r[0]) for r in db.execute('SELECT data FROM papers ORDER BY rowid DESC')]
            if field or batch:
                from .library_classification import source_projection,classify_inventory,filter_papers
                from .reading_labels import missing_field_ids
                aliases=dict(db.execute('SELECT alias,paper_id FROM aliases'))
                canonical=lambda pid:aliases.get(pid,pid)
                tag_rows,batches,batch_members=source_projection(db)
        if field or batch:
            tag_rows.extend((pid,n.get('tags',[]),'user',pid) for pid,n in notes.items())
            lightweight=[{'id':pid} for pid in {canonical(p['id']) for p in papers}]
            supplements=self.reading_labels.labels(missing_field_ids(lightweight,tag_rows,canonical),canonical)
            classified=classify_inventory(lightweight,tag_rows,batches,batch_members,canonical,supplements)
            classification_ids=filter_papers(lightweight,classified['fields'],field,batch)
            unique={}
            for paper in papers:
                pid=canonical(paper['id'])
                if pid not in unique or paper['id']==pid:unique[pid]={**paper,'id':pid}
            papers=list(unique.values())
        for p in papers:
            pid=p['id'];n=notes.get(pid,{});tags=set(n.get('tags',[]))|{t for s in sources.get(pid,[]) for t in s.get('tags',[])}
            if classification_ids is not None and canonical(pid) not in classification_ids:continue
            if processed_only and pid not in published:continue
            if unclassified and pid in assigned:continue
            if fulltext=='available' and availability.get(pid)!='available':continue
            if fulltext=='missing' and availability.get(pid)=='available':continue
            if members is not None and pid not in members:continue
            if tag and tag not in tags:continue
            if state and n.get('reading_state','unread')!=state:continue
            if starred and not n.get('starred'):continue
            if q.casefold() not in (' '.join([p.get('title',''),p.get('doi') or '',str(p.get('authors',[])),n.get('note',''),' '.join(tags)])).casefold():continue
            rows.append({**p,'annotation':n,'tags':sorted(tags),'reading_id':published.get(pid)})
        page=self.lab._decorate_library(rows[offset:offset+limit],sources)
        for p in page:p['tags']=sorted(set(p.get('tags',[]))|set(notes.get(p['id'],{}).get('tags',[])))
        return {'papers':page,'total':len(rows),'offset':offset,'next_offset':offset+limit if offset+limit<len(rows) else None}

    def inventory(self,fulltext='available',*,include_reading_labels=True,include_author_search=False):
        """Complete, lightweight catalogue for statistics and the classification tree.

        Metadata, annotations and identities are projected once, without rich
        per-paper decoration or model calls. Missing field assignments may use
        cached, validated reading-card concepts with source provenance. Only a
        changed publication requires card/source JSON reads; warm requests use
        the existing publication stamp and PDF identity/hash validation caches.
        """
        if fulltext not in {'available','missing','all'}:raise ValueError('INVALID_FULLTEXT_SCOPE')
        from .catalog import pdf_states
        availability=pdf_states(self.lab)
        with self.lab.store.tx() as db:
            db.execute('BEGIN')
            aliases=dict(db.execute('SELECT alias,paper_id FROM aliases'))
            metadata=[dict(r) for r in db.execute("""SELECT id,
                json_extract(data,'$.title') AS title,json_extract(data,'$.year') AS year,
                json_extract(data,'$.doi') AS doi,json_extract(data,'$.authors') AS authors
                FROM papers ORDER BY rowid DESC""")]
            readings=[dict(r) for r in db.execute("""SELECT id,
                json_extract(data,'$.paper_id') AS paper_id,
                json_extract(data,'$.created_at') AS created_at,
                json_extract(data,'$.updated_at') AS updated_at
                FROM records WHERE kind='readings' AND json_extract(data,'$.status')='ready'""")]
            from .library_classification import source_projection,classify_inventory
            tag_rows,batches,batch_members=source_projection(db)
        canonical=lambda pid:aliases.get(pid,pid)
        # The canonical metadata record takes precedence over a stale alias row.
        papers={}
        for row in metadata:
            pid=canonical(row['id'])
            if pid not in papers or row['id']==pid:papers[pid]={**row,'id':pid}
        ready={}
        for row in sorted(readings,key=publication_key):ready[canonical(row['paper_id'])]=row['id']
        available={canonical(pid) for pid,status in availability.items() if status=='available'}
        with self.db() as db:
            topics=[dict(r) for r in db.execute('SELECT id,parent_id,title,description,origin,revision FROM topics ORDER BY origin,title,id')]
            types=dict(db.execute('SELECT id,node_type FROM topic_attributes'))
            notes={canonical(r['paper_id']):dict(r) for r in db.execute("""SELECT paper_id,
                json_extract(data,'$.reading_state') AS reading_state,
                json_extract(data,'$.starred') AS starred,
                json_extract(data,'$.tags') AS tags FROM notes ORDER BY updated_at,rowid""")}
            memberships=[tuple(r) for r in db.execute('SELECT DISTINCT topic_id,paper_id FROM members')]
        topic_map={t['id']:t for t in topics};warnings=[]
        # Bad historical hierarchy data must not hide a whole branch or loop the
        # renderer. Repair only this read-only view, never the saved hierarchy.
        for topic in topics:
            parent=topic['parent_id']
            if parent and parent not in topic_map:
                warnings.append({'topic_id':topic['id'],'reason':'missing_parent','parent_id':parent})
                topic['parent_id']=None
        checked=set()
        for start in topic_map:
            path=[];positions={};key=start
            while key and key not in checked:
                if key in positions:
                    cycle=path[positions[key]:];root=min(cycle)
                    warnings.append({'topic_id':root,'reason':'cycle','parent_id':topic_map[root]['parent_id']})
                    topic_map[root]['parent_id']=None
                    break
                positions[key]=len(path);path.append(key);key=topic_map[key]['parent_id']
            checked.update(path)
        assigned={}
        for tid,pid in memberships:
            pid=canonical(pid)
            if tid in topic_map and pid in papers:assigned.setdefault(pid,set()).add(tid)
        overall={'total':len(papers),'pdf_available':len(set(papers)&available),'reading_ready':len(set(papers)&set(ready))}
        rows=[];years={};descendant_papers={tid:set() for tid in topic_map}
        counts={k:0 for k in ('total','pdf_available','reading_ready','unclassified','classified','starred','unread','reading','read')}
        for pid,paper in papers.items():
            pdf=pid in available
            if (fulltext=='available' and not pdf) or (fulltext=='missing' and pdf):continue
            note=notes.get(pid,{})
            state=note.get('reading_state')
            if state not in {'unread','reading','read'}:state='unread'
            topic_ids=sorted(assigned.get(pid,()))
            authors=paper['authors']
            try:authors=json.loads(authors) if authors is not None else []
            except (ValueError,TypeError):pass
            # Only the display is abbreviated. The internal catalogue search
            # needs every coauthor, including historical structured names.
            if include_author_search:paper['_author_search']=authors
            if isinstance(authors,list):
                authors='; '.join(str(a.get('name') or a.get('display_name') or '') if isinstance(a,dict) else str(a) for a in authors[:6])+(' et al.' if len(authors)>6 else '')
            elif not isinstance(authors,str):authors=''
            year=paper['year']
            try:year=int(year) if year is not None and str(year).strip().isdigit() else None
            except (ValueError,TypeError,OverflowError):year=None
            row={**paper,'title':paper['title'] or '未命名文献','authors':authors,'year':year,
                'pdf_available':pdf,'reading_id':ready.get(pid),'reading_state':state,
                'starred':bool(note.get('starred')),'topic_ids':topic_ids}
            rows.append(row);counts['total']+=1;counts['pdf_available']+=int(pdf)
            counts['reading_ready']+=int(bool(row['reading_id']));counts[state]+=1
            counts['starred']+=int(row['starred']);counts['classified' if topic_ids else 'unclassified']+=1
            years[year]=years.get(year,0)+1
            for tid in topic_ids:
                while tid:
                    descendant_papers[tid].add(pid);tid=topic_map[tid]['parent_id']
        for topic in topics:
            topic['node_type']=types.get(topic['id'],'question' if topic['origin'] in {'review','novelty'} else 'topic')
            topic['count']=len(descendant_papers[topic['id']])
        tag_rows.extend((pid,note.get('tags'),'user',pid) for pid,note in notes.items())
        from .reading_labels import missing_field_ids
        supplements=self.reading_labels.labels(missing_field_ids(rows,tag_rows,canonical),canonical) if include_reading_labels else {}
        classifications=classify_inventory(rows,tag_rows,batches,batch_members,canonical,supplements)
        return {'scope':{'fulltext':fulltext},'counts':counts,'overall_counts':overall,
            'years':[{'year':year,'count':years[year]} for year in sorted(years,key=lambda y:(y is None,-(y or 0)))],
            'topics':topics,'papers':rows,'hierarchy_warnings':warnings,**classifications}

    def network(self,topic='',paper_id=None,offset=0,limit=30,include_citations=False):
        page=self.library(topic=topic,offset=offset,limit=limit,fulltext='all',processed_only=True) if not paper_id else {'papers':[self.detail(paper_id)['paper']],'total':1}
        ids={p['id'] for p in page['papers']};nodes=[];edges=[]
        with self.lab.store.tx() as source_db:aliases=dict(source_db.execute('SELECT alias,paper_id FROM aliases'))
        for p in page['papers']:nodes.append({'id':'paper:'+p['id'],'kind':'paper','label':p['title'],'paper_id':p['id']})
        with self.db() as db:
            for t in self.topics():
                nodes.append({'id':t['id'],'kind':'topic','node_type':t['node_type'],'label':t['title'],'description':t['description'],'origin':t['origin']})
                if t['parent_id']:edges.append({'source':t['parent_id'],'target':t['id'],'kind':'subtopic'})
            linked=set()
            bindings={}
            for version in db.execute('SELECT * FROM member_versions'):
                bindings.setdefault((version['topic_id'],version['paper_id']),[]).append(version['reading_id'])
            for r in db.execute('SELECT * FROM members'):
                pid=aliases.get(r['paper_id'],r['paper_id'])
                if pid in ids:
                    edges.append({'source':r['topic_id'],'target':'paper:'+pid,'kind':'classified','origin':r['origin'],
                        'data':{'origin':r['origin'],'reading_ids':bindings.get((r['topic_id'],r['paper_id']),[])}});linked.add(pid)
            nodes.append({'id':'unclassified','kind':'topic','label':'尚未归类'})
            for pid in ids-linked:edges.append({'source':'unclassified','target':'paper:'+pid,'kind':'unclassified'})
            if paper_id:
                for r in db.execute('SELECT c.* FROM cards c JOIN publications p ON p.reading_id=c.reading_id WHERE c.paper_id=?',(self.lab.canonical_paper_id(paper_id),)):
                    card=json.loads(r['data']);nodes.append({'id':r['id'],'kind':'claim','label':card.get('claim') or card.get('title'),'card':card})
                    edges.append({'source':'paper:'+r['paper_id'],'target':r['id'],'kind':'reports','origin':card.get('origin')})
                    if card.get('conditions'):
                        cid=r['id']+':conditions';nodes.append({'id':cid,'kind':'condition','label':'适用条件','conditions':card['conditions'],'reading_id':r['reading_id'],'card_id':r['card_id']})
                        edges.append({'source':r['id'],'target':cid,'kind':'under_conditions'})
                    for index,e in enumerate(card.get('evidence',[])):
                        eid=r['id']+':evidence:'+str(index);nodes.append({'id':eid,'kind':'evidence','label':'原文第 '+str(e.get('page') or '?')+' 页','evidence':e})
                        edges.append({'source':r['id'],'target':eid,'kind':'anchored_in'})
            for r in db.execute('SELECT * FROM relations'):
                node_ids={n['id'] for n in nodes}
                if not paper_id and r['source'] not in node_ids and r['target'] not in node_ids:
                    pair=[db.execute('SELECT paper_id FROM cards WHERE id=?',(k,)).fetchone() for k in (r['source'],r['target'])]
                    if all(pair) and all(p[0] in ids for p in pair):
                        edges.append({'id':r['id'],'source':'paper:'+pair[0][0],'target':'paper:'+pair[1][0],
                            'kind':r['kind'],'data':{**json.loads(r['data']),'card_refs':[r['source'],r['target']]}})
                if r['target'] in node_ids or r['source'] in node_ids:
                    for key in (r['source'],r['target']):
                        if key not in node_ids:
                            card=db.execute('SELECT * FROM cards WHERE id=?',(key,)).fetchone()
                            if card:
                                c=json.loads(card['data']);nodes.append({'id':key,'kind':'claim','label':c.get('claim',c.get('title','')),'card':c})
                    edges.append({**dict(r),'data':json.loads(r['data'])})
            counts={name:db.execute('SELECT count(*) FROM '+name).fetchone()[0] for name in ('publications','cards','topics','relations')}
        if include_citations:
            with self.lab.store.tx() as db:
                citation_rows=db.execute('SELECT id,data FROM graph_edges GROUP BY id').fetchall()
            for row in citation_rows:
                edge=json.loads(row['data'])
                if edge['source'] in ids and edge['target'] in ids:
                    edges.append({'id':'citation:'+row['id'],'source':'paper:'+edge['source'],'target':'paper:'+edge['target'],
                        'kind':'citation','data':{**edge,'origin':'citation_index','reason':'引用关系，不表示科学支持。'}})
        topic_nodes={n['id']:n for n in nodes if n['kind']=='topic'}
        selected_topics={e['source'] for e in edges if e['source'] in topic_nodes and e['target'].startswith('paper:')}
        for _ in topic_nodes:
            before=len(selected_topics)
            selected_topics.update(e['source'] for e in edges if e['kind']=='subtopic' and e['target'] in selected_topics)
            if len(selected_topics)==before:break
        nodes=[n for n in nodes if n['kind']!='topic' or n['id'] in selected_topics]
        node_ids={n['id'] for n in nodes};edges=[e for e in edges if e['source'] in node_ids and e['target'] in node_ids]
        return {'nodes':nodes,'edges':edges,'total_papers':page['total'],'offset':offset,'next_offset':page.get('next_offset'),'counts':counts,
                'scope':'分类树与带来源的论点/证据网络；引用关系和科学支持分别保存。'}

    def relation(self,source,target,kind,reason,conditions=''):
        if kind not in {'supports','refutes','comparable','different_conditions'} or not reason.strip():raise ValueError('RELATION_REASON_REQUIRED')
        if source==target:raise ValueError('SELF_RELATION')
        with self.db() as db:
            cards=[db.execute('SELECT * FROM cards WHERE id=?',(key,)).fetchone() for key in (source,target)]
        if not all(cards):raise ValueError('UNKNOWN_KNOWLEDGE_CARD')
        for card in cards:
            checked=self.lab.reading.cards(card['reading_id'],card_ids=[card['card_id']],limit=1)
            if not checked['cards']:raise ValueError('EVIDENCE_CARD_UNAVAILABLE')
        value={'reason':reason,'conditions':conditions,'origin':'user_review','scientific_status':'user_assertion',
            'created_at':now(),'reading_ids':[c['reading_id'] for c in cards],'cards':[json.loads(c['data']) for c in cards]}
        from review_writing.store import digest
        key='relation:'+digest([source,target,kind,reason,conditions])
        with self.db() as db:db.execute('INSERT OR IGNORE INTO relations VALUES(?,?,?,?,?)',(key,source,target,kind,dump(value)))
        return {'id':key,**value}

    def compare(self,paper_ids):
        if not 1<=len(paper_ids)<=20:raise ValueError('SELECT_1_TO_20_PAPERS')
        rows=[]
        for pid in dict.fromkeys(paper_ids):
            detail=self.detail(pid)
            with self.db() as db:
                cards=[{'key':r['id'],**json.loads(r['data'])} for r in db.execute('SELECT * FROM cards WHERE reading_id=?',(detail['reading_id'],))]
            rows.append({**detail,'cards':cards})
        return {'papers':rows,'comparison_policy':'人工整理字段与原文证据分别展示；不同条件不自动合并数值或判断支持。'}
