"""Provenance-first single-paper RAG. Candidate evidence, never automatic scientific answers."""
from __future__ import annotations
import argparse, contextlib, datetime as dt, hashlib, json, math, os, re, site, sqlite3, sys, time, unicodedata, uuid
from pathlib import Path
HERE=Path(__file__).resolve().parent
DEFAULT_MODEL='sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2'
SCHEMA_VERSION='managed-paper-rag-1.0'
SOURCE_TYPES={'paragraph','caption','figure','table','equation','reference','metadata'}
LEVELS=['L0','L1','L2','L3','L4']
def dumps(v,pretty=False): return json.dumps(v,ensure_ascii=False,indent=2 if pretty else None,sort_keys=True)
def sha_bytes(v): return hashlib.sha256(v).hexdigest()
def sha_file(p):
    h=hashlib.sha256()
    with Path(p).open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def read_json(p): return json.loads(Path(p).read_text(encoding='utf-8-sig'))
def write_json(p,data):
    p=Path(p); p.parent.mkdir(parents=True,exist_ok=True)
    t=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp'); t.write_text(dumps(data,True),encoding='utf-8'); t.replace(p)
def utc_now(): return dt.datetime.now(dt.timezone.utc).isoformat()
def normalize(text):
    text=unicodedata.normalize('NFKC',str(text or '')).replace('\u00ad','')
    text=re.sub(r'(?<=\w)-\s*\n\s*(?=\w)','',text)
    return re.sub(r'\s+',' ',text).strip().lower()
def search_terms(text):
    clean=normalize(text); terms=re.findall(r'[a-z0-9]+(?:\.[0-9]+)?',clean)
    for run in re.findall(r'[\u3400-\u4dbf\u4e00-\u9fff]+',clean):
        terms.extend(run); terms.extend(run[i:i+2] for i in range(len(run)-1))
    return terms
def token_estimate(text): return max(1,math.ceil(len(re.findall(r'[\u3400-\u9fff]|\w+|[^\s\w]',text))*1.35))
def source_file(root,paper):
    root=Path(root).resolve()
    p=Path(paper.get('source_path','source/original.pdf'))
    p=(p if p.is_absolute() else root/p).resolve()
    if p.is_relative_to(root): return p
    # Imported legacy metadata may point at its old absolute PDF location.
    # The managed package must use its own verified source copy instead.
    local=root/'source'/'original.pdf'
    if local.is_file() and sha_file(local)==paper.get('sha256'): return local
    raise ValueError('UNSAFE_SOURCE_PATH: source PDF must be inside the managed package')
def load_inputs(root):
    source=read_json(root/'source_map.json'); kp=root/'knowledge.json'
    knowledge=read_json(kp) if kp.exists() else {'cards':[]}
    p=source_file(root,source['paper'])
    if not p.is_file(): raise ValueError(f'Source PDF missing: {p}')
    if not source['paper'].get('sha256') or sha_file(p)!=source['paper']['sha256']:
        raise ValueError('SOURCE_SHA_MISMATCH: PDF differs from source_map.json; re-parse and rebuild.')
    return source,knowledge
def make_config(model,lexical_only):
    return {'schema_version':SCHEMA_VERSION,'retrieval':'sqlite-fts5-bm25' if lexical_only else 'sqlite-fts5-bm25+qdrant-cosine-rrf',
        'lexical_tokenizer':'porter unicode61 remove_diacritics 2; Han unigrams+bigrams',
        'chunk_target_estimated_tokens':550,'chunk_max_estimated_tokens':800,'chunk_min_preferred_estimated_tokens':400,
        'chunk_estimator':'1.35 * Unicode-word/punctuation/Han count; section/object boundaries retained',
        'card_retrieval_fields':['title','claim','review_summary','review_role','synthesis_topics','conditions','data','search_terms_zh','search_terms_en'],'embedding_model':None if lexical_only else model,'embedding_window_content_tokens':100,
        'embedding_window_overlap_tokens':20,'embedding_pooling':'normalize each actual-tokenizer sliding window; mean; L2 normalize',
        'embedding_input_policy':'all chunk windows; query uses same pooling','L1_candidate_pool':'cached_cards_if_available','rrf_k':60,'rrf_weights':{'bm25':1.0,'vector':1.5},'lexical_only':lexical_only,'relevance_gate':{'minimum_cosine':0.50,'minimum_distinct_keyword_matches':2,'minimum_keyword_coverage':0.25,'policy':'exact label OR reliable keyword coverage OR cosine threshold; relevance never certifies scientific support','calibration_note':'Conservative relevance heuristic; not a general-domain or scientific entailment benchmark'}}
def fingerprint(root,config):
    inputs={'source_map_sha256':sha_file(root/'source_map.json'),
        'source_pdf_sha256':sha_file(source_file(root,read_json(root/'source_map.json')['paper'])),
        'knowledge_sha256':sha_file(root/'knowledge.json') if (root/'knowledge.json').exists() else None,
        'implementation_sha256':sha_file(Path(__file__)),
        'worker_sha256':sha_file(HERE/'worker.py') if (HERE/'worker.py').is_file() else None,'index_config':config,
        'model_files_current':{name:sha_file(root/name) if (root/name).is_file() else 'MISSING' for name in config.get('model_files_sha256',{})}}
    return sha_bytes(dumps(inputs).encode()),inputs
