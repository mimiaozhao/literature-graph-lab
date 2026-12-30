"""Delivery receipts for the user's ordinary browser. No CDP or session access."""
from __future__ import annotations

import ipaddress
import json
import logging
import os
from pathlib import Path
import threading
import time
from urllib.parse import quote, urlsplit
from uuid import uuid4

from .providers import normalize_doi
from .sciencedirect import _launch_regular, article_url
from .repository_download import eprint_record_url
from .store import now

log = logging.getLogger(__name__)
PROFILES = {'edge':'Microsoft/Edge', 'chrome':'Google/Chrome',
            'brave':'BraveSoftware/Brave-Browser','vivaldi':'Vivaldi','chromium':'Chromium'}


def default_directory(browser='default'):
    """Read only the default download setting for the chosen browser, not its history."""
    folder = Path.home()/'Downloads'
    if os.name != 'nt':
        return folder
    import winreg
    def read(key, value):
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as handle:
            return os.path.expandvars(winreg.QueryValueEx(handle, value)[0])
    try:
        folder = Path(read(r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders',
                           '{374DE290-123F-4565-9164-39C4925E467B}'))
    except OSError:
        pass
    try:
        if browser=='default':
            app=read(r'Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice','ProgId').lower()
            browser=next((v for k,v in [('msedge','edge'),('brave','brave'),('vivaldi','vivaldi'),
                                        ('opera','opera'),('chrome','chrome')] if app.startswith(k)),browser)
        if browser=='opera':
            path=Path(os.environ['APPDATA'])/'Opera Software/Opera Stable'
        else:
            path=Path(os.environ['LOCALAPPDATA'])/PROFILES[browser]/'User Data'
        state=json.loads((path/'Local State').read_text(encoding='utf-8'))
        name=state.get('profile',{}).get('last_used','Default')
        if not name or name in ('.','..') or Path(name).name!=name:
            return folder
        prefs=json.loads((path/name/'Preferences').read_text(encoding='utf-8'))
        dest=Path(prefs.get('download',{}).get('default_directory',''))
        if dest.is_absolute() and not dest.drive.startswith('\\\\') and dest.is_dir():
            return dest
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        pass
    return folder


def public_link(value):
    if not isinstance(value,str) or len(value)>4096 or any(ord(c)<33 or c=='\\' for c in value):
        return ''
    try:
        u=urlsplit(value)
        if (u.scheme!='https' or not u.hostname or u.username or u.password or u.port not in (443,None)
                or '.' not in u.hostname or u.hostname.endswith(('.local','.internal','.localhost'))):
            return ''
        try:
            if not ipaddress.ip_address(u.hostname).is_global:
                return ''
        except ValueError:
            pass
        return value
    except ValueError:
        return ''


def destination(paper):
    urls=paper.get('urls') or {}
    doi=normalize_doi(paper.get('doi') or (paper.get('ids') or {}).get('doi'))
    from .downloads import browser_publisher
    from .books import work_kind
    if (doi and work_kind(paper)=='article' and browser_publisher(paper)=='wiley'
            and not public_link(urls.get('pdf'))):
        return 'https://onlinelibrary.wiley.com/doi/pdf/'+quote(doi,safe='/.()-_')
    return (public_link(urls.get('pdf')) or article_url(paper) or public_link(urls.get('landing'))
            or ('https://doi.org/'+quote(doi,safe='/.()-_') if doi else ''))


def resolved_paper(adapter,paper):
    """Use the catalogue's verified URL when an older record points at a landing page."""
    from .books import work_kind
    urls=paper.get('urls') or {}
    record=eprint_record_url(urls.get('landing') or '') or eprint_record_url(urls.get('pdf') or '')
    try:
        if record:
            entry=adapter.resolve_repository(record).get('paper')
        elif work_kind(paper) in ('book','chapter') and not urls.get('pdf') and urls.get('landing'):
            entry=adapter._worker(paper,'repository_record',adapter.state_dir/(uuid4().hex+'.pdf')).get('paper')
        else:
            return paper
        pdf=public_link(((entry or {}).get('urls') or {}).get('pdf'))
        if pdf and (not record or eprint_record_url(pdf)==record):
            return {**paper,'urls':{**urls,'pdf':pdf,'landing':record or urls.get('landing')}}
    except (OSError,ValueError,KeyError,RuntimeError):
        pass
    return paper


