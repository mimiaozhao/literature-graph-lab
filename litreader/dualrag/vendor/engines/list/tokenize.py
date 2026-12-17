"""中英混排轻量分词器:拉丁词/数字串整体成词,CJK 取单字+二元组。

BM25 稀疏检索对中文没有自带分词,此处不引入 jieba 等重依赖,
用"字符二元组"近似短语匹配,配合 BGE 稠密向量互补召回(计划 C4 混合检索)。
"""
from __future__ import annotations

import re

_LATIN_RE = re.compile(r"[a-z0-9][a-z0-9_\-\.\+]{0,63}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def tokenize(text: str) -> list[str]:
    """返回小写化 token 列表:拉丁词/数字串 + CJK 单字 + CJK 二元组。"""
    tokens: list[str] = []
    for m in _LATIN_RE.finditer(text.lower()):
        tokens.append(m.group(0))
    cjk = _CJK_RE.findall(text)
    tokens.extend(cjk)
    for i in range(len(cjk) - 1):
        tokens.append(cjk[i] + cjk[i + 1])
    return tokens
