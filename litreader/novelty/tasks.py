"""Reuse the reader's durable leases, hashes and idempotent submissions."""
from ..research_tasks import ResearchTasks
from ..research_schema import CandidateScreen
from .models import MODELS


class NoveltyTasks(ResearchTasks):
    def bundle(self, tid):
        task=self.task(tid);profile=task['profile_snapshot'];stage=task['stage']
        prompts=profile['profile']['novelty']
        key=stage.removeprefix('novelty_')
        from .clarification import Questions
        from .assessment import Assessment,Selection
        model=Selection if stage=='novelty_assessment_select' else Assessment if stage=='novelty_assessment' else Questions if stage=='novelty_clarify' else CandidateScreen if stage=='candidate_screen' else MODELS[stage]
        schema=model.model_json_schema()
        if stage=='novelty_assessment_select':
            if task['inputs']['papers']:
                schema['$defs']['SelectedPaper']['properties']['reading_id']['enum']=[p['reading_id'] for p in task['inputs']['papers']]
            else:schema['properties']['papers']['maxItems']=0
        if stage=='novelty_clarify':
            schema['$defs']['Question']['properties']['target_ids']['items']['enum']=[t['id'] for t in task['inputs']['targets']]
            schema['$defs']['RemainingCondition']['properties']['target_id']['enum']=[t['id'] for t in task['inputs']['targets']]
        if stage=='novelty_compare':
            count=sum(len(p['aspect_ids']) for p in task['inputs']['papers'])
            schema['properties']['comparisons'].update(minItems=count,maxItems=count)
        elif stage=='novelty_advice':
            count=len(task['inputs']['aspects']);schema['properties']['items'].update(minItems=count,maxItems=count)
        instructions=prompts['common']+'\n'+prompts[key]
        if stage=='novelty_advice':instructions+='\n'+prompts.get('gap','')
        if task['inputs'].get('user_decisions'):
            instructions+='\nUser-confirmed conditions in user_decisions and aspects.conditions supersede earlier descriptions of missing inputs. Only unspecified_conditions remain unresolved. These definitions are user scope, never proof of experimental results.'
        return {'task_id':tid,'stage':stage,'revision':task['revision'],'input_hash':task['input_hash'],
                'inputs':task['inputs'],'profile_snapshot':profile,'profile_hash':profile['hash'],
                'instructions':instructions, 'output_schema':schema}
