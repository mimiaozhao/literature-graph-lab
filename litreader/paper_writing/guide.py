"""Section-dependent guidance for the conversational writer. Never opens a paper."""
from __future__ import annotations

import re
from . import settings
from .analysis import TOPICS
from .editions import read_edition
from .preferences import read as read_preferences

# Foundation from the author's specification; separate from corpus-derived evidence.
BRIEF = {
    "narrative": (
        "从最想让读者相信的一项判断倒推所需证据，再按读者理解它的顺序编排各节。只在证据支持时提出创新性。",
        "本研究解决的具体困难是什么？哪项结果最能改变已有判断？",
        "标明各节交给下一节什么结论。核对摘要、引言末段、核心图表和结论能否相互对应。"),
    "title": (
        "用研究对象和可识别的贡献限定题名。材料、方法、条件只有在区分研究时才进入标题。",
        "读者最需要从题名认出研究对象、方法还是发现？",
        "题名的范围不能宽于研究范围。删去无依据的首创、最优和普适评价。"),
    "abstract": (
        "在有限篇幅中保留问题、切入点、关键证据和受限的回答。用结果支撑意义，不把摘要写成目录。",
        "哪一项结果值得读者只读摘要也能记住？",
        "核对每一项结果、条件和范围能在正文找到对应依据。避免引入只出现一次且无必要的缩写。"),
    "introduction": (
        "按研究问题组织前人工作，保留代表性证据和真正影响判断的分歧。引出本文所处理的具体缺口。",
        "已有工作在哪个条件下仍无法回答当前问题？",
        "区分前人已证实的结果、本文对不足的判断和本文将要做的工作。文献不足以证明空白时收窄说法。"),
    "gap": (
        "先说清已有工作做到哪里，再说明限制如何影响问题的解答，最后引出本文的选择。",
        "这里的缺口是缺少验证、适用条件受限，还是不同解释尚难区分？",
        "未在给定文献中找到与领域内从未有人研究过，不能互换。"),
    "theory": (
        "建立对象、尺度和假设，再按推导依赖顺序给出关系。每次省略中间步骤时，保留读者重建推导所需的信息。",
        "这个关系在哪些近似或边界条件下才成立？",
        "核对符号、方向、量纲、等号与近似号。公式后的定义和适用条件有信息价值，不因重复符号而删除。"),
    "methods": (
        "围绕可复现性和比较公平性交代对象、参数来源、工况、边界、指标定义与验证。区分实测、输入、标定和预测。",
        "哪个选择最有可能改变比较结论？其他组保持了哪些条件不变？",
        "不补造试样数量、网格、设备、材料参数和统计方法。核对单位及处理顺序，保留必要的参数并列。"),
    "validation": (
        "说明用什么独立观测检验哪项预期，先对齐比较口径，再定位吻合区与偏差区。",
        "用于验证的材料是否也用于拟合？误差的分母和取值区间是什么？",
        "局部吻合只支持已验证条件。解释偏差需区分已排除原因和尚未验证的猜想。"),
    "results": (
        "首次报告时让读者找得到图表、比较对象与工况，再陈述真正改变判断的趋势、转折或量级。",
        "这段要突出哪个变化？不同曲线的共同基准是什么？",
        "区分原始量与归一化量、绝对差与相对变化。已有上下文能确定时无需句句重复图号和条件。"),
    "discussion": (
        "从已报告的现象推到解释，明确哪项证据能区分可能机制。必要时与前人结论比较，并说明不可直接比较的条件。",
        "是要讨论变形机理还是设计取舍？现有证据能否排除另一种原因？",
        "曲线趋势本身不等于机制验证。讨论已有结果可概括设计含义，无需为显得具体而重新罗列数值。"),
    "limits": (
        "指出结论依赖的假设和未覆盖的工况，说明这些限制具体影响哪项判断。",
        "哪些条件一变就不宜外推？",
        "保留真正影响推论的限制；不要把固定的局限与展望套到每个段尾。"),
    "conclusion": (
        "回应引言提出的问题，概括最可靠的发现及其意义，必要时交代适用边界。",
        "希望读者带走哪项可验证的判断？",
        "复述核心量值可以有新的归纳用途。避免引入正文未支持的新机理、数据和普适主张。"),
    "caption": (
        "给出对象、变量、子图对应关系和识别工况所需的信息。图注与正文各自承担明确任务。",
        "读者离开正文后，还缺什么信息才能读懂图例？",
        "核对图号、子图顺序、单位、符号和颜色对应。不从图注推断未给定的因果关系。"),
}
SUBTASKS = {"introduction": ("gap",), "results": ("validation",), "discussion": ("limits",),
            "methods": ("validation",), "conclusion": ("limits",)}
