"""Orthogonal, source-preserving tag projection. No title-based guesses or LLM calls."""
from collections import defaultdict
import json
from ..library_classification import normalized
from ..reading_labels import _pattern


class _LiteralConcepts(dict):
    """A cheap rejection test for the escaped literals built below, never for arbitrary regexes."""
    def candidates(self,claims):
        # Keep the exact re.IGNORECASE path for unusual Unicode case equivalents.
        text='\n'.join(claims)
        if any(c in text for c in 'İıſK'):return self.items()
        folded=text.casefold()
        return ((path,variants) for path,variants in self.items()
                if any(label in folded for label,_ in variants))


def concepts(terms):
    result=_LiteralConcepts()
    for tag in terms:
        if tag.get('merged_into'):continue
        aliases=[normalized(a) for a in tag['aliases']]
        aliases=[a for a in aliases if a and (not a.isascii() or len(a)>3)]
        result[(tag['facet'],tag['id'])]=[(a,_pattern(a)) for a in aliases]
    return result


def canonical_tag(key,by_id):
    seen=set()
    while key in by_id and by_id[key].get('merged_into'):
        if key in seen:raise ValueError('TAG_MERGE_CYCLE')
        seen.add(key);key=by_id[key]['merged_into']
    return key


def term_lookup(terms):
    by_id={t['id']:t for t in terms};lookup=defaultdict(set)
    for term in terms:
        target=canonical_tag(term['id'],by_id)
        for alias in term['aliases']:lookup[normalized(alias)].add(target)
    return by_id,lookup


def project(paper,terms,decisions,reading_labels,index=None):
    by_id,lookup=index or term_lookup(terms)
    found={}
    for source in [*paper.get('tags',[]),*reading_labels]:
        for key in lookup.get(normalized(source.get('label','')),()):
            tag=by_id[key]
            entry=found.setdefault(key,{'id':key,'facet':tag['facet'],'label':tag['label'],'sources':[]})
            if source not in entry['sources']:entry['sources'].append(source)
    combined={}
    for key,d in decisions.items():
        target=canonical_tag(key,by_id)
        if target not in by_id:continue
        # An explicit decision on the destination wins over an old merged alias.
        if target not in combined or key==target:combined[target]=d
    for key,d in combined.items():
        tag=by_id[key];found.setdefault(key,{'id':key,'facet':tag['facet'],'label':tag['label'],'sources':[]})
    for key,entry in found.items():
        decision=combined.get(key)
        if decision:
            entry['status']='confirmed' if decision['status']=='accepted' else 'rejected'
            entry['manual']=True
            saved=json.loads(decision.get('data') or '{}')
            if not entry['sources']:
                entry['sources']=[{**s,'saved_at_confirmation':True} for s in saved.get('sources',[])]
        elif any(s['source']=='user' for s in entry['sources']):entry['status']='confirmed'
        elif any(s['source']!='reading' for s in entry['sources']):entry['status']='imported'
        else:entry['status']='suggested'
    return sorted(found.values(),key=lambda t:(t['facet'],t['label'],t['id']))
