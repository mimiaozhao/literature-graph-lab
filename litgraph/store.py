from __future__ import annotations
import hashlib, json, sqlite3, threading, uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote
from .books import book_isbns, isbns, work_kind

def now():
    return datetime.now(timezone.utc).isoformat()
def dumps(value):
    return json.dumps(value,ensure_ascii=False,separators=(",",":"))
def ident(prefix):
    return prefix + uuid.uuid4().hex[:16]
def doi_normalize(value):
    value = unquote(str(value or "")).strip()
    for prefix in ("https://doi.org/","http://doi.org/","http://dx.doi.org/","https://dx.doi.org/","doi:"):
        if value.lower().startswith(prefix): value=value[len(prefix):]
    return value.lower().strip().rstrip(".,;")
def aliases(p):
    result = {p["id"]} if p.get("id") else set()
    if p.get("doi"): result.add("doi:"+doi_normalize(p["doi"]))
    for kind,value in (p.get("ids") or {}).items():
        if not value: continue
        if kind.lower() in {"isbn","isbns","isbn10","isbn13"}: continue
        if kind == "doi": result.add("doi:"+doi_normalize(value))
        elif kind in ("semantic_scholar","s2"): result.add("s2:"+str(value).removeprefix("s2:"))
        elif kind == "openalex": result.add("openalex:"+str(value).rsplit("/",1)[-1].removeprefix("openalex:"))
        else: result.add(kind+":"+str(value))
    if work_kind(p) == "book" and p.get("title"):
        from .providers import norm_title
        for number in book_isbns(p):
            result.add("book-isbn:" + number + ":" + norm_title(p["title"]))
    return result

