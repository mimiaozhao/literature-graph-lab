"""Context-sensitive checks for original research, sharing the reader's invariants.

Deterministic checks can veto an edit, but cannot certify scientific meaning.
The writing model compares the text to the author's materials in a separate pass.
Only unresolved decisions are shown to the author.
"""
from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
import re
import secrets
import time
import unicodedata

from litreader import language_audit as audit, review_style, writing_guard as guard
from . import digest
from .analysis import TOPICS
from .guide import BRIEF, EVIDENCE, PLACEMENT

CITATION = re.compile(r"\[(?:\s*\d+(?:[-–,，、 ]+\d+)*)\s*\]|\\(?:cite|ref|eqref|label)\w*\{[^}\n]+\}|"
                      r"\[[^\]]*?@[^\]\n]+\]|(?:图|式|表)\s*[（(]?[A-Za-z]?\d+(?:[.\-]\d+)*[)）]?(?:\([A-Za-z]\))?")
SYMBOL = re.compile(r"(?<![A-Za-z])[A-Z](?:[A-Za-z0-9_-]+)?(?![A-Za-z])|[α-ωΑ-Ω]|"
                    r"(?<!\w)[a-z]_[a-z0-9]+|\\[A-Za-z]+")
MATH = re.compile(r"\$\$.*?\$\$|\\\[.*?\\\]|\\begin\{(?:align|equation)\*?\}.*?\\end\{(?:align|equation)\*?\}", re.S)
MODE = re.compile(r"试验|实验|仿真|模拟|理论|测量|实测|预测|假定|拟合|估算|观测|统计显著|显著性")
RELATION = re.compile(
    r"(?P<up>提高|增加|上升|升高|增长|增大|增强|上移|增至|上调|高出|高于|大于|超过|高(?=[约近了\s\d]))"
    r"|(?P<down>降低|减小|减少|下降|减弱|下移|降至|下调|低于|小于|低(?=[约近了\s\d]))"
    r"|(?P<equal>等于|持平|不变)|(?P<early>早于|先于|提前)|(?P<late>迟于|晚于|滞后)"
    r"|(?P<positive>正相关)|(?P<negative>负相关)|(?P<tension>拉伸|受拉)|(?P<compression>压缩|受压)")
OBJECTIVE = re.compile(r"(?:旨在|以期|为了?|目标(?:是|在于|为)|目的(?:是|在于)|以)\s*(?:进一步)?$")
CAUSAL = re.compile(r"证明|必然|归因于|导致|证实|引起|源于|起因于|原因(?:是|在于)|造成|得益于|"
                    r"解释了|决定了|直接引发|揭示了|由[^。！？；，]{1,30}所致")
HEDGE = re.compile(r"可能|推测|或许|倾向于|有待|尚需|似乎|提示|不排除|猜测|尚不能|不能|无法|假设|未证实")
POLARITY = re.compile(r"没有|尚未|未见|不再|并非|非线性|未能|始终|往往|通常|总是|至少|仅|约|近似|"
                      r"不(?!但|过|妨|难|仅)|所有|均|禁止|缺乏|否定")
PRIOR = re.compile(r"首(?:次|创)|从未|填补.{0,10}空白|国际领先|尚无(?:任何)?(?:研究|报道|工作)|世界第一")
SUMMARY = re.compile(r"重要.{0,6}(?:指导|意义|价值|启示)|广阔的应用|优异|有效性|充分证明|"
                     r"提供.{0,12}(?:依据|参考|思路|支撑)|具有.{0,10}潜力|可为.{1,26}提供")
GUIDES = re.compile(r"值得注意的是|不难发现|显而易见|众所周知|不可忽视的是")
COMPARE = re.compile(r"提高了?|下降了?|增加了?|降低了?|减少了?|上升了?|增大了?|减小了?|高出|低于|高于|优于")
BASIS = re.compile(r"相比|相较|对照|基准|相对于|较[^\s，。；]{1,12}|从.{1,25}(?:升|至|降)|"
                   r"较之|分别|由.{1,20}(?:增|升|减|降|变)|比.{1,12}(?:提高|下降|增加|减少|降低)|另一组")
