"""Hierarchical presentation over the existing evidence-bound paragraph plan."""


def validate_outline(plan):
    nodes = plan.get("outline") or []
    if not nodes:  # Previously published flat plans remain readable.
        return
    seen, bound, previous = set(), [], 0
    for node in nodes:
        if node["id"] in seen:
            raise ValueError("OUTLINE_DUPLICATE_ID: " + node["id"])
        seen.add(node["id"])
        level = node["level"]
        if not 1 <= level <= 4 or level > previous + 1:
            raise ValueError("OUTLINE_LEVEL_INVALID: 从一级开始，不能跳级，最多四级")
        previous = level
        bound.extend(node["paragraph_ids"])
    expected = [p["id"] for p in plan["paragraphs"]]
    if bound != expected or len(bound) != len(set(bound)):
        raise ValueError("OUTLINE_PARAGRAPH_BINDING: 目录应按正文顺序覆盖每个证据段落且仅一次")
    for index, node in enumerate(nodes):
        has_children = index + 1 < len(nodes) and nodes[index + 1]["level"] > node["level"]
        if not node["paragraph_ids"] and not has_children and not node.get("evidence_gap"):
            raise ValueError("OUTLINE_EMPTY_SECTION: 末级标题需关联已有论述段落")


def numbered_outline(plan):
    nodes = plan.get("outline") or [
        {"id": p["id"], "level": 1, "title": p.get("question") or p.get("intent") or p["id"],
         "summary": p.get("intent", ""), "paragraph_ids": [p["id"]]}
        for p in plan.get("paragraphs", [])]
    counts = [0] * 4
    for node in nodes:
        level = node["level"]
        counts[level - 1] += 1
        counts[level:] = [0] * (4 - level)
        number = ".".join(str(n) for n in counts[:level])
        label = f"第{counts[0]}章" if level == 1 else number
        yield {**node, "number": number, "label": label}


def paragraph_outline(plan, paragraph_id):
    ancestors = []
    for node in numbered_outline(plan):
        ancestors = ancestors[:node["level"] - 1]
        ancestors.append({k: node[k] for k in ("id", "level", "title", "summary", "number")})
        if paragraph_id in node["paragraph_ids"]:
            return ancestors
    return []


def validate_research_binding(plan, context):
    if not context:
        return
    expected = context["outline"]["nodes"]
    actual = plan.get("outline", [])
    fields = ("id", "level", "title", "summary")
    if [[n[k] for k in fields] for n in actual] != [[n[k] for k in fields] for n in expected]:
        raise ValueError("CONFIRMED_OUTLINE_CHANGED: 保留已确认目录的ID、层级、标题、说明和顺序")
    own = {s["node_id"]: set(s["evidence_ids"]) for s in context["sections"]}
    paragraphs = {p["id"]: p for p in plan["paragraphs"]}
    for index, node in enumerate(actual):
        allowed = set(own.get(node["id"], set()))
        for child in actual[index+1:]:
            if child["level"] <= node["level"]:
                break
            allowed.update(own.get(child["id"], set()))
        for pid in node["paragraph_ids"]:
            if pid not in paragraphs:
                raise ValueError("OUTLINE_PARAGRAPH_BINDING: 目录引用不存在的段落："+pid)
            used = {eid for sentence in paragraphs[pid]["sentences"] for eid in sentence["evidence_ids"]}
            if not used <= allowed:
                raise ValueError("SECTION_EVIDENCE_OUT_OF_SCOPE: "+node["id"])
def remove_repeated_parent_bindings(plan):
    """Some generated tables of contents repeat their children's paragraph lists.

    Retain the unique direct placement; sibling duplication, missing bindings and
    out-of-order paragraphs still go through the normal strict validator.
    """
    nodes=plan.get("outline",[])
    for i,node in enumerate(nodes):
        owned=set()
        for child in nodes[i+1:]:
            if child["level"]<=node["level"]:break
            owned.update(child.get("paragraph_ids",[]))
        if owned:
            node["paragraph_ids"]=[pid for pid in node.get("paragraph_ids",[]) if pid not in owned]
    return plan

