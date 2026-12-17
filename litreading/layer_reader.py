"""Read saved layers with publication checks, without starting a model process."""
import sqlite3,json
from .trace_reader import check_source_index
def layers(root,level=None):
    if level not in {None,'L0','L1','L2','L3','L4'}:raise ValueError('INVALID_LEVEL')
    with sqlite3.connect((root/'index/rag.sqlite3').as_uri()+'?mode=ro',uri=True) as db:
        db.row_factory=sqlite3.Row;manifest=check_source_index(root,db)
        row=db.execute("SELECT json FROM knowledge_sections WHERE name='layers'").fetchone()
        value=json.loads(row[0]) if row else {}
    if level and level not in value:raise ValueError('No stored content for '+level)
    return {**({'level':level,'content':value.get(level)} if level else {'levels':value}),
        'paper':manifest['paper'],
        'fingerprint':manifest['fingerprint'],'source_map_sha256':manifest['inputs']['source_map_sha256'],
        'knowledge_sha256':manifest['inputs']['knowledge_sha256']}