CONDITION = re.compile(r"在.{1,25}下|当.{1,35}时|相同|保持|相等|等质量|等密度|条件|工况|范围")
INTRODUCE = re.compile(r"图\s*\d|表\s*\d|结果|试验|测得|仿真|图中|样品|组别|载荷|应变|实测|曲线|对照")
UNFINISHED = re.compile(r"待(?:核实|补充|填写|确定|引用)|TODO|待定|待填|[【\[]此处|XX(?:%|[，。])|\?{3,}|^占位")
COMMENTARY = re.compile(r"^(?:\*\*)?(?:以下是|下面是|这是)?(?:润色后的版本|修改建议|修改说明|审查记录|英译参考|英译提示|中英术语对照|写作指导|审核意见)[：:＊*\s]*$")
LEVELS = ("repair", "author", "review", "retain")
METRIC = re.compile(
    r"(?P<sea>比吸能|单位质量(?:所)?吸(?:收的?)?能量?|单位质量能量吸收量?|质量比吸能)|"
    r"(?P<energy>吸能量?|吸收(?:的)?能量|能量吸收量?|耗能量?)|"
    r"(?P<peak>初始峰值(?:力|载荷|荷载)|峰值(?:力|载荷|荷载)|最大(?:力|载荷|荷载))|"
    r"(?P<average>平均(?:力|载荷|荷载))|(?P<velocity>压缩速率|加载速率|加载速度)|"
    r"(?P<stress>应力)|(?P<strain>应变)|(?P<mass>质量)|(?P<density>密度)|"
    r"(?P<deflection>位移)|(?P<temperature>温度)|(?P<elastic>弹性模量|杨氏模量)|"
    r"(?P<strength>强度)|(?P<stiffness>刚度)|(?P<error>误差)|(?P<time>时间)|"
    r"(?P<accuracy>准确率|正确率)|(?P<recall>召回率)|(?P<precision>精确率|查准率)")


def normalize(s):
    return unicodedata.normalize("NFKC", s).replace("−", "-").replace("–", "-").replace("％", "%")


def _matches(rx, s):
    return [re.sub(r"\s+", "", m.group()) for m in rx.finditer(s)]


def _quantities(s):
    # Separate numerals from citations and formula numbers; no tolerance rounding.
    text = CITATION.sub("", normalize(s))
    return _matches(guard.NUMBER, text)


def _directions(text):
    found = []
    for match in RELATION.finditer(text):
        left = text[max(0, match.start() - 18):match.start()]
        right = text[match.end():match.end()+20]
        if (match.group() in {"提高", "增加", "降低", "减小"} and OBJECTIVE.search(left)
                and not re.match(r"[了至约\d\s]", right)):
            # “设计目标是提高吸能量” is a goal, not a measured increase.
            continue
        found.append(match.lastgroup)
    return found


def _bindings(text, terms):
    """Bind unambiguous adjacent metric names and signs to each displayed value.

    A missed match leaves the semantic decision to the writer. A number alone
    does not identify a result; compare only fields known on both sides.
    """
    text = CITATION.sub(" ", normalize(text))
    extra = [normalize(s) for s in terms if len(s) > 1]
    by_value = {}
    for m in guard.NUMBER.finditer(text):
        token = re.sub(r"\s+", "", m.group())
        left = re.split(r"[，,。；;！？\n]", text[max(0,m.start()-60):m.start()])[-1]
        labels = list(METRIC.finditer(left))
        pos, field = (labels[-1].end(), labels[-1].lastgroup) if labels else (-1, None)
        for term in extra:
            p = left.rfind(term)
            if p >= 0 and p + len(term) >= pos:
                pos, field = p + len(term), term
        signs = [s for s in _directions(left + token) if s in {"up", "down", "equal"}]
        sign = signs[-1] if signs else None
        by_value.setdefault(token, []).append((field,sign))
    return by_value


