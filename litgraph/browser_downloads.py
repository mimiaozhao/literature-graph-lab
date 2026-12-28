"""Persistent, local-only JSON-lines bridge to the user's authorized browser."""
from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from concurrent.futures import Future, TimeoutError
from pathlib import Path
from urllib.parse import urlparse


def node_binary(settings):
    configured = settings.get("node_path")
    if configured and os.path.isfile(configured):
        return str(configured)
    found = shutil.which("node")
    if found:
        return found
    candidates = [Path(os.environ[variable]) / "nodejs/node.exe"
                  for variable in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA") if os.environ.get(variable)]
    if os.environ.get("LOCALAPPDATA"):
        candidates.append(Path(os.environ["LOCALAPPDATA"]) / "Programs/nodejs/node.exe")
    candidates.append(Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/node/bin/node.exe")
    return next((str(path) for path in candidates if os.path.isfile(path)), None)


def read_active_endpoint(path, *, hostname="127.0.0.1", expected_port=None):
    try:
        if path.name != "DevToolsActivePort" or path.is_symlink() or path.stat().st_size > 4096:
            raise ValueError("browser_endpoint_file_invalid")
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except UnicodeDecodeError as exc:
        raise ValueError("browser_endpoint_file_invalid") from exc
    except OSError as exc:
        raise ValueError("browser_endpoint_file_unavailable") from exc
    if (len(lines) != 2 or not re.fullmatch(r"[0-9]{1,5}", lines[0])
            or not 1 <= int(lines[0]) <= 65535
            or expected_port is not None and int(lines[0]) != expected_port
            or not re.fullmatch(r"/devtools/browser/[A-Za-z0-9_-]+/?", lines[1])):
        raise ValueError("browser_endpoint_file_invalid")
    return f"ws://{hostname}:{int(lines[0])}{lines[1]}"


class BrowserDownloadClient:
    def __init__(self, settings=None):
        self.settings = settings or {}
        self.endpoint = self.settings.get('endpoint', 'ws://127.0.0.1:9222/devtools/browser')
        self.configured_endpoint = self.endpoint
        url = urlparse(self.endpoint)
        if (url.scheme != 'ws' or url.hostname not in ('127.0.0.1', 'localhost')
                or url.username or url.password or url.query or url.fragment
                or not (url.path == '/devtools/browser' or url.path.startswith('/devtools/browser/'))):
            raise ValueError('Browser endpoint must be a local browser WebSocket.')
        self._process = None
        self._pending = {}
        self._lock = threading.RLock()
        self._calls = threading.RLock()
        self._last_status = {'status': 'disconnected'}

    def _start(self):
        if self._process and self._process.poll() is None:
            return
        node = node_binary(self.settings)
        if not node:
            raise FileNotFoundError('node_runtime_not_found')
        env = dict(os.environ)
        env.pop('NODE_OPTIONS', None)
        process = subprocess.Popen(
            [node, str(Path(__file__).with_name('browser_worker.cjs'))],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding='utf-8', bufsize=1, env=env,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
        )
        self._process = process
        atexit.register(self.close)
        self._last_status = {'status': 'disconnected'}
        threading.Thread(target=self._read, args=(process,), daemon=True, name='browser-json-reader').start()

    def _read(self, process):
        try:
            for line in process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    continue
                with self._lock:
                    future = self._pending.pop(message.get('id'), None)
                if future and not future.done():
                    future.set_result(message.get('result', {'status': 'unavailable', 'error': 'invalid_browser_response'}))
        finally:
            with self._lock:
                if self._process is process:
                    self._last_status = {'status': 'disconnected', 'error': 'browser_worker_stopped'}
                    for future in self._pending.values():
                        if not future.done():
                            future.set_result({'status': 'waiting_user', 'error': 'browser_disconnected'})
                    self._pending.clear()

    def call(self, action, *, timeout=5, **payload):
        with self._calls:
            try:
                request_id = uuid.uuid4().hex
                future = Future()
                with self._lock:
                    self._start()
                    process = self._process
                    self._pending[request_id] = future
                    process.stdin.write(json.dumps({'id': request_id, 'action': action,
                        'endpoint': self.endpoint, **payload}, ensure_ascii=False) + '\n')
                    process.stdin.flush()
                result = future.result(timeout=timeout)
                if action in ('connect', 'status'):
                    self._last_status = dict(result)
                elif result.get('browser_status'):
                    self._last_status = {'status': result['browser_status'], 'connection_generation': result.get('connection_generation')}
                return result
            except TimeoutError:
                self.close()
                return {'status': 'waiting_user', 'error': 'browser_operation_timeout', 'retryable': True}
            except (OSError, ValueError):
                self.close()
                return {'status': 'unavailable', 'error': 'browser_worker_unavailable', 'retryable': True}

    def status(self):
        if not self._process or self._process.poll() is not None:
            return dict(self._last_status)
        if not self._calls.acquire(blocking=False):
            return {**self._last_status, 'busy': True}
        try:
            return self.call('status')
        finally:
            self._calls.release()

    def _current_endpoint(self):
        """Optional, explicitly configured discovery metadata; never reads browser credentials."""
        filename = self.settings.get('active_port_file')
        if not filename:
            return self.configured_endpoint
        configured = urlparse(self.configured_endpoint)
        return read_active_endpoint(Path(filename), hostname=configured.hostname,
                                    expected_port=configured.port or 80)

    def connect(self):
        with self._calls:
            try:
                endpoint = self._current_endpoint()
            except ValueError as exc:
                self._last_status = {'status': 'configuration_required', 'error': str(exc)}
                return dict(self._last_status)
            if endpoint != self.endpoint:
                self.close()
                self.endpoint = endpoint
            return self.call('connect')

    def inspect_paper(self, paper):
        if not self._process or self._process.poll() is not None:
            return {'status': 'disconnected', 'error': 'browser_connection_required', 'tabs': []}
        return self.call('inspect_paper', timeout=12, paper=paper)

    def open_library(self,platform_id,request_id):
        if not self._process or self._process.poll() is not None:
            return {'status':'disconnected','error':'browser_connection_required'}
        if not self._calls.acquire(blocking=False):return {'status':'busy'}
        try:return self.call('open_library',timeout=20,platform_id=platform_id,request_id=request_id)
        finally:self._calls.release()

    def inspect_library_login(self,platform_id,request_id):
        if not self._process or self._process.poll() is not None:return {'status':'disconnected'}
        if not self._calls.acquire(blocking=False):return {'status':'busy'}
        try:return self.call('inspect_library_login',timeout=12,platform_id=platform_id,request_id=request_id)
        finally:self._calls.release()

    def download(self, paper, output_path, timeout=40):
        return self.call('download', timeout=timeout + 5, paper=paper,
                         output_path=str(Path(output_path).resolve()), timeout_seconds=timeout)

    def close(self):
        with self._lock:
            atexit.unregister(self.close)
            process, self._process = self._process, None
            self._last_status = {'status': 'disconnected'}
            for future in self._pending.values():
                if not future.done():
                    future.set_result({'status': 'waiting_user', 'error': 'browser_disconnected'})
            self._pending.clear()
        if process:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
            for pipe in (process.stdin, process.stdout):
                if pipe:
                    pipe.close()