PLACEMENT = {
    "standalone": "先确定本段在前后文中的位置。只起草指定部分，缺少前文时询问相关结论或按已知材料限定范围。",
    "opening": "判断读者此时已知什么。首次陈述需要能定位对象和依据，必要时先提出问题或预期。",
    "development": "承接已定义的对象，按本段任务展开证据、比较、推导或解释。避免用连接词替代实质联系。",
    "transition": "找出上一段留下的问题或本段改变的条件。承接句可以提炼已有判断，无需独立复述两段。",
    "closing": "末句可以归纳贡献、说明取舍、界定适用范围或引出下一问题。没有新作用时允许停在结果上。",
    "whole": "先与作者确认中心判断和证据顺序，再逐节讨论。标题、摘要和结论在主体稳定后回查。",
}
EVIDENCE = {
    "unknown": "先利用对话中已有的材料；缺少影响结论的关键信息时只问最重要的一项。",
    "observation": "目前只有观察或曲线。报告所见，机理只能作为作者有依据的待验证解释，不能直接归因。",
    "supported": "说明哪项独立证据支持解释及其强度，不将局部证据扩展为一般规律。",
    "hypothesis": "明确是理论假设或推测，避免改写成实验结果或已证实机制。",
    "mixed": "按句区分本文观测、文献结论、模型预测和作者推论。不要让它们共用一个不确切的主语。",
}


def guide(state, section, position="standalone", evidence="unknown", purpose="", edition=""):
    if section not in TOPICS or position not in PLACEMENT or evidence not in EVIDENCE:
        raise ValueError("未知写作任务、位置或证据类型")
    current = read_edition(state, edition)
    cfg = settings(state)
    learned = []
    relevant = [section, *SUBTASKS.get(section, ())]
    if section == "results" and re.search(r"机理|讨论|原因|归因|机制|解释", purpose):
        relevant.insert(1, "discussion")
    for key in relevant:
        material = current["topics"].get(key, [])
        def rank(rule):
            cues = re.findall(r"[\u3400-\u9fff]{2}", purpose[:240])
            return rule["weight"] + .06 * sum(k in (rule["situation"] + rule["practice"]) for k in cues)
        for rule in sorted(material, key=rank, reverse=True)[:3 if key == section else 1]:
            learned.append({"task": key, "when": rule["situation"], "how": rule["practice"],
                            "except": rule["exception"], "check": rule["review"],
                            "english_cue": rule["english_habit"]})
    preferences = read_preferences(state)
    active = [p for p in preferences["items"] if p["section"] in relevant + ["all"]]
    intent, question, review = BRIEF[section]
    checkpoints = {}
    if section == "narrative":
        # For a compact manuscript the writer may produce all sections in one
        # pass. Supply concrete section checks even in that case.
        checkpoints = {
            name: {"focus": BRIEF[name][2],
                   "practice": (current["topics"].get(name) or [{"practice": BRIEF[name][0]}])[0]["practice"]}
            for name in ("title", "abstract", "introduction", "theory", "methods", "results", "discussion", "conclusion")}
    return {"edition": current["id"], "section": section, "objective": intent,
            "position": PLACEMENT[position], "evidence": EVIDENCE[evidence],
            "discuss_if_unsettled": question, "review": review,
            "section_checks": checkpoints,
            "learned": learned, "author_preferences": active, "max_revisions": cfg["revision_limit"],
            "instruction": "经验只适用于给定语境，作者当前要求优先。写作经验不能充当研究证据。"
                           "只使用作者提供或已核实的量值，不自行增添差值、增幅、起点或范围。"
                           "先讨论会改变主线的选择，成稿后用 audit_draft 和 resolve_review 核验。"
                           "只有通过核验的文本可以交付；正文只用中文，保留必要符号和引用。"}
