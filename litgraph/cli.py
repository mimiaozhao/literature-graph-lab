from __future__ import annotations
import argparse,json,sys
from .config import ROOT
from .service import LiteratureLab
from .zotero_client import ZoteroError
from litreading.backend import ReadingBackendError

def build_parser():
    p=argparse.ArgumentParser(prog="litgraph",description="文献扩充、引用图与源头追溯")
    p.add_argument("--root",default=str(ROOT))
    sub=p.add_subparsers(dest="command",required=True)
    def command(name):
        q=sub.add_parser(name);q.add_argument("--json",action="store_true");return q
    q=command("resolve");q.add_argument("identifier")
    q=command("create");q.add_argument("identifier");q.add_argument("--topic",default="")
    q=command("graphs")
    q=command("graph");q.add_argument("graph_id")
    q=command("expand");q.add_argument("graph_id");q.add_argument("--paper-id")
    for name,default in (("backward-depth",3),("forward-depth",1),("max-nodes",300),("max-requests",200),("max-seconds",300),("download-limit",10)):
        q.add_argument("--"+name,type=int,default=default)
    q.add_argument("--wait",action="store_true");q.add_argument("--timeout",type=int,default=600)
    q=command("trace");q.add_argument("graph_id");q.add_argument("--mode",choices=["foundation","earliest","classic"],default="foundation");q.add_argument("--metric",choices=["citations","pagerank","fwci"],default="citations")
    q=command("download");q.add_argument("paper_ids",nargs="+");q.add_argument("--graph-id");q.add_argument("--wait",action="store_true");q.add_argument("--timeout",type=int,default=600)
    q=command("jobs");q.add_argument("job_id",nargs="?");q.add_argument("--action",choices=["list","pause","resume","cancel","wait"],default="list");q.add_argument("--timeout",type=int,default=600)
    q=command("export");q.add_argument("graph_id");q.add_argument("--format",choices=["json","graphml","csv","bibtex","html","evidence"],default="json")
    q=command("import-rag");q.add_argument("directory");q.add_argument("paper_id");q.add_argument("--graph-id")
    q=command("import-pdf");q.add_argument("path");q.add_argument("paper_id")
    q=command("import-zotero");q.add_argument("--preview",action="store_true");q.add_argument("--wait",action="store_true");q.add_argument("--timeout",type=int,default=7200)
    q=command("library");q.add_argument("--query",default="");q.add_argument("--collection",default="");q.add_argument("--tag",default="");q.add_argument("--fulltext",choices=["","available","missing","unverified"],default="");q.add_argument("--offset",type=int,default=0);q.add_argument("--limit",type=int,default=50);q.add_argument("--paper-id")
    from litreading.cli import configure_reading_parser
    configure_reading_parser(command("reading"))
    from review_writing.cli import configure_review_parser
    configure_review_parser(command("review"))
    q=command("serve");q.add_argument("--port",type=int,default=8765)
    return p
def main(argv=None):
    args=build_parser().parse_args(argv)
    if hasattr(sys.stdout,"reconfigure"):sys.stdout.reconfigure(encoding="utf-8")
    if args.command=="serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(args.root),host="127.0.0.1",port=args.port);return 0
    lab=LiteratureLab(args.root)
    try:
        c=args.command
        if c=="resolve":result=lab.resolve(args.identifier)
        elif c=="create":
            resolved=lab.resolve(args.identifier)
            result=lab.create_graph(resolved["paper"]["id"],topic=args.topic or None) if resolved["status"]=="resolved" else resolved
        elif c=="graphs":result={"graphs":lab.list_graphs()}
        elif c=="graph":result=lab.graph(args.graph_id)
        elif c=="expand":
            keys=("backward_depth","forward_depth","max_nodes","max_requests","max_seconds","download_limit")
            result=lab.expand(args.graph_id,paper_id=args.paper_id,**{k:getattr(args,k) for k in keys})
            if args.wait:result=lab.wait(result["id"],args.timeout)
        elif c=="trace":result=lab.trace(args.graph_id,mode=args.mode,metric=args.metric)
        elif c=="download":result=lab.download(args.paper_ids,args.graph_id,wait=args.wait,timeout=args.timeout)
        elif c=="jobs":
            if not args.job_id:result={"jobs":lab.jobs()}
            elif args.action=="list":result=lab.job(args.job_id)
            elif args.action=="wait":result=lab.wait(args.job_id,args.timeout)
            else:result=getattr(lab,args.action)(args.job_id)
        elif c=="export":result={"path":str(lab.export(args.graph_id,args.format))}
        elif c=="import-rag":result=lab.import_rag(args.directory,args.paper_id,args.graph_id)
        elif c=="import-pdf":result=lab.import_pdf(args.path,args.paper_id)
        elif c=="import-zotero":
            result=lab.zotero_preview() if args.preview else lab.import_zotero()
            if args.wait and not args.preview:result=lab.wait(result["id"],args.timeout)
            if not args.preview:result=lab.public_job(result)
        elif c=="library":
            result=lab.library_paper(args.paper_id) if args.paper_id else lab.library_papers(q=args.query,collection=args.collection,tag=args.tag,fulltext=args.fulltext,offset=args.offset,limit=args.limit)
        elif c=="reading":
            from litreading.cli import dispatch_reading_command
            result=dispatch_reading_command(lab,args)
        elif c=="review":
            from review_writing.cli import dispatch_review_command
            result=dispatch_review_command(lab,args)
        print(json.dumps(result,ensure_ascii=False,indent=2,default=str))
        return 1 if isinstance(result,dict) and result.get("status")=="failed" else 0
    except ReadingBackendError as exc:
        print(json.dumps({"status":"error","code":exc.code,"error":exc.message},ensure_ascii=False));return 2
    except (KeyError,ValueError,ZoteroError) as exc:
        print(json.dumps({"status":"error","error":str(exc)},ensure_ascii=False));return 2
    finally:
        # Standalone CLI owns its worker; finish in foreground to avoid abandoned jobs.
        lab.close()