def files(folder):
    """Use directory entries only. Never recurse or follow download-directory links."""
    result={}
    try:
        for path in folder.iterdir():
            try:
                if path.suffix.lower()!='.pdf' or path.is_symlink() or not path.is_file():
                    continue
                st=path.stat()
                if st.st_size:
                    result[path]=(st.st_size,st.st_mtime_ns,st.st_ctime_ns)
            except OSError:
                continue
    except OSError:
        pass
    return result


class RegularInbox:
    def __init__(self, lab, directory=None, launch=None):
        self.lab=lab
        self.directory=directory or default_directory
        self.launch=launch or _launch_regular
        self.lock=threading.RLock()
        self.serial=threading.Lock()
        self.stop=threading.Event()
        self.pending={}
        self.seen={}
        self.stable={}
        self.thread=None

    def close(self):
        self.stop.set()
        if self.thread and self.thread is not threading.current_thread():
            self.thread.join(timeout=3)

    def receive(self,jid,paper,first,interrupted):
        with self.serial:
            pid=paper['id']
            key=jid+'|'+pid
            prefs=self.lab.downloader.settings
            browser=prefs.get('daily_browser','default')
            folder=self.directory(browser)
            paper=resolved_paper(self.lab.downloader,paper)
            url=public_link(first['regular_copy']) if first.get('regular_copy') else destination(paper)
            base={**self.lab.downloader._base(paper),'provider':'regular_browser',
                  'attempts':first.get('attempts',[]),'retryable':True,'manual_pdf':True}
            if first.get('public_retry'):
                base['public_retry']=True
            if not url or not folder.is_dir():
                return {**base,'error':'no_publication_link' if not url else 'download_directory_unavailable'}
            with self.lock:
                try:
                    ticket=self.lab.store.get('browser_receipts',key)
                except KeyError:
                    ticket=None
                if ticket and ticket.get('file'):
                    from .downloads import validate_pdf
                    previous=ticket['file']
                    cached=Path(previous['path'])
                    if cached.is_file() and cached.resolve().is_relative_to((self.lab.root/'downloads').resolve()):
                        validated=validate_pdf(cached,paper,source_url=url)
                        if validated.get('valid') and validated['sha256']==previous.get('sha256'):
                            return previous
                    return {**base,'error':'receipt_file_changed','message':'原下载文件已变动，请核对后重新下载。'}
                if interrupted() or self.stop.is_set():
                    return {'status':'interrupted'}
                start=time.time_ns()
                if not self.pending:
                    self.seen.clear()
                    self.stable.clear()
                if folder not in self.seen:
                    self.seen[folder]=files(folder)
                if not ticket:
                    # Commit the intent before navigation. Never open this same request twice.
                    ticket=dict(id=key,job=jid,pid=pid,since=start,created_at=now())
                    self.lab.store.put('browser_receipts',ticket)
                    try:
                        self.launch(url,browser)
                    except (OSError,ValueError):
                        return {**base,'error':'regular_browser_unavailable'}
                else:
                    # A file could have arrived during shutdown.
                    for path,stat in files(folder).items():
                        if max(stat[1:])>=ticket['since']:
                            self.seen[folder].pop(path,None)
                self.pending[key]=dict(ticket=ticket,paper=paper,folder=folder,url=url,
                                       base=base,until=time.monotonic()+3600,late=False)
            deadline=time.monotonic()+max(1,min(300,float(prefs.get('daily_wait_seconds',35))))
            self.lab.downloader.active_transfer={'paper_id':pid,'source':'regular_browser','received_bytes':0}
            try:
                while not self.stop.wait(.25):
                    if interrupted():
                        break
                    self.poll()
                    with self.lock:
                        if ticket.get('file'):
                            return ticket['file']
                        if key not in self.pending:
                            return {'status':'interrupted'}
                        if time.monotonic()>=deadline:
                            self.pending[key]['late']=True
                            if not self.thread or not self.thread.is_alive():
                                self.thread=threading.Thread(target=self._watch,name='regular-pdf-inbox',daemon=True)
                                self.thread.start()
                            return {**base,'error':'regular_pdf_pending','round_invalid':True,
                                    'message':'尚未检测到匹配的 PDF，已继续下一篇。请检查网页是否仅预览或需要本人验证。'}
                with self.lock:
                    self.pending.pop(key,None)
                return {'status':'interrupted'}
            finally:
                self.lab.downloader.active_transfer=None

    def _watch(self):
        while not self.stop.wait(2):
            try:
                with self.lock:
                    if not self.pending:
                        self.thread=None
                        self.seen.clear()
                        self.stable.clear()
                        return
                self.poll()
            except Exception:
                log.exception('Late browser receipt could not be processed')

    def poll(self):
        with self.lock:
            for key,row in list(self.pending.items()):
                ticket=row['ticket']
                job=self.lab.job(ticket['job'])
                if job['status'] in ('paused','pausing','cancelled') or time.monotonic()>row['until']:
                    self.pending.pop(key,None)
                elif row['late'] and ticket.get('file') and job['status']=='completed':
                    self._deliver_late(job,ticket)
                    self.pending.pop(key,None)
            for folder in {r['folder'] for r in self.pending.values()}:
                for path,stamp in files(folder).items():
                    if self.seen[folder].get(path)==stamp:
                        continue
                    prior=self.stable.get(path)
                    if not prior or prior[0]!=stamp:
                        self.stable[path]=(stamp,time.monotonic())
                        continue
                    if time.monotonic()-prior[1]<.20:
                        continue
                    try:
                        self._match(folder,path,stamp)
                    except OSError:
                        continue
                    self.seen[folder][path]=stamp
                    self.stable.pop(path,None)

    def _match(self,folder,path,stamp):
        from .downloads import validate_pdf
        matches=[]
        for key,row in self.pending.items():
            ticket=row['ticket']
            if row['folder']!=folder or ticket.get('file') or max(stamp[1:])<ticket['since']:
                continue
            paper=row['paper']
            record=eprint_record_url((paper.get('urls') or {}).get('landing') or '')
            proof={'record_url':record,'source_url':row['url']} if record else None
            test=validate_pdf(path,paper,source_url=row['url'],repository=proof)
            authorized_version=False
            if not test['valid'] and paper.get('open_version_catalog') and test.get('sha256'):
                from .open_version import verify_version
                authorized_version=bool(verify_version(path,paper,paper['open_version_catalog'],row['url'],test))
            if test['valid'] or authorized_version:
                matches.append((key,row,proof,test['sha256']))
        if len(matches)!=1:
            return
        key,row,proof,digest=matches[0]
        ticket=row['ticket']
        if self.lab.job(ticket['job'])['status'] in ('cancelled','paused','pausing'):
            return
        import shutil,hashlib
        folder=self.lab.root/'downloads'
        stage=folder/'.unverified'
        stage.mkdir(parents=True,exist_ok=True)
        tmp=stage/(uuid4().hex+'.pdf')
        try:
            if path.is_symlink():
                return
            shutil.copyfile(path,tmp)
            with tmp.open('rb') as f:
                if hashlib.file_digest(f,'sha256').hexdigest()!=digest:
                    raise OSError('下载文件仍在变化')
            base={**row['base'],'manual_pdf':False,'source_url':row['url']}
            result=self.lab.downloader._accept(tmp,row['paper'],folder,base,repository=proof,
                                               catalog=row['paper'].get('open_version_catalog'))
            if result['status']=='success':
                ticket['file']=result
                self.lab.store.put('browser_receipts',ticket)
                if not row['late']:
                    self.pending.pop(key,None)
        finally:
            tmp.unlink(missing_ok=True)

    def _deliver_late(self,job,ticket):
        pid=ticket['pid']
        with self.lab._lock:
            job=self.lab.job(job['id'])
            if job['status']!='completed':
                return
            result={**ticket['file'],'paper_id':pid,'download_job_id':job['id']}
            stored=self.lab.primary_file(pid) or self.lab._save_download(result)
            result.update(file_id=stored['id'],acquired_by_job=True)
            if job['params'].get('enqueue_reading',True):
                result.update(self.lab.reading.on_download(stored,job.get('graph_id'),job['id']))
            rows=[result if r['paper_id']==pid else r for r in job['state']['results']]
            job['state']['results']=rows
            job['result'].update(results=rows,downloaded=sum(r.get('status') in ('success','cached','already_downloaded') for r in rows))
            self.lab.store.put('jobs',job)
        reader=getattr(self.lab,'_reader',None)
        if reader:
            from litreader.expansion_delivery import accept_late
            accept_late(reader,job,pid)
