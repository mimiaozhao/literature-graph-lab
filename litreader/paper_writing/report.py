"""Offline, searchable publication record. Never includes author feedback or draft text."""
from __future__ import annotations

from html import escape
from pathlib import Path
import logging
import os
import tempfile

from . import ROOT, load, settings, state_dir, valid_hash
from .catalog import snapshot
from .editions import read_edition
from .analysis import TOPICS

LABELS = {"narrative":"全文主线", "title":"标题", "abstract":"摘要", "introduction":"引言", "gap":"研究问题",
          "theory":"理论推导", "methods":"研究方法", "validation":"验证与误差", "results":"结果",
          "discussion":"讨论", "limits":"适用范围", "conclusion":"结论", "caption":"图表说明"}


def _cite(rows, record, alias):
    origin = record["sources"][alias]
    paper = rows.get(origin["paper"])
    text = record["result"]["assessments"]
    note = next((m["note"] for m in text if m["id"] == alias), "")
    if paper is None or paper.version != origin["pdf_sha256"]:
        return "<li>早期版本的文献，当前未能核对路径。</li>"
    anchors = origin.get("anchors") or []
    if record["task"] != "narrative":
        anchors = anchors[:1]
    pages = sorted({int(a["page"]) for block in anchors for a in block}) or [1]
    if origin.get("title_field"):
        pages = [1]
    link = escape(paper.pdf.as_uri() + "#page=" + str(pages[0]), quote=True)
    label = escape(paper.meta["title"] or paper.meta.get("doi") or "本机论文")
    return (f'<li><a href="{link}" target="_blank" rel="noopener noreferrer">{label}</a>'
            f'<span>PDF 第 {"、".join(map(str,pages))} 页</span><div>{escape(note)}</div></li>')


def render(root=ROOT, *, rows=None):
    state = state_dir(root)
    version = read_edition(state)
    if version["id"] == "base":
        raise ValueError("尚无已发布版本")
    if rows is None:
        rows, _ = snapshot(root, settings(state))
    buttons, chapters, cited = [], [], set()
    serial = 0
    for key, label in LABELS.items():
        rules = version["topics"].get(key, ())
        if not rules:
            continue
        buttons.append(f'<button type="button" data-key="{key}" aria-pressed="false">{label} <small>{len(rules)}</small></button>')
        cards = []
        for rule in rules:
            serial += 1
            if not valid_hash(rule["record"]):
                raise ValueError("invalid_source_record")
            record = load(state / "readings" / (rule["record"] + ".json"))
            citations = "".join(_cite(rows, record, alias) for alias in rule["examples"])
            cited.update(rule["support"])
            cards.append(f"""<article>
              <div class="number">{serial:02}</div>
              <div class="body"><div class="when">{escape(rule['situation'])}</div>
              <h3>{escape(rule['practice'])}</h3>
              <dl><dt>例外</dt><dd>{escape(rule['exception'])}</dd>
              <dt>核对</dt><dd>{escape(rule['review'])}</dd>
              <dt>英文写法</dt><dd>{escape(rule['english_habit'])}</dd></dl>
              <details><summary>查看 {len(rule['examples'])} 篇原文及入选理由</summary>
                <ol>{citations}</ol>
              </details></div></article>""")
        chapters.append(f'<section id="{key}"><h2>{label}</h2><p>{escape(TOPICS[key])}</p>{"".join(cards)}</section>')
    page = PAGE.replace("@@COUNT@@", str(serial)).replace("@@DATE@@", escape(version["created"][:10]))
    page = page.replace("@@CITED@@", str(len(cited))).replace("@@VERSION@@", version["id"][:12])
    page = page.replace("@@PAPERS@@", f'{len(version["papers"]):,}')
    return page.replace("@@FILTERS@@", "".join(buttons)).replace("@@CHAPTERS@@", "".join(chapters))


