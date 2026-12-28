"""Join independent signal decisions with the whole-paragraph review.

The model supplies choices, never text for the UI. All anchors are computed
from offsets in the checked draft. Disputed locations are suggestion-only.
"""
from collections import defaultdict
from .review_style import AXES,location


SIGNALS={'catalogue':'organization','instructional':'voice','coda':'ending','calque':'diction'}
POSITIVE={'wordy','compare'}


def attach(packet,paragraphs,flags,style):
    if not style:return
    entries={(p.section,p.number):p for p in paragraphs}
    anchors=[]
    by_section=defaultdict(list)
    for seg in packet['style']['segments']:
        at=(seg['section'],seg['paragraph'])
        answers={key:style['decisions'][seg['id']+'_'+key] for key in AXES}
        by_section[at].append((seg,answers))
        choice=answers['organization']
        if choice.startswith('link_s'):
            # Resolve each chosen sentence separately, never include unchosen
            # intervening sentences as supporting evidence.
            points=[location(entries[at],*seg['spans'][int(i)-1]) for i in choice[6:].split('_s')]
            anchors.append({**points[0],'support':points,
                            'source_count':len(set(entries[at].sources))})
    # Register selections for each exact sentence independently. A decision
    # on a neighbouring sentence must not clear or rewrite the current one.
    judgments=defaultdict(list)
    positive={key:set() for key in AXES}
    program_retained=[]
    for f in flags:
        axis=SIGNALS.get(f['rule'])
        if not axis:continue
        decision=f.get('decision')
        for span in f['spans']:
            coord=(span['section'],span['paragraph'])
            pos=coord+(axis,)+( () if axis=='organization' else (span['start'],span['end']) )
            judgments[pos].append(decision)
            if decision in POSITIVE:
                positive[axis].add(coord)
                for seg,votes in by_section[coord]:
                    if not seg['spans'][0][0]<=span['start']<seg['spans'][-1][1]:continue
                    other=votes[axis]
                    if other in ('clear','unsure') or other.startswith('link_s'):
                        f['disputed']=True
            elif decision not in ('unsure',None):
                program_retained.append({'axis':axis,'span':span,'id':f['id']})
    for f in flags:
        if f.get('origin')!='paragraph_review':continue
        axis=f['rule'].removeprefix('style_')
        for span in f['spans']:
            coord=(span['section'],span['paragraph'])
            positive[axis].add(coord)
            pos=coord+(axis,)+( () if axis=='organization' else (span['start'],span['end']) )
            if any(d not in POSITIVE for d in judgments.get(pos,())):
                f['disputed']=True
    style.update(links=anchors,retained=program_retained,
                 combined_counts={k:len(v)for k,v in positive.items()},
                 flagged_paragraphs=len(set().union(*positive.values())),
                 disputed=sum(bool(f.get('disputed')) for f in flags))
