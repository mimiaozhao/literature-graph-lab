"""Keep verification records separate from the scholarly body export."""
from pathlib import Path
import html,json


def write_reports(output,data):
    output=Path(output);paths={}
    for key,value in data.items():
        path=output/(key+'.json')
        if path.is_symlink():raise ValueError('UNSAFE_EXPORT_PATH')
        path.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');paths[key]=str(path.resolve())
    body=['<!doctype html><meta charset="utf-8"><title>独立审查报告</title><h1>独立审查报告</h1><p>本报告为核查记录，不计入综述正文篇幅。</p>']
    labels={'quality_report':'实质内容验收','review_issues':'问题与解决记录','citation_contributions':'逐篇引用贡献',
            'local_source_rechecks':'本地原文补查','repair_proposal_report':'旧新版本对照与移出正文的记录','source_verification':'导出前本地文件与原文锚点复核'}
    for key,value in data.items():body.append('<details><summary>'+labels[key]+'</summary><pre>'+html.escape(json.dumps(value,ensure_ascii=False,indent=2))+'</pre></details>')
    path=output/'quality_review.html'
    if path.is_symlink():raise ValueError('UNSAFE_EXPORT_PATH')
    path.write_text('\n'.join(body),encoding='utf-8');paths['quality_review']=str(path.resolve())
    return paths
