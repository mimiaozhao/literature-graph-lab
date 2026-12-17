"""Small additive organization tables in the existing knowledge database."""
import json
import uuid
from pathlib import Path
from litgraph.store import now
from ..knowledge import dump
from .taxonomy import canonical_tag


class OrganizationStore:
    def __init__(self,knowledge):
        self.knowledge=knowledge;self.lab=knowledge.lab
        self.defaults=json.loads((Path(__file__).parents[1]/'library_taxonomy.json').read_text(encoding='utf-8'))
        with knowledge.db() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS organization_meta(id INTEGER PRIMARY KEY,revision INTEGER NOT NULL);
                INSERT OR IGNORE INTO organization_meta VALUES(1,0);
                CREATE TABLE IF NOT EXISTS organization_tags(id TEXT PRIMARY KEY,data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS organization_decisions(paper_id TEXT,tag_id TEXT,status TEXT NOT NULL,updated_at TEXT,data TEXT NOT NULL DEFAULT '{}',PRIMARY KEY(paper_id,tag_id));
                CREATE TABLE IF NOT EXISTS organization_views(id TEXT PRIMARY KEY,title TEXT NOT NULL,filters TEXT NOT NULL,revision INTEGER NOT NULL,deleted INTEGER NOT NULL DEFAULT 0);
            ''')
            if 'data' not in {r['name'] for r in db.execute('PRAGMA table_info(organization_decisions)')}:
                db.execute("ALTER TABLE organization_decisions ADD COLUMN data TEXT NOT NULL DEFAULT '{}'")
            for term in self.defaults['terms']:
                db.execute('INSERT OR IGNORE INTO organization_tags VALUES(?,?)',(term['id'],dump(term)))

    @staticmethod
    def revision(db):return db.execute('SELECT revision FROM organization_meta WHERE id=1').fetchone()[0]

    def expect(self,db,revision):
        db.execute('BEGIN IMMEDIATE')
        if self.revision(db)!=revision:raise ValueError('STALE_ORGANIZATION_REVISION: 分类已更新，请刷新后重试。')

    @staticmethod
    def touch(db):db.execute('UPDATE organization_meta SET revision=revision+1 WHERE id=1')

    def registry(self):
        with self.knowledge.db() as db:
            terms=[json.loads(r[0]) for r in db.execute('SELECT data FROM organization_tags ORDER BY id')]
            views=[{**dict(r),'filters':json.loads(r['filters'])} for r in db.execute('SELECT * FROM organization_views WHERE deleted=0 ORDER BY rowid')]
            return {'revision':self.revision(db),'facets':self.defaults['facets'],'terms':terms,'views':views}

    def save_tag(self,facet,label,aliases,expected_revision,tag_id=None):
        from ..library_classification import normalized
        if facet not in {f['id'] for f in self.defaults['facets']}:raise ValueError('UNKNOWN_FACET')
        label=label.strip();aliases=list(dict.fromkeys([label,*[a.strip() for a in aliases if a.strip()]]))
        if not label or len(label)>80 or len(aliases)>50 or any(len(a)>150 for a in aliases):raise ValueError('INVALID_TAG')
        with self.knowledge.db() as db:
            self.expect(db,expected_revision)
            by_id={r['id']:json.loads(r['data']) for r in db.execute('SELECT * FROM organization_tags')}
            if tag_id and (tag_id not in by_id or by_id[tag_id].get('merged_into')):raise ValueError('UNKNOWN_TAG')
            if tag_id and by_id[tag_id]['facet']!=facet:raise ValueError('TAG_FACET_IMMUTABLE')
            old=by_id.get(tag_id,{})
            # Preserve old names as aliases so existing source tags remain mapped.
            aliases=list(dict.fromkeys([*aliases,*old.get('aliases',[])]))
            for term in by_id.values():
                if term['id']==tag_id or term.get('merged_into') or term['facet']!=facet:continue
                if {normalized(a) for a in aliases}&{normalized(a) for a in term['aliases']}:
                    raise ValueError('TAG_ALIAS_EXISTS: 同维度已有该名称，请使用合并标签。')
            key=tag_id or facet+':user_'+uuid.uuid4().hex[:12]
            db.execute('INSERT OR REPLACE INTO organization_tags VALUES(?,?)',(key,dump({'id':key,'facet':facet,'label':label,'aliases':aliases})))
            self.touch(db)
        self.invalidate();return self.registry()

    def merge_tags(self,source_id,target_id,expected_revision):
        with self.knowledge.db() as db:
            self.expect(db,expected_revision)
            terms={r['id']:json.loads(r['data']) for r in db.execute('SELECT * FROM organization_tags')}
            if source_id not in terms or target_id not in terms:raise ValueError('UNKNOWN_TAG')
            source_id=canonical_tag(source_id,terms);target_id=canonical_tag(target_id,terms)
            if source_id==target_id:raise ValueError('SAME_TAG')
            source,target=terms[source_id],terms[target_id]
            if source['facet']!=target['facet']:raise ValueError('CANNOT_MERGE_DIFFERENT_FACETS')
            target['aliases']=list(dict.fromkeys([*target['aliases'],*source['aliases']]))
            source['merged_into']=target_id
            for term in (source,target):db.execute('UPDATE organization_tags SET data=? WHERE id=?',(dump(term),term['id']))
            self.touch(db)
        self.invalidate();return self.registry()

    def save_view(self,title,filters,expected_revision,view_id=None):
        filters=self.validate_filters(filters)
        if not title.strip() or len(title)>120:raise ValueError('INVALID_VIEW_TITLE')
        with self.knowledge.db() as db:
            self.expect(db,expected_revision)
            old=db.execute('SELECT * FROM organization_views WHERE id=? AND deleted=0',(view_id,)).fetchone() if view_id else None
            if view_id and old is None:raise ValueError('UNKNOWN_VIEW')
            key=view_id or 'view_'+uuid.uuid4().hex[:16]
            db.execute('INSERT OR REPLACE INTO organization_views VALUES(?,?,?,?,0)',(key,title.strip(),dump(filters),(old['revision'] if old else 0)+1))
            self.touch(db)
        return {**self.registry(),'view_id':key}

    def delete_view(self,view_id,expected_revision):
        with self.knowledge.db() as db:
            self.expect(db,expected_revision)
            if not db.execute('SELECT 1 FROM organization_views WHERE id=? AND deleted=0',(view_id,)).fetchone():raise ValueError('UNKNOWN_VIEW')
            db.execute('UPDATE organization_views SET deleted=1,revision=revision+1 WHERE id=?',(view_id,));self.touch(db)
        return self.registry()

    def batch(self,paper_ids,action,expected_revision,tag_ids=(),value=None,topic_id=None):
        allowed={'accept','reject','restore','accept_suggestions','reading_state','starred','add_topic','remove_topic'}
        if action not in allowed or not paper_ids or len(paper_ids)>100:raise ValueError('INVALID_BATCH')
        ids=sorted({self.lab.paper(pid)['id'] for pid in paper_ids})
        by_paper={p['id']:p for p in self.catalogue()['papers']} if action in {'accept_suggestions','accept','reject'} else {}
        registry=self.registry();terms={t['id']:t for t in registry['terms']}
        if any(key not in terms for key in tag_ids):raise ValueError('UNKNOWN_TAG')
        tags=sorted({canonical_tag(key,terms) for key in tag_ids})
        if action in {'accept','reject','restore'} and not tags:raise ValueError('TAGS_REQUIRED')
        if action=='reading_state' and value not in {'unread','reading','read'}:raise ValueError('INVALID_READING_STATE')
        if action=='starred' and type(value) is not bool:raise ValueError('INVALID_STARRED')
        with self.lab.store.tx() as source_db:aliases=dict(source_db.execute('SELECT alias,paper_id FROM aliases'))
        canonical=lambda pid:aliases.get(pid,pid)
        with self.knowledge.db() as db:
            self.expect(db,expected_revision)
            if action in {'add_topic','remove_topic'}:
                topic=db.execute('SELECT origin FROM topics WHERE id=?',(topic_id,)).fetchone()
                if not topic:raise ValueError('UNKNOWN_TOPIC')
                if topic['origin']!='user':raise ValueError('EDIT_TOPIC_AT_ITS_SOURCE')
            for pid in ids:
                if action in {'accept','reject','restore','accept_suggestions'}:
                    chosen=[t['id'] for t in by_paper.get(pid,{}).get('classification',[]) if t['status']=='suggested'] if action=='accept_suggestions' else tags
                    for key in chosen:
                        # Resolve historical aliases without altering imported tags.
                        for row in list(db.execute('SELECT paper_id,tag_id FROM organization_decisions')):
                            if canonical(row['paper_id'])==pid and canonical_tag(row['tag_id'],terms)==key:
                                db.execute('DELETE FROM organization_decisions WHERE paper_id=? AND tag_id=?',tuple(row))
                        if action!='restore':
                            entry=next((t for t in by_paper.get(pid,{}).get('classification',[]) if t['id']==key),{})
                            provenance={'sources':entry.get('sources',[]),'label':terms[key]['label']}
                            db.execute('INSERT OR REPLACE INTO organization_decisions VALUES(?,?,?,?,?)',(pid,key,'rejected' if action=='reject' else 'accepted',now(),dump(provenance)))
                else:
                    related=[r for r in db.execute('SELECT * FROM notes ORDER BY updated_at DESC,rowid DESC') if canonical(r['paper_id'])==pid]
                    old=related[0] if related else None;data=json.loads(old['data']) if old else {'tags':[],'note':'','reading_state':'unread','starred':False,'comparison':{},'topic_ids':[]}
                    if action in {'reading_state','starred'}:data[action]=value
                    else:
                        members={r['topic_id'] for r in db.execute("SELECT topic_id,paper_id FROM members WHERE origin='user'") if canonical(r['paper_id'])==pid}
                        if action=='add_topic':members.add(topic_id)
                        else:members.discard(topic_id)
                        data['topic_ids']=sorted(members)
                        for old_pid in {pid,*[r['paper_id'] for r in related]}:db.execute("DELETE FROM members WHERE paper_id=? AND origin='user'",(old_pid,))
                        for key in members:db.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(key,pid,'user'))
                    db.execute('INSERT OR REPLACE INTO notes VALUES(?,?,?,?)',(pid,(old['revision'] if old else 0)+1,dump(data),now()))
            self.touch(db)
        self.invalidate();return {'updated':len(ids),'revision':self.registry()['revision']}