def split_node(node,max_tokens=760):
    text=node.get('content') or ''
    if not text.strip(): return []
    spans=[]; cursor=0
    while cursor<len(text):
        if token_estimate(text[cursor:])<=max_tokens: end=len(text)
        else:
            low,high=cursor+1,len(text)
            while low<high:
                middle=(low+high+1)//2
                if token_estimate(text[cursor:middle])<=max_tokens: low=middle
                else: high=middle-1
            end=low
            boundary=max(text.rfind('\n',cursor+(end-cursor)//2,end),text.rfind('. ',cursor+(end-cursor)//2,end))
            if boundary>cursor: end=boundary+1
        spans.append({'node_id':node['node_id'],'start':cursor,'end':end,'text':text[cursor:end]}); cursor=end
    return spans
def make_chunks(source,knowledge):
    chunks=[]; pending=[]; pending_key=None
    byid={n['node_id']:n for n in source.get('nodes',[])}
    def emit(parts,kind='source',card=None):
        if not parts and card is None: return
        source_text='\n\n'.join(p['text'] for p in parts); card_text='' if card is None else dumps({k:card[k] for k in ('title','claim','review_summary','review_role','synthesis_topics','conditions','data','search_terms_zh','search_terms_en') if k in card})
        readable=[]
        for part in parts:
            node=byid[part['node_id']]
            if part['start']==0 and part['end']==len(node.get('content','')):
                readable.append(node.get('display_plain_text') or node.get('display_text') or part['text'])
                if node.get('latex'): readable.extend([node['latex'],node.get('meaning_zh','')])
            else:
                readable.append(re.sub(r'\s+',' ',part['text'].replace('\u00ad\n','').replace('\u00ad','')))
        text='\n\n'.join(readable) if card is None else card_text
        cid=('S' if card is None else 'K')+'-'+sha_bytes(dumps({'parts':parts,'card':card}).encode())[:20]
        chunks.append({'chunk_id':cid,'kind':kind,'source_text':source_text,'derived_text':card_text,'retrieval_text':text,
            'search_text':' '.join(search_terms(text)),'spans':[{k:v for k,v in p.items() if k!='text'} for p in parts],
            'node_ids':list(dict.fromkeys(p['node_id'] for p in parts)) if card is None else card.get('evidence_node_ids',[]),
            'card_id':None if card is None else card['id'],'section_path':[] if card else pending_key,'estimated_tokens':token_estimate(text)})
    for node in sorted(source.get('nodes',[]),key=lambda n:n.get('order',0)):
        if node.get('node_type') not in SOURCE_TYPES: continue
        key=node.get('section_path',[]); pieces=split_node(node)
        if not pieces and node.get('caption_node_id'):
            caption=next((n for n in source['nodes'] if n['node_id']==node['caption_node_id']),None)
            if caption: pieces=split_node(caption)
        dedicated=node.get('node_type') in {'figure','table','equation','caption','reference','metadata'}
        if dedicated or key!=pending_key: emit(pending); pending=[]
        pending_key=key
        if dedicated:
            for piece in pieces:
                emit([piece])
                if node.get('node_type')=='figure':
                    chunks[-1]['node_ids']=list(dict.fromkeys(chunks[-1]['node_ids']+[node['node_id']]))
                    chunks[-1]['source_object_node_id']=node['node_id']
                    chunks[-1]['chunk_id']+='-object-'+node['node_id']
            continue
        for piece in pieces:
            if pending and token_estimate('\n\n'.join(p['text'] for p in pending)+piece['text'])>800: emit(pending); pending=[]
            pending.append(piece)
            if token_estimate('\n\n'.join(p['text'] for p in pending))>=550: emit(pending); pending=[]
    emit(pending)
    for card in knowledge.get('cards',[]): emit([],'card',card)
    return chunks
def basic_validation(root,source,knowledge,chunks=None):
    errors=[]; warnings=[]; nodes={n['node_id']:n for n in source.get('nodes',[])}
    if len(nodes)!=len(source.get('nodes',[])): errors.append('Duplicate node IDs')
    card_ids={c['id'] for c in knowledge.get('cards',[])}
    if len(card_ids)!=len(knowledge.get('cards',[])): errors.append('Duplicate card IDs')
    for field,expected in [('paper_id',source['paper']['paper_id']),('source_version_id',source['paper'].get('version_id'))]:
        if knowledge.get(field) is not None and knowledge[field]!=expected: errors.append('Knowledge identity mismatch: '+field)
    def check_links(value):
        if isinstance(value,dict):
            for key,item in value.items():
                if key in ('card_ids','node_ids'):
                    allowed=card_ids if key=='card_ids' else set(nodes)
                    if not isinstance(item,list) or any(i not in allowed for i in item): errors.append('Unresolved layer links: '+key)
                else: check_links(item)
        elif isinstance(value,list):
            for item in value: check_links(item)
    check_links(knowledge.get('layers',{}))
    pages={int(p['pdf_page']):p for p in source.get('pages',[])}
    for node in nodes.values():
        parent=node.get('parent_id')
        if parent and parent not in nodes: errors.append(f"Missing parent {parent}: {node['node_id']}")
        if node.get('text_sha256') and node['text_sha256']!=sha_bytes((node.get('content') or '').encode()): errors.append(f"Node text hash mismatch: {node['node_id']}")
        for loc in node.get('source_locations',[]):
            p=int(loc['pdf_page']); bbox=loc.get('bbox')
            if p not in pages: errors.append(f"Unknown PDF page {p}: {node['node_id']}")
            if not bbox or len(bbox)!=4 or bbox[0]>bbox[2] or bbox[1]>bbox[3]: errors.append(f"Invalid bbox: {node['node_id']}")
            elif p in pages and (bbox[0]<-1 or bbox[1]<-1 or bbox[2]>pages[p]['width']+1 or bbox[3]>pages[p]['height']+1): errors.append(f"Out-of-page bbox: {node['node_id']}")
        if node.get('asset_path'):
            asset=(root/node['asset_path']).resolve()
            if not asset.is_relative_to(root.resolve()): errors.append(f"Unsafe asset: {node['asset_path']}")
            elif not asset.is_file(): errors.append(f"Missing asset: {node['asset_path']}")
    for card in knowledge.get('cards',[]):
        cited=set(card.get('evidence_node_ids',[])); cited.update(e['node_id'] for e in card.get('evidence',[]) if e.get('node_id'))
        if not cited: errors.append(f"Card has no evidence: {card['id']}")
        for nid in cited:
            if nid not in nodes: errors.append(f"Unknown evidence {nid}: {card['id']}")
        for ev in card.get('evidence',[]):
            if ev.get('source_version_id') is not None and ev['source_version_id']!=source['paper'].get('version_id'): errors.append(f"Evidence version mismatch: {card['id']}")
            node=nodes.get(ev.get('node_id'))
            if node is None: continue
            quote=ev.get('source_exact_span',ev.get('quote',''))
            if quote and normalize(quote) not in normalize(node.get('content','')): errors.append(f"Quote not source substring: {card['id']} / {node['node_id']}")
            span=ev.get('node_char_span')
            if span is not None:
                a,b=(span.get('start'),span.get('end')) if isinstance(span,dict) else span
                if not isinstance(a,int) or not isinstance(b,int) or not 0<=a<b<=len(node.get('content','')) or normalize(node.get('content','')[a:b])!=normalize(quote): errors.append(f"Evidence character-span mismatch: {card['id']} / {node['node_id']}")
            if ev.get('page') and not any(int(loc['pdf_page'])==int(ev['page']) for loc in node.get('source_locations',[])): errors.append(f"Evidence page mismatch: {card['id']} / {node['node_id']}")
        if card.get('verification_status')!='human_verified': warnings.append(f"{card['id']}: machine review is not human scientific verification")
    for chunk in chunks or []:
        for span in chunk['spans']:
            if not 0<=span['start']<span['end']<=len(nodes[span['node_id']].get('content','')): errors.append(f"Invalid character span: {chunk['chunk_id']}")
        if chunk['kind']=='card' and chunk['source_text']: errors.append('Derived content leaked into source_text')
    return {'ok':not errors,'errors':errors,'warnings':warnings,'checked_nodes':len(nodes),'checked_cards':len(knowledge.get('cards',[]))}

class Embedder:
    def __init__(self,root,model_name,allow_download=False,specific_model_path=None):
        from fastembed import TextEmbedding
        from tokenizers import Tokenizer
        self.model=TextEmbedding(model_name=model_name,cache_dir=str(root/'models'),local_files_only=not allow_download,threads=4,providers=['CPUExecutionProvider'],specific_model_path=specific_model_path)
        self.tokenizer=Tokenizer.from_str(self.model.model.tokenizer.to_str())
        self.tokenizer.no_truncation(); self.tokenizer.no_padding(); self.dim=self.model.embedding_size
    def windows(self,text):
        offsets=self.tokenizer.encode(text,add_special_tokens=False).offsets
        if not offsets: return [' ']
        result=[]; start=0
        while start<len(offsets):
            end=min(start+100,len(offsets))
            part=text[offsets[start][0]:offsets[end-1][1]] or ' '
            while end>start+1 and len(self.tokenizer.encode(part,add_special_tokens=False).ids)>100:
                end-=1; part=text[offsets[start][0]:offsets[end-1][1]] or ' '
            result.append(part)
            if end==len(offsets): break
            start=max(start+1,end-20)
        return result
    def embed(self,texts):
        import numpy as np
        windows=[]; counts=[]
        for text in texts:
            parts=self.windows(text); counts.append(len(parts)); windows.extend(parts)
        vectors=list(self.model.embed(windows,batch_size=48)); result=[]; cursor=0
        for count in counts:
            matrix=np.asarray(vectors[cursor:cursor+count],dtype=np.float32)
            matrix/=np.maximum(np.linalg.norm(matrix,axis=1,keepdims=True),1e-12)
            vec=matrix.mean(axis=0); vec/=max(float(np.linalg.norm(vec)),1e-12)
            result.append(vec.tolist()); cursor+=count
        return result,counts

def connect_db(root):
    path=root/'index'/'rag.sqlite3'
    if not path.exists(): raise ValueError('No index; run build first.')
    db=sqlite3.connect(path); db.row_factory=sqlite3.Row; return db
def audit(root,operation,payload):
    ts=dt.datetime.now(dt.timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
    path=root/'runs'/(ts+'-'+operation+'-'+uuid.uuid4().hex[:8]+'.json')
    write_json(path,{'operation':operation,'timestamp_utc':utc_now(),**payload}); return str(path)
def build(root,model=DEFAULT_MODEL,lexical_only=False,allow_download=False,model_path=None):
    started=time.perf_counter(); source,knowledge=load_inputs(root); chunks=make_chunks(source,knowledge)
    report=basic_validation(root,source,knowledge,chunks)
    if report['errors']: raise ValueError('Input validation failed:\n'+'\n'.join(report['errors']))
    config=make_config(model,lexical_only)
    if not lexical_only:
        embedder=Embedder(root,model,allow_download,model_path)
        model_dir=Path(embedder.model.model._model_dir).resolve()
        config['model_snapshot_directory']=str(model_dir.relative_to(root)) if model_dir.is_relative_to(root) else str(model_dir)
        config['model_files_sha256']={(str(f.relative_to(root)) if f.is_relative_to(root) else str(f)):sha_file(f) for f in sorted(model_dir.rglob('*')) if f.is_file() and (f.suffix.lower() in {'.onnx','.json','.model','.txt'} or f.name.endswith('.onnx_data'))}
        if not any(name.endswith('.onnx') for name in config['model_files_sha256']): raise ValueError('Unable to fingerprint the actual ONNX model weights')
    fp,inputs=fingerprint(root,config)
    index_dir=root/'index'; index_dir.mkdir(parents=True,exist_ok=True); vector_dir=None; embedding_meta=None
    if not lexical_only:
        from qdrant_client import QdrantClient, models as qm
        import importlib.metadata
        print(f'Embedding {len(chunks)} chunks using all 100-token sliding windows...',file=sys.stderr)
        vectors,counts=embedder.embed([c.get('retrieval_text') or c['source_text'] or c['derived_text'] for c in chunks])
        vector_dir=str(Path('index')/'vectors'/(fp[:16]+'-'+uuid.uuid4().hex[:8]))
        client=QdrantClient(path=str(root/vector_dir))
        try:
            client.create_collection('evidence',vectors_config=qm.VectorParams(size=embedder.dim,distance=qm.Distance.COSINE))
            for offset in range(0,len(chunks),128):
                client.upsert('evidence',points=[qm.PointStruct(id=i,vector=vectors[i],payload={'chunk_id':chunks[i]['chunk_id'],'kind':chunks[i]['kind']}) for i in range(offset,min(offset+128,len(chunks)))])
            if client.count('evidence',exact=True).count!=len(chunks): raise ValueError('Vector count mismatch')
        finally: client.close()
        for c,count in zip(chunks,counts): c['embedding_windows']=count
        embedding_meta={'dimensions':embedder.dim,'total_windows':sum(counts),'model':model,
            'fastembed_version':importlib.metadata.version('fastembed'),'qdrant_client_version':importlib.metadata.version('qdrant-client'),
            'device':'CPU','model_cache':'models','query_downloads':False}
    manifest={'fingerprint':fp,'created_utc':utc_now(),'inputs':inputs,'config':config,'vector_directory':vector_dir,'embedding':embedding_meta,
        'paper':source['paper'],'counts':{'nodes':len(source['nodes']),'cards':len(knowledge.get('cards',[])),'chunks':len(chunks)},'validation':report}
    temp_db=index_dir/('rag.'+uuid.uuid4().hex+'.sqlite3'); db=sqlite3.connect(temp_db)
    try:
        db.executescript('''
        PRAGMA foreign_keys=ON;
        CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
        CREATE TABLE paper(paper_id TEXT PRIMARY KEY,json TEXT NOT NULL);
        CREATE TABLE pages(pdf_page INTEGER PRIMARY KEY,json TEXT NOT NULL);
        CREATE TABLE nodes(node_id TEXT PRIMARY KEY,parent_id TEXT,node_type TEXT,label TEXT,content TEXT,json TEXT NOT NULL);
        CREATE TABLE cards(card_id TEXT PRIMARY KEY,kind TEXT,claim TEXT,json TEXT NOT NULL);
        CREATE TABLE relations(relation_id TEXT PRIMARY KEY,origin TEXT,json TEXT NOT NULL);
        CREATE TABLE knowledge_sections(name TEXT PRIMARY KEY,json TEXT NOT NULL);
        CREATE TABLE chunks(chunk_id TEXT PRIMARY KEY,kind TEXT,source_text TEXT,derived_text TEXT,card_id TEXT,json TEXT NOT NULL);
        CREATE TABLE tags(tag_id TEXT PRIMARY KEY,label TEXT NOT NULL UNIQUE);
        CREATE TABLE paper_tags(paper_id TEXT REFERENCES paper(paper_id),tag_id TEXT REFERENCES tags(tag_id),PRIMARY KEY(paper_id,tag_id));
        CREATE VIRTUAL TABLE chunks_fts USING fts5(chunk_id UNINDEXED,search_text,tokenize='porter unicode61 remove_diacritics 2');
        ''')
        db.execute('INSERT INTO metadata VALUES (?,?)',('manifest',dumps(manifest)))
        db.execute('INSERT INTO paper VALUES (?,?)',(source['paper']['paper_id'],dumps(source['paper'])))
        db.executemany('INSERT INTO pages VALUES (?,?)',[(p['pdf_page'],dumps(p)) for p in source['pages']])
        db.executemany('INSERT INTO nodes VALUES (?,?,?,?,?,?)',[(n['node_id'],n.get('parent_id'),n.get('node_type'),n.get('label'),n.get('content') or '',dumps(n)) for n in source['nodes']])
        db.executemany('INSERT INTO cards VALUES (?,?,?,?)',[(c['id'],c.get('kind'),c.get('claim'),dumps(c)) for c in knowledge.get('cards',[])])
        relations=[('source',r) for r in source.get('relations',[])]+[('knowledge',r) for r in knowledge.get('argument_edges',[])]
        db.executemany('INSERT INTO relations VALUES (?,?,?)',[(f'R{i:04d}',origin,dumps(r)) for i,(origin,r) in enumerate(relations)])
        for name,value in knowledge.items():
            if name!='cards': db.execute('INSERT INTO knowledge_sections VALUES (?,?)',(name,dumps(value)))
        db.executemany('INSERT INTO chunks VALUES (?,?,?,?,?,?)',[(c['chunk_id'],c['kind'],c['source_text'],c['derived_text'],c['card_id'],dumps(c)) for c in chunks])
        db.executemany('INSERT INTO chunks_fts VALUES (?,?)',[(c['chunk_id'],c['search_text']) for c in chunks])
        for tag in source['paper'].get('tags',[]) or knowledge.get('tags',[]):
            label=tag if isinstance(tag,str) else str(tag.get('label',tag.get('name',tag))); tid='T-'+sha_bytes(label.encode())[:12]
            db.execute('INSERT OR IGNORE INTO tags VALUES (?,?)',(tid,label)); db.execute('INSERT OR IGNORE INTO paper_tags VALUES (?,?)',(source['paper']['paper_id'],tid))
        db.commit()
    finally: db.close()
    temp_db.replace(index_dir/'rag.sqlite3'); write_json(index_dir/'manifest.json',manifest)
    manifest['elapsed_seconds']=round(time.perf_counter()-started,3); manifest['audit_path']=audit(root,'build',manifest); return manifest
def check_fresh(root,db):
    manifest=json.loads(db.execute("SELECT value FROM metadata WHERE key='manifest'").fetchone()[0]); load_inputs(root)
    current,inputs=fingerprint(root,manifest['config'])
    if current!=manifest['fingerprint']:
        changed=[key for key in inputs if inputs[key]!=manifest['inputs'].get(key)]
        raise ValueError('STALE_INDEX: '+', '.join(changed)+' changed; run build before retrieval.')
    return manifest
def label_requests(query):
    result=[];consumed=[]
    extended=r'(?:extended\s+data\s+fig(?:ure)?s?\.?|扩展数据图|扩展图|附图)\s*[.：(（:]?\s*(\d+)'
    for m in re.finditer(extended,query,re.I):
        result.append(('extended_figure',int(m[1])));consumed.append(m.span())
    pattern=r'(fig(?:ure)?s?\.?|图|equations?|eqs?\.?|公式|式|tables?|表)\s*[.：(（:]?\s*(\d+)'
    for m in re.finditer(pattern,query,re.I):
        if any(a<=m.start()<b for a,b in consumed):continue
        word,number=m.groups();word=word.lower().rstrip('.')
        kind='figure' if word.startswith('fig') or word=='图' else 'table' if word.startswith('table') or word=='表' else 'equation'
        result.append((kind,int(number)))
    return list(dict.fromkeys(result))

def node_label(node):
    """Use explicit metadata or a caption's leading object label, never mentions.

    Generic extraction deliberately keeps source text unchanged. This retrieval
    accessor recovers labels such as ``Table 4`` from caption headings without
    inventing an object node or interpreting body references as object identity.
    """
    label=node.get('label')
    if isinstance(label,str) and label.strip(): return label
    if node.get('node_type') not in {'caption','figure_caption','table_caption'}: return label
    lines=(node.get('content') or '').lstrip().splitlines()
    if not lines: return label
    match=re.match(r'(?i)^(?:(?:extended[ \t]+data[ \t]+fig(?:ure)?s?\.?|扩展数据图|扩展图|附图)|(?:fig(?:ure)?s?\.?|tables?|equations?|eqs?\.?|图|表|公式|式))[ \t]*[.：(（:]?[ \t]*\d+',lines[0])
    return match.group(0).strip() if match else label

def choose_level(query,requested,source_only):
    if source_only: return 'L3'
    if requested!='auto': return requested
    if re.search(r'全文复核|全文审查|全文整合|全篇综述|整篇论文|full.paper.review',query,re.I): return 'L4'
    if re.search(r'推导|证明|derive|derivation',query,re.I): return 'L3'
    if re.search(r'局限|矛盾|机制|为什么|why|assumption|limitation',query,re.I): return 'L2'
    if label_requests(query) or re.search(r'公式|边界|原文|equation|source',query,re.I): return 'L3'
    if re.search(r'作者|年份|doi|title|author|标题',query,re.I): return 'L0'
    return 'L1'
def source_evidence(root,node,span=None,quote=None):
    content=node.get('content') or ''; start,end=(span['start'],span['end']) if span else (0,len(content))
    if quote is None: quote=content[start:end]
    elif span is None and quote and quote in content:
        start=content.index(quote); end=start+len(quote)
    locations=node.get('source_locations',[]); asset=node.get('asset_path')
    return {'node_id':node['node_id'],'node_type':node.get('node_type'),'label':node_label(node),'quote':quote,
        'char_start':start,'char_end':end,'page':locations[0]['pdf_page'] if locations else None,
        'bbox':locations[0].get('bbox') if locations else None,'locations':locations,'asset_path':asset,
        'asset_absolute_path':str(root/asset) if asset else None,'section_path':node.get('section_path',[]),
        'display_text':node.get('display_text',content),'latex':node.get('latex'),
        'meaning_zh':node.get('meaning_zh'),'symbols':node.get('symbols',[]),
        'constraints':node.get('constraints'),'inline_formula_transcriptions':node.get('inline_formula_transcriptions',[]),
        'description_zh':node.get('description_zh'),'caption_text':node.get('caption_text'),
        'transcription':node.get('transcription',{}),'display_text_scope':'complete source node; raw quote and offsets retained separately',
        'origin':'source_extraction','caption_node_id':node.get('caption_node_id'),'coordinate_note':'bbox covers source node; character offsets refer to exact extracted node text, not character-level pixel bounds'}
def condition_gaps(question,card):
    return [card['scope_note']] if card.get('scope_note') else []

def missing_conditions(question,selected):
    # This conservative lexical triage cannot establish compatibility. Only stored
    # conditions count; unsupported_extensions and unrelated source numbers do not.
    condition_records=[]
    for item in selected:
        if item.get('type')!='knowledge_card': continue
        data=item.get('data') or {}
        condition_records.extend([item.get('conditions'),data.get('conditions')])
        value,unit=data.get('value'),data.get('unit')
        if isinstance(value,dict) and isinstance(unit,dict):
            condition_records.extend(str(v)+' '+str(unit.get(k,'')) for k,v in value.items())
        elif value is not None: condition_records.append(str(value)+' '+str(unit or ''))
    conditions=normalize(dumps(condition_records))
    missing=[]
    temperatures=re.findall(r'(\d+(?:\.\d+)?)\s*(?:℃|°\s*c|摄氏度|degrees?\s*c|deg\s*c)',question,re.I)
    for num in temperatures:
        if not re.search(re.escape(num)+r'\s*(?:℃|°\s*c|摄氏度|degrees?\s*c|deg\s*c)',conditions,re.I): missing.append(num+' deg C')
    rates=re.findall(r'\d+(?:\.\d+)?\s*(?:s[−-]?1|s\^[-−]1|/s|mm/s|mm/min)',question,re.I)
    for rate in rates:
        if normalize(rate) not in conditions: missing.append(rate)
    checks=[(r'疲劳|fatigue',r'疲劳|fatigue'),(r'高应变率|high.strain.rate',r'高应变率|high.strain.rate'),
            (r'寿命|lifetime',r'寿命|lifetime|fatigue.life'),(r'拉伸|tensile|tension',r'拉伸|tensile|tension')]
    for qpattern,spattern in checks:
        if re.search(qpattern,question,re.I) and not re.search(spattern,conditions,re.I): missing.append(re.search(qpattern,question,re.I).group(0))
    return missing

def relevance_gate(question,selected,semantic,config,direct):
    stop={'what','this','that','paper','does','have','with','from','which','about','given','give','result','study','explain',
          '这篇','论文','给出','出的','多少','为什么','什么','为何','本文','研究','结果','数据','这个','中的','的是','怎么'}
    terms={t for t in search_terms(question) if (len(t)>=4 and re.search('[a-z]',t) or len(t)==2 and re.fullmatch(r'[\u3400-\u9fff]+',t)) and t not in stop}
    evidence_text=normalize(' '.join((str(i.get('claim') or '')+' '+str(i.get('conditions') or '')+' '+' '.join(e.get('quote') or '' for e in i.get('evidence',[]))) for i in selected))
    matched={t for t in terms if t in evidence_text}; coverage=len(matched)/max(1,len(terms))
    cfg=config['relevance_gate']; cosine=max([score for _,score in semantic],default=None)
    lexical_ok=bool(terms) and len(matched)>=min(cfg['minimum_distinct_keyword_matches'],len(terms)) and coverage>=cfg['minimum_keyword_coverage']
    accepted=bool(direct) or lexical_ok or (cosine is not None and cosine>=cfg['minimum_cosine'])
    return {'passed':accepted,'maximum_cosine':cosine,'distinctive_keywords':sorted(terms),'matched_keywords':sorted(matched),
        'keyword_coverage':round(coverage,4),'thresholds':cfg,'limitation':'Heuristic relevance triage only; uncalibrated for scientific entailment and may reject valid paraphrases or admit related but insufficient evidence.'}

def query(root,question,top_k=5,level='auto',source_only=False):
    started=time.perf_counter()
    with contextlib.closing(connect_db(root)) as db:
        manifest=check_fresh(root,db); resolved=choose_level(question,level,source_only)
        key=sha_bytes(dumps({'fingerprint':manifest['fingerprint'],'question':question,'top_k':top_k,'level':level,'source_only':source_only}).encode())
        cache_path=root/'cache'/(key+'.json')
        if cache_path.exists():
            result=read_json(cache_path); result['cache_hit']=True; result['elapsed_seconds']=round(time.perf_counter()-started,3)
            result['audit_path']=audit(root,'query',result); return result
        nodes={r['node_id']:json.loads(r['json']) for r in db.execute('SELECT node_id,json FROM nodes')}
        cards={r['card_id']:json.loads(r['json']) for r in db.execute('SELECT card_id,json FROM cards')}
        chunks={r['chunk_id']:json.loads(r['json']) for r in db.execute('SELECT chunk_id,json FROM chunks')}
        knowledge={r['name']:json.loads(r['json']) for r in db.execute('SELECT name,json FROM knowledge_sections')}
        source_relations=[json.loads(r['json']) for r in db.execute("SELECT json FROM relations WHERE origin='source'")]
        pool_kind='source' if source_only else 'card' if resolved=='L1' and cards else None
        eligible={cid:c for cid,c in chunks.items() if pool_kind is None or c['kind']==pool_kind}
        terms=list(dict.fromkeys(search_terms(question)))[:100]; lexical=[]
        if terms:
            expression=' OR '.join('"'+t.replace('"','""')+'"' for t in terms)
            lexical=[(r['chunk_id'],r['score']) for r in db.execute('SELECT chunk_id,bm25(chunks_fts) AS score FROM chunks_fts WHERE chunks_fts MATCH ? ORDER BY score LIMIT ?',(expression,max(100,top_k*12))) if r['chunk_id'] in eligible]
        semantic=[]
        if not manifest['config']['lexical_only'] and resolved!='L0':
            from qdrant_client import QdrantClient, models as qm
            embedder=Embedder(root,manifest['config']['embedding_model'],False,str(root/manifest['config']['model_snapshot_directory'])); vectors,_=embedder.embed([question])
            client=QdrantClient(path=str(root/manifest['vector_directory']))
            try:
                filt=qm.Filter(must=[qm.FieldCondition(key='kind',match=qm.MatchValue(value=pool_kind))]) if pool_kind else None
                points=client.query_points(collection_name='evidence',query=vectors[0],query_filter=filt,limit=max(50,top_k*10),with_payload=True).points
                semantic=[(p.payload['chunk_id'],p.score) for p in points if p.payload['chunk_id'] in eligible]
            finally: client.close()
        scores={}; channels={}
        for name,ranking in [('bm25',lexical),('vector',semantic)]:
            for rank,(cid,raw) in enumerate(ranking,1):
                scores[cid]=scores.get(cid,0)+manifest['config'].get('rrf_weights',{}).get(name,1.0)/(manifest['config'].get('rrf_k',60)+rank); channels.setdefault(cid,{})[name]={'rank':rank,'score':float(raw)}
        direct=[]
        for kind,number in label_requests(question):
            for node in nodes.values():
                label=str(node_label(node) or '')
                if (kind,number) in label_requests(label) or (node.get('node_type')==kind and re.fullmatch(r'\(?0*'+str(number)+r'\)?',label)): direct.append(node['node_id'])
        for cid,c in eligible.items():
            if set(c['node_ids'])&set(direct): scores[cid]=scores.get(cid,0)+1; channels.setdefault(cid,{})['exact_label']=True
            if resolved=='L1' and c['kind']=='card' and cid in scores: scores[cid]+=0.005
        if direct: scores={cid:score for cid,score in scores.items() if channels.get(cid,{}).get('exact_label')}
        selected=[]; seen=set()
        for cid in sorted(scores,key=lambda c:scores[c],reverse=True):
            c=eligible[cid]
            if c['kind']=='card':
                card=cards[c['card_id']]; identity=('card',card['id']); evs=[]
                for ev in card.get('evidence',[]):
                    node=nodes.get(ev.get('node_id'))
                    if node:
                        char_span=ev.get('node_char_span')
                        span={'start':char_span[0],'end':char_span[1]} if isinstance(char_span,(list,tuple)) and len(char_span)==2 else char_span if isinstance(char_span,dict) else None
                        evidence=source_evidence(root,node,span=span,quote=ev.get('source_exact_span',ev.get('quote'))); evidence['source_exact_span']=ev.get('source_exact_span',evidence['quote']); evidence['requested_quote']=ev.get('quote'); evidence['cross_block_quote']=ev.get('cross_block_quote',False); evidence['quote_scope']='exact source substring where directly found; otherwise normalized substring with enclosing node offsets'; evs.append(evidence)
                if not evs: evs=[source_evidence(root,nodes[nid]) for nid in card.get('evidence_node_ids',[]) if nid in nodes]
                item={'type':'knowledge_card','card_id':card['id'],'claim':card.get('claim'),'origin':card.get('origin'),
                    'conditions':card.get('conditions'),'verification_status':card.get('verification_status'),
                    'title':card.get('title'),'review_summary':card.get('review_summary'),'review_sentence':card.get('review_sentence'),
                    'review_role':card.get('review_role'),'synthesis_topics':card.get('synthesis_topics',[]),
                    'comparison_dimensions':card.get('comparison_dimensions',[]),'scope_note':card.get('scope_note'),
                    'data':card.get('data'),'evidence':evs,'deep_reading_gaps':condition_gaps(question,card)}
            else:
                identity=('source',tuple(c['node_ids']))
                item={'type':'source_excerpt','claim':None,'origin':'source_extraction',
                    'evidence':[source_evidence(root,nodes[s['node_id']],s) for s in c['spans']],
                    'deep_reading_gaps':[]}
            if identity in seen: continue
            seen.add(identity); item.update({'chunk_id':cid,'retrieval_score':scores[cid],'retrieval_channels':channels.get(cid,{}),'eligible_as_automatic_scientific_answer':False})
            selected.append(item)
            if len(selected)>=top_k: break
        represented={e['node_id'] for item in selected for e in item['evidence']}
        for nid in direct:
            if nid not in represented: selected.insert(0,{'type':'source_object','evidence':[source_evidence(root,nodes[nid])]+([source_evidence(root,nodes[nodes[nid]['caption_node_id']])] if nodes[nid].get('caption_node_id') in nodes else []),
                'retrieval_channels':{'exact_label':True},'eligible_as_automatic_scientific_answer':False,'deep_reading_gaps':['Inspect source object and caption.']})
        selected=selected[:top_k]
        gaps=[]
        layer_content=knowledge.get('layers',{}).get(resolved)
        if resolved=='L4' and not layer_content: gaps.append('This library has no stored full-paper synthesis yet.')
        gate=relevance_gate(question,selected,semantic,manifest['config'],direct)
        if not gate['passed']: gaps.append('No reliable keyword coverage or sufficient semantic similarity; diagnostic candidates do not establish relevant evidence.')
        missing=missing_conditions(question,selected)
        if missing: gaps.append('Unsupported query conditions: '+', '.join(missing))
        status='metadata_only' if resolved=='L0' else 'stored_full_review' if resolved=='L4' and layer_content and not missing and gate['passed'] else 'full_review_required' if resolved=='L4' and not layer_content else 'insufficient_evidence' if missing or not selected or not gate['passed'] else 'candidate_evidence_only'
        result={'question':question,'requested_level':level,'activated_level':resolved,'status':status,
            'automatic_scientific_answer':None,'paper':manifest['paper'],'source_pdf_absolute_path':str(source_file(root,manifest['paper'])),
            'fingerprint':manifest['fingerprint'],'retrieval_mode':manifest['config']['retrieval'],
            'candidates':[] if resolved=='L0' else selected,'limitations':gaps,'unsupported_query_conditions':missing,'condition_compatibility':'requires_review','relevance_gate':gate,
            'source_only':source_only,'cache_hit':False,'cache_key':key,'elapsed_seconds':round(time.perf_counter()-started,3)}
        if layer_content:
            result['layer_content']=layer_content
            result['layer_content_origin']='stored import-time synthesis, linked to original evidence'
            result['layer_scope']='paper-level stored knowledge; candidates reflect the current query'
        result['available_layers']=list(knowledge.get('layers',{}))
        if resolved=='L0': result['reading_map']=knowledge.get('reading_map',[])
        if resolved in {'L2','L3','L4'}:
            ids={i.get('card_id') for i in selected}; ids.update(e['node_id'] for i in selected for e in i['evidence'])
            result['argument_subgraph']=[e for e in knowledge.get('argument_edges',[]) if any(str(nid) in dumps(e) for nid in ids if nid)]
            modules=knowledge.get('layers',{}).get('L2',{}).get('modules',[])
            selected_card_ids={i.get('card_id') for i in selected}
            result['cached_thematic_analysis']=[m for m in modules if selected_card_ids & set(m.get('card_ids',[]))] or knowledge.get('thematic_analyses',[])
            if not result['cached_thematic_analysis'] and resolved=='L2': gaps.append('No stored thematic module matched the retrieved cards.')
        if resolved in {'L3','L4'}:
            ev_ids={e['node_id'] for i in selected for e in i['evidence']}; context=[]
            result['source_relations']=[r for r in source_relations if r.get('source_id') in ev_ids or r.get('target_id') in ev_ids]
            for rel in result['source_relations']:
                for field in ('source_id','target_id'):
                    linked=rel.get(field)
                    if linked in nodes and linked not in ev_ids: context.append(linked)
            for nid in ev_ids:
                n=nodes[nid]
                near=sorted([x for x in nodes.values() if x.get('parent_id')==n.get('parent_id') and x['node_id'] not in ev_ids and x.get('node_type') in SOURCE_TYPES],key=lambda x:abs(x.get('order',0)-n.get('order',0)))[:2]
                context.extend(x['node_id'] for x in near)
            result['adjacent_context']=[source_evidence(root,nodes[nid]) for nid in list(dict.fromkeys(context))[:16]]
        write_json(cache_path,result); result['audit_path']=audit(root,'query',result); return result
def trace(root,identifier):
    with contextlib.closing(connect_db(root)) as db:
        manifest=check_fresh(root,db); nodes={r['node_id']:json.loads(r['json']) for r in db.execute('SELECT node_id,json FROM nodes')}
        record=db.execute('SELECT json FROM cards WHERE card_id=?',(identifier,)).fetchone()
        if record:
            card=json.loads(record[0]); ids=list(dict.fromkeys(card.get('evidence_node_ids',[])+[e['node_id'] for e in card.get('evidence',[])]))
            evidence=[]
            for ev in card.get('evidence',[]):
                node=nodes.get(ev.get('node_id'))
                if node is None: continue
                char_span=ev.get('node_char_span')
                span={'start':char_span[0],'end':char_span[1]} if isinstance(char_span,(list,tuple)) and len(char_span)==2 else char_span if isinstance(char_span,dict) else None
                item=source_evidence(root,node,span=span,quote=ev.get('source_exact_span',ev.get('quote')))
                item.update(source_exact_span=ev.get('source_exact_span',item['quote']),source_version_id=ev.get('source_version_id',manifest['paper'].get('version_id')))
                evidence.append(item)
            represented={e['node_id'] for e in evidence}
            evidence.extend(source_evidence(root,nodes[nid]) for nid in ids if nid in nodes and nid not in represented)
            value={'type':'card','card':card,'evidence':evidence}
        elif identifier in nodes:
            node=nodes[identifier]; siblings=[n for n in nodes.values() if n.get('parent_id')==node.get('parent_id') and n['node_id']!=identifier]
            siblings.sort(key=lambda n:abs(n.get('order',0)-node.get('order',0)))
            value={'type':'source_node','node':node,'evidence':[source_evidence(root,node)],'adjacent_node_ids':[n['node_id'] for n in siblings[:4]]}
        else:
            row=db.execute('SELECT json FROM chunks WHERE chunk_id=?',(identifier,)).fetchone()
            if row:
                c=json.loads(row[0]); value={'type':'chunk','chunk':c,'evidence':[source_evidence(root,nodes[s['node_id']],s) for s in c['spans']]}
            else:
                matches=[n for n in nodes.values() if normalize(node_label(n) or '')==normalize(identifier) or set(label_requests(identifier))&set(label_requests(node_label(n) or ''))]
                if not matches: raise ValueError('Unknown card/node/chunk/figure/equation/table label: '+identifier)
                value={'type':'source_label','evidence':[source_evidence(root,n) for n in matches]}
        trace_ids={e['node_id'] for e in value.get('evidence',[])}
        relations=[json.loads(r['json']) for r in db.execute('SELECT json FROM relations')]
        value['relations']=[r for r in relations if r.get('source_id') in trace_ids or r.get('target_id') in trace_ids]
        linked_ids={r.get(k) for r in value['relations'] for k in ('source_id','target_id')} - trace_ids
        value['related_evidence']=[source_evidence(root,nodes[nid]) for nid in sorted(linked_ids) if nid in nodes]
        value.update({'paper':manifest['paper'],'source_pdf_absolute_path':str(source_file(root,manifest['paper'])),'fingerprint':manifest['fingerprint']})
        value['audit_path']=audit(root,'trace',value); return value

def validate(root):
    source,knowledge=load_inputs(root); chunks=make_chunks(source,knowledge); report=basic_validation(root,source,knowledge,chunks)
    with contextlib.closing(connect_db(root)) as db:
        manifest=check_fresh(root,db); integrity=db.execute('PRAGMA integrity_check').fetchone()[0]
        if integrity!='ok': report['errors'].append('SQLite integrity: '+integrity)
        for table,expected in [('nodes',len(source['nodes'])),('cards',len(knowledge.get('cards',[]))),('chunks',len(chunks))]:
            actual=db.execute('SELECT COUNT(*) FROM '+table).fetchone()[0]
            if actual!=expected: report['errors'].append(f'{table} count: {actual} != {expected}')
        if not manifest['config']['lexical_only']:
            from qdrant_client import QdrantClient
            client=QdrantClient(path=str(root/manifest['vector_directory']))
            try:
                report['vector_points']=client.count('evidence',exact=True).count
                if report['vector_points']!=len(chunks): report['errors'].append('Qdrant count mismatch')
            finally: client.close()
        report['fingerprint']=manifest['fingerprint']
    report['ok']=not report['errors']; report['audit_path']=audit(root,'validate',report); return report

def stats(root):
    with contextlib.closing(connect_db(root)) as db:
        manifest=check_fresh(root,db)
        return {'manifest':manifest,'counts':{t:db.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in ['paper','pages','nodes','cards','relations','chunks','tags','paper_tags']},
            'node_types':{r[0]:r[1] for r in db.execute('SELECT node_type,COUNT(*) FROM nodes GROUP BY node_type')}}


def layers(root,level=None):
    with contextlib.closing(connect_db(root)) as db:
        manifest=check_fresh(root,db)
        row=db.execute("SELECT json FROM knowledge_sections WHERE name='layers'").fetchone()
        stored=json.loads(row[0]) if row else {}
        if level:
            if level not in stored: raise ValueError('No stored content for '+level)
            return {'level':level,'content':stored[level],'paper':manifest['paper'],'fingerprint':manifest['fingerprint']}
        return {'levels':stored,'paper':manifest['paper'],'fingerprint':manifest['fingerprint']}

def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--root',type=Path,default=HERE)
    subs=parser.add_subparsers(dest='command',required=True)
    p=subs.add_parser('build'); p.add_argument('--model',default=DEFAULT_MODEL); p.add_argument('--lexical-only',action='store_true'); p.add_argument('--allow-download',action='store_true')
    p=subs.add_parser('query'); p.add_argument('question'); p.add_argument('--top-k',type=int,default=5); p.add_argument('--level',choices=['auto']+LEVELS,default='auto'); p.add_argument('--source-only',action='store_true'); p.add_argument('--json',action='store_true')
    p=subs.add_parser('trace'); p.add_argument('identifier'); subs.add_parser('validate'); subs.add_parser('stats'); subs.add_parser('layers')
    p=subs.add_parser('layer'); p.add_argument('level',choices=LEVELS)
    for p in subs.choices.values(): p.add_argument('--root',type=Path,default=argparse.SUPPRESS)
    args=parser.parse_args(argv); root=args.root.resolve(); sys.path.insert(0,str(root/'.deps')); site.addsitedir(str(root/'.deps'))
    try:
        if args.command=='build': result=build(root,args.model,args.lexical_only,args.allow_download)
        elif args.command=='query':
            if not 1<=args.top_k<=30: raise ValueError('--top-k must be in 1..30')
            result=query(root,args.question,args.top_k,args.level,args.source_only)
        elif args.command=='trace': result=trace(root,args.identifier)
        elif args.command=='validate': result=validate(root)
        elif args.command in {'layer','layers'}: result=layers(root,getattr(args,'level',None))
        else: result=stats(root)
        print(dumps(result,True)); return 1 if args.command=='validate' and not result['ok'] else 0
    except Exception as exc:
        result={'error':type(exc).__name__,'message':str(exc),'command':args.command}
        try: result['audit_path']=audit(root,'error',result)
        except OSError: pass
        print(dumps(result,True),file=sys.stderr); return 2

if __name__=='__main__': raise SystemExit(main())
