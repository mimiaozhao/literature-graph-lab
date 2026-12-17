"""Conservative field supplements from currently validated reading cards.

This is a derived view, never an edit of author keywords or a reading package.
Both a paper-specific author-report claim and its verbatim source sentence must
name the same field concept. References, background, negation and speculation
are excluded. The existing corpus validator remains the publication authority.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import unicodedata
import uuid

from litreading.publication import publication_key
from .library_classification import _ALIASES, field_paths, tag_labels


VERSION = 'validated-card-fields-v1'
_BACKGROUND = re.compile(r'\b(?:previous(?:ly)?|prior|earlier|literature|reported by|review of|et\s+al|prospective|future|most|many|typically|generally|commonly|usually|widely|some|such as|for example|in general|as we can see|we discuss|we categorize)\b|背景|已有|前人|他人|其他研究|综述|作者引用|未来|通常|一般来说|普遍',re.I)
_NEGATIVE = re.compile(r'\b(?:no|not|never|without|lack(?:s|ing)?|neither|rather than|instead of|excluded|could|may|might|cannot|unable|inapplicable|infeasible|ignored|neglect(?:ed)?|omitted|beyond the scope|further (?:examination|study|investigation))\b|未使用|未采用|没有|并未|不涉及|未研究|不采用|不使用|有望|可能|尚未|无法|不考虑|忽略|未纳入|未验证|超出|进一步研究',re.I)
_OWN = re.compile(r'\b(?:we|our|this (?:study|work|paper|research)|herein|here\s*,)\b|本文|本研究|本工作|作者(?:采用|提出|设计|构建|建立|制备|开展|研究|使用|报告|通过|开发|给出|测量|利用|发现|将)',re.I)
_METHOD = re.compile(r'\b(?:is|are|was|were|has been|have been)\s+(?:used|utili[sz]ed|conducted|performed|adopted|implemented|constructed|developed|fabricated|manufactured|investigated|evaluated|simulated|designed|presented|established)\b',re.I)
_METHOD_SUBJECT = re.compile(r'\b(?:specimens?|samples?|prototypes?|finite[- ]element (?:analysis|method|simulations?)|(?:numerical|computational) (?:analysis|simulations?|model))\b',re.I)
_REFERENCE_SECTION = re.compile(r'references?|bibliograph|acknowledg|declarations?|funding|参考文献|致谢|利益冲突',re.I)
_REFERENCE_TEXT = re.compile(r'^\s*\[\s*\d+\s*\]|\bdoi\s*:|https?://doi\.org/|\b(?:19|20)\d{2};\s*\d+',re.I)
_CITATION = re.compile(r'\[\s*\d+(?:\s*[-–,;]\s*\d+)*\s*\]')


def _text(value):
    text=unicodedata.normalize('NFKC',value).replace('’',"'").replace('–','-').replace('—','-')
    text=re.sub(r'(?<=[A-Za-z])-\s*\n\s*(?=[a-z])','',text)
    return re.sub(r'\s+',' ',text).strip()


def _pattern(label):
    # Word boundaries prevent e.g. "PLA" matching "plate". Chinese concepts
    # naturally occur within unspaced source and claim sentences.
    value=re.escape(label)
    return re.compile((r'(?<![A-Za-z0-9_-])' if label[0].isascii() and label[0].isalnum() else '')+value+
        (r'(?![A-Za-z0-9_-])' if label[-1].isascii() and label[-1].isalnum() else ''),re.I)


_CONCEPTS={}
for _label,_paths in _ALIASES.items():
    # Abbreviations such as CT also mean compact tension; source sentences must
    # supply the full concept, rather than inheriting a saved-tag abbreviation.
    if _label.isascii() and len(_label)<=3:continue
    for _path in _paths:_CONCEPTS.setdefault(_path,[]).append((_label,_pattern(_label)))
# These are spelling variants of existing concepts, not extra categories.
for _label,_canonical in (('有限元','有限元分析'),('finite-element','finite element'),('tpms surfaces','tpms'),
        ('增材制造技术','增材制造'),('能量耗散能力','能量耗散')):
    for _path in field_paths(_canonical):_CONCEPTS.setdefault(_path,[]).append((_canonical,_pattern(_label)))


def _sentences(text):
    for match in re.finditer(r'[^.!?。！？]+(?:[.!?。！？]|$)',text):
        raw=match.group();quote=raw.strip()
        if quote:yield quote,match.start()+len(raw)-len(raw.lstrip()),match.end()-(len(raw)-len(raw.rstrip()))


def _positive(text,*,source=False):
    if _BACKGROUND.search(text) or _NEGATIVE.search(text):return False
    # The accepted card already records author_report provenance; its Chinese
    # claim need not repeat "本文". The quoted source still needs positive
    # paper-specific wording (or an actual method-use statement).
    if not source:return True
    if _OWN.search(text):return True
    method=_METHOD.search(text)
    return bool(source and method and _METHOD_SUBJECT.search(text[:method.start()]) and not _CITATION.search(text))


def derive_labels(record,cards,source,concept_catalog=None):
    """Return traceable labels; inputs have passed the existing corpus validator."""
    nodes={n.get('node_id'):n for n in source.get('nodes',[])};found={}
    for card in cards:
        if card.get('origin')!='author_report':continue
        if card.get('reading_id')!=record['id'] or card.get('source_version_id')!=record.get('source_version_id'):continue
        if card.get('knowledge_sha256')!=record.get('knowledge_sha256'):continue
        claim=card.get('claim','')
        if not isinstance(claim,str):continue
        claims=[sentence for s,_,_ in _sentences(claim) if _positive(sentence:=_text(s))]
        if not claims:continue
        catalog=concept_catalog if concept_catalog is not None else _CONCEPTS
        candidates=catalog.candidates(claims) if hasattr(catalog,'candidates') else catalog.items()
        concepts={path:aliases for path,aliases in candidates
            if any(pattern.search(sentence) for _,pattern in aliases for sentence in claims)}
        if not concepts:continue
        for evidence in card.get('evidence',[]):
            node=nodes.get(evidence.get('node_id'),{});content=node.get('content','')
            if node.get('node_type')!='paragraph' or _REFERENCE_SECTION.search(str(node.get('section_path',[]))):continue
            if not isinstance(content,str) or _REFERENCE_TEXT.search(content):continue
            span=evidence.get('node_char_span');quote=evidence.get('source_exact_span')
            if not (isinstance(span,list) and len(span)==2 and all(type(i) is int for i in span)
                    and 0<=span[0]<span[1]<=len(content) and isinstance(quote,str) and content[span[0]:span[1]]==quote):continue
            if evidence.get('source_version_id')!=record.get('source_version_id'):continue
            for sentence,start,end in _sentences(quote):
                normalized=_text(sentence)
                if not _positive(normalized,source=True):continue
                for path,aliases in concepts.items():
                    if path in found:continue
                    label=next((label for label,pattern in aliases if pattern.search(normalized)),None)
                    if not label:continue
                    page=evidence.get('page') or (node.get('source_locations') or [{}])[0].get('pdf_page')
                    if type(page) is not int or page<1:continue
                    found[path]={'label':label,'source':'reading','source_id':record['id'],
                        'reading_id':record['id'],'card_id':card.get('card_id') or card['id'],
                        'node_id':node['node_id'],'page':page,'quote':sentence,
                        'node_char_span':[span[0]+start,span[0]+end],
                        'source_version_id':record['source_version_id'],'knowledge_sha256':record['knowledge_sha256'],
                        'derivation_kind':'validated_card_concept','status':'machine_derived_not_human_verified'}
    # A specific concept already carries its ancestors in the tree. Avoid a
    # second placement of the same paper at that concept's broad parent.
    return [value for path,value in found.items()
        if not any(len(other)>len(path) and other[:len(path)]==path for other in found)]


def missing_field_ids(papers,tag_rows,canonical):
    wanted={p['id'] for p in papers}
    for pid,value,_,_ in tag_rows:
        pid=canonical(pid)
        if pid in wanted and any(field_paths(label) for label in tag_labels(value)):wanted.discard(pid)
    return wanted


class ReadingLabelProjection:
    def __init__(self,knowledge,*,concepts=None,version=VERSION):
        self.knowledge=knowledge;self.cache={};self.lock=threading.RLock()
        self.concepts=concepts;self.version=version

    def _cache_file(self):
        # Only the organisation catalogue has a version including its full term registry.
        if not self.version.startswith('library-facets-1:'):return None
        path=getattr(self.knowledge,'path',None)
        return Path(path).with_name('catalog-labels.json') if path else None

    def _read_labels(self):
        path=self._cache_file()
        if not path:return {}
        try:
            data=json.loads(path.read_bytes())
            rows=data['rows']
            if (data['version']!=[VERSION,self.version] or not isinstance(rows,dict)
                    or data['digest']!=self._digest(rows)):return {}
            return {(rid,item['stamp'],self.version):item['labels'] for rid,item in rows.items()
                    if isinstance(item['labels'],list) and all(isinstance(x,dict) and x.get('reading_id')==rid
                                                              for x in item['labels'])}
        except (OSError,ValueError,TypeError,KeyError):return {}

    @staticmethod
    def _digest(rows):
        return hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

    def _save_labels(self):
        path=self._cache_file()
        if not path:return
        tmp=path.with_suffix('.'+uuid.uuid4().hex+'.tmp')
        rows={rid:{'stamp':stamp,'labels':item['labels']} for (rid,stamp,_),item in self.cache.items()}
        try:
            tmp.write_text(json.dumps({'version':[VERSION,self.version],'rows':rows,
                                       'digest':self._digest(rows)},ensure_ascii=False),encoding='utf8')
            tmp.replace(path)
        except OSError:
            # Read-only installations still use the in-memory copy.
            try:tmp.unlink(missing_ok=True)
            except OSError:pass

    def labels(self,paper_ids,canonical):
        """Warm requests only project current identities and stat package files.

        A changed/deleted file drops its labels immediately; the existing corpus
        worker is asked to validate it. No validation/model/index build blocks a
        library request and no stale labels are kept while validation runs.
        """
        search=self.knowledge.service.search_engine
        database=getattr(search,'database',None)
        if not paper_ids or not database or not callable(getattr(search,'_stamp',None)):return {}
        with self.lock:
            with self.knowledge.db() as db:
                headers=[dict(r) for r in db.execute('SELECT paper_id,reading_id,stamp FROM publications')
                    if canonical(r['paper_id']) in paper_ids]
            ids={r['reading_id'] for r in headers};records={}
            if not ids:return {}
            fields=('id','paper_id','reading_paper_id','package_path','status','source_version_id','pdf_sha256',
                'knowledge_sha256','source_map_sha256','processing_version','created_at','updated_at')
            with self.knowledge.lab.store.tx() as db:
                for start in range(0,len(ids),400):
                    part=sorted(ids)[start:start+400]
                    sql='SELECT '+','.join("json_extract(data,'$."+f+"') AS "+f for f in fields)
                    sql+=",json_extract(data,'$.validation.ok') AS validation_ok FROM records WHERE kind='readings' AND id IN ("+','.join('?' for _ in part)+')'
                    for row in db.execute(sql,part):records[row['id']]=dict(row)
            accepted={};cold_metadata={};cold_cards={}
            with sqlite3.connect(database) as db:
                for start in range(0,len(ids),400):
                    part=sorted(ids)[start:start+400]
                    for rid,valid,stamp in db.execute('SELECT reading_id,valid,stamp FROM packages WHERE reading_id IN ('+','.join('?' for _ in part)+')',part):
                        accepted[rid]=(valid,stamp)
            cold={h['reading_id'] for h in headers if (h['reading_id'],h['stamp'],self.version) not in self.cache}
            persisted=self._read_labels() if cold else {}
            dirty=False
            if cold:
                with self.knowledge.db() as db:
                    for start in range(0,len(cold),400):
                        part=sorted(cold)[start:start+400];slots=','.join('?' for _ in part)
                        for row in db.execute('SELECT reading_id,stamp,metadata FROM publications WHERE reading_id IN ('+slots+')',part):
                            cold_metadata[(row['reading_id'],row['stamp'])]=row['metadata']
                        missing=[rid for rid in part if (rid,accepted.get(rid,(None,None))[1],self.version) not in persisted]
                        if not missing:continue
                        slots=','.join('?' for _ in missing)
                        for row in db.execute('SELECT reading_id,data FROM cards WHERE reading_id IN ('+slots+')',missing):
                            cold_cards.setdefault(row['reading_id'],[]).append(row['data'])
            result={};refresh=False
            for header in sorted(headers,key=lambda h:publication_key(records.get(h['reading_id'],{})),reverse=True):
                pid=canonical(header['paper_id']);record=records.get(header['reading_id'])
                if pid in result or not record or record['status']!='ready' or record['validation_ok']!=1:continue
                if canonical(record['paper_id'])!=pid:continue
                key=(record['id'],header['stamp'],self.version);cached=self.cache.get(key)
                validation=accepted.get(record['id'])
                if not validation or validation[0]!=1 or validation[1]!=header['stamp']:continue
                # An empty derived result cannot expose stale evidence. Keep it
                # empty until the validator publishes a new stamp, avoiding a
                # full assets stat walk for every unsupported reading.
                if cached and not cached['labels']:
                    result[pid]=[];continue
                if cached:metadata=cached['metadata']
                else:
                    try:metadata=json.loads(cold_metadata[(record['id'],header['stamp'])])
                    except (TypeError,ValueError,KeyError):continue
                try:current_stamp=search._stamp(record,metadata)
                except (OSError,TypeError,ValueError,KeyError):current_stamp=None
                if current_stamp!=header['stamp']:
                    self.cache.pop(key,None);refresh=True;continue
                # Publication synchronization can lag a failed cache validation.
                # Check the existing validator's decision, without rerunning it.
                if not cached and key in persisted:
                    cached={'metadata':metadata,'labels':persisted[key]}
                    self.cache[key]=cached
                if not cached:
                    try:
                        source=json.loads((Path(record['package_path'])/'source_map.json').read_text(encoding='utf-8-sig'))
                        cards=[json.loads(value) for value in cold_cards.get(record['id'],())]
                        labels=derive_labels(record,cards,source,self.concepts)
                        if search._stamp(record,metadata)!=current_stamp:
                            refresh=True;continue
                    except (OSError,ValueError,TypeError,KeyError):continue
                    cached={'metadata':metadata,'labels':labels};self.cache[key]=cached
                    dirty=True
                result[pid]=copy.deepcopy(cached['labels'])
            # Bound memory to current accepted versions, including empty results.
            published={(h['reading_id'],h['stamp'],self.version) for h in headers}
            for key in set(self.cache)-published:self.cache.pop(key,None)
            if dirty:self._save_labels()
            if refresh and callable(getattr(search,'request_refresh',None)):search.request_refresh()
            return result
