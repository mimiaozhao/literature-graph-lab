"""Select this project's local service without taking over another application's port."""
import json
import os
from pathlib import Path
import socket
import subprocess
import time
import urllib.request
import uuid
from litgraph.config import load_config


def _json(url,timeout=1):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as response:
        return json.load(response)


def same_server(root,port):
    try:
        health=_json(f'http://127.0.0.1:{port}/api/v1/health')
        return isinstance(health,dict) and health.get('status')=='ok' and isinstance(health.get('root'),str) and Path(health['root']).resolve()==root
    except (OSError,ValueError,TypeError):return False


def available(port):
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as listener:
        try:listener.bind(('127.0.0.1',port));return True
        except OSError:return False


def select_port(root,port=None):
    root=Path(root).resolve();explicit=port is not None
    preferred=port if explicit else load_config(root).get('port',8765)
    if type(preferred) is not int or not 1<=preferred<=65535:raise ValueError('服务端口必须为 1–65535 的整数。')
    runtime=root/'.state'/'server.json'
    try:saved=json.loads(runtime.read_text(encoding='utf-8'))
    except (OSError,ValueError):saved={}
    if not isinstance(saved,dict):
        saved={}
    remembered=saved.get('port')
    if type(remembered) is int and 1<=remembered<=65535 and same_server(root,remembered):
        requested=saved.get('requested_port',remembered)
        if explicit and preferred!=remembered:
            raise RuntimeError(f'本项目已在 http://127.0.0.1:{remembered} 运行；更改端口前请先停止本项目服务。')
        return remembered,True,requested
    # Preserve the launch address of earlier Windows library installations.
    if not explicit and preferred == 8765 and remembered == saved.get('requested_port') == 8766:
        preferred = remembered
    candidates=[preferred] if explicit else list(dict.fromkeys([preferred,*range(8765,8800)]))
    for candidate in candidates:
        if same_server(root,candidate):return candidate,True,preferred
        if available(candidate):return candidate,False,preferred
    raise RuntimeError(f'指定端口 {preferred} 被其他服务占用。请选择其他端口。' if explicit else '没有找到可用的本地端口，请指定其他端口。')


def _check_features(base):
    try:
        schema=_json(base+'/openapi.json',timeout=15)
        required = {'/api/v1/reader/zotero/read', '/api/v1/imports/zotero/status', '/api/v1/browser/options'}
        if not required.issubset(schema.get('paths', {})):
            raise ValueError('Missing first-use endpoints')
        _json(base+'/api/v1/reader/config',timeout=15)
        _json(base+'/api/v1/reader/evidence-traces',timeout=15)
        _json(base+'/api/v1/reader/proposals',timeout=15)
        _json(base+'/api/v1/reader/dual-reviews',timeout=15)
        result=_json(base+'/api/v1/reader/novelty',timeout=15)
        if not isinstance(result,dict) or not isinstance(result.get('sessions'),list):raise ValueError('Wrong service')
    except (OSError,ValueError,TypeError) as exc:
        raise RuntimeError('现有文献服务需要更新：请运行项目 stop.ps1 后重新启动阅读器。') from exc


def ensure_server(root,port=None):
    root=Path(root).resolve();selected,running,requested=select_port(root,port);base=f'http://127.0.0.1:{selected}'
    state=root/'.state';state.mkdir(exist_ok=True)
    def record(pid=None):
        value={'root':str(root),'port':selected,'requested_port':requested,'base_url':base}
        if pid is not None:value['pid']=pid
        if pid is None:
            try:
                previous=json.loads((state/'server.json').read_text(encoding='utf-8'))
                if isinstance(previous,dict) and previous.get('root')==str(root) and previous.get('port')==selected and type(previous.get('pid')) is int:
                    value['pid']=previous['pid']
            except (OSError,ValueError):
                pass
        temporary=state/('server.'+uuid.uuid4().hex+'.tmp')
        temporary.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
        os.replace(temporary,state/'server.json')
    if running:
        _check_features(base);record();return base
    python=root/'.venv'/'Scripts'/'python.exe'
    if not python.is_file():raise RuntimeError('缺少项目 Python 环境，请先运行 setup-reader.ps1。')
    with (state/'server.stdout.log').open('ab') as stdout,(state/'server.stderr.log').open('ab') as stderr:
        process=subprocess.Popen([str(python),'-m','litgraph','serve','--port',str(selected)],cwd=root,
            stdin=subprocess.DEVNULL,stdout=stdout,stderr=stderr,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    for _ in range(60):
        if process.poll() is not None:break
        if same_server(root,selected):
            _check_features(base)
            (state/'server.pid').write_text(str(process.pid),encoding='ascii');record(process.pid);return base
        time.sleep(.5)
    raise RuntimeError('文献服务未能启动，请查看 .state/server.stderr.log。其他服务未被停止。')
