"""An additive profile section; legacy persisted snapshots retain their hashes."""
from copy import deepcopy
import json
from pathlib import Path


def defaults():
    return json.loads(Path(__file__).with_name('defaults.json').read_text(encoding='utf-8'))


def validate_novelty(value):
    original=defaults()
    optional={'gap','clarify','assessment','assessment_select'}
    if not isinstance(value,dict) or not set(original)-optional <= set(value) or not set(value) <= set(original):raise ValueError('NOVELTY_CONFIG_FIELDS')
    for key in set(original)-{'options'}:
        if key in optional and key not in value:continue
        if not isinstance(value[key],str) or not value[key].strip() or len(value[key])>100000:raise ValueError('NOVELTY_PROMPT_INVALID')
    limits={'local_limit':(1,100),'batch_size':(1,5),'candidate_limit':(1,20),'max_seeds':(1,3),'max_downloads':(1,10),'max_rounds':(0,2)}
    if not isinstance(value['options'],dict) or set(value['options'])!=set(limits):raise ValueError('NOVELTY_OPTIONS_INVALID')
    for key,(low,high) in limits.items():
        if type(value['options'][key]) is not int or not low<=value['options'][key]<=high:raise ValueError('NOVELTY_OPTION_INVALID: '+key)
    return deepcopy(value)


def snapshot(profiles):
    from ..profiles import freeze_profile, default_profile
    current=profiles.get();profile=deepcopy(current['profile'])
    if profile['schema_version'] in {'reader-profile-1.2','reader-profile-1.3'}:
        if all(key in profile['novelty'] for key in ('gap','clarify','assessment','assessment_select')):return freeze_profile(current)
        for key in ('gap','clarify','assessment','assessment_select'):profile['novelty'].setdefault(key,defaults()[key])
        return freeze_profile({'revision':current['revision'],'profile':profile})
    profile.update(schema_version='reader-profile-1.2',novelty=defaults())
    profile.setdefault('planning',default_profile()['planning'])
    return freeze_profile({'revision':current['revision'],'profile':profile})