def conflicts(before, after, terms=()):
    a, b = _bindings(before, terms), _bindings(after, terms)
    mismatches = set()
    for value in set(a) & set(b):
        if len(a[value]) != 1 or len(b[value]) != 1:
            continue
        for i, reason in enumerate(("指标归属", "变化方向")):
            x, y = a[value][0][i], b[value][0][i]
            if x and y and x != y:
                mismatches.add(reason)
    return sorted(mismatches)


def revision_differences(before, after, terms=()):
    """Conservative invariants; any difference goes to the author, never auto-adopt."""
    a, b = normalize(before), normalize(after)
    changes = []
    if _directions(a) != _directions(b):
        changes.append("方向或先后次序")
    for label, rx in (
            ("数值和单位", guard.NUMBER), ("公式", guard.FORMULA), ("独立公式", MATH),
            ("引用或图表标识", CITATION), ("符号或比较对象", SYMBOL), ("信息来源", guard.ATTRIBUTION),
            ("证据类型", MODE), ("因果关系", CAUSAL), ("推测强度", HEDGE),
            ("限定条件", guard.LIMITERS), ("否定或范围", POLARITY)):
        if _matches(rx, a) != _matches(rx, b):
            changes.append(label)
    if any(a.count(normalize(t)) != b.count(normalize(t)) for t in terms):
        changes.append("受保护术语")
    if guard.LIMITED_SOURCE.findall(a) != guard.LIMITED_SOURCE.findall(b):
        changes.append("材料的适用范围")
    if len(before.splitlines()) != len(after.splitlines()):
        changes.append("段落结构")
    changes.extend(conflicts(before,after,terms))
    return changes


def _sentences(text):
    return [text[i:j] for i, j in review_style.sentence_spans(text)]


def _supporting(context):
    return bool(INTRODUCE.search(context) and (guard.NUMBER.search(context) or
                                               re.search("发现|发生|显示|观察到|吻合|验证|对比|一致", context)))


