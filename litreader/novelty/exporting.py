"""Export frozen novelty results using the existing file-serving and BibTeX code."""
import json
import uuid
from html import escape
from urllib.parse import quote
from litgraph.store import now
from litgraph.exporting import _bibtex
from review_writing.store import digest
from .presentation import graph,materials,COVERAGE,DIRECTION


def export_session(flow,s,base_url=''):
    public=flow.public(s);data=materials(flow,s);g=graph(flow,s,material=data)
    result={'schema_version':'novelty-result-1','session':public,'graph':g,'materials':data,
            'profile_hash':flow.task_profile(s)['hash'],'profile_snapshot':flow.task_profile(s),'search_needs':s['needs']}
    if public.get('assessment'):
        result['assessment_profile_snapshot']=(s.get('assessment_request') or {}).get('profile_snapshot')
    base=(flow.service.root/'novelty_runs').resolve()
    if not base.is_relative_to(flow.service.root.resolve()):raise ValueError('INVALID_EXPORT_PATH')
    folder=(base/s['id']/str(s['revision'])/digest([result,base_url])[:24]).resolve()
    if not folder.is_relative_to(base):raise ValueError('INVALID_EXPORT_PATH')
    folder.mkdir(parents=True,exist_ok=True)
    safe=lambda text:escape(str(text),quote=False)
    md=['# 命题查新','', '> '+safe(s['proposition']).replace('\n','\n> '),'',
        '状态：'+s['phase']+'；版本：'+str(s['revision']),'',public['coverage']['scope_note'],'',
        '## 研究范围','', '纳入：'+safe('；'.join(s['scope_in']) or '未另行限定'),
        '排除：'+safe('；'.join(s['scope_out']) or '未另行限定'),
        '年份：'+str(s['year_from'] or '不限')+'—'+str(s['year_to'] or '不限'),'',
        '## Idea 完善说明','',safe((s.get('advice') or {}).get('paragraph') or '尚未完成建议核对。'),'']
    evidence={e['id']:e for e in data['evidence']};papers={p['reading_id']:p for p in data['papers']}
    if public.get('assessment'):
        from .assessment import markdown
        md=md[:md.index('## Idea 完善说明')]+markdown(public['assessment'],base_url)
    for a in (s.get('decomposition') or {}).get('aspects',[]):
        md.extend(['## '+safe(a['title']),'',safe(a['description']),'',
                   '尚未指定：'+safe('；'.join(a['unspecified_conditions']) or '当前未列出'),''])
        rows=[c for c in public['comparisons'] if c['aspect_id']==a['id']]
        if not rows:md.extend(['当前没有经过原文核对的比较记录。',''])
        for c in rows:
            p=papers[c['reading_id']]
            md.extend(['### '+safe(p['title']),'',COVERAGE[c['coverage']]+' · '+DIRECTION[c['direction']]+(' · 已人工排除' if c.get('excluded') else ''),'',
                       '相同：'+safe(c['similarities']),'不同：'+safe(c['differences']),'支持：'+safe(c['supports']),'不能支持：'+safe(c['cannot_support']),''])
            if c.get('human_annotation'):md.extend(['人工备注：'+safe(c['human_annotation']['note']),''])
            for eid in c['evidence_ids']:
                e=evidence[eid];url=base_url+'/reader/?reading='+quote(e['reading_id'],safe='')+'&pdf_page='+str(e['page'])
                md.extend([f"- [{safe(eid)} · PDF p.{e['page']}]({url}) · 原文节点 `{safe(e['node_id'])}` · 字符 {e['node_char_span']}",
                           '> '+safe(e['source_exact_span']).replace('\n','\n> '),''])
    md.extend(['## 搜索记录与缺口','', '```json',json.dumps({'coverage':public['coverage'],'sources':s['source_log'],
              'needs':s['needs'],'warnings':s['warnings'],'candidate_history':s['candidate_history']},ensure_ascii=False,indent=2).replace('```',r'\u0060\u0060\u0060'),'```',''])
    bib_papers=[]
    for p in data['papers']:
        meta=p['metadata'];authors=[v if isinstance(v,str) else v.get('name') or v.get('display_name') or '' for v in meta.get('authors',[])]
        bib_papers.append({**meta,'id':p['paper_id'],'title':p['title'],'authors':[a for a in authors if a]})
    payloads={'novelty.json':json.dumps(result,ensure_ascii=False,indent=2),'graph.json':json.dumps(g,ensure_ascii=False,indent=2),
              'novelty.md':'\n'.join(md),'references.bib':_bibtex({'nodes':bib_papers})}
    paths={}
    for name,text in payloads.items():
        path=folder/name
        if path.is_symlink():raise ValueError('INVALID_EXPORT_PATH')
        temp=folder/(name+'.'+uuid.uuid4().hex+'.tmp')
        try:
            temp.write_text(text,encoding='utf-8')
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
        paths[name]=str(path)
    export_id='readerexport_'+uuid.uuid4().hex[:20]
    flow.store.put('reader_exports',{'id':export_id,'paths':paths,'kind':'novelty','created_at':now()})
    return {'status':s['phase'],'revision':s['revision'],'files':[{'name':name,'url':'/api/v1/reader/exports/'+export_id+'/'+name} for name in paths]}
