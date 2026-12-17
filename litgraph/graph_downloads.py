"""Download state shared by graph views, file links, SDK and HTTP clients."""
from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path
from .jobs import SUCCESS

WAITING = {'auth_required', 'waiting_user', 'carsi_waiting_user', 'publisher_verification_waiting_user',
           'needs_login', 'authentication_required', 'publisher_blocked_waiting_user', 'sciencedirect_robot_check'}
UNVERIFIED = {'identity_mismatch', 'unverified', 'pending_verification', 'identity_unverified'}
STATES = ('downloaded', 'not_downloaded', 'queued', 'downloading', 'waiting_user', 'paused', 'failed', 'unverified', 'missing')


class GraphDownloadMixin:
    def verified_file_path(self, record, *, force_hash=False):
        """Only serve verified files inside this project's download directory.

        Cache digests by file stat for graph polling; always rehash on an actual
        PDF open. A changed or removed file loses its ready status immediately.
        """
        if record.get('status') not in SUCCESS or record.get('identity_status') != 'verified':
            return None
        if not record.get('path') or not record.get('sha256'):
            return None
        try:
            path = Path(record['path']).resolve()
            if not path.is_relative_to((self.root / 'downloads').resolve()) or not path.is_file():
                return None
            stat = path.stat()
            fingerprint = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, record['sha256'])
            key = str(path)
            with self._lock:
                cache = self.__dict__.setdefault('_file_checks', {})
                cached = cache.get(key)
                if not force_hash and cached and cached[0] == fingerprint:
                    return path if cached[1] else None
            with path.open('rb') as stream:
                valid = hashlib.file_digest(stream, 'sha256').hexdigest() == record['sha256']
            with self._lock:
                cache[key] = (fingerprint, valid)
            return path if valid else None
        except (OSError, ValueError):
            return None

    def file_view(self, record):
        """Public file metadata, with a link only when it can be opened."""
        fields = ('id', 'paper_id', 'status', 'identity_status', 'provider', 'source_url', 'sha256',
                  'error', 'retryable', 'created_at', 'elapsed_ms', 'page_count', 'version')
        result = {key: record[key] for key in fields if key in record}
        path = self.verified_file_path(record)
        result.update(file_id=record['id'], available=bool(path),
                      filename=path.name if path else None,
                      pdf_url='/api/v1/files/' + record['id'] if path else None)
        return result

    def public_files(self, pid):
        return [self.file_view(record) for record in self.files(pid)]

    def public_job(self, job):
        """Expose in-progress per-paper results without internal queue/session data."""
        output = {key: value for key, value in job.items() if key != 'state'}
        output['remaining_branches'] = len(job.get('state', {}).get('queue', []))
        if job.get('kind') == 'zotero_read':
            output['papers'] = job.get('state', {}).get('papers', [])
        if job.get('kind') != 'download':
            return output
        def public_result(record):
            item = dict(record)  # Preserve the programmatic download-result contract (including path).
            item['pdf_url'] = None
            if record.get('file_id'):
                try:
                    view = self.file_view(self.store.get('files', record['file_id']))
                    item['pdf_url'] = view['pdf_url']
                except KeyError:
                    pass
            return item
        state = job.get('state', {})
        output['state'] = {'index': state.get('index', 0),
                           'results': [public_result(r) for r in state.get('results', [])]}
        if job.get('result'):
            output['result'] = {**job['result'],
                                'results': [public_result(r) for r in job['result'].get('results', [])]}
        return output

    def attach_downloads(self, graph):
        ids = {paper['id'] for paper in graph['nodes']}
        grouped = defaultdict(list)
        raw_files = defaultdict(list)
        with self.store.tx() as db:
            files=db.execute("""SELECT data FROM records WHERE kind='files'
                AND json_extract(data,'$.paper_id') IN (SELECT value FROM json_each(?))
                ORDER BY rowid DESC""",(json.dumps(list(ids)),)).fetchall()
            downloads=db.execute("""SELECT id,json_extract(data,'$.params.paper_ids') AS papers,
                json_extract(data,'$.state.index') AS position,json_extract(data,'$.status') AS status,
                json_extract(data,'$.error') AS error,json_extract(data,'$.message') AS message
                FROM records WHERE kind='jobs' AND json_extract(data,'$.kind')='download'
                ORDER BY json_extract(data,'$.updated_at') DESC,rowid DESC""").fetchall()
        for raw, in files:
            record=json.loads(raw)
            raw_files[record['paper_id']].append(record)
            grouped[record['paper_id']].append(self.file_view(record))
        graph['files'] = [record for records in grouped.values() for record in records]
        primaries = {record['paper_id']: record for record in self.store.list('primary_pdfs')}
        jobs = defaultdict(list)
        # Files and downloads are shared between graphs; the job retains its
        # original graph_id so clients can resume it without creating a duplicate.
        for row in downloads:
            for position,pid in enumerate(json.loads(row['papers'] or '[]')):
                if pid in ids:
                    jobs[pid].append({**dict(row),'paper_index':position})
        for paper in graph['nodes']:
            pid = paper['id']; records = grouped[pid]
            selected = self._primary_from_records(pid, raw_files[pid], primaries.get(pid))
            ready = next((record for record in records if selected and record['id'] == selected['id']), None)
            latest = ready or (records[0] if records else {})
            summary = {key: latest.get(key) for key in ('file_id', 'pdf_url', 'error', 'provider', 'identity_status', 'elapsed_ms')}
            summary.update(status='not_downloaded', pages=latest.get('page_count'), job_id=None, resume_allowed=False)
            if ready:
                summary['status'] = 'downloaded'
                summary['error'] = None
            else:
                # An independently viewable attachment is not automatically the main text.
                summary['pdf_url'] = None
                summary['file_id'] = None
                status = latest.get('status')
                if any(record.get('available') for record in records):
                    summary.update(status='unverified', error='请先确认论文主文 PDF', primary_selection_required=True)
                elif status in SUCCESS:
                    summary['status'] = 'missing' if latest.get('identity_status') == 'verified' else 'unverified'
                    summary['error'] = '本地文件缺失或校验失败' if summary['status'] == 'missing' else '论文身份尚未核验'
                elif status in WAITING:
                    summary['status'] = 'waiting_user'
                elif status in UNVERIFIED or latest.get('identity_status') in ('mismatch', 'unverified') and latest.get('sha256'):
                    summary['status'] = 'unverified'
                elif status:
                    summary['status'] = 'failed'
                # Prefer a live job over historical attempts. Completed entries
                # within a live batch use their own persisted file state.
                related = jobs[pid]
                active = next((job for job in related if job['status'] in ('queued', 'running', 'pausing', 'waiting_user', 'paused')
                               and job['paper_index'] >= (job['position'] or 0)), None)
                job = active or (related[0] if related else None)
                if job:
                    summary['job_id'] = job['id']
                    summary['job_status'] = job['status']
                    index = job['position'] or 0
                    position = job['paper_index']
                    summary['resume_allowed'] = job['status'] in ('waiting_user', 'paused', 'failed') and position >= index
                    if active and position >= index:
                        if position > index:
                            summary['status'] = 'paused' if job['status'] in ('paused', 'pausing', 'waiting_user') else 'queued'
                        else:
                            summary['status'] = {'running': 'downloading', 'pausing': 'paused'}.get(job['status'], job['status'])
                        summary['error'] = job.get('error') or job.get('message')
                    elif not latest and job['status'] == 'failed':
                        summary.update(status='failed', error=job.get('error'))
                    elif summary['status'] == 'waiting_user' and job['status'] == 'cancelled':
                        summary.update(status='failed', error='下载任务已取消，可重新下载')
            paper['download'] = summary
        counts = Counter(paper['download']['status'] for paper in graph['nodes'])
        graph['download_summary'] = {status: counts[status] for status in STATES}
        graph['download_summary']['total'] = len(ids)
        return graph