def export(root=ROOT, *, rows=None):
    state = state_dir(root)
    data = render(root, rows=rows)
    out = state / "writing-lessons.html"
    fd, path = tempfile.mkstemp(dir=state, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(data)
        os.replace(path, out)
    finally:
        Path(path).unlink(missing_ok=True)
    return out


def refresh(root, rows=None):
    """A preview error cannot undo the atomic activation of a validated edition."""
    try:
        export(root, rows=rows)
    except Exception:
        logging.getLogger(__name__).exception("请手动重新生成本地写作经验清单。")
        return False
    return True


PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>论文写作经验 · 本机文献库</title>
<style>
:root{--ink:#152e33;--teal:#03655a;--muted:#4c6668;--line:#d2dfdb;--paper:#f8f9f6}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.75 'Microsoft YaHei','PingFang SC',sans-serif}
header{background:#103b3c;color:white;border-bottom:5px solid #91bdae}
.wrap,main{width:min(1160px,92%);margin:auto}
.wrap{padding:36px 0 28px}.kicker{font-size:13px;letter-spacing:.09em;color:#b7dcd3}
h1,h2,h3,p,dl{margin:0}h1{font:600 clamp(30px,4vw,42px)/1.38 'STSong','SimSun',serif;margin:10px 0 12px}
header p{max-width:870px;color:#e0f0e9}header b{color:white;font-weight:650}
main{display:grid;grid-template-columns:215px minmax(0,1fr);column-gap:4%;padding:30px 0 60px}
aside{align-self:start;position:sticky;top:18px;max-height:calc(100vh - 36px);overflow:auto;padding:3px}
label{font-size:14px;color:var(--teal);font-weight:bold}
input,button{font:inherit;color:inherit}input{width:100%;border:1px solid #a6bcb6;background:white;border-radius:7px;padding:6px 10px;margin:5px 0 12px}
nav{display:grid;gap:2px}
button{border:none;cursor:pointer;background:transparent;color:var(--muted);border-radius:6px;padding:4px 10px;text-align:left;display:flex;align-items:center;justify-content:space-between}
small{font-size:13px;font-variant-numeric:tabular-nums}
button:hover{background:#e6eeea}button[aria-pressed=true]{background:#d2e8df;color:#074f44;font-weight:700}
:focus-visible{outline:3px solid #aa653b;outline-offset:1px}
.hint{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;padding-bottom:16px;border-bottom:1px solid var(--line);color:var(--muted);font-size:14px}
#shown{font-weight:600;color:var(--teal)}
section{margin:17px 0 36px}h2{font-size:26px}section>p{color:var(--muted);font-size:15px;margin-bottom:13px}
article{border:1px solid var(--line);border-radius:12px;margin:0 0 15px;background:#fff;display:grid;grid-template-columns:42px minmax(0,1fr);gap:15px;padding:22px 26px 20px 21px}
.number{font:italic 26px/1.15 Georgia,serif;color:var(--teal)}.when{font-size:14px;color:var(--teal)}
h3{font-size:19px;margin:5px 0 14px;font-weight:650;line-height:1.65}
dl{display:grid;grid-template-columns:5em minmax(0,1fr);row-gap:5px}
dt{font-size:14px;color:var(--muted);line-height:2}dd{margin:0}
details{margin-top:16px;padding-top:12px;border-top:1px dashed var(--line);font-size:14px}
summary{cursor:pointer;color:var(--teal)}ol{padding-left:20px;margin-bottom:0}
li{margin-top:13px;overflow-wrap:anywhere}li span{display:inline-block;color:var(--muted);padding-left:10px}
a{color:#135d65;text-decoration-thickness:1px;text-underline-offset:3px}
footer{color:var(--muted);font-size:13px} [hidden]{display:none!important}
@media(max-width:760px){main{display:block;padding:18px 0}aside{position:static;max-height:none;margin-bottom:16px}
nav{display:flex;flex-wrap:wrap;gap:3px}button{font-size:14px;gap:6px;background:#edf2ef}article{padding:16px;gap:8px;grid-template-columns:29px minmax(0,1fr)}
.number{font-size:21px}.wrap{padding:20px 0}h3{font-size:17px}dl{display:block}dt{margin-top:8px}dd{font-size:15px}}
@media print{aside{display:none}main{display:block}article{break-inside:avoid}details:not([open]){display:none}header{background:white;color:var(--ink)}header p,header b,.kicker{color:var(--ink)}}
</style></head>
<body><header><div class="wrap">
<div class="kicker">本机文献库　 /　 原创研究论文　 ·　 @@DATE@@</div>
<h1>一段话，放在这里合适吗？</h1>
<p>本地程序分析了 <b>@@PAPERS@@</b> 篇具有可用片段的论文。Codex 精读其中的代表性段落，当前 <b>@@COUNT@@</b> 条写作经验可追溯到 <b>@@CITED@@</b> 篇原文。先看适用条件和例外，再决定是否采用。</p>
</div></header>
<main><aside><label for="query">查找写作经验</label>
<input type="search" id="query" placeholder="如  机理、图表、偏差">
<nav aria-label="按写作任务筛选"><button type="button" data-key="all" aria-pressed="true">全部任务 <small>@@COUNT@@</small></button>@@FILTERS@@</nav>
</aside>
<div><div class="hint"><span id="shown" aria-live="polite">显示 @@COUNT@@ 条经验</span>
<span>点击卡片底部可核对本机原文。范文不构成当前研究的事实依据。</span></div>
<div id="chapters">@@CHAPTERS@@</div>
<footer>写作指导版本 @@VERSION@@ · 仅在本机使用。页码按 PDF 顺序标记。若浏览器未定位到原页，请按标注页码核对。</footer></div>
</main>
<script>
const buttons=[...document.querySelectorAll('button')],query=document.querySelector('input');
let active='all';
function apply(){
 let n=0;
 const term=query.value.trim().toLowerCase();
 document.querySelectorAll('section').forEach(s=>{
  let matches=0;
  s.querySelectorAll('article').forEach(a=>{
   const text=(s.querySelector('h2').textContent+' '+a.textContent).toLowerCase();
   a.hidden=(active!=='all'&&active!==s.id)||!text.includes(term);
   if(!a.hidden) matches++;
  });
  s.hidden=matches===0;
  n+=matches;
 });
 document.getElementById('shown').textContent=n?'显示 '+n+' 条经验':'此范围没有匹配项，请换个词或选择全部任务。';
}
buttons.forEach(b=>b.addEventListener('click',()=>{
 active=b.dataset.key;
 buttons.forEach(t=>t.setAttribute('aria-pressed',String(t===b)));
 apply();
 if(window.scrollY>document.querySelector('header').offsetHeight)
    document.querySelector('.hint').scrollIntoView({block:'start'});
}));
query.addEventListener('input',apply);
</script></body></html>"""


if __name__ == "__main__":
    print(export())
