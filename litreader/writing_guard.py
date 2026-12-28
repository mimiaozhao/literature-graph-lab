"""Deterministic manuscript invariants. No model verdict can waive them."""
from collections import Counter
import re
import unicodedata

CLOSED = re.compile(r'''[。！？!?.][”’」』）)\]】"']*$''')
DANGLING = re.compile(r"(?:性能应|结果适用|变化的制|但仍需|应当|以及|取决于|分别为|包括了|因此|为此|由此可见|"
                      r"研究表明|有助于|基于|表明了|可以通过|仍有待|其主要|受到|受制于|从而|与其|"
                      r"(?<![A-Za-z])(?:and|the|because|which|with|of|can|should|would))"
                      r"[。！？!?.]$",re.I)
INTERNAL = re.compile(r"\{\{[^{}\n]{1,80}\}\}|(?:pdf_)?evidence_[a-f0-9]{6,}|\[(?:主证据|依赖段落|待填入)\]|"
                      r"(?<![A-Za-z0-9_])P[0-9]{4}(?![A-Za-z0-9_])|(?:引文|证据|来源)[ 编号：:#]*E\d+",re.I)
FORMULA = re.compile(r"\$[^$\n]+\$|\\\(.+?\\\)|\\\[.+?\\\]|[A-Za-zα-ωΑ-Ω][A-Za-zα-ωΑ-Ω0-9_]*\s*=\s*[^\s，。；;、]+")
NUMBER = re.compile(r"(?:[<>≤≥≈~±=]\s*)?[+\-−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][+\-]?\d+)?"
                    r"(?:\s*(?:×\s*10\s*\^?\s*[+\-]?\d+))?"
                    r"(?:\s*(?:%|‰|°[CF]?|微米|毫米|厘米|纳米|千帕|兆帕|吉帕|千牛|毫秒|秒钟?|分钟|小时|摄氏度|[TGMkmunμ]?(?:Pa|Hz|N|J|W|V|A|K|m|g|s)(?:[./·][A-Za-zμ]+)?"
                    r"(?:\^?[-−]?\d+)?(?![A-Za-z])|min(?![A-Za-z])|h(?![A-Za-z])|组|次|倍|个|年|天|层|维))?")
LIMITERS = re.compile(r"未能|尚未|不能|不宜|无法|并非|不得|不超过|不低于|不高于|未|无|仅|可能|推测|假设|拟|计划|"
                      r"显著|导致|证明|必然|首次|完全|高于|低于|大于|小于|至多|至少|"
                      r"\b(?:not|never|no|without|only|may|might|could|cannot|first|significant|prove[sd]?|causes?)\b",re.I)
TECH = re.compile(r"(?<![A-Za-z])[A-Z][A-Z0-9]{1,}(?:[-/][A-Z0-9]+)*(?![A-Za-z])")
WIRE_GROUP=re.compile(r"[（(\[]\s*(E[1-9]\d*(?:\s*[,，、;；]\s*E[1-9]\d*)+)\s*[）)\]](?=\s*(?:[。！？.!?]|$))")
SAMPLE_LABEL=re.compile(r"(?:试件|试样|样品|组别|分组|编号|样本|构型|试验组|单元|模型|代号|标号|公式|方程|模式|材料|图|表|"
                        r"\b(?:specimens?|samples?|groups?|equations?|models?))\s*$",re.I)


def wire_groups(text):
    for match in WIRE_GROUP.finditer(text):
        if not SAMPLE_LABEL.search(text[:match.start()]):yield match


def remove_bound_labels(text,refs,aliases):
    """Strip redundant wire citations only for an exact, already-bound selector set."""
    expected={aliases[r] for r in refs if r in aliases}
    for match in reversed(list(wire_groups(text))):
        tags=re.findall(r'E[1-9]\d*',match[1])
        if set(tags)!=expected or len(set(tags))!=len(tags) or len(expected)!=len(set(refs)):
            raise ValueError('正文中的证据序号和已绑定原文不匹配，请只通过 refs 引用')
        text=text[:match.start()].rstrip()+text[match.end():]
    return text
ATTRIBUTION = re.compile(r"摘要|讨论部分|结论部分|转述|二手|评论|推断|据报道|实测|数值模拟|有限元|仿真|团队前期|拟开展|"
                         r"\b(?:abstract|discussion|commentary|secondary|simulation[s]?|experimental|proposed)\b",re.I)
