"""One bounded local model process; stdout is JSONL, diagnostics stay in a file."""
import json,subprocess,threading
from concurrent.futures import ThreadPoolExecutor,TimeoutError

class ResidentWorker:
    def __init__(self):self.lock=threading.RLock();self.process=None;self.reader=ThreadPoolExecutor(max_workers=1)
    def call(self,command,request,*,env,cwd,timeout,creationflags=0,log_path):
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                with open(log_path,'ab') as log:
                    self.process=subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=log,
                        text=True,encoding='utf-8',env=env,cwd=cwd,creationflags=creationflags,bufsize=1)
            try:
                self.process.stdin.write(json.dumps(request,ensure_ascii=False)+'\n');self.process.stdin.flush()
                raw=self.reader.submit(self.process.stdout.readline).result(timeout=timeout)
                if not raw:raise ValueError('SEARCH_WORKER_EXITED')
                return json.loads(raw)
            except (TimeoutError,BrokenPipeError,ValueError):
                if self.process and self.process.poll() is None:self.process.kill()
                self.process=None
                raise ValueError('SEARCH_WORKER_FAILED: local worker unavailable; retry is safe')
    def close(self):
        with self.lock:
            if self.process and self.process.poll() is None:self.process.kill();self.process.wait(timeout=10)
            self.process=None
        self.reader.shutdown(wait=False,cancel_futures=True)