def inspect_text(text, section, *, position="standalone", evidence="unknown",
                 previous="", following="", source_facts="", terms=()):
    if section not in TOPICS or position not in PLACEMENT or evidence not in EVIDENCE:
        raise ValueError("unknown_writing_context")
    if not isinstance(text, str) or not text.strip() or len(text) > 30000:
        raise ValueError("请按段或小节复核，每次正文需为 1 到 30000 字符。")
    if len(terms) > 200 or any(not isinstance(t, str) or not 1 <= len(t) <= 120 for t in terms):
        raise ValueError("invalid_terms")
    if any(len(t) > 30000 for t in (previous, following, source_facts)):
        raise ValueError("context_too_long")
    notes, seen, paragraphs = [], set(), []

    def add(level, code, idx, reason, quote=""):
        if (idx, code) in seen:
            return
        seen.add((idx, code))
        notes.append({"level": level, "code": code, "line": idx, "reason": reason, "excerpt": quote[:90]})

    math_block = False
    reference_section = False
    for idx, raw in enumerate(text.splitlines(), 1):
        body = raw.strip()
        if not body:
            continue
        if body == "$$":
            math_block = not math_block
            continue
        if body.startswith(("$$", "\\[", "\\begin{equation", "\\begin{align")):
            math_block = True
        if math_block:
            if body.endswith(("$$", "\\]")) or "\\end{" in body:
                math_block = False
            continue
        if re.fullmatch(r"(?:#+\s*)?(?:参考文献|References)\s*",body, re.I):
            reference_section = True
            continue
        if reference_section:
            if not body.startswith("#"):
                continue
            reference_section = False
        heading = body.startswith("#") or section == "title"
        if COMMENTARY.match(body.lstrip("# ")):
            add("repair","editor_comment",idx,"请将审查、翻译或改稿说明移出中文正文。",body)
        if not re.search(r"[\u3400-\u9fff]", body) and len(re.findall(r"\b[A-Za-z]{2,}\b",body)) >= 7:
            add("repair","not_chinese",idx,"此段疑为整段英文。请按中文初稿要求核对，保留必要的术语、公式和引文。",body)
        if UNFINISHED.search(body):
            add("repair", "placeholder", idx, "有缺项或占位符。需补充依据，不能猜填。", body)
        continuous = (not heading and section != "caption" and not body.startswith(("|", "!", ">"))
                      and not body.endswith(("：", ":")) and not re.match(r"^(?:图|表)\s*\d+\s+", body))
        for warning in guard.integrity(body, continuous=continuous):
            add("repair", "integrity", idx, warning, body[-60:])
        if heading:
            if PRIOR.search(body) and evidence != "supported":
                add("author","novelty",idx,"标题中的首创论断需文献和作者核实。",body)
            if CAUSAL.search(body) and evidence in {"observation","hypothesis"} and not HEDGE.search(body):
                add("author","causal_strength",idx,"标题的因果判断超过当前证据。",body)
            continue
        if body.startswith(("|", "!", ">")):
            continue
        p = audit.Paragraph(1, idx, body)
        paragraphs.append(p)
        context = previous + "\n" + "\n".join(t.text for t in paragraphs[:-1])
        if source_facts:
            issues = conflicts(source_facts, body, terms)
            if issues:
                add("author", "value_binding", idx, "同一数值可能对应不同的" + "、".join(issues) + "。请核对原始材料。", body)
            known = set(_quantities(source_facts + "\n" + previous))
            extra = [v for v in _quantities(body) if v not in known]
            if extra:
                add("author", "new_number", idx, "作者所列依据中未找到以下量值，先核对口径、单位和来源。", "、".join(dict.fromkeys(extra)))
            refs = set(_matches(CITATION, normalize(source_facts + previous)))
            new_refs = set(_matches(CITATION, normalize(body))) - refs
            if new_refs:
                add("author", "new_reference", idx, "标识未在本次所列材料中出现，需核对来源。", "、".join(sorted(new_refs)))
        for sentence in _sentences(body):
            support = _supporting(context) or evidence == "supported"
            if CAUSAL.search(sentence) and not HEDGE.search(sentence):
                if evidence in {"observation", "hypothesis"}:
                    add("author", "causal_strength", idx, "已有材料仅属观察或假设。归因需要独立依据，请作者确认。", sentence)
                elif evidence != "supported":
                    add("review", "causal_check", idx, "对照该句的归因与实际验证材料，区分本文推测、观测和文献结论。", sentence)
            if PRIOR.search(sentence):
                add("author" if evidence != "supported" else "review", "novelty", idx,
                    "确认首创或领域空白的文献覆盖与适用范围。", sentence)
            if SUMMARY.search(sentence):
                if support and (position in ("closing", "transition") or section in ("discussion", "conclusion")):
                    add("retain", "grounded_summary", idx, "此处可概括前文支持的意义或取舍。若有独立作用，保留原句。", sentence)
                else:
                    add("review", "summary_context", idx,
                        "这是首次报告还是承接前文？首次报告核对基准和依据，已有论证时允许概括。", sentence)
            if COMPARE.search(sentence) and re.search(r"[%％]|倍", sentence) and not BASIS.search(context[-640:] + sentence):
                add("review", "comparison_basis", idx, "核对变化的基准、比较对象和工况。若前文已给出，无须机械重述。", sentence)
            if GUIDES.search(sentence):
                add("review", "emphasis", idx, "此处是否有反常、转折或确需强调的发现？有则可以保留强调语。", sentence)
            context += sentence
    if math_block:
        add("repair", "incomplete_formula", len(text.splitlines()), "独立公式没有闭合。")
    if paragraphs and section != "caption":
        for f in audit.scan(paragraphs):
            if f["rule"] not in ("voice", "frame", "internal"):
                continue
            span = f["spans"][0]
            add("repair" if f["rule"] == "internal" else "review", f["rule"], span["paragraph"],
                "检查正文是否残留内部标识、写作过程口吻或连续相同的段落开头。", span["quote"])
        for f in [*review_style.lexical_hints(paragraphs, set()),
                  *audit.repeated_language(paragraphs, set(), by_quantity=True)]:
            rule, span = f["rule"], f["spans"][0]
            if rule == "catalogue" and section not in {"gap", "introduction", "discussion"}:
                continue
            if rule == "coda" and (span["paragraph"], "grounded_summary") in seen:
                continue
            add("review", rule, span["paragraph"], audit.OPTIONAL[rule][0], span["quote"])
        for p in paragraphs:
            for code in ("syntax", "copy", "scope", "stock", "abstract"):
                match = audit.OPTION_RULES[code].search(p.text)
                if match:
                    add("review", code, p.number, audit.OPTIONAL[code][0], match.group())
    notes.sort(key=lambda v: (LEVELS.index(v["level"]), v["line"]))
    if following and paragraphs:
        last = _sentences(paragraphs[-1].text)
        if last and len(last[-1]) > 15 and following.strip().startswith(last[-1]):
            add("review", "handoff", paragraphs[-1].number, "段末与下一段起句相同，核对是否有独立的承接作用。", last[-1])
    return {"counts": dict(Counter(i["level"] for i in notes)), "findings": notes[:30],
            "truncated": len(notes) > 30, "review_question": BRIEF[section][2],
            "check_source": "已与给定量值和标识作字面比对，仍需核对对象、条件和归因。" if source_facts
                            else "未提供可比对的事实清单，需由当前对话核对原始材料。",
            "scope": "线索供语境判断，不因命中自动删句。用当前研究材料核实科学含义。"}


