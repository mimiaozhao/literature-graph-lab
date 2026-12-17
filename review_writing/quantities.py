"""Lossless quantity relationships; no unit conversion or scientific inference."""
import re
import unicodedata


def spelling(value):
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', value)).replace('−', '-')


def number(value):
    return re.sub(r'^–(?=\d|\.)','-',spelling(value))


def source_values(fact):
    from .validation import _NUMBER
    literal=fact['source_value'] if fact['kind'] in {'reported','visual_reported'} else fact['value']
    if literal is None:return None
    literal=unicodedata.normalize('NFKC',literal).strip().replace('−','-')
    approximate=bool(re.match(r'^(?:≈|~|about\s+|approximately\s+)',literal,re.I))
    literal=re.sub(r'^(?:≈|~|about\s+|approximately\s+)','',literal,flags=re.I)
    literal=re.sub(r'^–(?=\d|\.)','-',literal)
    dimensions=re.split(r'\s*[×xX]\s*',literal)
    if len(dimensions)>1 and all(re.fullmatch(_NUMBER,x) for x in dimensions):
        return {'form':'dimensions','values':[number(x) for x in dimensions],'approximate':approximate}
    interval=re.fullmatch(r'('+_NUMBER+r')\s*(?:–|~|～|至|to|-)\s*('+_NUMBER+r')',literal)
    if interval:return {'form':'interval','values':[number(interval[1]),number(interval[2])],'approximate':approximate}
    scalar=re.fullmatch(_NUMBER,literal)
    if scalar:return {'form':'scalar','values':[number(literal)],'approximate':approximate}
    pieces=re.split(r'\s*(?:,\s*(?:and\s*)?|、|，|\band\b|和)\s*',literal)
    if len(pieces)>1 and all(re.fullmatch(_NUMBER,x) for x in pieces):
        return {'form':'discrete','values':[number(x) for x in pieces],'approximate':approximate}
    return None


def validate_descriptor(fact):
    q=fact.get('quantity')
    if not q:return
    parsed=source_values(fact)
    if not parsed:raise ValueError('QUANTITY_SOURCE_FORM_UNREADABLE: '+fact['id'])
    expected_form='scalar' if q['form']=='ratio' else q['form']
    if parsed['form']!=expected_form or parsed['values']!=[number(v) for v in q['values']]:
        raise ValueError('QUANTITY_SOURCE_RELATION_MISMATCH: '+fact['id'])
    if q['approximate']!=parsed['approximate']:raise ValueError('QUANTITY_APPROXIMATION_MISMATCH: '+fact['id'])
    if q['form']=='ratio' and not q['reference'].strip():raise ValueError('QUANTITY_RATIO_REFERENCE_REQUIRED: '+fact['id'])


def matches(match,text,fact):
    from .validation import _unit_spelling
    q=fact.get('quantity') or {}
    ratio=q.get('form')=='ratio' and match['unit']=='倍' and fact['unit']==q.get('reference')
    if ratio:
        around=text[max(0,match.start()-35):min(len(text),match.end()+35)]
        if not re.search(r'(?<![A-Za-z0-9])'+re.escape(q['reference'])+r'(?![A-Za-z0-9])',around):return False
    elif _unit_spelling(match['unit'])!=_unit_spelling(fact['unit']):return False
    parsed=source_values(fact)
    actual=source_values({'kind':'reported','source_value':match['value'],'value':match['value']})
    if not parsed or not actual:return False
    prefix=text[max(0,match.start()-25):match.start()]
    approx=bool(re.search(r'(?:≈|~|约|大约|about\s*|approximately\s*)$',prefix,re.I))
    if parsed['approximate']!=approx:return False
    if parsed['form']==actual['form'] and parsed['values']==actual['values']:return True
    # A declared discrete observation may be reported individually, but two
    # endpoints never imply that an intervening continuous interval was studied.
    return parsed['form']=='discrete' and actual['form']=='scalar' and actual['values'][0] in parsed['values']


def iter_quantities(text):
    from .validation import _NUMBER,_UNIT_EXPRESSION
    _NUMBER=_NUMBER.replace('[+\\-−]?','[+\\-−–]?')
    interval=_NUMBER+r'(?:\s*(?:–|~|～|至|to|±|-)\s*'+_NUMBER+r')'
    discrete=_NUMBER+r'(?:\s*(?:,\s*(?:and\s*)?|、|，|\band\b|和)\s*'+_NUMBER+r')+'
    dimensions=_NUMBER+r'(?:\s*[×xX]\s*'+_NUMBER+r')+'
    pattern=re.compile(r'(?<![\dA-Za-z_.])(?P<value>(?:'+dimensions+'|'+discrete+'|'+interval+'|'+_NUMBER+r'))\s*(?P<unit>'+_UNIT_EXPRESSION+r')(?![A-Za-zμµ/⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻^])')
    return pattern.finditer(text)