class Store:
    def __init__(self,path):
        self.path=Path(path); self.path.parent.mkdir(parents=True,exist_ok=True)
        self.lock=threading.RLock()
        with self.tx() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS papers(id TEXT PRIMARY KEY,data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS aliases(alias TEXT PRIMARY KEY,paper_id TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS records(kind TEXT NOT NULL,id TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(kind,id));
            CREATE TABLE IF NOT EXISTS record_payloads(id TEXT PRIMARY KEY,data TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS reader_execution_queue
            ON records(kind,json_extract(data,'$.execution_status'))
            WHERE kind IN ('reader_novelty','reader_expansions');
            CREATE TABLE IF NOT EXISTS graph_nodes(graph_id TEXT,paper_id TEXT,PRIMARY KEY(graph_id,paper_id));
            CREATE TABLE IF NOT EXISTS graph_edges(graph_id TEXT,id TEXT,data TEXT,PRIMARY KEY(graph_id,id));
            CREATE TABLE IF NOT EXISTS coverage(graph_id TEXT,paper_id TEXT,direction TEXT,provider TEXT,data TEXT,PRIMARY KEY(graph_id,paper_id,direction,provider));
            PRAGMA user_version=1;
            """)
    @contextmanager
    def tx(self):
        with self.lock:
            db=sqlite3.connect(str(self.path),timeout=30)
            db.row_factory=sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            try:
                yield db
                db.commit()
            except BaseException:
                db.rollback(); raise
            finally: db.close()
    def put(self,kind,value):
        with self.tx() as db:
            if kind=='reader_novelty':
                from .record_payloads import compact_novelty
                value=compact_novelty(db,value)
            db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)",(kind,value["id"],dumps(value)))
        return value
    def payload(self,value):
        if not isinstance(value,dict) or 'payload_ref' not in value:return value
        with self.tx() as db:row=db.execute('SELECT data FROM record_payloads WHERE id=?',(value['payload_ref'],)).fetchone()
        if not row:raise ValueError('MISSING_IMMUTABLE_PAYLOAD')
        if 'payload_'+hashlib.sha256(row[0].encode()).hexdigest()!=value['payload_ref']:
            raise ValueError('IMMUTABLE_PAYLOAD_HASH_MISMATCH')
        return json.loads(row[0])
    def project(self,kind,fields,key=None):
        if any(not f.replace('_','').isalnum() for f in fields):raise ValueError('INVALID_PROJECTION')
        sql='SELECT '+','.join("json_extract(data,'$."+f+"') AS "+f for f in fields)+' FROM records WHERE kind=?'
        args=[kind]
        if key is not None:sql+=' AND id=?';args.append(key)
        with self.tx() as db:rows=db.execute(sql,args).fetchall()
        return [dict(r) for r in rows]
    def get(self,kind,key):
        with self.tx() as db:
            row=db.execute("SELECT data FROM records WHERE kind=? AND id=?",(kind,key)).fetchone()
        if not row: raise KeyError(key)
        return json.loads(row[0])
    def list(self,kind):
        with self.tx() as db:
            rows=db.execute("SELECT data FROM records WHERE kind=? ORDER BY rowid DESC",(kind,)).fetchall()
        return [json.loads(r[0]) for r in rows]
    def runnable_reader_records(self,kind):
        """Filter through the small queue index before loading potentially huge histories."""
        if kind not in {"reader_novelty","reader_expansions"}:raise ValueError("INVALID_READER_QUEUE_KIND")
        with self.tx() as db:
            rows=db.execute("""SELECT data FROM records
                WHERE kind IN ('reader_novelty','reader_expansions') AND kind=?
                AND json_extract(data,'$.execution_status') IN ('queued','running')
                ORDER BY rowid DESC""",(kind,)).fetchall()
        return [json.loads(row[0]) for row in rows]
    def canonical(self,key):
        with self.tx() as db:
            row=db.execute("SELECT paper_id FROM aliases WHERE alias=?",(key,)).fetchone()
        return row[0] if row else key
    def paper(self,key):
        key=self.canonical(key)
        with self.tx() as db:
            row=db.execute("SELECT data FROM papers WHERE id=?",(key,)).fetchone()
        if not row: raise KeyError(key)
        return json.loads(row[0])
    def upsert_paper(self,paper):
        paper=json.loads(dumps(paper))
        if not paper.get("id"): paper["id"]="doi:"+doi_normalize(paper["doi"]) if paper.get("doi") else ident("local:")
        aset=aliases(paper)
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            found=set()
            for alias in aset:
                row=db.execute("SELECT paper_id FROM aliases WHERE alias=?",(alias,)).fetchone()
                if row: found.add(row[0])
            incoming_doi=doi_normalize(paper.get("doi"))
            # A shared provider identifier never collapses two explicitly different DOIs.
            compatible=[]
            for key in sorted(found):
                row=db.execute("SELECT data FROM papers WHERE id=?",(key,)).fetchone()
                old=json.loads(row[0])
                if not (incoming_doi and old.get("doi") and incoming_doi != doi_normalize(old["doi"])):
                    compatible.append((key,old))
            known_dois = {doi_normalize(record["doi"]) for _, record in compatible if record.get("doi")}
            if len(known_dois) > 1:
                raise ValueError("PAPER_IDENTITY_CONFLICT: external identifiers refer to different DOIs")
            key,old = compatible[0] if compatible else (paper["id"],{})
            for other,other_data in compatible[1:]:
                for name,val in other_data.items():
                    if name not in old or not old[name]: old[name]=val
                    elif isinstance(val,dict) and isinstance(old.get(name),dict):
                        old[name]={**val,**old[name]}
                    elif isinstance(val,list) and isinstance(old.get(name),list):
                        old[name] += [v for v in val if v not in old[name]]
                self._merge_identity(db,key,other)
            incoming_stub=paper.get("metadata_status") in ("reference_stub","unresolved_reference")
            existing_rich=bool(old and old.get("metadata_status") not in ("reference_stub","unresolved_reference"))
            if not compatible and found and db.execute("SELECT 1 FROM papers WHERE id=?",(key,)).fetchone():
                key="doi:"+incoming_doi if incoming_doi else ident("local:")
            for field,value in paper.items():
                if value is None or value=="" or value==[]: continue
                if field in ("ids","metrics","urls","reference_status"):
                    old.setdefault(field,{})
                    if isinstance(value,dict):
                        for sub,val in value.items():
                            if isinstance(val,dict) and isinstance(old[field].get(sub),dict):
                                old[field][sub].update({k:v for k,v in val.items() if v is not None and v!=""})
                            elif val is not None and val!="": old[field][sub]=val
                elif field=="isbns":
                    old[field] = isbns(old.get(field), value)
                elif field=="sources":
                    old[field]=(old.get(field) or [])+[v for v in value if v not in (old.get(field) or [])]
                elif field in ("evidence","version_relations"):
                    old[field]=(old.get(field) or [])+[v for v in value if v not in (old.get(field) or [])]
                elif field!="id" and not (incoming_stub and existing_rich and field in ("title","type","metadata_status","authors","year","abstract")): old[field]=value
            old["id"]=key; old["updated_at"]=now()
            old.setdefault("title","未识别论文"); old.setdefault("authors",[])
            if old.get("doi"): old["doi"]=doi_normalize(old["doi"])
            db.execute("INSERT OR REPLACE INTO papers VALUES(?,?)",(key,dumps(old)))
            for provider,metric in (old.get("metrics") or {}).items():
                sid=hashlib.sha256(dumps([key,provider,metric]).encode()).hexdigest()[:24]
                snapshot={"id":sid,"paper_id":key,"provider":provider,"metrics":metric,"recorded_at":now()}
                db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?)",("metric_snapshots",sid,dumps(snapshot)))
            for alias in aliases(old)|aset:
                previous=db.execute("SELECT paper_id FROM aliases WHERE alias=?",(alias,)).fetchone()
                if not previous or previous[0]==key:
                    db.execute("INSERT OR REPLACE INTO aliases VALUES(?,?)",(alias,key))
        return old
    def _merge_identity(self,db,keep,other):
        """Merge exact identifier bridges, including graph membership and checkpoints."""
        db.execute("UPDATE aliases SET paper_id=? WHERE paper_id=?",(keep,other))
        db.execute("INSERT OR IGNORE INTO graph_nodes SELECT graph_id,? FROM graph_nodes WHERE paper_id=?",(keep,other))
        db.execute("DELETE FROM graph_nodes WHERE paper_id=?",(other,))
        for row in db.execute("SELECT graph_id,id,data FROM graph_edges").fetchall():
            edge=json.loads(row["data"])
            if other not in (edge.get("source"),edge.get("target")):continue
            db.execute("DELETE FROM graph_edges WHERE graph_id=? AND id=?",(row["graph_id"],row["id"]))
            edge["source"]=keep if edge["source"]==other else edge["source"]
            edge["target"]=keep if edge["target"]==other else edge["target"]
            if edge["source"]==edge["target"]:continue
            eid=hashlib.sha256(dumps([edge["source"],edge["target"],edge.get("kind","citation"),edge.get("provider"),edge.get("method")]).encode()).hexdigest()[:24]
            edge["id"]=eid
            db.execute("INSERT OR REPLACE INTO graph_edges VALUES(?,?,?)",(row["graph_id"],eid,dumps(edge)))
        for row in db.execute("SELECT * FROM coverage WHERE paper_id=?",(other,)).fetchall():
            c=json.loads(row["data"]);c["paper_id"]=keep
            db.execute("INSERT OR IGNORE INTO coverage VALUES(?,?,?,?,?)",(row["graph_id"],keep,row["direction"],row["provider"],dumps(c)))
        db.execute("DELETE FROM coverage WHERE paper_id=?",(other,))
        def remap(value):
            if isinstance(value,str):return keep if value==other else value
            if isinstance(value,list):return [remap(v) for v in value]
            if isinstance(value,dict):return {k:remap(v) for k,v in value.items()}
            return value
        # Identity aliases resolve immutable readings, evidence, generation
        # inputs and confirmed workflow snapshots. Never rewrite their content
        # behind an existing hash/revision/lease.
        mutable=('files','texts','primary_pdfs','zotero_items','zotero_attachments',
                 'zotero_notes','metric_snapshots','graphs','jobs')
        placeholders=','.join('?' for _ in mutable)
        for row in db.execute(f"SELECT kind,id,data FROM records WHERE kind IN ({placeholders})",mutable).fetchall():
            raw=json.loads(row["data"])
            # Only identity-bearing fields are mutable, not arbitrary strings
            # in annotations, PDF text or external provenance.
            mapped=dict(raw)
            for field in ('paper_id','seed_id'):
                if mapped.get(field)==other:mapped[field]=keep
            if row['kind']=='jobs':
                for field in ('params','state','result'):
                    if field in raw:mapped[field]=remap(raw[field])
            if raw!=mapped:
                new_id=keep if row["id"]==other else row["id"]
                mapped['id']=new_id
                db.execute("DELETE FROM records WHERE kind=? AND id=?",(row["kind"],row["id"]))
                db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)",(row["kind"],new_id,dumps(mapped)))
        db.execute("DELETE FROM papers WHERE id=?",(other,))
    def add_node(self,gid,pid):
        pid=self.canonical(pid)
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO graph_nodes VALUES(?,?)",(gid,pid))
    def node_ids(self,gid):
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT paper_id FROM graph_nodes WHERE graph_id=? ORDER BY rowid",(gid,))]
    def edge(self,gid,edge):
        edge=dict(edge); edge["source"]=self.canonical(edge["source"]); edge["target"]=self.canonical(edge["target"])
        with self.tx() as db:
            self._write_edge(db,gid,edge)
    @staticmethod
    def _write_edge(db,gid,edge):
        if edge["source"]==edge["target"]: return
        edge.setdefault("kind","citation")
        key=hashlib.sha256(dumps([edge["source"],edge["target"],edge["kind"],edge.get("provider"),edge.get("method")]).encode()).hexdigest()[:24]
        edge["id"]=key
        db.execute("INSERT OR REPLACE INTO graph_edges VALUES(?,?,?)",(gid,key,dumps(edge)))

    def replace_rag_import(self, registration, receipt):
        """Publish the current evidence from one source without removing other sources or graph membership."""
        pid, source = receipt["paper_id"], receipt["source_map"]
        references = receipt["references"]
        with self.tx() as db:
            db.execute("BEGIN IMMEDIATE")
            for gid in receipt["synced_graph_ids"]:
                db.execute("""DELETE FROM graph_edges WHERE graph_id=? AND json_extract(data,'$.source')=?
                    AND json_extract(data,'$.provider')='local_pdf' AND json_extract(data,'$.evidence.source_map')=?""",
                    (gid,pid,source))
                for ref in references:
                    target = ref["paper_id"]
                    db.execute("INSERT OR IGNORE INTO graph_nodes VALUES(?,?)",(gid,target))
                    self._write_edge(db,gid,{"source":pid,"target":target,"kind":"citation","provider":"local_pdf",
                        "method":registration["id"],"fetched_at":receipt["created_at"],
                        "evidence":{k:v for k,v in ref.items() if k!="paper_id"}})
                count = db.execute("""SELECT count(DISTINCT json_extract(data,'$.target')) FROM graph_edges
                    WHERE graph_id=? AND json_extract(data,'$.source')=? AND json_extract(data,'$.provider')='local_pdf'
                    AND json_extract(data,'$.evidence.source_map') IS NOT NULL""",
                    (gid,pid)).fetchone()[0]
                coverage = {"paper_id":pid,"direction":"references","provider":"local_pdf","complete":bool(count),
                    "bibliographic_complete":False,"edge_count":count,"fetched_at":receipt["created_at"],
                    "warnings":["本地原文引用已保留；未解析身份的参考文献仍需核对"]}
                db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?)",(gid,pid,"references","local_pdf",dumps(coverage)))
            paper = json.loads(db.execute("SELECT data FROM papers WHERE id=?",(pid,)).fetchone()[0])
            paper["evidence"] = [e for e in paper.get("evidence",[]) if e.get("source_map")!=source]
            paper["evidence"].append({"source":"rag_import","source_map":source,"sha256":registration["source_sha256"],"references":references})
            paper["updated_at"]=now()
            db.execute("UPDATE papers SET data=? WHERE id=?",(dumps(paper),pid))
            for kind, row in (("rag_sources",registration),("imports",receipt)):
                db.execute("INSERT OR REPLACE INTO records VALUES(?,?,?)",(kind,row["id"],dumps(row)))
    def cover(self,gid,coverage):
        c=dict(coverage); c["paper_id"]=self.canonical(c["paper_id"]); c.setdefault("provider","unknown"); c["fetched_at"]=now()
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?)",(gid,c["paper_id"],c["direction"],c["provider"],dumps(c)))
    def graph(self,gid):
        g=self.get("graphs",gid)
        with self.tx() as db:
            g["nodes"]=[json.loads(r[0]) for r in db.execute("SELECT p.data FROM papers p JOIN graph_nodes n ON p.id=n.paper_id WHERE n.graph_id=?",(gid,))]
            g["edges"]=[json.loads(r[0]) for r in db.execute("SELECT data FROM graph_edges WHERE graph_id=?",(gid,))]
            g["coverage"]=[json.loads(r[0]) for r in db.execute("SELECT data FROM coverage WHERE graph_id=?",(gid,))]
        g["reviews"]=[r for r in self.list("reviews") if r.get("graph_id")==gid]
        return g