@dataclass
class Draft:
    text: str
    section: str
    options: dict
    edition: str
    limit: int
    history: tuple
    report: dict
    created: float


class Sessions:
    """In-memory review passes bound to one MCP process. Never log manuscript text."""
    def __init__(self):
        self.pending = OrderedDict()

    def _expire(self):
        while self.pending and (len(self.pending) > 18 or
                                time.monotonic() - next(iter(self.pending.values())).created > 1800):
            self.pending.popitem(last=False)

    def begin(self, text, section, edition, limit, *, history=(), **options):
        report = inspect_text(text, section, **options)
        token = secrets.token_hex(12)
        self.pending[token] = Draft(text, section, options, edition, limit, history, report, time.monotonic())
        self._expire()
        return {**report, "review_id": token, "edition": edition, "rounds_left": limit - len(history),
                "next": "先对照材料和前后文核对本稿，再用 resolve_review 选择保留、润色或请作者判断。"}

    def resolve(self, token, action, meaning, replacement=""):
        self._expire()
        item = self.pending.get(token)
        if not item:
            raise ValueError("复核已结束或失效，请按当前文本重新检查。")
        if action not in {"keep", "polish", "ask_author"} or meaning not in {"preserved", "uncertain", "changed"}:
            raise ValueError("invalid_review_vote")
        if action == "polish" and not replacement.strip():
            raise ValueError("缺少改写后的完整段落。")
        if action != "polish" and replacement:
            raise ValueError("只有润色时才传入替换稿。")
        result = {"edition": item.edition, "rounds_used": len(item.history),
                  "applied": False, "deliverable": False}

        def stop(status, reason):
            self.pending.pop(token, None)
            if status == "accepted":
                result.update(deliverable=True, accepted_digest=digest(item.text.strip()))
            else:
                result["next"] = "不可交付这版正文。草稿自行引入的无依据说法应撤回，按原始材料更正并重新核验。有实质分歧再询问作者。"
            return {**result, "status": status, "reason": reason}

        def reject(reason):
            # A failed proposal must not invalidate the last verified draft.
            # Consume an attempt to bound autonomous retries. 'keep' remains
            # available when the original is independently defensible.
            item.history = (*item.history, digest(replacement))
            return {**result, "review_id": token, "status": "ask_author",
                    "rounds_used": len(item.history), "rounds_left": item.limit - len(item.history),
                    "retained_original": True, "reason": reason,
                    "next": "未采用候选改写。原意可靠时可沿用此标识选 keep；有实质性分歧时请作者确认。"}

        if item.report["counts"].get("author"):
            result["unresolved"] = [v for v in item.report["findings"] if v["level"] == "author"]
            return stop("ask_author", "以下量值、来源或论断尚未核实。请撤掉模型自行补充的内容。")
        if meaning != "preserved" or action == "ask_author":
            return stop("ask_author", "向作者核实可能改变判断的依据或选项。")
        if item.report.get("truncated"):
            return stop("split_required", "线索太多，请按自然段拆开复核。")
        if action == "keep" or replacement == item.text:
            if item.report["counts"].get("repair"):
                return stop("needs_repair", "正文有残缺或占位符，先处理后再交稿。")
            return stop("accepted", "保留当前版本，按已有语境交付中文正文。")
        if len(item.history) >= item.limit or digest(replacement) in item.history:
            return {**result, "status": "limit", "review_id": token, "retained_original": True,
                    "reason": "已达上限或改法反复。停止改写。复核当前稿后用同一标识选 keep 或 ask_author。"}
        changes = revision_differences(item.text, replacement, item.options.get("terms", ()))
        if changes:
            return reject("改写触及受保护内容，未采用。请核对" + "、".join(changes))
        trial = self.begin(replacement, item.section, item.edition, item.limit,
                           history=(*item.history, digest(item.text)), **item.options)
        if trial["counts"].get("author") or trial["counts"].get("repair"):
            self.pending.pop(trial["review_id"], None)
            return reject("候选改写未通过复核，保留上一版并处理未确定的内容。")
        self.pending.pop(token)
        return {**result, **trial, "applied": True, "status": "recheck", "rounds_used":len(item.history)+1}


