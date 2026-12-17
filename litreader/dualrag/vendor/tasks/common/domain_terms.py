"""领域术语表（单一来源，可选覆盖）——让任务层词表与具体课题解耦。

背景
----
任务层的若干启发式词表(范式分类、维度覆盖、方法要素、应用场景)原先内嵌了
某一具体方向的术语(接触力学/摩擦学/AFM/颗粒再悬浮 等)。这些词表**不是个人
信息**,但会让发布仓库带上发布者的研究痕迹,也让换方向的人无从下手。

本模块把四张表集中到一处,并提供 DOMAIN_KEYWORDS.json 覆盖机制:
内置表保持**跨学科通用**(机理/模型/基础/方法/对象/环境/应用),开箱即用;
用户只需在仓库根放一个 JSON 即可把自己的术语叠加上去,无需改代码。

覆盖文件格式(只写要覆盖的键;`add` 追加、`set` 整体替换)
-------------------------------------------------------
    {
      "theory_re":  { "add": ["your-own-method-name"] },
      "experiment_re": { "add": ["your-instrument"] },
      "elements":   { "apparatus": { "add": ["your-device"] } },
      "applications": { "set": ["your-application-domain"] }
    }
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 内置默认表（跨学科通用，不含任何特定课题组内容）
# ---------------------------------------------------------------------------
#: 理论范式关键词（用于"理论/实验"范式分类启发式）
THEORY_TERMS: list[str] = [
    "theory", "theoretical", "model", "modelling", "modeling", "numerical",
    "simulation", "analytical", "analytic", "equation", "derivation",
    "discrete element", "monte carlo", "dns\\b", "finite element",
    "asymptotic", "perturbation",
    "理论", "模型", "数值", "模拟", "推导", "解析", "方程", "离散元", "有限元", "渐近",
]

#: 实验范式关键词
EXPERIMENT_TERMS: list[str] = [
    "experiment", "experimental", "measurement", "measured", "characteriz",
    "spectroscop", "imaging", "microscop", "calibrat", "sample preparation",
    "实验", "测量", "显微", "表征", "测试", "仪器", "标定", "成像",
]
#: 方法要素：装置 / 测量量 / 条件（供 experiment 任务要素提取）
ELEMENT_TERMS: dict[str, list[str]] = {
    "apparatus": [
        "apparatus", "instrument", "device", "sensor", "detector", "probe",
        "spectrometer", "microscope", "camera", "laser", "optical", "acoustic",
        "electrical", "magnetic",
        "装置", "仪器", "器件", "传感器", "探测器", "探针", "光谱仪",
        "显微镜", "相机", "激光", "光学", "声学", "电学", "磁学",
    ],
    "measured": [
        "force", "moment", "torque", "displacement", "strain", "stress",
        "velocity", "frequency", "amplitude", "coefficient", "response",
        "signal", "resolution", "sensitivity",
        "力", "力矩", "扭矩", "位移", "应变", "应力", "速度", "频率",
        "振幅", "系数", "响应", "信号", "分辨率", "灵敏度",
    ],
    "condition": [
        "temperature", "pressure", "humidity", "vacuum", "ambient", "load",
        "rate", "scale", "interface", "boundary",
        "温度", "压力", "湿度", "真空", "环境", "载荷", "速率", "尺度", "界面", "边界",
    ],
}

#: 应用场景关键词（供 review 证据组织按应用维度聚合）
APPLICATION_TERMS: list[str] = [
    "application", "engineering", "industrial", "device", "process",
    "performance", "reliability", "scalability", "manufacturing", "design",
    "应用", "工程", "工业", "器件", "工艺", "性能", "可靠性",
    "可扩展性", "制造", "设计",
]


# ---------------------------------------------------------------------------
# 可选覆盖
# ---------------------------------------------------------------------------
def _project_root():
    try:
        from ... import config  # type: ignore
        return config.PROJECT_DIR
    except Exception:  # noqa: BLE001
        return None


def _load_override() -> dict[str, Any]:
    root = _project_root()
    if root is None:
        return {}
    try:
        from pathlib import Path
        path = Path(root) / "DOMAIN_KEYWORDS.json"
        if not path.exists():
            return {}
        data = json.loads(path.read_text(encoding="utf-8-sig", errors="replace"))
        return data if isinstance(data, dict) else {}
    except Exception as e:  # noqa: BLE001 —— 可选配置,失败沿用默认
        logger.info("DOMAIN_KEYWORDS.json 读取失败(%s),沿用内置通用词表", e)
        return {}


def _merge_list(base: list[str], spec: Any) -> list[str]:
    if not isinstance(spec, dict):
        return base
    add = spec.get("add")
    if isinstance(add, list) and add:
        base = base + [str(x) for x in add]
    repl = spec.get("set")
    if isinstance(repl, list) and repl:
        base = [str(x) for x in repl]
    return base


def _apply() -> None:
    data = _load_override()
    if not data:
        return
    global THEORY_TERMS, EXPERIMENT_TERMS, APPLICATION_TERMS, ELEMENT_TERMS

    THEORY_TERMS = _merge_list(THEORY_TERMS, data.get("theory_re"))
    EXPERIMENT_TERMS = _merge_list(EXPERIMENT_TERMS, data.get("experiment_re"))
    APPLICATION_TERMS = _merge_list(APPLICATION_TERMS, data.get("applications"))

    el = data.get("elements")
    if isinstance(el, dict):
        for key in ("apparatus", "measured", "condition"):
            if key in el:
                ELEMENT_TERMS[key] = _merge_list(ELEMENT_TERMS.get(key, []), el[key])
    logger.info("已应用 DOMAIN_KEYWORDS.json 的领域术语覆盖")


_apply()


def theory_re() -> "re.Pattern[str]":
    return re.compile("|".join(THEORY_TERMS), re.I)


def experiment_re() -> "re.Pattern[str]":
    return re.compile("|".join(EXPERIMENT_TERMS), re.I)


def application_re() -> "re.Pattern[str]":
    return re.compile("|".join(APPLICATION_TERMS), re.I)