LIMITED_SOURCE = re.compile(r"(?:所给|所引|现有|当前|上述|所提供)?(?:材料|引文|证据|片段|摘录|此处|段落|节选)"
                            r".{0,12}?(?:未|无法|不(?:足|能)|缺少|没有|尚无)|"
                            r"\b(?:excerpts?|snippets?|quotations?|extracts?)\b.{0,24}?\b(?:not|no|lack|insufficient)\b",re.I)
PAIRS = {'(':')','【':'】','[':']','“':'”','「':'」','『':'』'}


def integrity(text, *, continuous=True):
    """Continuous prose only. Headings, tables, equations and references are separate fields."""
    text=text.strip()
    problems=[]
    if not text:return ['正文为空']
    if re.search(r'[\ufffd\ufffe\uffff\x00-\x08\x0b\x0c\x0e-\x1f]|\u951f\u65a4\u62f7|(?:Ã.|Â.|æ.|ç.|å.){3,}',text):
        problems.append('疑似乱码或不可见控制字符，请核对原句和编码')
    if re.search(r'([，、。：；])\1|[，、；][。！？]|。[，、；]|([的了与及而在将把为])\2\2',text):
        problems.append('疑似重复标点或连续错字，请检查正文')
    if continuous and (not CLOSED.search(text) or DANGLING.search(text)):
        problems.append('段尾疑似截断，请对照原文恢复完整句子，不能只补标点')
    if INTERNAL.search(text) or any(wire_groups(text)):problems.append('正文遗留内部标记或模板占位符')
    clean=re.sub(r"[\[(]\s*[+-]?(?:\d+(?:\.\d+)?|∞)\s*,\s*[+-]?(?:\d+(?:\.\d+)?|∞)\s*[\])]","",unicodedata.normalize('NFKC',text))
    stack=[]
    for ch in clean:
        if ch in PAIRS:stack.append(PAIRS[ch])
        elif ch in PAIRS.values() and (not stack or stack.pop()!=ch):
            problems.append('引号或括号不配对');break
    if stack and '引号或括号不配对' not in problems:problems.append('引号或括号不配对')
    return problems


def require_complete(text):
    problems=integrity(text)
    if problems:
        raise ValueError('PROSE_INCOMPLETE: '+ '，'.join(problems)+'。原段末尾 '+repr(text[-75:]))


def protected(text, terms=(), *, strict=True):
    value=unicodedata.normalize('NFKC',text).replace('−','-')
    patterns=[NUMBER,FORMULA]
    if strict:patterns.extend([LIMITERS,TECH,ATTRIBUTION])
    return [tuple(re.sub(r'\s+','',m.group()) for m in pattern.finditer(value)) for pattern in patterns]+[
        Counter({t:text.count(t) for t in terms if t and t in text})]


def check_change(before, after, terms=(), *, strict=True):
    require_complete(after)
    if strict:
        # Preserve the direction of comparisons and loading, not a single
        # translation. Equivalent wordings may still need independent review.
        if change_directions(before)!=change_directions(after):
            raise ValueError('PROTECTED_CONTENT_CHANGED: 请保留加载方向和增减关系')
    a,b=protected(before,terms,strict=strict),protected(after,terms,strict=strict)
    if a!=b:
        names=['数值或单位','公式']+(['条件或判断','英文缩写','信息来源与归属'] if strict else [])+['术语']
        changed=[k for k,old,new in zip(names,a,b) if old!=new]
        raise ValueError("PROTECTED_CONTENT_CHANGED: 请按原有顺序保留"+'、'.join(changed))
    if strict and len(LIMITED_SOURCE.findall(before))!=len(LIMITED_SOURCE.findall(after)):
        raise ValueError('PROTECTED_CONTENT_CHANGED: 请保留原文范围，摘录缺少信息不能推断整篇研究缺少信息')


_DIRECTIONS=re.compile(r'(?P<increasing>上升|增大|提高|增加|升高)|(?P<decreasing>下降|降低|减小|减少)'
                       r'|(?P<tension>拉伸|受拉)|(?P<compression>压缩|受压)'
                       r'|(?P<earlier>早于|提前)|(?P<later>晚于|滞后|推迟)')


def change_directions(text):
    return [m.lastgroup for m in _DIRECTIONS.finditer(text)]


def blockers(chapters):
    issues=[]
    for i,c in enumerate(chapters,1):
        for j,p in enumerate(c.get("paragraphs",[]),1):
            text=p['text'] if isinstance(p,dict) else ''.join(x["text"] for x in p)
            for problem in integrity(text):
                issues.append({"section":i,"paragraph":j,"reason":problem,"ending":text[-58:]})
    return issues
