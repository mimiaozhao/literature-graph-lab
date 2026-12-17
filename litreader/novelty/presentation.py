"""Read-only views, independent of retrieval and model execution."""
from copy import deepcopy
from review_writing.store import digest
from .models import coverage,actionable_gaps

LABELS={'decomposing':'拆解命题','clarifying':'生成指标澄清选项','awaiting_clarification':'等待你确认研究条件','assessing':'综合最接近的研究与命题差异','retrieving':'检索已有知识卡','collecting':'读取已有原文证据','comparing':'核对命题异同',
        'advising':'整理不足与验证建议','discovering':'补充检索','candidate_screening':'候选用途初筛','downloading':'下载与处理新文献',
        'completed':'本次查新已完成','completed_with_gaps':'已完成，仍有证据缺口','paused':'已暂停','cancelled':'已取消','waiting_user':'需要处理后继续'}
COVERAGE={'covered':'已覆盖','partial':'部分重合','background':'背景／方法','different':'存在实质差异','insufficient':'证据不足','irrelevant':'不相关'}
DIRECTION={'supports':'支持','refutes':'反证','mixed':'结果混合','untested':'尚未检验'}


def progress(s):
    return {'phase':s['phase'],'message':LABELS[s['phase']],'active':s['phase'] in LABELS and s['phase'] not in {'completed','completed_with_gaps','paused','cancelled','waiting_user','awaiting_clarification'},
            'matched_papers':len(s['matches']),'collected_papers':sum(m['reading_id'] in s['sources'] for m in s['matches']),
            'compared_pairs':len(s['comparisons']),'round':s['round'],'max_rounds':s['max_rounds'],
            'new_papers':len(s['ledger']),'error':s.get('error'),'updated_at':s['updated_at']}


def public_session(flow,s):
    keys=('id','revision','proposition','scope_in','scope_out','year_from','year_to','phase','execution_status','decomposition',
          'advice','annotations','round','max_rounds','batch_ids','needs','source_log','candidate_history','warnings','error','created_at','updated_at')
    result={k:deepcopy(s[k]) for k in keys}
    assessment=s.get('assessment') or {}
    # A supplementary search can change the underlying comparisons within
    # the same user revision. Never present an old verdict as the new one.
    current=(assessment.get('revision')==s['revision'] and
             (not assessment.get('comparison_hash') or assessment['comparison_hash']==digest(s['comparisons'])))
    result['assessment']=deepcopy(assessment) if current else None
    effective=flow.effective(s)
    result.update(comparisons=effective,machine_comparisons=deepcopy(s['comparisons']),coverage=coverage(s,effective),progress=progress(s),
                  options=deepcopy(s['novelty']['profile_snapshot']['profile']['novelty']['options']),
                  history=[{'revision':h['revision'],'proposition':h['proposition'],'updated_at':h['updated_at']} for h in s['history']])
    result.update(excluded_paper_ids=s.get('excluded_paper_ids',[]),paper_annotations=s.get('paper_annotations',{}),
                  profile_hash=flow.task_profile(s)['hash'],profile_revision=flow.task_profile(s)['revision'],
                  can_enrich=bool(actionable_gaps(s,effective)))
    from .clarification import public
    result.update(public(s))
    return result


def materials(flow,s,reading_id=None):
    from .retrieval import load_source
    papers,records,cards={}, {}, {}
    for rid in {m['reading_id'] for m in s['matches']}:
        if reading_id is not None and rid!=reading_id:continue
        if rid not in s['sources']:continue
        item=load_source(flow.service,s['sources'][rid]);snapshot=item['snapshot']
        pid=flow.service.lab.canonical_paper_id(snapshot['paper_id'])
        papers[pid]={'paper_id':pid,'reading_id':rid,'title':snapshot['title'],
                     'metadata':snapshot['metadata'],'verified':True}
        records.update({r['id']:r for r in item['records']})
        cards[rid]=item['cards']
    return {'papers':list(papers.values()),'evidence':list(records.values()),'cards':cards}


def graph(flow,s,material=None):
    if material is None:material=materials(flow,s)
    papers={p['paper_id']:p for p in material['papers']}
    rid_pid={p['reading_id']:p['paper_id'] for p in papers.values()}
    nodes=[{'id':'proposition','kind':'proposition','label':s['proposition'],'verified':True}]
    edges=[]
    for a in (s.get('decomposition') or {}).get('aspects',[]):
        nodes.append({'id':'aspect:'+a['id'],'kind':'aspect','aspect_id':a['id'],'label':a['title'],'verified':True})
        edges.append({'id':'decompose:'+a['id'],'source':'proposition','target':'aspect:'+a['id'],'kind':'decomposes','label':'命题要点'})
    for c in flow.effective(s):
        if c['reading_id'] not in rid_pid:continue
        edges.append({'id':c['id'],'comparison_id':c['id'],'source':'aspect:'+c['aspect_id'],'target':'paper:'+rid_pid[c['reading_id']],
                      'kind':'comparison','coverage':c['coverage'],'direction':c['direction'],'excluded':c.get('excluded',False),
                      'verified':True,'label':COVERAGE[c['coverage']]+' · '+DIRECTION[c['direction']]})
    seen={(e['source'],e['target']) for e in edges}
    for match in s['matches']:
        pid=flow.service.lab.canonical_paper_id(match['paper_id'])
        if pid not in papers:
            meta=match.get('paper') or flow.service.lab.paper(pid)
            papers[pid]={'paper_id':pid,'reading_id':match['reading_id'],'title':meta.get('title',pid),'verified':False}
        for aid in match['aspect_ids']:
            pair=('aspect:'+aid,'paper:'+pid)
            if pair not in seen:
                edges.append({'id':'local:'+aid+':'+pid,'source':pair[0],'target':pair[1],'kind':'candidate','provenance':'local_retrieval',
                              'verified':False,'excluded':pid in s.get('excluded_paper_ids',[]),'label':'本地命中 · 待比对'})
                seen.add(pair)
    for history in s['candidate_history']:
        verdicts={d['paper_id']:d for d in history['decisions']}
        for candidate in history['candidates']:
            pid=flow.service.lab.canonical_paper_id(candidate['paper_id'])
            if pid not in papers:papers[pid]={**candidate,'paper_id':pid,'verified':False}
            d=verdicts.get(candidate['paper_id'],{})
            for aid in d.get('need_ids',[]):
                pair=('aspect:'+aid,'paper:'+pid)
                if pair in seen:continue
                edges.append({'id':'candidate:'+aid+':'+pid,'source':pair[0],'target':pair[1],'kind':'candidate',
                              'verified':False,'excluded':pid in s.get('excluded_paper_ids',[]),'label':'候选 · 待原文核查'})
                seen.add(pair)
    for pid,p in papers.items():
        nodes.append({'id':'paper:'+pid,'kind':'paper','paper_id':pid,'reading_id':p.get('reading_id'),
                      'label':p.get('translated_title') or p['title'],'verified':p['verified'],
                      'excluded':pid in s.get('excluded_paper_ids',[])})
    return {'session_id':s['id'],'revision':s['revision'],'nodes':nodes,'edges':edges,'coverage':coverage(s,flow.effective(s))}
