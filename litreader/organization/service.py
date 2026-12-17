"""One filtered catalogue drives the list, counts, directories and saved views."""
from collections import Counter
from copy import deepcopy
from datetime import datetime,timezone,timedelta
import json
import hashlib
import threading
import time

from ..library_classification import normalized
from ..catalog import catalog_matcher,catalog_search_text
from ..reading_labels import ReadingLabelProjection
from .store import OrganizationStore
from .taxonomy import concepts,project,canonical_tag,term_lookup


class LibraryOrganization(OrganizationStore):
    def __init__(self,knowledge):
        super().__init__(knowledge)
        self.lock=threading.RLock();self.cache=None;self.projection=None;self.projection_revision=None

    def invalidate(self):
        with self.lock:self.cache=None

    def catalogue(self):
        return deepcopy(self._snapshot())

    def _snapshot(self):
        """Share immutable rows between searches; copy only the returned page."""
        registry=self.registry()
        with self.lock:
            if self.cache and self.cache['revision']==registry['revision'] and time.monotonic()-self.cache['time']<15:
                return self.cache['data']
            inventory=self.knowledge.inventory('all',include_reading_labels=False,include_author_search=True)
            with self.lab.store.tx() as db:aliases=dict(db.execute('SELECT alias,paper_id FROM aliases'))
            canonical=lambda pid:aliases.get(pid,pid)
            term_stamp=hashlib.sha256(json.dumps(registry['terms'],sort_keys=True).encode()).hexdigest()
            if self.projection_revision!=term_stamp:
                self.projection=ReadingLabelProjection(self.knowledge,concepts=concepts(registry['terms']),version='library-facets-1:'+term_stamp)
                self.projection_revision=term_stamp
            derived=self.projection.labels({p['id'] for p in inventory['papers']},canonical)
            with self.knowledge.db() as db:
                notes={};notes_text={}
                for row in db.execute('SELECT * FROM notes ORDER BY updated_at,rowid'):
                    pid=canonical(row['paper_id'])
                    notes[pid]=dict(row)
                    notes_text.setdefault(pid,[]).append(json.loads(row['data']).get('note') or '')
                decisions={}
                for row in db.execute('SELECT * FROM organization_decisions ORDER BY updated_at'):
                    decisions.setdefault(canonical(row['paper_id']),{})[row['tag_id']]=dict(row)
            batches={b['id']:b for b in inventory['batches']}
            lookup=term_lookup(registry['terms'])
            term_text={t['id']:catalog_search_text([t['label'],*t['aliases']]) for t in registry['terms']}
            for index,p in enumerate(inventory['papers']):
                note=notes.get(p['id']);annotation=json.loads(note['data']) if note else {}
                p['classification']=project(p,registry['terms'],decisions.get(p['id'],{}),derived.get(p['id'],[]),lookup)
                p['_note']=annotation.get('note','');p['_order']=index
                p['_search']=catalog_search_text([p['title'],p.pop('_author_search',p['authors']),p.get('doi'),
                    *notes_text.get(p['id'],[]),*[t['label'] for t in p['tags']]])
                p['annotation_revision']=note['revision'] if note else 0
                p['added_at']=max((batches.get(key,{}).get('created_at') or '' for key in p['batch_ids']),default='')
            data={**registry,'_term_text':term_text,'papers':inventory['papers'],'topics':inventory['topics'],'batches':inventory['batches'],
                  'overall_counts':inventory['overall_counts'],'hierarchy_warnings':inventory['hierarchy_warnings']}
            self.cache={'revision':registry['revision'],'time':time.monotonic(),'data':data}
            return data

    def validate_filters(self,value):
        if not isinstance(value,dict):raise ValueError('INVALID_FILTERS')
        allowed={'q','topic','tag','state','fulltext','processed','starred','recent_days','facets','label_status','batch','year_from','year_to','sort'}
        if set(value)-allowed:raise ValueError('UNKNOWN_LIBRARY_FILTER')
        filters={'q':'','topic':'','tag':'','state':'','fulltext':'all','processed':'','starred':False,
                 'recent_days':None,'facets':{},'label_status':'all','batch':'','year_from':None,'year_to':None,'sort':'recent',**deepcopy(value)}
        for name in ('q','topic','tag','batch'):
            if not isinstance(filters[name],str) or len(filters[name])>1000:raise ValueError('INVALID_FILTER_VALUE')
        choices={'state':{'','unread','reading','read'},'fulltext':{'all','available','missing'},'processed':{'','ready','missing'},
                 'label_status':{'all','confirmed','suggested','imported'},'sort':{'recent','year_desc','title'}}
        for name,allowed_values in choices.items():
            if not isinstance(filters[name],str) or filters[name] not in allowed_values:raise ValueError('INVALID_FILTER_VALUE: '+name)
        if type(filters['starred']) is not bool:raise ValueError('INVALID_FILTER_VALUE')
        for name,low,high in (('recent_days',1,3650),('year_from',1000,9999),('year_to',1000,9999)):
            v=filters[name]
            if v is not None and (type(v) is not int or not low<=v<=high):raise ValueError('INVALID_FILTER_VALUE: '+name)
        if filters['year_from'] and filters['year_to'] and filters['year_from']>filters['year_to']:raise ValueError('YEAR_RANGE_INVALID')
        registry=self.registry();by_id={t['id']:t for t in registry['terms']};dimensions={f['id'] for f in registry['facets']}
        if not isinstance(filters['facets'],dict) or not set(filters['facets'])<=dimensions:raise ValueError('UNKNOWN_FACET')
        for facet,keys in filters['facets'].items():
            if not isinstance(keys,list) or len(keys)>50 or any(not isinstance(k,str) or k not in by_id or by_id[k]['facet']!=facet for k in keys):raise ValueError('INVALID_FACET_TAG')
            filters['facets'][facet]=sorted({canonical_tag(k,by_id) for k in keys})
        return filters

    @staticmethod
    def ancestors(topics):
        by_id={t['id']:t for t in topics};result={}
        for key in by_id:
            seen=set();current=key
            while current in by_id and current not in seen:
                seen.add(current);current=by_id[current]['parent_id']
            result[key]=seen
        return result

    def query(self,filters=None,offset=0,limit=30,refresh=False):
        if type(offset) is not int or offset<0 or type(limit) is not int or not 1<=limit<=100:raise ValueError('INVALID_PAGINATION')
        if refresh:self.invalidate()
        filters=self.validate_filters(filters or {});data=self._snapshot()
        match=catalog_matcher(filters['q'])
        ancestors=self.ancestors(data['topics']);rows=[]
        if filters['topic'] and filters['topic']!='unfiled' and filters['topic'] not in ancestors:raise ValueError('UNKNOWN_TOPIC')
        if filters['batch'] and filters['batch'] not in {b['id'] for b in data['batches']}:raise ValueError('UNKNOWN_BATCH')
        cutoff=datetime.now(timezone.utc)-timedelta(days=filters['recent_days']) if filters['recent_days'] else None
        for p in data['papers']:
            active=[t for t in p['classification'] if t['status']!='rejected' and (filters['label_status']=='all' or t['status']==filters['label_status'])]
            if filters['label_status']!='all' and not active:continue
            membership=set().union(*(ancestors.get(t,{t}) for t in p['topic_ids'])) if p['topic_ids'] else set()
            if filters['topic']=='unfiled' and membership:continue
            if filters['topic'] not in {'','unfiled'} and filters['topic'] not in membership:continue
            if filters['fulltext']=='available' and not p['pdf_available']:continue
            if filters['fulltext']=='missing' and p['pdf_available']:continue
            if filters['processed']=='ready' and not p['reading_id']:continue
            if filters['processed']=='missing' and p['reading_id']:continue
            if filters['state'] and p['reading_state']!=filters['state']:continue
            if filters['starred'] and not p['starred']:continue
            if filters['batch'] and filters['batch'] not in p['batch_ids']:continue
            if filters['year_from'] and (not p['year'] or p['year']<filters['year_from']):continue
            if filters['year_to'] and (not p['year'] or p['year']>filters['year_to']):continue
            if cutoff:
                try:date=datetime.fromisoformat(p['added_at'].replace('Z','+00:00'))
                except (ValueError,TypeError):continue
                if date.tzinfo is None:date=date.replace(tzinfo=timezone.utc)
                if date<cutoff:continue
            if filters['tag']:
                labels=[t['label'] for t in p['tags']]+[t['label'] for t in active]
                if normalized(filters['tag']) not in {normalized(t) for t in labels}:continue
            if match:
                text='\n'.join([p['_search'],*(data['_term_text'][t['id']] for t in active)])
                if not match(text,p.get('doi')):continue
            ids={t['id'] for t in active}
            if any(keys and not ids.intersection(keys) for keys in filters['facets'].values()):continue
            rows.append(p)
        if filters['sort']=='year_desc':rows.sort(key=lambda p:(-(p['year'] or 0),p['_order']))
        elif filters['sort']=='title':rows.sort(key=lambda p:(p['title'].casefold(),p['id']))
        else:rows.sort(key=lambda p:(p['added_at'],-p['_order']),reverse=True)
        facets=Counter();topic_counts=Counter();counts=Counter({'total':len(rows)})
        for p in rows:
            counts['pdf_available']+=int(p['pdf_available']);counts['reading_ready']+=int(bool(p['reading_id']))
            counts[p['reading_state']]+=1;counts['starred']+=int(p['starred'])
            active=[t for t in p['classification'] if t['status']!='rejected' and (filters['label_status']=='all' or t['status']==filters['label_status'])]
            facets.update({t['id'] for t in active});counts['needs_confirmation']+=int(any(t['status']=='suggested' for t in active))
            topic_counts.update(set().union(*(ancestors.get(t,{t}) for t in p['topic_ids'])) if p['topic_ids'] else set())
        terms=[{**t,'count':facets[t['id']]} for t in data['terms'] if not t.get('merged_into')]
        page=[{k:v for k,v in p.items() if not k.startswith('_')} for p in rows[offset:offset+limit]]
        return deepcopy({'revision':data['revision'],'filters':filters,'total':len(rows),'papers':page,'counts':dict(counts),
                'next_offset':offset+limit if offset+limit<len(rows) else None,'overall_counts':data['overall_counts'],
                'facets':data['facets'],'terms':terms,'views':data['views'],'batches':data['batches'],
                'topics':[{**t,'count':topic_counts[t['id']]} for t in data['topics']],
                'scope_note':'列表、分类数量与目录数量均来自当前全部筛选；同维度多选取并集，不同维度取交集。'})

    def paper(self,paper_id):
        pid=self.lab.paper(paper_id)['id'];data=self._snapshot()
        paper=next((p for p in data['papers'] if p['id']==pid),None)
        if paper is None:raise KeyError(pid)
        return deepcopy({'revision':data['revision'],'paper':{k:v for k,v in paper.items() if not k.startswith('_')},'facets':data['facets'],
                'terms':[t for t in data['terms'] if not t.get('merged_into')]})