def release_checks(manifest):
    """Cheap local safety and compatibility checks before switching the live pointer."""
    phrase = "该结果为结构设计提供了重要的理论指导。"
    early = inspect_text(phrase, "results", evidence="observation", position="opening")
    late = inspect_text(phrase, "discussion", evidence="supported", position="closing",
                        previous="两组试验均显示，峰值力随壁厚增加。")
    test = "结构A的峰值力下降了8%，这可能与局部屈曲有关[2]。"
    session = Sessions()
    candidate = session.begin("A组吸能量高25%。", "results", "base", 2, source_facts="A组吸能量高18%。")
    blocked = session.resolve(candidate["review_id"], "keep", "preserved")
    return {"preserve_meaning": all(revision_differences(test, test.replace(a, b)) for a, b in
                                   (("8%", "9%"), ("[2]", "[3]"), ("可能", ""), ("下降", "上升"))),
            "stop_unsupported_draft": blocked["status"] == "ask_author" and not blocked["deliverable"],
            "metric": "指标归属" in revision_differences("吸能量高18%，峰值力高25%。", "峰值力高18%，吸能量高25%。"),
            "placement": any(f["code"] == "summary_context" for f in early["findings"])
                         and any(f["code"] == "grounded_summary" for f in late["findings"]),
            "scope": all(topic in BRIEF for topic in manifest["topics"]),
            "no_private_fields": all(set(rule) == {"situation", "practice", "exception", "review", "english_habit",
                                                    "weight", "support", "record", "examples"}
                                     for group in manifest["topics"].values() for rule in group)}
