"""Publisher access is declared by the user, separately from scientific screening."""
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlparse,urlencode
import json,time
from litgraph.store import now
from litgraph.providers import normalize_doi
from review_writing.store import digest

REGISTRY=json.loads((Path(__file__).resolve().parents[1]/'litgraph/library_platforms.json').read_text(encoding='utf-8'))
PLATFORMS={x['id']:x for x in REGISTRY}
UNKNOWN={'id':'unknown','name':'平台待确认','url':None}
LOGIN_VERSION='institution-login-v1'


def valid_entity_id(value):
    try:
        parsed = urlparse(value)
        return (parsed.scheme == 'https' and bool(parsed.hostname) and not parsed.username
                and not parsed.password and not parsed.query and not parsed.fragment and not parsed.params
                and parsed.path.endswith('/idp/shibboleth') and not any(c.isspace() for c in value)
                and '\\' not in value and parsed.port != 0)
    except ValueError:
        return False


def institution_profile(config):
    institution = config.get('institution') or {}
    fields = {'name': institution.get('name') or '',
              'entity_id': institution.get('entity_id') or institution.get('entry_url') or ''}
    return {**fields, 'revision': digest(fields)}


def save_institution(lab, name, entity_id, expected_revision):
    from uuid import uuid4
    name, entity_id = name.strip(), entity_id.strip()
    if entity_id and not valid_entity_id(entity_id):
        raise ValueError('请填写学校提供的 HTTPS 机构标识，路径应以 /idp/shibboleth 结尾，或留空。')
    path = lab.root / 'config.local.json'
    with lab._lock:
        # Persist only user-supplied fields. Environment overrides may contain credentials.
        config = json.loads(path.read_text(encoding='utf-8-sig')) if path.exists() else {}
        if institution_profile(config)['revision'] != expected_revision:
            raise ValueError('机构设置已变更，请重新读取后再保存。')
        institution = config.setdefault('institution', {})
        institution.update(name=name, entity_id=entity_id)
        if 'entry_url' in institution:
            institution['entry_url'] = entity_id
        temporary = path.with_suffix('.' + uuid4().hex + '.tmp')
        try:
            temporary.write_text(json.dumps(config, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        lab.config['institution'] = institution
        return institution_profile(config)


def login_entry(platform,institution):
    spec=platform.get('login',{'kind':'unverified'});kind=spec['kind']
    if kind!='institution':return {'login_kind':kind,'login_url':None}
    params=dict(spec.get('parameters',{}))
    if spec.get('institution_parameter'):
        entity=institution.get('entity_id') or institution.get('entry_url') or ''
        if not valid_entity_id(entity):
            return {'login_kind':'institution_config_required','login_url':None}
        params[spec['institution_parameter']]=entity
    return {'login_kind':'institution','login_url':spec['url']+('?' + urlencode(params) if params else ''),'institution_name':institution.get('name','')}


def opening_rows(flow,s,platform_ids=None):
    groups=grouped(flow,s);available={r['id']:r for r in groups if r['login_kind']=='institution'}
    requested=list(available) if platform_ids is None else list(dict.fromkeys(platform_ids))
    if not set(requested)<=set(available):raise ValueError('INSTITUTION_LOGIN_ENTRY_UNAVAILABLE')
    return [{'platform_id':pid,'status':'pending','entry_kind':'institution','entry_version':LOGIN_VERSION,
             'request_id':'institution-login:'+digest([s['id'],s['round'],pid,available[pid]['login_url']])} for pid in requested]


def classify(paper):
    urls=paper.get('urls') or {}
    for value in (urls.get('landing'),urls.get('pdf')):
        host=(urlparse(value or '').hostname or '').lower()
        for row in REGISTRY:
            if any(host==h or host.endswith('.'+h) for h in row['hosts']):return row['id'],'published_url'
    doi=str(paper.get('doi') or '').lower().removeprefix('https://doi.org/')
    for row in REGISTRY:
        if any(doi.startswith(prefix) for prefix in row['doi_prefixes']):return row['id'],'doi_prefix'
    return 'unknown','unidentified'


def enabled(s):return bool(s.get('access_policy'))


def grouped(flow,s):
    aliases=flow.alias_map();seen=set();groups={};baseline={aliases.get(x,x) for x in s['baseline_ids']}
    known=baseline|{aliases.get(pid,pid) for pid,v in s['ledger'].items() if v['status'] in {'success','existing'}}
    for c in s['candidates'].values():
        pid=aliases.get(c['paper_id'],c['paper_id']);doi=normalize_doi(c.get('doi'));identity='doi:'+doi if doi else pid
        if identity in seen:continue
        seen.add(identity);key=c.get('platform_id','unknown');definition=PLATFORMS.get(key,UNKNOWN);key=definition['id']
        row=groups.setdefault(key,{k:definition[k] for k in ('id','name','url')}|{'total':0,'this_round':0,'new_this_round':0,'accepted':0,'unscreened':0,'existing':0,'paper_ids':[],'doi_inferred':0})
        row['browser_download_supported']=key in {'elsevier','wiley','ieee','springer'}
        row.update(login_entry(definition,flow.lab.config.get('institution',{})))
        if getattr(flow.lab.downloader,'daily',False) is True or (key=='elsevier' and getattr(flow.lab.downloader,'manual_sciencedirect',False) is True):
            row.update(login_kind='manual',login_url=None,browser_download_supported=False)
        row['total']+=1;row['paper_ids'].append(pid)
        row['this_round']+=int(s['round'] in c.get('discovery_rounds',[1]));row['new_this_round']+=int(c.get('first_seen_round',1)==s['round'])
        row['accepted']+=int(c.get('classification') in ({'direct','background'} if s['strategy']['include_background'] else {'direct'}))
        row['unscreened']+=int(not c.get('classification'));row['existing']+=int(pid in known)
        row['doi_inferred']+=int(c.get('platform_basis')=='doi_prefix')
    return sorted(groups.values(),key=lambda r:(r['id']=='unknown',-r['total'],r['name']))


def snapshot_hash(s):
    return digest([s['revision'],s['round'],sorted((p['paper_id'],p.get('platform_id','unknown')) for p in s['candidates'].values())])


def prepare(flow,s):
    # Whole volumes use local or openly available files. Keep institution
    # login available on demand, without opening journal login tabs for books.
    openings=[] if s['strategy'].get('document_scope')=='book' else opening_rows(flow,s)
    flow.commit(s,access_snapshot=snapshot_hash(s),platform_openings=openings,access_selection=None,login_return_phase=None,
                phase='opening_platforms' if openings else 'access_review',execution_status='queued' if openings else 'waiting_user')


def open_next(flow,s):
    if getattr(flow.lab.downloader,'daily',False) is True:
        return flow.commit(s,phase=s.get('login_return_phase') or 'access_review',platform_openings=[],execution_status='waiting_user')
    if time.time()<s.get('platform_retry_at',0):return
    rows=deepcopy(s['platform_openings']);row=next((r for r in rows if r['status']=='pending'),None)
    return_phase=s.get('login_return_phase') or 'access_review'
    return_status='paused' if return_phase=='paused' else 'waiting_user'
    if row is None:flow.commit(s,phase=return_phase,execution_status=return_status);return
    method=getattr(flow.lab.downloader,'open_library',None)
    result=method(row['platform_id'],row.get('request_id') or 'library-access:'+digest([s['id'],s['round'],row['platform_id']])) if method else {'status':'disabled'}
    if result.get('status')=='busy':flow.commit(s,platform_retry_at=time.time()+2);return
    if result.get('status')=='not_required' and result.get('entry_kind')=='manual':
        row.update(status='skipped',entry_kind='manual')
        flow.commit(s,platform_openings=rows,platform_retry_at=0)
    elif result.get('status') in {'opened','reused'}:
        row.pop('error',None)
        row.update(status=result['status'],opened_at=now(),target_id=result.get('target_id'),entry_kind=result.get('entry_kind','institution'),entry_version=result.get('entry_version',LOGIN_VERSION))
        flow.commit(s,platform_openings=rows,platform_retry_at=0)
    else:
        # No reconnection, credential probing, or repeated navigation on failure.
        row.update(status='waiting',error=result.get('error') or result.get('status'))
        flow.commit(s,platform_openings=rows,phase=return_phase,execution_status=return_status,platform_retry_at=0)


def select(flow,sid,expected_revision,access_snapshot,platform_ids,request_id,paper_ids=None,manual=False,models=None):
    with flow.service.lock:
        s=flow.get(sid)
        if not enabled(s):raise ValueError('PLATFORM_REVIEW_NOT_ENABLED')
        if s['revision']!=expected_revision or access_snapshot!=s.get('access_snapshot') or access_snapshot!=snapshot_hash(s):raise ValueError('STALE_PLATFORM_SELECTION')
        ids=sorted(set(platform_ids))
        papers = sorted(set(paper_ids)) if paper_ids is not None else None
        payload=digest([access_snapshot,ids] if papers is None else [access_snapshot,ids,papers])
        if manual or models: payload=digest([payload,manual,models])
        receipt=s.get('access_selection')
        if receipt and receipt.get('request_id')==request_id:
            if receipt['payload_hash']!=payload:raise ValueError('EXPANSION_IDEMPOTENCY_CONFLICT')
            return flow.public(s)
        if s['phase']!='access_review':raise ValueError('PLATFORM_REVIEW_REQUIRED')
        groups=grouped(flow,s)
        available={r['id'] for r in groups}
        if not ids or not set(ids)<=available:raise ValueError('请选择本次候选中你可访问的平台')
        decision={'platform_ids':ids,'request_id':request_id,'payload_hash':payload,'at':now(),'round':s['round'],'basis':'user_declared_access'}
        if papers is not None:
            permitted = {pid for group in groups if group['id'] in ids for pid in group['paper_ids']}
            chosen = set(papers)
            if not chosen or not chosen <= permitted:
                raise ValueError('请在所选平台的本轮候选文献中选择下载范围')
            aliases = flow.alias_map()
            decision['paper_ids'] = dict.fromkeys((p['paper_id'] for p in s['candidates'].values()
                                                  if aliases.get(p['paper_id'],p['paper_id']) in chosen), True)
            decision['paper_ids'].update(dict.fromkeys(papers, True))
        from .profiles import batch_profile
        if manual:
            from .expansion_delivery import choose
            s=choose(flow,s,decision,papers,models)
        else:
            s=flow.commit(s,profile_snapshot=batch_profile(s['profile_snapshot'],models),access_selection=decision,access_history=s.get('access_history',[])+[decision],phase='discovering',execution_status='queued',epoch=s['epoch']+1)
    flow.service.scheduler.wake();return flow.public(s)


def reopen(flow,sid,expected_revision,platform_ids=None):
    with flow.service.lock:
        s=flow.get(sid)
        if s['revision']!=expected_revision:raise ValueError('STALE_EXPANSION_REVISION')
        if s['phase'] not in {'access_review','paused','round_review','partial'} or not enabled(s):raise ValueError('PLATFORM_REVIEW_REQUIRED')
        rows=opening_rows(flow,s,platform_ids)
        archived=s.get('platform_opening_history',[])+[{'at':now(),'rows':deepcopy(s.get('platform_openings',[]))}]
        return_phase=s['phase'];return_status='paused' if return_phase=='paused' else 'waiting_user'
        s=flow.commit(s,platform_openings=rows,platform_opening_history=archived,login_return_phase=return_phase,
            phase='opening_platforms' if rows else return_phase,execution_status='queued' if rows else return_status,epoch=s['epoch']+1)
    flow.service.scheduler.wake();return flow.public(s)


def inspect_logins(flow,sid):
    s=flow.get(sid);result=[]
    for row in s.get('platform_openings',[]):
        if row.get('entry_version')!=LOGIN_VERSION:continue
        state=flow.lab.downloader.inspect_library_login(row['platform_id'],row['request_id'])
        result.append({'platform_id':row['platform_id'],**state})
    return {'session_id':sid,'entries':result}


def allowed(s,p):
    if not enabled(s):
        return True
    selection = s.get('access_selection') or {}
    return (p.get('platform_id','unknown') in selection.get('platform_ids',[]) and
            ('paper_ids' not in selection or p['paper_id'] in selection['paper_ids']))


def round_review(flow,s,reason):
    flow.commit(s,phase='round_review',execution_status='waiting_user',stop_reason=reason)


def next_round(flow,sid,expected_revision,action,requirements,request_id):
    with flow.service.lock:
        s=flow.get(sid)
        if s['revision']!=expected_revision:raise ValueError('STALE_EXPANSION_REVISION')
        if not enabled(s):raise ValueError('PLATFORM_REVIEW_NOT_ENABLED')
        payload=digest([action,requirements]);old=next((x for x in s.get('round_requests',[]) if x['request_id']==request_id),None)
        if old:
            if old['payload_hash']!=payload:raise ValueError('EXPANSION_IDEMPOTENCY_CONFLICT')
            return flow.public(s)
        if s['phase'] not in {'access_review','round_review','partial'}:raise ValueError('ROUND_DECISION_REQUIRES_SAVED_BOUNDARY')
        receipt={'request_id':request_id,'payload_hash':payload,'action':action,'requirements':requirements,'at':now(),'from_round':s['round']}
        requests=s.get('round_requests',[])+[receipt]
        if action=='stop':s=flow.commit(s,round_requests=requests,phase='partial',execution_status='idle',stop_reason='user_finished')
        elif action=='same_scope':
            if not any(not t['exhausted'] for t in s['streams']):raise ValueError('当前查询已无后续页，请提出新的检索要求')
            streams=[{**t,'primed':bool(t['exhausted']),'errors':0} for t in s['streams']]
            for stream in streams:stream.pop('disabled',None)
            s=start_round(flow,s,s['strategy'],streams,requests)
        elif action=='revise_scope':
            if not requirements.strip():raise ValueError('请填写是否扩大范围及必须保留的要求')
            s=flow.commit(s,round_requests=requests,pending_round=receipt,round_proposal=None,phase='round_planning',execution_status='queued',task_id=None,epoch=s['epoch']+1,error=None)
        else:raise ValueError('INVALID_ROUND_ACTION')
    flow.service.scheduler.wake();return flow.public(s)


def start_round(flow,s,strategy,streams,requests=None):
    changed=strategy!=s['strategy'];candidates=deepcopy(s['candidates'])
    if strategy.get('document_scope','all') != s['strategy'].get('document_scope','all'):
        scope = strategy.get('document_scope','all')
        candidates = {pid:p for pid,p in flow.enrich_catalog(candidates).items()
                      if scope == 'all' or p.get('work_kind') == scope}
    if changed:
        for row in candidates.values():
            if row.get('classification'):
                row.setdefault('screening_history',[]).append({'round':s['round'],'strategy_hash':digest(s['strategy']),**{k:row.get(k) for k in ('classification','reason','metadata_quotes','matched_conditions')}})
                for key in ('classification','reason','metadata_quotes','matched_conditions','screening_basis'):row.pop(key,None)
    history=s.get('round_history',[])+[{'round':s['round'],'strategy':s['strategy'],'streams':s['streams'],'access_selection':s.get('access_selection'),'used':s['used'],'stop_reason':s.get('stop_reason')}]
    return flow.commit(s,round_history=history,round_requests=requests if requests is not None else s.get('round_requests',[]),
        strategy=deepcopy(strategy),streams=streams,candidates=candidates,round=s['round']+1,confirmed_revision=s['revision'],
        access_selection=None,access_snapshot=None,platform_openings=[],pending_round=None,round_proposal=None,
        limits={**s['limits'],'attempts':s['limits']['attempts']+3*s['target_count']},phase='discovering',execution_status='queued',
        stop_reason=None,error=None,task_id=None,epoch=s['epoch']+1)
