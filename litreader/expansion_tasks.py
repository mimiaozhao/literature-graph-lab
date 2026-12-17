"""Use the existing generation leases, repair loop and immutable input hashes."""
from .research_tasks import ResearchTasks
from .expansion_models import PlanningResult, ScreeningResult


class ExpansionTasks(ResearchTasks):
    def bundle(self, tid):
        task = self.task(tid)
        schema = (PlanningResult if task["stage"] == "expansion_plan" else ScreeningResult).model_json_schema()
        if task["stage"] == "expansion_screen":
            ids = [p["paper_id"] for p in task["inputs"]["candidates"]]
            schema["$defs"]["Decision"]["properties"]["paper_id"]["enum"] = ids
            schema["properties"]["decisions"].update(minItems=len(ids), maxItems=len(ids))
        profile = task["profile_snapshot"]
        instructions = task["inputs"]["prompt_snapshot"][task["stage"]]
        if task['stage']=='expansion_plan' and task['inputs'].get('user_round_requirements'):
            instructions+='\n这是后续轮次策略评估。结合previous_strategy、remaining_target、available_platforms和user_round_requirements，判断是否需要扩大检索范围。在clarification中明确解释判断与变化；未经用户要求不要放宽必须条件或排除条件。返回待确认的strategy，不执行检索，不推断用户已经获得平台访问权限。'
        if task["stage"] == "expansion_screen":
            instructions += "\n摘录从句中开始也须保留原来的小写首字母；例如原文为 the potential 时，不要输出 The potential。失败反馈中的paper_id和quote_index指明需要修正的摘录。"
        return {"task_id": tid, "stage": task["stage"], "revision": task["revision"],
                "input_hash": task["input_hash"], "inputs": task["inputs"],
                "profile_snapshot": profile, "profile_hash": profile["hash"],
                "instructions": instructions, "output_schema": schema}
